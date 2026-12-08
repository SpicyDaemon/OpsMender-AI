"""M1-210: a workspace keeps one default model config, and two never make
the server answer 500.

A scratch database where the app started before the demo seed ran held two
defaults (the bootstrap's and the seed's), and GET /sessions/{id} answered
500. The readers now take the earliest created default, the doctor names
the workspace, and the writers (the model config repo and the demo seed)
leave one default.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import doctor
from backend.api.deps import get_current_session_factory
from backend.config_loader import ProviderConfig, set_env_path
from backend.db.models import Base, ModelConfig, Organization
from backend.db.repos import ModelConfigRepo, OrganizationRepo, SessionRepo
from backend.llm.bootstrap import bootstrap_model_config
from backend.llm.selection import choose_model_for_incident_service
from scripts import seed_demo
from tests.test_role_access import _headers, client as _client_fixture

client = pytest.fixture(_client_fixture.__wrapped__)

EARLIER = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'defaults.db').as_posix()}", echo=False
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _config(org_id: uuid.UUID, name: str, *, created_at: datetime) -> ModelConfig:
    """A default row written straight to the table, as the demo seed did."""
    return ModelConfig(
        org_id=org_id,
        name=name,
        provider="ollama",
        model_id=name,
        is_default=True,
        created_at=created_at,
    )


async def _two_defaults(db, org_id: uuid.UUID) -> tuple[ModelConfig, ModelConfig]:
    # The later row's name sorts first, so a choice by name would differ.
    first = _config(org_id, "zz-bootstrap", created_at=EARLIER)
    second = _config(org_id, "aa-seed", created_at=EARLIER + timedelta(minutes=5))
    db.add_all([second, first])
    await db.commit()
    return first, second


async def _org_id(client, headers) -> uuid.UUID:
    me = await client.get("/auth/me", headers=headers)
    return uuid.UUID(me.json()["primary_org_id"])


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------


async def test_a_session_page_opens_with_two_default_model_configs(client):
    h = await _headers(client)
    org_id = await _org_id(client, h["admin"])
    async with get_current_session_factory()() as db:
        first, _ = await _two_defaults(db, org_id)
        session = await SessionRepo.create(db, org_id, tier=2)
        await db.commit()

    for who in ("admin", "operator"):
        detail = await client.get(f"/sessions/{session.id}", headers=h[who])
        assert detail.status_code == 200, (who, detail.text)
        # The earliest created default is the one offered.
        assert detail.json()["allowed_model_config_ids"] == [str(first.id)]


async def test_the_models_page_names_the_same_default(client):
    h = await _headers(client)
    org_id = await _org_id(client, h["admin"])
    async with get_current_session_factory()() as db:
        first, _ = await _two_defaults(db, org_id)

    status = await client.get("/models/bootstrap", headers=h["admin"])
    assert status.status_code == 200, status.text
    assert status.json()["has_default"] is True
    assert status.json()["default_config"]["id"] == str(first.id)


async def test_starting_a_session_picks_the_earliest_default(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Main", slug="main")
        first, _ = await _two_defaults(db, org.id)

        assert (await ModelConfigRepo.get_default(db, org.id)).id == first.id
        chosen = await choose_model_for_incident_service(
            db, org.id, service_id=None, respect_capacity=True
        )
        assert chosen is not None and chosen.id == first.id


async def test_the_same_creation_time_is_settled_by_id(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Main", slug="main")
        rows = [
            _config(org.id, f"tie-{index}", created_at=EARLIER) for index in range(3)
        ]
        db.add_all(rows)
        await db.commit()

        default = await ModelConfigRepo.get_default(db, org.id)
        assert default.id == min(row.id for row in rows)


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------


async def _defaults(db, org_id: uuid.UUID) -> list[str]:
    rows = await db.execute(
        select(ModelConfig.name)
        .where(ModelConfig.org_id == org_id, ModelConfig.is_default.is_(True))
        .order_by(ModelConfig.name)
    )
    return list(rows.scalars())


async def test_creating_a_default_clears_the_others_in_its_workspace_only(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Main", slug="main")
        # A row of another workspace, as an older multi-workspace database
        # holds; the repo refuses to create a second one today.
        other = Organization(name="Other", slug="other")
        db.add(other)
        await db.flush()
        await ModelConfigRepo.create(
            db,
            other.id,
            name="theirs",
            provider="ollama",
            model_id="m",
            is_default=True,
        )
        await ModelConfigRepo.create(
            db, org.id, name="first", provider="ollama", model_id="m", is_default=True
        )
        await ModelConfigRepo.create(
            db, org.id, name="second", provider="ollama", model_id="m", is_default=True
        )
        await ModelConfigRepo.create(
            db, org.id, name="plain", provider="ollama", model_id="m"
        )
        await db.commit()

        assert await _defaults(db, org.id) == ["second"]
        assert await _defaults(db, other.id) == ["theirs"]


async def test_an_upsert_that_makes_a_default_clears_the_others(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Main", slug="main")
        await ModelConfigRepo.create(
            db, org.id, name="first", provider="ollama", model_id="m", is_default=True
        )
        await ModelConfigRepo.create(
            db, org.id, name="second", provider="ollama", model_id="m"
        )
        await ModelConfigRepo.upsert(
            db, org.id, name="second", provider="ollama", model_id="m", is_default=True
        )
        await db.commit()
        assert await _defaults(db, org.id) == ["second"]

        await ModelConfigRepo.upsert(
            db, org.id, name="third", provider="ollama", model_id="m", is_default=True
        )
        await db.commit()
        assert await _defaults(db, org.id) == ["third"]


async def test_the_demo_seed_after_the_bootstrap_leaves_one_default(
    tmp_path, monkeypatch
):
    db_file = tmp_path / "demo.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    env_file = tmp_path / "empty.env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    monkeypatch.setenv("OPSMENDER_BOOTSTRAP_ADMIN_EMAIL", "admin@example.test")
    monkeypatch.setenv("OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD", "DemoSeed123!")

    # The app started first: its bootstrap made its own config the default.
    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            org = await OrganizationRepo.create(db, name="Main", slug="main")
            await db.commit()
        await bootstrap_model_config(factory, ProviderConfig())
        async with factory() as db:
            assert await _defaults(db, org.id) == ["default-ollama"]

        set_env_path(env_file)
        try:
            await seed_demo.main()
        finally:
            set_env_path(None)

        async with factory() as db:
            names = {row.name for row in await ModelConfigRepo.list_all(db, org.id)}
            # The seed's model is the default its live sessions run on; the
            # bootstrap's config stays, no longer the default.
            assert await _defaults(db, org.id) == ["Claude Sonnet (default)"]
            assert "default-ollama" in names
            sessions = await SessionRepo.list_all(db, org.id)
            pinned = {s.model_config_id for s in sessions if s.model_config_id}
            default = await ModelConfigRepo.get_default(db, org.id)
            assert pinned == {default.id}
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------


async def test_the_doctor_names_a_workspace_with_two_defaults(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Acme Corp", slug="acme")
        await _two_defaults(db, org.id)

    results = await doctor.check_default_model(factory)

    assert len(results) == 1
    [result] = results
    assert result.status == "warn"
    assert result.name == "Default model: Acme Corp"
    assert "2 model configs are marked default" in result.detail
    assert "'zz-bootstrap', 'aa-seed'" in result.detail
    assert "uses 'zz-bootstrap'" in result.detail
    assert "/models/configs/{id}/set-default" in result.detail


async def test_the_doctor_is_quiet_with_one_default(factory):
    async with factory() as db:
        org = await OrganizationRepo.create(db, name="Main", slug="main")
        await ModelConfigRepo.create(
            db, org.id, name="only", provider="ollama", model_id="m", is_default=True
        )
        await db.commit()

    [result] = await doctor.check_default_model(factory)
    assert result.status == "ok"
    assert result.name == "Default model"


async def test_the_doctor_skips_without_a_database():
    [result] = await doctor.check_default_model(None)
    assert result.status == "warn"
    assert "skipped" in result.detail
