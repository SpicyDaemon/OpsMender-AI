"""An administrator resets a user's MFA (M1-209).

For a user who lost their authenticator, or whose MFA secret this server's
key cannot open, with too few recovery codes to turn MFA off themselves.
The reset clears the stored secret and every recovery code, so the user
signs in with their password and can set MFA up again. It takes an admin
who signed in, never an API token. One Activity entry says who reset whom
and what was cleared, never a secret or a code, and the user's Inbox says
who reset it and when.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.api.auth import hash_password
from backend.db.models import AuditEntry, InAppNotification, Organization, UserMFA
from backend.db.repos import InAppNotificationRepo, TeamRepo, UserMFARepo, UserRepo
from tests.test_api import (
    TEST_ORG_ID,
    _enable_mfa,
    app as _app_fixture,
    auth_headers as _auth_headers_fixture,
)

app = pytest.fixture(_app_fixture.__wrapped__)
auth_headers = pytest.fixture(_auth_headers_fixture.__wrapped__)

KEY_A = "fake-mfa-reset-key-a"
KEY_B = "fake-mfa-reset-key-b"
PASSWORD = "securepass123"
TOKEN_REFUSED = "An MFA reset needs a signed-in admin, not an API token."


@pytest.fixture
async def client(app):
    # An unhandled error answers 500, as a real server does.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def key_a(monkeypatch):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_A)


async def _sign_in(client: AsyncClient, username: str) -> dict[str, str]:
    """Sign in with the password alone; fails if MFA is asked for."""
    login = await client.post(
        "/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert login.json().get("access_token"), login.json()
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def _person(
    client: AsyncClient, username: str, role: str = "operator"
) -> tuple[str, dict[str, str]]:
    resp = await client.post(
        "/auth/register",
        json={
            "username": username,
            "email": f"{username}@test.com",
            "password": PASSWORD,
            "role": role,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"], await _sign_in(client, username)


async def _api_token(
    client: AsyncClient, headers: dict[str, str], *, role: str
) -> dict[str, str]:
    created = await client.post(
        "/api/v1/api-tokens", headers=headers, json={"name": role, "role": role}
    )
    assert created.status_code == 201, created.text
    return {"Authorization": f"Bearer {created.json()['token']}"}


async def _challenge(client: AsyncClient, username: str) -> str:
    login = await client.post(
        "/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["mfa_required"] is True
    return login.json()["mfa_token"]


async def _my_id(client: AsyncClient, headers: dict[str, str]) -> str:
    return (await client.get("/auth/me", headers=headers)).json()["id"]


async def _mfa_row(app, user_id) -> UserMFA | None:
    async with app.state.session_factory() as db:
        return await UserMFARepo.get(db, uuid.UUID(str(user_id)))


async def _entries(app) -> list[AuditEntry]:
    async with app.state.session_factory() as db:
        return list((await db.execute(select(AuditEntry))).scalars().all())


async def _notices(app) -> list[InAppNotification]:
    async with app.state.session_factory() as db:
        stmt = select(InAppNotification).where(
            InAppNotification.event_type == "account.mfa_reset"
        )
        return list((await db.execute(stmt)).scalars().all())


async def _nothing_recorded(app) -> None:
    assert not [e for e in await _entries(app) if e.entry_type == "mfa_reset"]
    assert await _notices(app) == []


def _reset(client: AsyncClient, user_id, headers: dict[str, str]):
    return client.post(f"/auth/users/{user_id}/reset-mfa", headers=headers)


async def test_an_unreadable_mfa_is_reset_and_the_password_signs_them_in(
    app, client, auth_headers, monkeypatch
):
    admin_id = await _my_id(client, auth_headers)
    ada_id, ada_session = await _person(client, "ada")
    setup, codes = await _enable_mfa(client, ada_session)
    used = await client.post(
        "/auth/mfa/verify",
        json={"mfa_token": await _challenge(client, "ada"), "recovery_code": codes[0]},
    )
    assert used.status_code == 200
    stored = await _mfa_row(app, ada_id)
    # The server now runs on another key: the secret cannot be read.
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", KEY_B)
    challenge = await _challenge(client, "ada")
    earlier = {entry.id for entry in await _entries(app)}

    resp = await _reset(client, ada_id, auth_headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == ada_id
    assert resp.json()["mfa_enabled"] is False
    assert await _mfa_row(app, ada_id) is None
    added = [entry for entry in await _entries(app) if entry.id not in earlier]
    assert [entry.entry_type for entry in added] == ["mfa_reset"]
    entry = added[0]
    assert entry.org_id == TEST_ORG_ID
    assert entry.tool_parameters == {"actor_id": admin_id, "user_id": ada_id}
    assert entry.result == {
        "mfa_enabled": True,
        "secret_readable": False,
        "recovery_codes_removed": 7,
    }

    # They are told once, in their Inbox, who reset it and when. Their
    # session from before still works: the reset does not sign them out.
    [notice] = await _notices(app)
    assert str(notice.user_id) == ada_id
    inbox = await client.get("/notifications", headers=ada_session)
    assert inbox.status_code == 200, inbox.text
    [item] = inbox.json()["items"]
    assert item["event_type"] == "account.mfa_reset"
    assert item["category"] == "account"
    assert item["title"] == "Your MFA was reset"
    assert re.match(
        r"testadmin reset your multi-factor authentication on "
        r"\d{4}-\d{2}-\d{2} at \d{2}:\d{2} UTC\. ",
        item["body"],
    ), item["body"]

    recorded = [
        resp.text,
        json.dumps(entry.tool_parameters),
        json.dumps(entry.result),
        inbox.text,
    ]
    for value in (
        setup["secret"],
        stored.totp_secret_encrypted,
        *codes,
        *stored.recovery_codes,
        KEY_A,
        KEY_B,
    ):
        for text in recorded:
            assert value not in text

    # The password alone signs them in. An old recovery code finds no MFA
    # to check, now or after they set MFA up again.
    ada = await _sign_in(client, "ada")
    late = await client.post(
        "/auth/mfa/verify", json={"mfa_token": challenge, "recovery_code": codes[1]}
    )
    assert late.status_code == 401
    new_setup, _ = await _enable_mfa(client, ada)
    old = await client.post(
        "/auth/mfa/verify",
        json={"mfa_token": await _challenge(client, "ada"), "recovery_code": codes[1]},
    )
    assert old.status_code == 401
    fresh = await client.post(
        "/auth/mfa/verify",
        json={
            "mfa_token": await _challenge(client, "ada"),
            "totp_code": pyotp.TOTP(new_setup["secret"]).now(),
        },
    )
    assert fresh.status_code == 200, fresh.text
    assert len(await _notices(app)) == 1


@pytest.mark.parametrize("confirmed", [True, False], ids=["enabled", "setup-pending"])
async def test_the_entry_says_what_was_cleared(app, client, auth_headers, confirmed):
    ada_id, ada = await _person(client, "ada")
    if confirmed:
        await _enable_mfa(client, ada)
    else:
        assert (await client.post("/auth/mfa/setup", headers=ada)).status_code == 200

    resp = await _reset(client, ada_id, auth_headers)

    assert resp.status_code == 200, resp.text
    assert await _mfa_row(app, ada_id) is None
    [entry] = [e for e in await _entries(app) if e.entry_type == "mfa_reset"]
    assert entry.result == {
        "mfa_enabled": confirmed,
        "secret_readable": True,
        "recovery_codes_removed": 8 if confirmed else 0,
    }
    assert len(await _notices(app)) == 1


async def test_a_notice_the_database_refuses_leaves_the_reset_whole(
    app, client, auth_headers, monkeypatch, caplog
):
    """The notice is written in a savepoint: when its insert fails, the
    reset and its one entry still commit, and no generic entry appears."""
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    insert = InAppNotificationRepo.create

    async def refused_insert(db, *args, **kwargs):
        # A row the database refuses at the insert (NOT NULL).
        return await insert(db, *args, **{**kwargs, "category": None})

    monkeypatch.setattr(InAppNotificationRepo, "create", refused_insert)
    earlier = {entry.id for entry in await _entries(app)}

    with caplog.at_level(logging.ERROR):
        resp = await _reset(client, ada_id, auth_headers)

    assert resp.status_code == 200, resp.text
    assert await _mfa_row(app, ada_id) is None
    added = [entry for entry in await _entries(app) if entry.id not in earlier]
    assert [entry.entry_type for entry in added] == ["mfa_reset"]
    assert await _notices(app) == []
    assert "Failed to emit in-app notification" in caplog.text


async def test_a_workspace_that_requires_mfa_asks_them_to_set_it_up_again(
    app, client, auth_headers
):
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    policy = await client.patch(
        "/admin/org/settings", headers=auth_headers, json={"mfa_required": True}
    )
    assert policy.status_code == 200, policy.text

    assert (await _reset(client, ada_id, auth_headers)).status_code == 200

    login = await client.post(
        "/auth/login", json={"username": "ada", "password": PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["access_token"]
    assert login.json()["mfa_enrollment_required"] is True


async def test_only_an_administrator_can_reset(app, client, auth_headers):
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    _, operator = await _person(client, "olga", role="operator")
    _, viewer = await _person(client, "vic", role="viewer")
    lead_id, lead = await _person(client, "lee", role="operator")
    async with app.state.session_factory() as db:
        team = await TeamRepo.create(db, TEST_ORG_ID, name="Core", slug="core")
        await TeamRepo.add_member(
            db, TEST_ORG_ID, team.id, user_id=uuid.UUID(lead_id), role="lead"
        )
        await TeamRepo.add_member(db, TEST_ORG_ID, team.id, user_id=uuid.UUID(ada_id))
        await db.commit()
    before = await _mfa_row(app, ada_id)

    for headers in (operator, viewer, lead):
        resp = await _reset(client, ada_id, headers)
        assert resp.status_code == 403, resp.text

    after = await _mfa_row(app, ada_id)
    assert after is not None and after.enabled_at is not None
    assert after.recovery_codes == before.recovery_codes
    await _nothing_recorded(app)


async def test_an_api_token_cannot_reset_even_an_admins(app, client, auth_headers):
    """A reset and a temporary password together sign anyone in without
    their second factor, so a token must not do both."""
    admin_id = await _my_id(client, auth_headers)
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    bob_id, _ = await _person(client, "bob")
    token = await _api_token(client, auth_headers, role="admin")
    before = await _mfa_row(app, ada_id)

    # The same answer for an unknown id, someone with MFA, someone without
    # and the token's own admin: it tells a token nothing of who exists.
    for user_id in (uuid.uuid4(), ada_id, bob_id, admin_id):
        refused = await _reset(client, user_id, token)
        assert (refused.status_code, refused.json()) == (
            403,
            {"detail": TOKEN_REFUSED},
        ), user_id

    after = await _mfa_row(app, ada_id)
    assert after is not None and after.enabled_at is not None
    assert after.recovery_codes == before.recovery_codes
    await _nothing_recorded(app)

    # The same admin, signed in, can.
    assert (await _reset(client, ada_id, auth_headers)).status_code == 200


async def test_an_administrator_cannot_reset_their_own_mfa(app, client, auth_headers):
    admin_id = await _my_id(client, auth_headers)
    await _enable_mfa(client, auth_headers)
    token = await _api_token(client, auth_headers, role="admin")

    own = await _reset(client, admin_id, auth_headers)
    with_token = await _reset(client, admin_id, token)

    assert own.status_code == 400, own.text
    assert "your own MFA" in own.json()["detail"]
    assert (with_token.status_code, with_token.json()) == (
        403,
        {"detail": TOKEN_REFUSED},
    )
    assert (await _mfa_row(app, admin_id)).enabled_at is not None
    await _nothing_recorded(app)


async def test_a_user_of_another_workspace_is_not_found_and_keeps_mfa(
    app, client, auth_headers
):
    async with app.state.session_factory() as db:
        org = Organization(name="Other", slug="other-workspace")
        db.add(org)
        await db.flush()
        other = await UserRepo.create(
            db,
            username="other-member",
            email="member@other.example.test",
            password_hash=hash_password("other-member-pass"),
            role="operator",
            primary_org_id=org.id,
        )
        await UserRepo.add_to_organization(
            db, user_id=other.id, org_id=org.id, role="operator"
        )
        db.add(
            UserMFA(
                user_id=other.id,
                totp_secret_encrypted="fake-not-a-token",
                enabled_at=datetime.now(timezone.utc),
                recovery_codes=["fake-hash"],
            )
        )
        await db.commit()
        other_id = other.id

    stranger = await _reset(client, other_id, auth_headers)
    nobody = await _reset(client, uuid.uuid4(), auth_headers)

    # The other workspace's person gets the answer an unknown id gets.
    assert (stranger.status_code, stranger.json()) == (
        404,
        {"detail": "User not found"},
    )
    assert (nobody.status_code, nobody.json()) == (404, stranger.json())
    row = await _mfa_row(app, other_id)
    assert row is not None and row.enabled_at is not None
    assert row.recovery_codes == ["fake-hash"]
    await _nothing_recorded(app)


async def test_a_deleted_user_is_not_found_and_keeps_mfa(app, client, auth_headers):
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    url = f"/auth/users/{ada_id}"
    off = await client.patch(url, json={"is_active": False}, headers=auth_headers)
    assert off.status_code == 200, off.text
    gone = await client.post(f"{url}/soft-delete", headers=auth_headers)
    assert gone.status_code == 200, gone.text

    resp = await _reset(client, ada_id, auth_headers)

    assert (resp.status_code, resp.json()) == (404, {"detail": "User not found"})
    assert (await _mfa_row(app, ada_id)).enabled_at is not None
    await _nothing_recorded(app)


async def test_a_user_without_mfa_gets_a_clear_answer_and_nothing_changes(
    app, client, auth_headers
):
    ada_id, _ = await _person(client, "ada")
    earlier = len(await _entries(app))

    # Like the other People actions it has no rate limit of its own: the
    # same answer every time, never 429.
    answers = [await _reset(client, ada_id, auth_headers) for _ in range(6)]

    assert {answer.status_code for answer in answers} == {409}
    assert answers[0].json() == {
        "detail": "ada has not set up MFA, so there is nothing to reset."
    }
    assert len(await _entries(app)) == earlier
    assert await _notices(app) == []


async def test_the_session_must_come_in_the_authorization_header(
    app, client, auth_headers
):
    """As for the other People actions there is no CSRF token: the session
    is a bearer token in the Authorization header, which a browser never
    adds to a request another site makes. A cookie alone is refused."""
    ada_id, ada = await _person(client, "ada")
    await _enable_mfa(client, ada)
    token = auth_headers["Authorization"].removeprefix("Bearer ")

    for action in ("reset-mfa", "set-temporary-password"):
        url = f"/auth/users/{ada_id}/{action}"
        assert (await client.post(url)).status_code == 401
        cookie = {"Cookie": f"opsmender_token={token}"}
        assert (await client.post(url, headers=cookie)).status_code == 401

    assert (await _mfa_row(app, ada_id)).enabled_at is not None


async def test_people_tells_administrators_whether_mfa_is_on(app, client, auth_headers):
    ada_id, ada = await _person(client, "ada")
    bea_id, bea = await _person(client, "bea")
    _, operator = await _person(client, "olga")
    await _enable_mfa(client, ada)
    # Bea started a setup and never confirmed it: her MFA is not on.
    assert (await client.post("/auth/mfa/setup", headers=bea)).status_code == 200
    # A token acts with the role it was made with, not its creator's.
    operator_token = await _api_token(client, auth_headers, role="operator")
    url = f"/auth/users/{ada_id}"

    assert (await client.get(url, headers=auth_headers)).json()["mfa_enabled"] is True
    pending = await client.get(f"/auth/users/{bea_id}", headers=auth_headers)
    assert pending.json()["mfa_enabled"] is False
    # An Operator reads the person, not whether MFA protects them.
    for headers in (operator, operator_token):
        read = await client.get(url, headers=headers)
        assert read.status_code == 200, read.text
        assert read.json()["mfa_enabled"] is False

    assert (await _reset(client, ada_id, auth_headers)).status_code == 200
    assert (await client.get(url, headers=auth_headers)).json()["mfa_enabled"] is False
