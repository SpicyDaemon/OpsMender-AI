"""SSO, SMTP and voice with a stored secret this server's key cannot open
(M1-208).

Each secret is saved under one key and the server then runs on another, as
after a key change before ``opsmender rotate-secrets``. Every path that
opens it answers with a refusal that names the cause instead of HTTP 500 or
an uncaught error: SSO sign-in fails closed with 503, admin actions say why
and how to get out, background senders record a failed delivery, and the
settings pages still load. A new secret saved over the unreadable one works.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth.signin_throttle import SignInThrottle
from backend.db.repos import (
    IncidentPageRepo,
    IncidentRepo,
    OrgEmailSettingsRepo,
    OrgSSOConfigRepo,
    OrgVoiceSettingsRepo,
    ReportScheduleRepo,
    UserNotificationPrefRepo,
    UserRepo,
)
from backend.paging import notification_escalation as ne
from backend.paging.dispatch import dispatch_page
from backend.paging.responders import send_request_emails
from backend.reports.scheduler import ReportScheduler
from tests.test_api import (
    TEST_ORG_ID,
    app as _app_fixture,
    auth_headers as _auth_headers_fixture,
)
from tests.test_sso import _patch_idp

app = pytest.fixture(_app_fixture.__wrapped__)
auth_headers = pytest.fixture(_auth_headers_fixture.__wrapped__)

KEY_A = "fake-settings-test-key-a"
KEY_B = "fake-settings-test-key-b"
UNREADABLE = "cannot be read with this server's secret key"
SSO_UNAVAILABLE = "Single sign-on is not available. Contact an administrator."

SSO = {
    "provider": "oidc",
    "discovery_url": "https://idp.example.com/.well-known/openid-configuration",
    "client_id": "opsmender-app",
    "client_secret": "fake-sso-client-secret",
}
EMAIL = {
    "host": "smtp.example.test",
    "port": 587,
    "security": "starttls",
    "username": "ops",
    "password": "fake-smtp-password",
    "from_name": "OpsMender",
    "from_address": "ops@example.test",
}
VOICE = {
    "enabled": True,
    "account_sid": "ACFAKE",
    "auth_token": "fake-voice-token",
    "sms_from_number": "+15551111111",
    "voice_from_number": "+15552222222",
}
SECRETS = (KEY_A, KEY_B, SSO["client_secret"], EMAIL["password"], VOICE["auth_token"])


@pytest.fixture
async def client(app):
    # An unhandled error answers 500, as a real server does, instead of
    # being raised into the test.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def key_a(monkeypatch):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_A)


def _on_key_b(monkeypatch) -> None:
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)


# The stored ciphertexts of this test, which no answer or log may carry.
STORED: list[str] = []


@pytest.fixture(autouse=True)
def _forget_stored():
    STORED.clear()
    yield
    STORED.clear()


async def _stored_values(app) -> list[str]:
    async with app.state.session_factory() as db:
        sso = await OrgSSOConfigRepo.get_for_org(db, TEST_ORG_ID)
        email = await OrgEmailSettingsRepo.get_for_org(db, TEST_ORG_ID)
        voice = await OrgVoiceSettingsRepo.get_for_org(db, TEST_ORG_ID)
    values = (
        sso and sso.client_secret_encrypted,
        email and email.password_encrypted,
        voice and voice.auth_token_encrypted,
    )
    return [value for value in values if value]


async def _save(app, client, headers, method, path, body) -> None:
    saved = await client.request(method, path, json=body, headers=headers)
    assert saved.status_code == 200, saved.text
    STORED.extend(await _stored_values(app))


async def _save_sso(app, client, headers) -> None:
    path = f"/organizations/{TEST_ORG_ID}/sso"
    await _save(app, client, headers, "PUT", path, SSO)


async def _save_email(app, client, headers) -> None:
    path = f"/organizations/{TEST_ORG_ID}/email-settings"
    await _save(app, client, headers, "PUT", path, EMAIL)


async def _save_voice(app, client, headers) -> None:
    await _save(app, client, headers, "PUT", "/api/v1/voice-settings", VOICE)


def _no_secret_in(*texts: str) -> None:
    assert STORED, "a test checks against what it stored"
    for text in texts:
        for secret in (*SECRETS, *STORED):
            assert secret not in text


def _logged(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records)


def _assert_log_names(caplog, what: str) -> None:
    logged = _logged(caplog)
    assert f"stored {what} of workspace {TEST_ORG_ID} cannot be opened" in logged
    assert "opsmender doctor" in logged
    assert "opsmender rotate-secrets --old-key-env NAME" in logged
    _no_secret_in(logged)


# ---------------------------------------------------------------------------
# SSO
# ---------------------------------------------------------------------------


async def test_sso_sign_in_fails_closed_with_503(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_sso(app, client, auth_headers)
    _on_key_b(monkeypatch)

    async def no_exchange(*args, **kwargs):
        raise AssertionError("the IdP must not be asked")

    from backend.api.routes import sso as sso_route

    monkeypatch.setattr(sso_route, "exchange_code", no_exchange)
    app.state.signin_throttle = SignInThrottle(
        account_limit=3, address_limit=3, window_seconds=600
    )

    with caplog.at_level(logging.WARNING):
        login = await client.get("/auth/sso/test-org/login", follow_redirects=False)
        callbacks = [
            await client.get(
                "/auth/sso/test-org/callback?code=stub&state=stub",
                follow_redirects=False,
            )
            for _ in range(5)
        ]

    for answer in (login, *callbacks):
        # No redirect, no token: the visitor learns only that SSO is not
        # available; a server-side condition, not counted as a failed
        # sign-in (so no 429 after the throttle's limit).
        assert answer.status_code == 503
        assert answer.json() == {"detail": SSO_UNAVAILABLE}
        assert "location" not in answer.headers
        assert "decrypt" not in answer.text and "key" not in answer.text
    _assert_log_names(caplog, "SSO client secret")
    _no_secret_in(login.text)


async def test_sso_settings_load_and_a_save_must_enter_the_secret_again(
    app, client, auth_headers, key_a, monkeypatch
):
    await _save_sso(app, client, auth_headers)
    async with app.state.session_factory() as db:
        before = (
            await OrgSSOConfigRepo.get_for_org(db, TEST_ORG_ID)
        ).client_secret_encrypted
    _on_key_b(monkeypatch)

    page = await client.get(f"/organizations/{TEST_ORG_ID}/sso", headers=auth_headers)
    assert page.status_code == 200
    assert page.json()["has_client_secret"] is True

    kept = {k: v for k, v in SSO.items() if k != "client_secret"}
    refused = await client.put(
        f"/organizations/{TEST_ORG_ID}/sso", json=kept, headers=auth_headers
    )
    assert refused.status_code == 400
    detail = refused.json()["detail"]
    assert "SSO client secret" in detail and UNREADABLE in detail
    assert "Enter it again" in detail
    async with app.state.session_factory() as db:
        row = await OrgSSOConfigRepo.get_for_org(db, TEST_ORG_ID)
        assert row.client_secret_encrypted == before  # neither kept nor dropped
    _no_secret_in(refused.text, page.text)

    # A new secret is the way out: sign-in starts again.
    await _save_sso(app, client, auth_headers)
    _patch_idp(monkeypatch)
    login = await client.get("/auth/sso/test-org/login", follow_redirects=False)
    assert login.status_code == 302
    query = parse_qs(urlparse(login.headers["location"]).query)
    assert query["client_id"] == ["opsmender-app"]


async def test_turning_sso_off_keeps_the_secret(
    app, client, auth_headers, key_a, monkeypatch
):
    """A save that turns SSO off needs no secret and keeps it as it is, as
    on main; sign-in then says SSO is not enabled."""
    await _save_sso(app, client, auth_headers)
    before = await _stored_values(app)
    _on_key_b(monkeypatch)

    off = {k: v for k, v in SSO.items() if k != "client_secret"}
    off["is_active"] = False
    saved = await client.put(
        f"/organizations/{TEST_ORG_ID}/sso", json=off, headers=auth_headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["is_active"] is False
    assert await _stored_values(app) == before
    login = await client.get("/auth/sso/test-org/login", follow_redirects=False)
    assert login.status_code == 400
    assert "not enabled" in login.json()["detail"]


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------


async def test_email_settings_load_and_test_says_why(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_email(app, client, auth_headers)
    _on_key_b(monkeypatch)

    def no_channel(settings):
        raise AssertionError("nothing is sent")

    monkeypatch.setattr(
        "backend.api.routes.organizations.build_email_channel", no_channel
    )
    path = f"/organizations/{TEST_ORG_ID}/email-settings"
    with caplog.at_level(logging.WARNING):
        page = await client.get(path, headers=auth_headers)
        test = await client.post(
            f"{path}/test", json={"recipient": "a@example.test"}, headers=auth_headers
        )

    assert page.status_code == 200
    body = page.json()
    assert body["configured"] is True
    assert body["has_password"] is True
    assert body["host"] == EMAIL["host"] and body["source"] == "database"

    assert test.status_code == 200
    assert test.json()["success"] is False
    detail = test.json()["detail"]
    assert "SMTP password" in detail and UNREADABLE in detail
    assert "Enter it again" in detail and "opsmender rotate-secrets" in detail
    _assert_log_names(caplog, "SMTP password")
    _no_secret_in(page.text, test.text)


async def test_email_save_must_enter_the_password_again(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_email(app, client, auth_headers)
    async with app.state.session_factory() as db:
        before = (
            await OrgEmailSettingsRepo.get_for_org(db, TEST_ORG_ID)
        ).password_encrypted
    _on_key_b(monkeypatch)
    path = f"/organizations/{TEST_ORG_ID}/email-settings"

    kept = {k: v for k, v in EMAIL.items() if k != "password"}
    with caplog.at_level(logging.WARNING):
        refused = await client.put(path, json=kept, headers=auth_headers)
    assert refused.status_code == 400
    _assert_log_names(caplog, "SMTP password")
    assert "SMTP password" in refused.json()["detail"]
    assert "Enter it again" in refused.json()["detail"]
    async with app.state.session_factory() as db:
        row = await OrgEmailSettingsRepo.get_for_org(db, TEST_ORG_ID)
        assert row.password_encrypted == before
    _no_secret_in(refused.text)

    class FakeChannel:
        async def send(self, **kwargs):
            from backend.paging.dispatch import DeliveryAttempt

            return DeliveryAttempt("email", "sent")

    monkeypatch.setattr(
        "backend.api.routes.organizations.build_email_channel",
        lambda settings: FakeChannel(),
    )
    await _save_email(app, client, auth_headers)
    test = await client.post(
        f"{path}/test", json={"recipient": "a@example.test"}, headers=auth_headers
    )
    assert test.json()["success"] is True


async def test_password_reset_and_invite_answer_with_the_link_and_the_cause(
    app, client, auth_headers, key_a, monkeypatch
):
    await _save_email(app, client, auth_headers)
    async with app.state.session_factory() as db:
        target = await UserRepo.create(
            db,
            username="reset-target",
            email="reset-target@example.test",
            password_hash="unused-test-hash",
            primary_org_id=TEST_ORG_ID,
        )
        target_id = target.id
        await db.commit()
    _on_key_b(monkeypatch)

    reset = await client.post(
        f"/auth/users/{target_id}/reset-password", headers=auth_headers
    )
    assert reset.status_code == 200, reset.text
    assert "token=" in reset.json()["url"]
    assert reset.json()["email_sent"] is False
    assert UNREADABLE in reset.json()["email_error"]

    invite = await client.post(
        f"/organizations/{TEST_ORG_ID}/invites",
        json={"email": "new-person@example.test", "role": "operator"},
        headers=auth_headers,
    )
    assert invite.status_code == 201, invite.text
    assert invite.json()["url"]
    assert invite.json()["email_sent"] is False
    assert UNREADABLE in invite.json()["email_error"]
    _no_secret_in(reset.text, invite.text)


async def test_scheduled_report_records_the_cause_and_logs_it_once(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_email(app, client, auth_headers)
    now = datetime(2026, 6, 19, tzinfo=timezone.utc)
    async with app.state.session_factory() as db:
        schedule = await ReportScheduleRepo.create(
            db,
            TEST_ORG_ID,
            name="Weekly",
            cadence="weekly",
            recipients=["ops@example.test"],
            filters={},
            format="csv",
            next_run_at=now,
        )
        await db.commit()
        schedule_id = schedule.id
    _on_key_b(monkeypatch)

    with caplog.at_level(logging.WARNING):
        assert await ReportScheduler(app.state.session_factory).tick(now=now) == 1

    async with app.state.session_factory() as db:
        row = await ReportScheduleRepo.get_by_id(db, TEST_ORG_ID, schedule_id)
        assert UNREADABLE in row.last_error and "SMTP password" in row.last_error
        assert row.next_run_at.replace(tzinfo=timezone.utc) > now
    warnings = [r for r in caplog.records if "SMTP password" in r.getMessage()]
    assert len(warnings) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    _no_secret_in(_logged(caplog), row.last_error)


async def test_responder_request_email_is_skipped_not_raised(
    app, client, auth_headers, key_a, monkeypatch
):
    await _save_email(app, client, auth_headers)
    _on_key_b(monkeypatch)
    async with app.state.session_factory() as db:
        sent = await send_request_emails(
            db,
            TEST_ORG_ID,
            requests=[],
            incident=None,
            actor=None,
            base_url=None,
        )
    assert sent == 0


# ---------------------------------------------------------------------------
# Voice
# ---------------------------------------------------------------------------


async def test_voice_settings_load_test_says_why_and_a_save_must_enter_it_again(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_voice(app, client, auth_headers)
    async with app.state.session_factory() as db:
        before = (
            await OrgVoiceSettingsRepo.get_for_org(db, TEST_ORG_ID)
        ).auth_token_encrypted
    _on_key_b(monkeypatch)

    async def no_provider(*args, **kwargs):
        raise AssertionError("the provider must not be asked")

    monkeypatch.setattr(
        "backend.api.routes.voice_settings.verify_twilio_credentials", no_provider
    )
    with caplog.at_level(logging.WARNING):
        page = await client.get("/api/v1/voice-settings", headers=auth_headers)
        test = await client.post("/api/v1/voice-settings/test", headers=auth_headers)
        availability = await client.get(
            "/api/v1/paging/channel-availability", headers=auth_headers
        )

    assert page.status_code == 200
    assert page.json()["configured"] is True
    assert page.json()["auth_token_set"] is True
    assert page.json()["source"] == "database"
    assert test.status_code == 200
    assert test.json()["ok"] is False
    assert "voice auth token" in test.json()["message"]
    assert UNREADABLE in test.json()["message"]
    assert availability.status_code == 200
    assert availability.json() == {"sms": False, "voice": False}
    _assert_log_names(caplog, "voice auth token")
    _no_secret_in(page.text, test.text)

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refused = await client.put(
            "/api/v1/voice-settings",
            json={"account_sid": "ACFAKE2"},
            headers=auth_headers,
        )
    assert refused.status_code == 400
    _assert_log_names(caplog, "voice auth token")
    assert "voice auth token" in refused.json()["detail"]
    assert "Enter it again" in refused.json()["detail"]
    async with app.state.session_factory() as db:
        row = await OrgVoiceSettingsRepo.get_for_org(db, TEST_ORG_ID)
        assert row.auth_token_encrypted == before
        assert row.account_sid == "ACFAKE"
    _no_secret_in(refused.text, availability.text)

    await _save_voice(app, client, auth_headers)
    availability = await client.get(
        "/api/v1/paging/channel-availability", headers=auth_headers
    )
    assert availability.json() == {"sms": True, "voice": True}


async def _page_by_sms_and_voice(db):
    """An operator with a phone, a P0 incident and its page, routed to SMS
    and voice call."""
    user = await UserRepo.create(
        db,
        username="operator",
        email="operator@example.test",
        password_hash="x",
        role="operator",
        primary_org_id=TEST_ORG_ID,
    )
    user.phone = "+15553333333"
    incident = await IncidentRepo.create(
        db,
        TEST_ORG_ID,
        title="Payment path down",
        description="checkout failures",
        priority="P0",
        response_mode="page",
    )
    page = await IncidentPageRepo.create(
        db, TEST_ORG_ID, incident_id=incident.id, user_id=user.id
    )
    await UserNotificationPrefRepo.upsert(
        db, TEST_ORG_ID, user.id, channels={}, routing={"P0": ["sms", "voice"]}
    )
    await db.commit()
    return user, incident, page


def _mock_provider(monkeypatch) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    import backend.paging.channels as channels

    monkeypatch.setattr(
        channels,
        "_default_http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: requests.append(r) or httpx.Response(201, json={})
            )
        ),
    )
    return requests


async def test_paging_records_a_failed_delivery_and_uses_no_other_credentials(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    await _save_voice(app, client, auth_headers)
    _on_key_b(monkeypatch)

    requests = _mock_provider(monkeypatch)
    asked: list[str] = []

    def factory(key):
        asked.append(key)
        return None

    async with app.state.session_factory() as db:
        user, incident, page = await _page_by_sms_and_voice(db)
        with caplog.at_level(logging.WARNING):
            result = await dispatch_page(
                db,
                TEST_ORG_ID,
                incident=incident,
                user=user,
                page=page,
                channel_factory=factory,
            )
            staged = await ne.build_notification_sender(factory)(
                db,
                TEST_ORG_ID,
                channel_id="voice",
                incident=incident,
                user=user,
                subject="s",
                body="b",
            )

    outcomes = {a.channel: (a.status, a.error) for a in result.attempts}
    assert set(outcomes) == {"sms", "voice"}
    for status, error in outcomes.values():
        assert status == "failed"
        assert "voice auth token" in error and UNREADABLE in error
    assert staged[0] == "failed" and UNREADABLE in staged[1]
    _no_secret_in(staged[1])
    assert requests == [] and asked == []
    # Once per delivery attempt: sms and voice of the page, voice staged.
    warnings = [r for r in caplog.records if "voice auth token" in r.getMessage()]
    assert len(warnings) == 3
    _no_secret_in(_logged(caplog), *(e for _, e in outcomes.values()))


async def test_turning_calling_off_keeps_the_token_and_pages_use_the_environment(
    app, client, auth_headers, key_a, monkeypatch
):
    """Turning calling off needs no token and keeps the stored one as it
    is, so paging goes back to the environment's account, as on main.
    Leaving calling on without the token is still refused."""
    await _save_voice(app, client, auth_headers)
    before = (await _stored_values(app))[0]
    _on_key_b(monkeypatch)
    monkeypatch.setenv("OPSMENDER_TWILIO_ACCOUNT_SID", "ACENV")
    monkeypatch.setenv("OPSMENDER_TWILIO_AUTH_TOKEN", "fake-env-token")
    monkeypatch.setenv("OPSMENDER_TWILIO_FROM_NUMBER", "+15550000000")

    # What the page sends: every field but the token.
    off = {k: v for k, v in VOICE.items() if k != "auth_token"} | {"enabled": False}
    saved = await client.put("/api/v1/voice-settings", json=off, headers=auth_headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["enabled"] is False
    assert saved.json()["source"] == "environment"
    assert await _stored_values(app) == [before]  # neither dropped nor rewritten

    requests = _mock_provider(monkeypatch)
    async with app.state.session_factory() as db:
        user, incident, page = await _page_by_sms_and_voice(db)
        result = await dispatch_page(
            db,
            TEST_ORG_ID,
            incident=incident,
            user=user,
            page=page,
            channel_factory=lambda key: None,
        )
    assert {a.channel: a.status for a in result.attempts} == {
        "sms": "sent",
        "voice": "sent",
    }
    assert len(requests) == 2
    assert all("/Accounts/ACENV/" in str(r.url) for r in requests)

    # A save that leaves `enabled` out keeps calling off, so it needs no
    # token either.
    sid_only = await client.put(
        "/api/v1/voice-settings",
        json={"account_sid": "ACFAKE3"},
        headers=auth_headers,
    )
    assert sid_only.status_code == 200, sid_only.text
    assert sid_only.json()["enabled"] is False
    assert sid_only.json()["account_sid"] == "ACFAKE3"
    assert await _stored_values(app) == [before]

    # Turning it on again without the token is refused, as is any save
    # that leaves calling on.
    for body in ({"enabled": True}, off | {"enabled": True}):
        refused = await client.put(
            "/api/v1/voice-settings", json=body, headers=auth_headers
        )
        assert refused.status_code == 400
        assert "voice auth token" in refused.json()["detail"]
    assert await _stored_values(app) == [before]
    async with app.state.session_factory() as db:
        assert (
            await OrgVoiceSettingsRepo.get_for_org(db, TEST_ORG_ID)
        ).enabled is False


async def test_my_routing_test_reports_the_cause(
    app, client, auth_headers, key_a, monkeypatch
):
    await _save_voice(app, client, auth_headers)
    async with app.state.session_factory() as db:
        admin = await UserRepo.get_by_username(db, "testadmin")
        admin.phone = "+15553333333"
        await UserNotificationPrefRepo.upsert(
            db, TEST_ORG_ID, admin.id, channels={}, routing={"P0": ["sms"]}
        )
        await db.commit()
    _on_key_b(monkeypatch)

    answer = await client.post(
        "/users/me/notification-preferences/test", headers=auth_headers
    )
    assert answer.status_code == 200, answer.text
    sms = [r for r in answer.json()["results"] if r["channel"] == "sms"]
    assert len(sms) == 1
    assert sms[0]["status"] == "failed" and UNREADABLE in sms[0]["detail"]
    _no_secret_in(answer.text)


# ---------------------------------------------------------------------------
# A missing key is a different fault
# ---------------------------------------------------------------------------


async def test_a_missing_key_is_not_taken_for_an_unreadable_secret(
    app, client, auth_headers, key_a, monkeypatch
):
    """Only a value the key does not open gets the refusal. A server with
    no key configured at all still fails loudly."""
    import backend.auth.secrets as secrets

    await _save_sso(app, client, auth_headers)

    def no_key():
        raise RuntimeError("Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET")

    monkeypatch.setattr(secrets, "secret_keys", no_key)
    login = await client.get("/auth/sso/test-org/login", follow_redirects=False)
    assert login.status_code == 500
    assert SSO_UNAVAILABLE not in login.text
    assert "location" not in login.headers


async def test_with_no_key_email_and_voice_fail_as_before(
    app, client, auth_headers, key_a, monkeypatch
):
    """No key configured is not an unreadable secret: a save that keeps the
    stored value goes through as on main, and reading it still fails."""
    import backend.auth.secrets as secrets

    await _save_email(app, client, auth_headers)
    await _save_voice(app, client, auth_headers)
    before = await _stored_values(app)

    def no_key():
        raise RuntimeError("Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET")

    monkeypatch.setattr(secrets, "secret_keys", no_key)
    kept = {k: v for k, v in EMAIL.items() if k != "password"}
    saved = await client.put(
        f"/organizations/{TEST_ORG_ID}/email-settings",
        json=kept,
        headers=auth_headers,
    )
    assert saved.status_code == 200, saved.text
    assert "cannot be kept" not in saved.text
    assert await _stored_values(app) == before

    for answer in (
        await client.get("/api/v1/voice-settings", headers=auth_headers),
        await client.post("/api/v1/voice-settings/test", headers=auth_headers),
        await client.post(
            f"/organizations/{TEST_ORG_ID}/email-settings/test",
            json={"recipient": "a@example.test"},
            headers=auth_headers,
        ),
    ):
        assert answer.status_code == 500
        assert UNREADABLE not in answer.text
