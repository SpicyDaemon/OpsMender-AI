"""OIDC and SAML sign-in do not link an account with MFA, and a link they
make is recorded.

Both callbacks find an existing account by the email the identity provider
asserts. One that already signs in through single sign-on signs in as
before, also by the other protocol or under a workspace slug since renamed
(one workspace per install), and an unknown email gets a new account, as
before. Any other account is linked to the provider: refused (403) before
anything about it changes when it has MFA, since whoever can change the
provider's settings could otherwise sign in as it without its second
factor; otherwise linked, with one Activity entry and a notice in the
owner's Inbox, and an MFA setup it never confirmed is dropped.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest
from httpx import AsyncClient
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql

from backend.api.auth import create_access_token, hash_password
from backend.api.routes import saml as saml_route
from backend.api.routes import sso as sso_route
from backend.auth.secrets import encrypt_secret
from backend.db.models import AuditEntry, InAppNotification, UserMFA, UserOrganization
from backend.db.repos import UserMFARepo, UserNotificationPrefRepo, UserRepo
from tests.test_saml import SAMPLE_IDP_METADATA
from tests.test_sso import (
    TEST_ORG_ID,
    _patch_idp,
    app as _app_fixture,
    auth_headers as _auth_headers_fixture,
    client as _client_fixture,
)

app = pytest.fixture(_app_fixture.__wrapped__)
client = pytest.fixture(_client_fixture.__wrapped__)
auth_headers = pytest.fixture(_auth_headers_fixture.__wrapped__)

MFA_REFUSED = (
    "This account is protected by MFA, so single sign-on can't link it. "
    "Sign in with your password and turn MFA off under Profile & Settings, "
    "or ask an admin to reset your MFA from People, then use single sign-on "
    "again."
)
LOCAL_ONLY = "MFA enrollment is available for local accounts only."


async def _set_up(client: AsyncClient, auth_headers, monkeypatch, protocol: str):
    """This workspace's OIDC or SAML provider, set up and active, with the
    identity provider's side replaced by stubs."""
    if protocol == "oidc":
        saved = await client.put(
            f"/organizations/{TEST_ORG_ID}/sso",
            json={
                "provider": "oidc",
                "discovery_url": "https://idp.example.com/.well-known/openid-configuration",
                "client_id": "opsmender-app",
                "client_secret": "fake-client-secret",
                "default_role": "viewer",
            },
            headers=auth_headers,
        )
        _patch_idp(monkeypatch)
    else:
        monkeypatch.setenv("OPSMENDER_SAML_SP_CERT", "fake-cert")
        monkeypatch.setenv("OPSMENDER_SAML_SP_KEY", "fake-key")
        saved = await client.put(
            f"/organizations/{TEST_ORG_ID}/saml",
            json={"idp_metadata_xml": SAMPLE_IDP_METADATA, "default_role": "viewer"},
            headers=auth_headers,
        )

        async def _metadata(_config):
            return {"entityId": "https://idp.example.com/saml"}

        monkeypatch.setattr(saml_route, "fetch_idp_metadata", _metadata)
        monkeypatch.setattr(saml_route, "build_settings", lambda **_kwargs: object())
    assert saved.status_code == 200, saved.text


@pytest.fixture(params=["oidc", "saml"])
async def provider(request, client: AsyncClient, auth_headers, monkeypatch):
    await _set_up(client, auth_headers, monkeypatch, request.param)
    return request.param


async def _sign_in(client: AsyncClient, monkeypatch, provider: str, email: str):
    """The provider's callback, for a person it vouches for as ``email``."""
    if provider == "oidc":

        async def _exchange(config, *, code, redirect_uri, nonce=None):
            return {"email": email, "nonce": nonce}

        monkeypatch.setattr(sso_route, "exchange_code", _exchange)
        login = await client.get("/auth/sso/test-org/login", follow_redirects=False)
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
        return await client.get(
            f"/auth/sso/test-org/callback?code=stub&state={state}",
            follow_redirects=False,
        )

    def _assertion(**_kwargs):
        return (
            {"email": [email]},
            "name-id",
            f"assertion-{uuid.uuid4()}",
            datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    monkeypatch.setattr(saml_route, "process_acs", _assertion)
    return await client.post(
        "/auth/saml/test-org/acs",
        data={"SAMLResponse": "stub"},
        follow_redirects=False,
    )


async def _account(
    app,
    email: str,
    *,
    auth_source: str = "local",
    member: bool = True,
    mfa: str | None = None,
    secret: str | None = None,
) -> uuid.UUID:
    """An account in the workspace; ``mfa`` is ``"enabled"`` or ``"pending"``
    (set up and not yet confirmed), with ``secret`` as its TOTP secret."""
    async with app.state.session_factory() as db:
        user = await UserRepo.create(
            db,
            username=email.split("@")[0],
            email=email,
            password_hash=hash_password("fake-password-1"),
            auth_source=auth_source,
            role="operator",
            primary_org_id=TEST_ORG_ID,
        )
        if member:
            await UserRepo.add_to_organization(
                db, user_id=user.id, org_id=TEST_ORG_ID, role="operator"
            )
        if mfa is not None:
            row = await UserMFARepo.upsert_pending(
                db,
                user.id,
                totp_secret_encrypted=encrypt_secret(secret or pyotp.random_base32()),
            )
            if mfa == "enabled":
                await UserMFARepo.enable(db, row, recovery_codes=["fake-code-hash"])
        await db.commit()
        return user.id


async def _state(app, email: str) -> tuple:
    """What a sign-in could change about the account."""
    async with app.state.session_factory() as db:
        user = await UserRepo.get_by_email(db, email)
        memberships = (
            await db.execute(
                select(UserOrganization.org_id, UserOrganization.role).where(
                    UserOrganization.user_id == user.id
                )
            )
        ).all()
        return (
            user.auth_source,
            user.primary_org_id,
            user.role,
            user.is_active,
            sorted(memberships),
        )


async def _mfa_row(app, user_id: uuid.UUID) -> UserMFA | None:
    async with app.state.session_factory() as db:
        return await UserMFARepo.get(db, user_id)


async def _links(app) -> list[AuditEntry]:
    async with app.state.session_factory() as db:
        stmt = select(AuditEntry).where(AuditEntry.entry_type == "sso_account_linked")
        return list((await db.execute(stmt)).scalars().all())


async def _notices(app) -> list[InAppNotification]:
    async with app.state.session_factory() as db:
        stmt = select(InAppNotification).where(
            InAppNotification.event_type == "account.sso_linked"
        )
        return list((await db.execute(stmt)).scalars().all())


@contextmanager
def _mfa_statements(app):
    """The statements sent for the MFA table, as PostgreSQL gets them (SQLite
    renders no row lock)."""
    engine = app.state.session_factory.kw["bind"].sync_engine
    sent: list[str] = []

    def _record(_connection, statement, *_args) -> None:
        text = str(statement.compile(dialect=postgresql.dialect()))
        if " user_mfa" in text:
            sent.append(" ".join(text.split()))

    event.listen(engine, "before_execute", _record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_execute", _record)


def _signed_in(resp) -> bool:
    return resp.status_code == 302 and "/login#sso_token=" in resp.headers.get(
        "location", ""
    )


@pytest.mark.parametrize(
    ("auth_source", "sso"),
    [
        ("oidc:test-org", True),
        ("saml:test-org", True),
        ("oidc:old-org", True),
        ("local", False),
        ("", False),
        (None, False),
        ("OIDC:test-org", False),
        ("oidc", False),
        ("ldap:test-org", False),
    ],
)
def test_which_auth_sources_are_single_sign_on(auth_source, sso):
    assert sso_route.is_sso_source(auth_source) is sso


@pytest.mark.parametrize("secret", ["readable", "unreadable"])
async def test_an_account_with_mfa_is_not_linked(
    app, client, provider, monkeypatch, secret
):
    # Not yet a member either, so a sign-in that went ahead would add it.
    user_id = await _account(app, "ada@acme.com", member=False, mfa="enabled")
    if secret == "unreadable":
        async with app.state.session_factory() as db:
            row = await db.get(UserMFA, user_id)
            row.totp_secret_encrypted = "not-a-ciphertext"
            await db.commit()
    before = await _state(app, "ada@acme.com")

    resp = await _sign_in(client, monkeypatch, provider, "ada@acme.com")

    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == MFA_REFUSED
    assert "sso_token" not in resp.headers.get("location", "")
    assert await _state(app, "ada@acme.com") == before
    assert before[0] == "local" and before[4] == []
    assert (await _mfa_row(app, user_id)).enabled_at is not None
    assert await _links(app) == []
    assert await _notices(app) == []


@pytest.mark.parametrize("mfa", [None, "pending"], ids=["no-mfa", "mfa-not-confirmed"])
async def test_an_account_without_mfa_is_linked_and_recorded(
    app, client, provider, monkeypatch, mfa
):
    user_id = await _account(app, "bea@acme.com", mfa=mfa)

    resp = await _sign_in(client, monkeypatch, provider, "bea@acme.com")

    assert _signed_in(resp), resp.text
    source = f"{provider}:test-org"
    assert await _state(app, "bea@acme.com") == (
        source,
        TEST_ORG_ID,
        "operator",
        True,
        [(TEST_ORG_ID, "operator")],
    )
    # A setup never confirmed does not survive the link.
    assert await _mfa_row(app, user_id) is None
    [entry] = await _links(app)
    assert entry.org_id == TEST_ORG_ID
    assert entry.tool_parameters == {"user_id": str(user_id)}
    assert entry.result == {
        "auth_source_before": "local",
        "auth_source_after": source,
    }
    [notice] = await _notices(app)
    assert notice.user_id == user_id
    assert notice.category == "account"
    assert notice.title == "Your account was linked to single sign-on"
    assert notice.body.startswith(f"Single sign-on ({provider.upper()}) signed you in")


async def test_a_setup_begun_before_the_link_cannot_be_confirmed_after_it(
    app, client, provider, monkeypatch
):
    secret = pyotp.random_base32()
    user_id = await _account(app, "lee@acme.com", mfa="pending", secret=secret)
    assert _signed_in(await _sign_in(client, monkeypatch, provider, "lee@acme.com"))
    session = {"Authorization": f"Bearer {create_access_token(user_id, 'operator')}"}

    confirm = await client.post(
        "/auth/mfa/confirm",
        json={"totp_code": pyotp.TOTP(secret).now()},
        headers=session,
    )

    assert confirm.status_code == 400, confirm.text
    assert confirm.json()["detail"] == LOCAL_ONLY
    assert await _mfa_row(app, user_id) is None
    status = await client.get("/auth/mfa/status", headers=session)
    assert status.json()["enabled"] is False


async def test_the_link_locks_the_mfa_row_and_removes_only_a_pending_setup(
    app, client, provider, monkeypatch
):
    await _account(app, "ann@acme.com", mfa="pending")

    with _mfa_statements(app) as sent:
        resp = await _sign_in(client, monkeypatch, provider, "ann@acme.com")

    assert _signed_in(resp), resp.text
    [read, removal] = sent
    # A confirm of the setup either commits before this read, and the link
    # refuses, or waits for the link.
    assert read.startswith("SELECT ") and read.endswith(" FOR UPDATE")
    assert removal.startswith("DELETE FROM user_mfa ")
    assert removal.endswith(" AND user_mfa.enabled_at IS NULL")


async def test_removing_a_pending_setup_leaves_a_confirmed_one(app):
    confirmed = await _account(app, "kit@acme.com", mfa="enabled")
    pending = await _account(app, "pat@acme.com", mfa="pending")

    async with app.state.session_factory() as db:
        await UserMFARepo.delete_pending(db, confirmed)
        await UserMFARepo.delete_pending(db, pending)
        await db.commit()

    assert (await _mfa_row(app, confirmed)).enabled_at is not None
    assert await _mfa_row(app, pending) is None


async def test_a_confirm_locks_the_setup_it_confirms(app, client):
    secret = pyotp.random_base32()
    user_id = await _account(app, "ola@acme.com", mfa="pending", secret=secret)
    session = {"Authorization": f"Bearer {create_access_token(user_id, 'operator')}"}

    with _mfa_statements(app) as sent:
        confirm = await client.post(
            "/auth/mfa/confirm",
            json={"totp_code": pyotp.TOTP(secret).now()},
            headers=session,
        )

    assert confirm.status_code == 200, confirm.text
    reads = [s for s in sent if s.startswith("SELECT ")]
    assert len(reads) == 1 and reads[0].endswith(" FOR UPDATE"), reads


async def test_an_sso_account_cannot_confirm_a_setup(app, client):
    # A setup left from before its link, as one made on an earlier version.
    secret = pyotp.random_base32()
    user_id = await _account(
        app, "mo@acme.com", auth_source="oidc:test-org", mfa="pending", secret=secret
    )
    session = {"Authorization": f"Bearer {create_access_token(user_id, 'operator')}"}

    confirm = await client.post(
        "/auth/mfa/confirm",
        json={"totp_code": pyotp.TOTP(secret).now()},
        headers=session,
    )

    assert confirm.status_code == 400, confirm.text
    assert confirm.json()["detail"] == LOCAL_ONLY
    assert (await _mfa_row(app, user_id)).enabled_at is None


async def test_a_user_who_muted_account_is_linked_with_no_notice(
    app, client, provider, monkeypatch
):
    user_id = await _account(app, "jo@acme.com")
    async with app.state.session_factory() as db:
        await UserNotificationPrefRepo.upsert(
            db,
            TEST_ORG_ID,
            user_id,
            routing={"in_app": {"muted_categories": ["account"]}},
        )
        await db.commit()

    resp = await _sign_in(client, monkeypatch, provider, "jo@acme.com")

    assert _signed_in(resp), resp.text
    [entry] = await _links(app)
    assert entry.tool_parameters == {"user_id": str(user_id)}
    assert await _notices(app) == []


async def test_a_first_sign_in_creates_the_account_with_no_link_entry(
    app, client, provider, monkeypatch
):
    resp = await _sign_in(client, monkeypatch, provider, "cy@acme.com")

    assert _signed_in(resp), resp.text
    assert await _state(app, "cy@acme.com") == (
        f"{provider}:test-org",
        TEST_ORG_ID,
        "viewer",
        True,
        [(TEST_ORG_ID, "viewer")],
    )
    assert await _links(app) == []
    assert await _notices(app) == []


@pytest.mark.parametrize("earlier", ["this-provider", "other-protocol", "old-slug"])
async def test_an_sso_account_signs_in_as_before(
    app, client, provider, monkeypatch, earlier
):
    # Already this workspace's SSO account, MFA row and all (as one linked
    # before this check existed): not a link, so nothing refuses it and
    # nothing is recorded. Only its auth source follows this provider.
    other = "saml" if provider == "oidc" else "oidc"
    source = {
        "this-provider": f"{provider}:test-org",
        "other-protocol": f"{other}:test-org",
        "old-slug": f"{provider}:old-org",
    }[earlier]
    user_id = await _account(app, "dee@acme.com", auth_source=source, mfa="enabled")
    before = await _state(app, "dee@acme.com")

    resp = await _sign_in(client, monkeypatch, provider, "dee@acme.com")

    assert _signed_in(resp), resp.text
    assert await _state(app, "dee@acme.com") == (f"{provider}:test-org", *before[1:])
    assert (await _mfa_row(app, user_id)).enabled_at is not None
    assert await _links(app) == []
    assert await _notices(app) == []


async def test_switching_between_oidc_and_saml_is_not_a_link(
    app, client, auth_headers, monkeypatch
):
    await _set_up(client, auth_headers, monkeypatch, "oidc")
    await _set_up(client, auth_headers, monkeypatch, "saml")

    for protocol in ["oidc", "saml", "oidc", "saml"]:
        resp = await _sign_in(client, monkeypatch, protocol, "max@acme.com")
        assert _signed_in(resp), resp.text
        assert (await _state(app, "max@acme.com"))[0] == f"{protocol}:test-org"

    assert await _links(app) == []
    assert await _notices(app) == []
