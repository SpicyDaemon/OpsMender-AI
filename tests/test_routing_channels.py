"""Chat channels for personal routing, for every member of the workspace.

``GET /bot-connectors/routing-channels`` lets any signed-in member see each
chat channel's id, name, platform and whether it is enabled, and nothing else,
so an operator or a viewer can route a stage to one in My routing. The full
``GET /bot-connectors`` stays admin-only. Saving My routing accepts a new
stage only on a delivery key or an enabled chat channel of the workspace.
"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.app import create_app
from backend.api.deps import get_db, set_session_factory
from backend.config_loader import set_env_path
from backend.db.models import Base, Organization
from backend.db.repos import BotConnectorRepo

TEST_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")
OTHER_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000189")
ROUTE = "/bot-connectors/routing-channels"
PREFS = "/users/me/notification-preferences"
FIELDS = {"id", "name", "platform", "is_enabled"}


@pytest.fixture
async def app(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    set_session_factory(factory)
    async with factory() as db:
        db.add(Organization(id=TEST_ORG_ID, name="Test Org", slug="test-org"))
        await db.commit()

    tmp_env = tmp_path / ".env"
    tmp_env.write_text(
        "OPSMENDER_TIER=2\n"
        "OPSMENDER_JWT_SECRET=test-secret\n"
        "OPSMENDER_DATABASE_URL=sqlite+aiosqlite://\n"
        f"OPSMENDER_MCP_SERVERS_JSON={json.dumps([])}\n"
    )
    set_env_path(tmp_env)

    application = create_app()
    application.state.session_factory = factory

    async def _get_db():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    application.dependency_overrides[get_db] = _get_db
    yield application
    set_env_path(None)
    await engine.dispose()


@pytest.fixture
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def _sign_in(client: AsyncClient, username: str, role: str) -> dict:
    await client.post(
        "/auth/register",
        json={
            "username": username,
            "email": f"{username}@test.com",
            "password": "secretpass123",
            "role": role,
        },
    )
    resp = await client.post(
        "/auth/login", json={"username": username, "password": "secretpass123"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def headers(client) -> dict[str, dict]:
    # The first user registered is the admin.
    return {
        "admin": await _sign_in(client, "admin189", "admin"),
        "operator": await _sign_in(client, "operator189", "operator"),
        "viewer": await _sign_in(client, "viewer189", "viewer"),
    }


@pytest.fixture
async def channels(app, headers) -> dict[str, str]:
    """An enabled Slack channel with fake secrets, a disabled Discord channel,
    and an enabled channel in another workspace."""
    async with app.state.session_factory() as db:
        db.add(Organization(id=OTHER_ORG_ID, name="Other Org", slug="other-org"))
        await db.flush()
        slack = await BotConnectorRepo.create(
            db,
            TEST_ORG_ID,
            name="Slack NOC",
            platform="slack",
            config={"allowed_chat_ids": ["C-FAKE"]},
            credentials={"bot_token": "fake-bot-token", "signing_secret": "fake"},
            allowed_capabilities=["notifications"],
            status="healthy",
            is_enabled=True,
        )
        slack.last_error = "fake error text"
        discord = await BotConnectorRepo.create(
            db,
            TEST_ORG_ID,
            name="Discord ops",
            platform="discord",
            allowed_capabilities=["notifications"],
            is_enabled=False,
        )
        other = await BotConnectorRepo.create(
            db,
            OTHER_ORG_ID,
            name="Other workspace Slack",
            platform="slack",
            allowed_capabilities=["notifications"],
            is_enabled=True,
        )
        await db.commit()
        return {
            "slack": str(slack.id),
            "discord": str(discord.id),
            "other": str(other.id),
        }


@pytest.mark.parametrize("role", ["admin", "operator", "viewer"])
async def test_every_member_reads_only_id_name_platform_and_enabled(
    client, headers, channels, role
):
    resp = await client.get(ROUTE, headers=headers[role])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"items", "total"}
    assert body["total"] == 2
    for item in body["items"]:
        assert set(item) == FIELDS
    assert body["items"] == [
        {
            "id": channels["discord"],
            "name": "Discord ops",
            "platform": "discord",
            "is_enabled": False,
        },
        {
            "id": channels["slack"],
            "name": "Slack NOC",
            "platform": "slack",
            "is_enabled": True,
        },
    ]
    assert "fake" not in resp.text
    assert "C-FAKE" not in resp.text


async def test_another_workspace_channel_is_not_listed(client, headers, channels):
    resp = await client.get(ROUTE, headers=headers["operator"])
    ids = {item["id"] for item in resp.json()["items"]}
    assert channels["other"] not in ids


async def test_anonymous_caller_is_refused(client, channels):
    resp = await client.get(ROUTE)
    assert resp.status_code == 401, resp.text


@pytest.mark.parametrize("role", ["operator", "viewer"])
async def test_full_channel_list_stays_admin_only(client, headers, channels, role):
    assert (
        await client.get("/bot-connectors", headers=headers[role])
    ).status_code == 403
    admin = await client.get("/bot-connectors", headers=headers["admin"])
    assert admin.status_code == 200


@pytest.mark.parametrize("role", ["operator", "viewer"])
async def test_member_saves_a_stage_on_an_enabled_chat_channel(
    client, headers, channels, role
):
    routing = {"P1": [{"channel_id": channels["slack"], "delay_seconds": 180}]}
    saved = await client.put(PREFS, json={"routing": routing}, headers=headers[role])
    assert saved.status_code == 200, saved.text
    again = await client.get(PREFS, headers=headers[role])
    assert again.json()["routing"]["P1"] == routing["P1"]


@pytest.mark.parametrize(
    "channel",
    ["discord", "other", "unknown"],
    ids=["disabled", "other-workspace", "unknown-id"],
)
async def test_a_new_stage_off_the_workspace_enabled_channels_is_refused(
    client, headers, channels, channel
):
    channel_id = channels.get(channel, str(uuid.uuid4()))
    resp = await client.put(
        PREFS,
        json={"routing": {"P1": [{"channel_id": channel_id, "delay_seconds": 0}]}},
        headers=headers["operator"],
    )
    assert resp.status_code == 422, resp.text
    assert channel_id in resp.json()["detail"]
    prefs = await client.get(PREFS, headers=headers["operator"])
    assert prefs.json()["routing"] == {}


async def test_a_saved_stage_on_a_channel_disabled_since_does_not_block_a_save(
    app, client, headers, channels
):
    stage = {"channel_id": channels["slack"], "delay_seconds": 180}
    first = await client.put(
        PREFS, json={"routing": {"P1": [stage]}}, headers=headers["operator"]
    )
    assert first.status_code == 200, first.text
    async with app.state.session_factory() as db:
        slack = await BotConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(channels["slack"])
        )
        slack.is_enabled = False
        await db.commit()
    routing = {"P0": [{"channel_id": "email", "delay_seconds": 0}], "P1": [stage]}
    again = await client.put(
        PREFS, json={"routing": routing}, headers=headers["operator"]
    )
    assert again.status_code == 200, again.text
    assert again.json()["routing"] == routing
