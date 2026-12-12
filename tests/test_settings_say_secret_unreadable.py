"""The email, voice and SSO settings reads say when their stored secret
cannot be read with this server's key (M1-219).

Since M1-208 a Test answers with the cause and a save without the secret
is refused, but nothing said so before either was tried. Each read now
carries one boolean: ``password_unreadable`` (email),
``auth_token_unreadable`` (voice) and ``client_secret_unreadable`` (SSO),
true only when a secret is stored and the key cannot open it. Never a
value or a ciphertext, the read still answers 200, and only admins, who
alone read these settings, get it.
"""

from __future__ import annotations

import logging

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api.auth import create_access_token
from backend.db.repos import OrgSSOConfigRepo, UserRepo
from tests.test_api import (
    TEST_ORG_ID,
    app as _app_fixture,
    auth_headers as _auth_headers_fixture,
)
from tests.test_unreadable_settings_secrets import (
    EMAIL,
    KEY_A,
    KEY_B,
    SECRETS,
    SSO,
    VOICE,
    _stored_values,
)

app = pytest.fixture(_app_fixture.__wrapped__)
auth_headers = pytest.fixture(_auth_headers_fixture.__wrapped__)

EMAIL_PATH = f"/organizations/{TEST_ORG_ID}/email-settings"
SSO_PATH = f"/organizations/{TEST_ORG_ID}/sso"
VOICE_PATH = "/api/v1/voice-settings"

# kind: (read path, flag, saved body, the secret's field, has-a-secret field)
SETTINGS = {
    "email": (EMAIL_PATH, "password_unreadable", EMAIL, "password", "has_password"),
    "voice": (
        VOICE_PATH,
        "auth_token_unreadable",
        VOICE,
        "auth_token",
        "auth_token_set",
    ),
    "sso": (
        SSO_PATH,
        "client_secret_unreadable",
        SSO,
        "client_secret",
        "has_client_secret",
    ),
}
FLAGS = {kind: flag for kind, (_, flag, *_rest) in SETTINGS.items()}


@pytest.fixture
async def client(app):
    # An unhandled error answers 500, as a real server does.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def key_a(monkeypatch):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_A)


async def _save(client, headers, kind: str, body: dict | None = None):
    path, _, saved, _, _ = SETTINGS[kind]
    answer = await client.put(path, json=body or saved, headers=headers)
    assert answer.status_code == 200, answer.text
    return answer


async def _read(client, headers, kind: str):
    answer = await client.get(SETTINGS[kind][0], headers=headers)
    assert answer.status_code == 200, answer.text
    return answer


def _nothing_secret_in(stored: list[str], *texts: str) -> None:
    assert stored, "a test checks against what it stored"
    for text in texts:
        for secret in (*SECRETS, *stored):
            assert secret not in text


async def test_with_nothing_stored_no_read_says_a_secret_cannot_be_read(
    app, client, auth_headers, key_a
):
    for kind, flag in FLAGS.items():
        body = (await _read(client, auth_headers, kind)).json()
        assert body[flag] is False, kind


@pytest.mark.parametrize("kind", sorted(SETTINGS))
async def test_a_read_says_so_only_while_the_key_cannot_open_the_secret(
    app, client, auth_headers, key_a, monkeypatch, caplog, kind
):
    _, flag, saved, field, has_secret = SETTINGS[kind]
    await _save(client, auth_headers, kind)
    stored = await _stored_values(app)
    readable = (await _read(client, auth_headers, kind)).json()
    assert readable[flag] is False
    assert readable[has_secret] is True

    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)
    with caplog.at_level(logging.DEBUG):
        unreadable = await _read(client, auth_headers, kind)
    assert unreadable.json()[flag] is True
    assert unreadable.json()[has_secret] is True
    # Never the value, the ciphertext or a key, in the answer or the log.
    _nothing_secret_in(
        stored, unreadable.text, "\n".join(r.getMessage() for r in caplog.records)
    )

    # Entering the secret again is the way out: the save's answer and the
    # next read no longer say so.
    again = await _save(client, auth_headers, kind, saved | {field: "fake-new-secret"})
    assert again.json()[flag] is False
    assert (await _read(client, auth_headers, kind)).json()[flag] is False


async def test_settings_stored_without_a_secret_or_from_the_environment(
    app, client, auth_headers, key_a, monkeypatch
):
    """Only a stored secret the key cannot open counts: none stored, or
    settings taken from the environment, read false."""
    monkeypatch.setenv("OPSMENDER_TWILIO_ACCOUNT_SID", "ACENV")
    monkeypatch.setenv("OPSMENDER_TWILIO_AUTH_TOKEN", "fake-env-token")
    monkeypatch.setenv("OPSMENDER_TWILIO_FROM_NUMBER", "+15550000000")
    from_env = (await _read(client, auth_headers, "voice")).json()
    assert from_env["source"] == "environment"
    assert from_env["auth_token_unreadable"] is False

    no_password = {k: v for k, v in EMAIL.items() if k != "password"}
    no_token = {k: v for k, v in VOICE.items() if k != "auth_token"}
    await _save(client, auth_headers, "email", no_password)
    await _save(client, auth_headers, "voice", no_token | {"enabled": False})
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)
    for kind in ("email", "voice"):
        body = (await _read(client, auth_headers, kind)).json()
        assert body[SETTINGS[kind][4]] is False, kind
        assert body[FLAGS[kind]] is False, kind


async def test_calling_or_sso_turned_off_still_says_the_secret_cannot_be_read(
    app, client, auth_headers, key_a, monkeypatch
):
    """Turned off, the secret is kept and not used, but turning it on again
    without entering it is refused, so the read says so all the same."""
    await _save(client, auth_headers, "voice")
    await _save(client, auth_headers, "sso")
    stored = await _stored_values(app)
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)

    voice_off = {k: v for k, v in VOICE.items() if k != "auth_token"}
    saved = await _save(client, auth_headers, "voice", voice_off | {"enabled": False})
    assert saved.json()["enabled"] is False
    assert saved.json()["auth_token_unreadable"] is True
    sso_off = {k: v for k, v in SSO.items() if k != "client_secret"}
    saved_sso = await _save(client, auth_headers, "sso", sso_off | {"is_active": False})
    assert saved_sso.json()["client_secret_unreadable"] is True
    assert await _stored_values(app) == stored

    for kind in ("voice", "sso"):
        read = await _read(client, auth_headers, kind)
        assert read.json()[FLAGS[kind]] is True, kind
        _nothing_secret_in(stored, read.text, saved.text, saved_sso.text)


async def test_values_only_the_earlier_key_opens_read_as_readable(
    app, client, auth_headers, monkeypatch, tmp_path
):
    """Values stored before OPSMENDER_SECRET_KEY was read from the env file
    are under the key derived from the JWT secret, which the server still
    reads with (M1-203). They are not flagged, and the Test and a save
    without the secret go through, as the server can read them."""
    from cryptography.fernet import Fernet, InvalidToken

    from backend.auth.secrets import secret_keys

    monkeypatch.delenv("OPSMENDER_SECRET_KEY", raising=False)
    for kind in SETTINGS:
        await _save(client, auth_headers, kind)
    stored = await _stored_values(app)
    # The env file the app fixture loads gains the key, as on an upgrade.
    env_file = tmp_path / ".env"
    env_file.write_text(
        env_file.read_text() + "OPSMENDER_SECRET_KEY=fake-settings-file-key\n"
    )
    keys = secret_keys()
    assert keys.earlier is not None
    for value in stored:  # only the earlier key opens them
        with pytest.raises(InvalidToken):
            Fernet(keys.key).decrypt(value.encode("ascii"))
        Fernet(keys.earlier).decrypt(value.encode("ascii"))

    for kind, flag in FLAGS.items():
        assert (await _read(client, auth_headers, kind)).json()[flag] is False, kind

    class SentChannel:
        async def send(self, **kwargs):
            from backend.paging.dispatch import DeliveryAttempt

            return DeliveryAttempt("email", "sent")

    monkeypatch.setattr(
        "backend.api.routes.organizations.build_email_channel",
        lambda settings: SentChannel(),
    )
    test = await client.post(
        f"{EMAIL_PATH}/test", json={"recipient": "a@example.test"}, headers=auth_headers
    )
    assert test.json() == {"success": True, "detail": "Test email sent."}
    for kind, (_, flag, saved, field, _) in SETTINGS.items():
        kept = {k: v for k, v in saved.items() if k != field}
        assert (await _save(client, auth_headers, kind, kept)).json()[flag] is False
    assert await _stored_values(app) == stored


async def test_a_corrupt_stored_secret_reads_as_unreadable(
    app, client, auth_headers, key_a
):
    await _save(client, auth_headers, "sso")
    async with app.state.session_factory() as db:
        row = await OrgSSOConfigRepo.get_for_org(db, TEST_ORG_ID)
        row.client_secret_encrypted = "not-a-token-é"
        await db.commit()
    assert (await _read(client, auth_headers, "sso")).json()[
        "client_secret_unreadable"
    ] is True


async def test_with_no_key_at_all_the_reads_answer_as_before(
    app, client, auth_headers, key_a, monkeypatch
):
    """No key configured is not an unreadable secret: the reads that did
    not open the secret before still answer 200, saying nothing."""
    import backend.auth.secrets as secrets

    await _save(client, auth_headers, "sso")
    no_token = {k: v for k, v in VOICE.items() if k != "auth_token"}
    await _save(client, auth_headers, "voice")
    await _save(client, auth_headers, "voice", no_token | {"enabled": False})

    def no_key():
        raise RuntimeError("Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET")

    monkeypatch.setattr(secrets, "secret_keys", no_key)
    for kind in ("sso", "voice"):
        body = (await _read(client, auth_headers, kind)).json()
        assert body[FLAGS[kind]] is False, kind


@pytest.mark.parametrize("role", ["operator", "viewer"])
async def test_only_admins_read_these_settings(
    app, client, auth_headers, key_a, monkeypatch, role
):
    """Operators and viewers read none of them, so neither the flag nor the
    fact reaches them; the admin's read carries it."""
    for kind in SETTINGS:
        await _save(client, auth_headers, kind)
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)
    async with app.state.session_factory() as db:
        user = await UserRepo.create(
            db,
            username=f"settings-{role}",
            email=f"settings-{role}@example.test",
            password_hash="x",
            role=role,
            primary_org_id=TEST_ORG_ID,
        )
        await db.commit()
    headers = {"Authorization": f"Bearer {create_access_token(user.id, role)}"}

    for kind, (path, flag, *_rest) in SETTINGS.items():
        refused = await client.get(path, headers=headers)
        assert refused.status_code == 403, (kind, refused.text)
        assert flag not in refused.text
        admin = await _read(client, auth_headers, kind)
        assert admin.json()[flag] is True, kind
