"""MFA with a stored secret this server's key cannot open (M1-204).

The secret is stored under one key and the server then runs on another, as
after a key change before ``opsmender rotate-secrets``. Every route that
opens it answers with a refusal that names the cause, not HTTP 500, and the
refusal never lets anyone in.
"""

from __future__ import annotations

import logging

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient

from backend.auth.signin_throttle import SignInThrottle
from backend.db.repos import UserMFARepo, UserRepo
from tests.test_api import (
    _enable_mfa,
    app as _app_fixture,
    auth_headers as _auth_headers_fixture,
)

app = pytest.fixture(_app_fixture.__wrapped__)
auth_headers = pytest.fixture(_auth_headers_fixture.__wrapped__)

KEY_A = "fake-mfa-test-key-a"
KEY_B = "fake-mfa-test-key-b"
PASSWORD = "securepass123"
UNREADABLE = "cannot be read with this server's secret key"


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


async def _challenge(client: AsyncClient) -> str:
    login = await client.post(
        "/auth/login", json={"username": "testadmin", "password": PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["mfa_required"] is True
    return login.json()["mfa_token"]


async def _mfa_row(app):
    async with app.state.session_factory() as db:
        user = await UserRepo.get_by_username(db, "testadmin")
        return await UserMFARepo.get(db, user.id)


def _small_throttle(app, *, account: int = 3) -> None:
    app.state.signin_throttle = SignInThrottle(
        account_limit=account, address_limit=100, window_seconds=600
    )


async def test_verify_refuses_with_the_cause_instead_of_500(
    app, client, auth_headers, key_a, monkeypatch, caplog
):
    setup, _ = await _enable_mfa(client, auth_headers)
    before = await _mfa_row(app)
    _on_key_b(monkeypatch)

    answers = []
    with caplog.at_level(logging.WARNING):
        for code in (pyotp.TOTP(setup["secret"]).now(), "000000"):
            answers.append(
                await client.post(
                    "/auth/mfa/verify",
                    json={"mfa_token": await _challenge(client), "totp_code": code},
                )
            )

    right, wrong = answers
    assert right.status_code == 503
    detail = right.json()["detail"]
    assert UNREADABLE in detail
    assert "administrator" in detail
    assert "access_token" not in right.json()
    # A right code and a wrong one get the same answer.
    assert wrong.status_code == right.status_code
    assert wrong.json() == right.json()
    # Not counted as a used factor.
    after = await _mfa_row(app)
    assert after.last_used_code == before.last_used_code
    assert after.recovery_codes == before.recovery_codes

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "MFA secret" in logged and "opsmender doctor" in logged
    assert "opsmender rotate-secrets" in logged
    for secret in (setup["secret"], KEY_A, KEY_B, before.totp_secret_encrypted):
        assert secret not in logged
        assert secret not in right.text


async def test_recovery_code_still_signs_in(
    app, client, auth_headers, key_a, monkeypatch
):
    _, recovery_codes = await _enable_mfa(client, auth_headers)
    _on_key_b(monkeypatch)

    verify = await client.post(
        "/auth/mfa/verify",
        json={
            "mfa_token": await _challenge(client),
            "recovery_code": recovery_codes[0],
        },
    )
    assert verify.status_code == 200
    assert verify.json()["access_token"]


async def test_wrong_codes_still_lock_out_and_the_refusal_lets_no_one_in(
    app, client, auth_headers, key_a, monkeypatch
):
    setup, recovery_codes = await _enable_mfa(client, auth_headers)
    _on_key_b(monkeypatch)
    _small_throttle(app, account=3)
    token = await _challenge(client)
    totp = {"mfa_token": token, "totp_code": pyotp.TOTP(setup["secret"]).now()}

    # The refusal checks no code, so it is not a wrong code: repeating it
    # neither locks the user out nor signs anyone in.
    for _ in range(5):
        assert (await client.post("/auth/mfa/verify", json=totp)).status_code == 503

    # Wrong recovery codes still count, and the lockout then answers first.
    for _ in range(3):
        wrong = {"mfa_token": token, "recovery_code": "ZZZZ-9999"}
        assert (await client.post("/auth/mfa/verify", json=wrong)).status_code == 401
    assert (await client.post("/auth/mfa/verify", json=totp)).status_code == 429
    right = {"mfa_token": token, "recovery_code": recovery_codes[0]}
    assert (await client.post("/auth/mfa/verify", json=right)).status_code == 429


async def test_disable_refuses_and_keeps_mfa_on(
    app, client, auth_headers, key_a, monkeypatch
):
    setup, recovery_codes = await _enable_mfa(client, auth_headers)
    _on_key_b(monkeypatch)

    refused = await client.request(
        "DELETE",
        "/auth/mfa",
        headers=auth_headers,
        json={"totp_code": pyotp.TOTP(setup["secret"]).now()},
    )
    assert refused.status_code == 503
    assert UNREADABLE in refused.json()["detail"]
    assert (await _mfa_row(app)).enabled_at is not None

    # A recovery code still turns it off, so the user can enroll again.
    disabled = await client.request(
        "DELETE",
        "/auth/mfa",
        headers=auth_headers,
        json={"recovery_code": recovery_codes[0]},
    )
    assert disabled.status_code == 204
    assert await _mfa_row(app) is None


async def test_confirm_asks_to_start_setup_again(
    app, client, auth_headers, key_a, monkeypatch
):
    setup = await client.post("/auth/mfa/setup", headers=auth_headers)
    assert setup.status_code == 200
    _on_key_b(monkeypatch)

    confirm = await client.post(
        "/auth/mfa/confirm",
        headers=auth_headers,
        json={"totp_code": pyotp.TOTP(setup.json()["secret"]).now()},
    )
    assert confirm.status_code == 409
    detail = confirm.json()["detail"]
    assert UNREADABLE in detail and "Start MFA setup again" in detail
    assert (await _mfa_row(app)).enabled_at is None

    # Starting again stores the secret under the key in force.
    _, recovery_codes = await _enable_mfa(client, auth_headers)
    assert len(recovery_codes) == 8


async def test_a_missing_key_is_not_taken_for_an_unreadable_secret(
    app, client, auth_headers, key_a, monkeypatch
):
    """Only a value the key does not open gets the refusal. A server with
    no key configured at all is a different fault, and still fails."""
    import backend.auth.secrets as secrets

    setup, _ = await _enable_mfa(client, auth_headers)

    def no_key():
        raise RuntimeError("Neither OPSMENDER_SECRET_KEY nor OPSMENDER_JWT_SECRET")

    monkeypatch.setattr(secrets, "secret_keys", no_key)
    verify = await client.post(
        "/auth/mfa/verify",
        json={
            "mfa_token": await _challenge(client),
            "totp_code": pyotp.TOTP(setup["secret"]).now(),
        },
    )
    assert verify.status_code == 500
    assert UNREADABLE not in verify.text
    assert "access_token" not in verify.text
