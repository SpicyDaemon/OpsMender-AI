"""M1-220 on real PostgreSQL connections: at most one default model config
per workspace.

The migration keeps the default the server used, clears the flag on the
others and builds the index the models declare, which refuses a second
default; its downgrade drops the index. The upgrade's table lock waits for
a writer that has not committed, so its row is repaired too instead of
failing the index. Writers of this release that run together take turns
and leave one default, the last one, none failing. A writer that does not
take turns (the release before, still running during a rolling upgrade,
or SQL by hand) and chooses an existing config leaves one default too; one
that inserts a new default meanwhile makes this release's choice fail on
the index, which the routes answer with 409. A change of default and an AI
session start that wait for the same row both finish: the change locks the
workspace's configs in id order, as the session start does (M1-236). Run
with PART4_PG_URL pointed at a disposable database. The URL is not logged.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.db.models import Base, ModelConfig, Organization
from backend.db.repos import ModelConfigRepo
from backend.llm.selection import choose_model_for_incident_service

pytestmark = pytest.mark.integration

MIGRATION = "backend.db.migrations.versions.89d04b399d90_one_default_model_config"
INDEX = "uq_model_config_default"
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
WRITERS = 4
CONFIGS = ModelConfig.__table__


@pytest.fixture
async def pg():
    url = os.environ.get("PART4_PG_URL")
    if not url:
        pytest.fail("PART4_PG_URL must target an isolated PostgreSQL database")
    engine = create_async_engine(url, pool_size=10)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield engine, async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _workspace(factory, name: str) -> uuid.UUID:
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name=name, slug=f"m1-220-{org_id.hex[:12]}"))
        await db.commit()
    return org_id


async def _configs(factory, org_id, names, *, default: str) -> dict[str, uuid.UUID]:
    ids = {}
    async with factory() as db:
        for name in names:
            cfg = await ModelConfigRepo.create(
                db,
                org_id,
                name=name,
                provider="ollama",
                model_id="m",
                is_default=name == default,
            )
            ids[name] = cfg.id
        await db.commit()
    return ids


async def _default_names(factory, org_id) -> list[str]:
    async with factory() as db:
        return [cfg.name for cfg in await ModelConfigRepo.list_defaults(db, org_id)]


async def _until_waiting(engine, pids: list[int]) -> None:
    """Return once the connection whose backend pid is put in ``pids`` waits
    for a lock that another connection holds."""
    async with engine.connect() as watcher:
        for _ in range(400):
            if pids:
                waiting = await watcher.scalar(
                    sa.text(
                        "SELECT count(*) FROM pg_locks WHERE pid = :p AND NOT granted"
                    ),
                    {"p": pids[0]},
                )
                if waiting:
                    return
            await asyncio.sleep(0.025)
    pytest.fail("the connection never waited for the other one")


# ---------------------------------------------------------------------------
# The migration
# ---------------------------------------------------------------------------


def _migrate(module, monkeypatch, step: str):
    def run(sync_connection) -> None:
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(sync_connection))
        )
        getattr(module, step)()

    return run


async def _index_definition(connection) -> str | None:
    return await connection.scalar(
        sa.text("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": INDEX}
    )


async def _defaults(connection, org_ids) -> dict[uuid.UUID, list[uuid.UUID]]:
    found = {org_id: [] for org_id in org_ids}
    rows = await connection.execute(
        sa.select(CONFIGS.c.org_id, CONFIGS.c.id)
        .where(CONFIGS.c.org_id.in_(org_ids), CONFIGS.c.is_default)
        .order_by(CONFIGS.c.id)
    )
    for org_id, config_id in rows:
        found[org_id].append(config_id)
    return found


async def test_the_upgrade_keeps_the_default_the_server_used(pg, monkeypatch):
    engine, _ = pg
    module = importlib.import_module(MIGRATION)
    several, single, none = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # Ids that sort as the numbers below, unlike their creation times.
    base = uuid.uuid4().int & ~0xFFFF

    def _id(n: int) -> uuid.UUID:
        return uuid.UUID(int=base + n)

    # (workspace, id, marked default, enabled, minutes after T0)
    rows = [
        (several, 0x10, True, False, 0),  # the earliest, but disabled
        (several, 0x30, True, True, 5),
        (several, 0x20, True, True, 5),  # enabled, earliest, lower id: kept
        (several, 0x05, True, True, 10),  # the lowest id, created later
        (several, 0x01, False, True, -60),
        (single, 0x40, True, False, 0),  # a single default, even disabled
        (none, 0x50, False, True, 0),
    ]
    expected = {several: [_id(0x20)], single: [_id(0x40)], none: []}

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            built = await _index_definition(connection)
            assert built is not None, "the models declare the index"
            await connection.execute(sa.text(f"DROP INDEX {INDEX}"))
            await connection.execute(
                Organization.__table__.insert(),
                [
                    {"id": org_id, "name": "M1-220", "slug": f"m1-220-{org_id.hex}"}
                    for org_id in expected
                ],
            )
            await connection.execute(
                CONFIGS.insert(),
                [
                    {
                        "id": _id(n),
                        "org_id": org_id,
                        "name": f"config-{n:x}",
                        "provider": "ollama",
                        "model_id": "m",
                        "is_default": default,
                        "is_active": active,
                        "created_at": T0 + timedelta(minutes=minutes),
                    }
                    for org_id, n, default, active, minutes in rows
                ],
            )
            # The server's own read, in a savepoint of this transaction.
            session = AsyncSession(
                bind=connection, join_transaction_mode="create_savepoint"
            )
            try:
                used = {}
                for org_id in expected:
                    default = await ModelConfigRepo.get_default(session, org_id)
                    used[org_id] = [] if default is None else [default.id]
            finally:
                await session.close()

            await connection.run_sync(_migrate(module, monkeypatch, "upgrade"))

            assert used == expected
            assert await _defaults(connection, list(expected)) == expected
            assert await _index_definition(connection) == built
            with pytest.raises(IntegrityError):
                async with connection.begin_nested():
                    await connection.execute(
                        CONFIGS.insert().values(
                            org_id=single,
                            name="second",
                            provider="ollama",
                            model_id="m",
                            is_default=True,
                        )
                    )

            await connection.run_sync(_migrate(module, monkeypatch, "downgrade"))

            assert await _index_definition(connection) is None
            # The flags the upgrade cleared stay cleared.
            assert await _defaults(connection, list(expected)) == expected
        finally:
            await transaction.rollback()


async def test_the_upgrade_waits_for_a_writer_that_has_not_committed(pg, monkeypatch):
    """A server of the release before has inserted a second default and not
    committed when the upgrade starts. The upgrade's table lock waits for it,
    so the repair, which runs after, sees its row and clears it, and the
    index is built. Without the lock the repair runs past the uncommitted
    row, and building the index fails on two defaults once it commits."""
    engine, factory = pg
    module = importlib.import_module(MIGRATION)
    org_id = await _workspace(factory, "Upgrade during a write")
    await _configs(factory, org_id, ["kept"], default="kept")
    async with engine.begin() as connection:
        await connection.execute(sa.text(f"DROP INDEX {INDEX}"))
    try:
        async with engine.connect() as writer, engine.connect() as migration:
            await writer.execute(
                CONFIGS.insert().values(
                    org_id=org_id,
                    name="late",
                    provider="ollama",
                    model_id="m",
                    is_default=True,
                    created_at=datetime.now(timezone.utc) + timedelta(days=1),
                )
            )
            pid = await migration.scalar(sa.text("SELECT pg_backend_pid()"))

            async def upgrade() -> None:
                await migration.run_sync(_migrate(module, monkeypatch, "upgrade"))
                await migration.commit()

            task = asyncio.create_task(upgrade())
            await _until_waiting(engine, [pid])
            await writer.commit()
            await asyncio.wait_for(task, 30)

        assert await _default_names(factory, org_id) == ["kept"]
        async with engine.connect() as connection:
            assert await _index_definition(connection) is not None
    finally:
        # Leave the database with its index whatever happened above.
        organizations = Organization.__table__
        async with engine.begin() as connection:
            await connection.execute(
                organizations.delete().where(organizations.c.id == org_id)
            )
            await connection.execute(
                sa.text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} "
                    "ON model_configs (org_id) WHERE is_default"
                )
            )


# ---------------------------------------------------------------------------
# Writers together
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kinds",
    [
        ("choose",) * WRITERS,
        ("create",) * WRITERS,
        ("choose", "create") * 2,
        ("save", "choose") * 2,
    ],
    ids=["choosing", "creating", "both", "saving and choosing"],
)
async def test_writers_together_take_turns_and_leave_one_default(pg, kinds):
    _, factory = pg
    org_id = await _workspace(factory, "Writers together")
    names = [f"config-{n}" for n in range(WRITERS)]
    ids = await _configs(factory, org_id, names, default="config-0")
    barrier = asyncio.Barrier(WRITERS)
    committed: list[str] = []

    async def write(n: int, kind: str) -> None:
        async with factory() as db:
            await db.execute(sa.select(1))
            await barrier.wait()
            if kind == "create":
                made = f"new-{n}"
                await ModelConfigRepo.create(
                    db,
                    org_id,
                    name=made,
                    provider="ollama",
                    model_id="m",
                    is_default=True,
                )
            elif kind == "save":
                # PUT /config/model of the current default: its row is
                # written before it is chosen, as the route does.
                made = names[0]
                await ModelConfigRepo.upsert(
                    db, org_id, name=made, provider="ollama", model_id="m"
                )
                await asyncio.sleep(0.05)
                await ModelConfigRepo.set_default(db, org_id, ids[made])
            else:
                made = names[(n + 1) % WRITERS]
                await ModelConfigRepo.set_default(db, org_id, ids[made])
            await asyncio.sleep(0.2)  # the others write meanwhile
            await db.commit()
            committed.append(made)

    await asyncio.gather(*(write(n, kind) for n, kind in enumerate(kinds)))

    assert len(committed) == WRITERS
    assert await _default_names(factory, org_id) == [committed[-1]]


# ---------------------------------------------------------------------------
# A writer that does not take turns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("other", ["chooses a config", "inserts a default"])
async def test_a_writer_that_does_not_take_turns(pg, other):
    engine, factory = pg
    org_id = await _workspace(factory, "Rolling upgrade")
    ids = await _configs(factory, org_id, ["old", "theirs", "ours"], default="old")
    pids: list[int] = []

    async def ours() -> None:
        async with factory() as db:
            pids.append(await db.scalar(sa.text("SELECT pg_backend_pid()")))
            await ModelConfigRepo.set_default(db, org_id, ids["ours"])
            await db.commit()

    async with engine.connect() as earlier:
        if other == "chooses a config":
            # The release before's set_default, held open: every config of
            # the workspace cleared, then its own marked.
            await earlier.execute(
                CONFIGS.update()
                .where(CONFIGS.c.org_id == org_id)
                .values(is_default=False)
            )
            await earlier.execute(
                CONFIGS.update()
                .where(CONFIGS.c.id == ids["theirs"])
                .values(is_default=True)
            )
        else:
            # A default inserted by hand, held open: the old one cleared,
            # then a new row marked.
            await earlier.execute(
                CONFIGS.update()
                .where(CONFIGS.c.id == ids["old"])
                .values(is_default=False)
            )
            await earlier.execute(
                CONFIGS.insert().values(
                    org_id=org_id,
                    name="inserted",
                    provider="ollama",
                    model_id="m",
                    is_default=True,
                )
            )
        task = asyncio.create_task(ours())
        await _until_waiting(engine, pids)
        await earlier.commit()

        if other == "chooses a config":
            # This release's clear waited for the row and then cleared it.
            await task
            assert await _default_names(factory, org_id) == ["ours"]
        else:
            # The inserted row was not there when the clear began; the index
            # refuses the second default instead of keeping two.
            with pytest.raises(IntegrityError):
                await task
            assert await _default_names(factory, org_id) == ["inserted"]


# ---------------------------------------------------------------------------
# A change of default and an AI session start (M1-236)
# ---------------------------------------------------------------------------

# A statement that waits longer fails instead of hanging the run.
STATEMENT_TIMEOUT = "SET LOCAL statement_timeout = '10s'"


@pytest.mark.parametrize("change", ["chooses", "saves"])
@pytest.mark.parametrize("first", ["the session start", "the change"])
async def test_a_change_of_default_and_a_session_start_both_finish(pg, first, change):
    """An AI session start locks a workspace's configs in id order. An edit
    of the middle one is open, and the session start and a change of default
    wait for it, the one named first before the other. The change used to
    update the rows in the order its scan met them, here the highest id
    first, and once the edit committed the two waited on each other and
    PostgreSQL cancelled one as a deadlock. The change now locks them in id
    order first. "saves" is PUT /config/model of the config with the highest
    id: its row is written before the default is chosen."""
    engine, factory = pg
    org_id = await _workspace(factory, "Default change and session start")
    base = uuid.uuid4().int & ~0xFFFF
    low, middle, high = (uuid.UUID(int=base + n) for n in (1, 2, 3))
    async with engine.begin() as connection:
        # Added and named in the reverse of id order.
        await connection.execute(
            CONFIGS.insert(),
            [
                {
                    "id": config_id,
                    "org_id": org_id,
                    "name": name,
                    "provider": "ollama",
                    "model_id": "m",
                    "is_default": config_id == low,
                }
                for config_id, name in (
                    (high, "a-high"),
                    (middle, "b-middle"),
                    (low, "c-low"),
                )
            ],
        )
    pids: dict[str, list[int]] = {"the session start": [], "the change": []}

    async def session_start() -> None:
        async with factory() as db:
            await db.execute(sa.text(STATEMENT_TIMEOUT))
            pid = await db.scalar(sa.text("SELECT pg_backend_pid()"))
            pids["the session start"].append(pid)
            chosen = await choose_model_for_incident_service(
                db, org_id, service_id=None, respect_capacity=True
            )
            assert chosen is not None
            await db.commit()

    async def change_the_default() -> None:
        async with factory() as db:
            await db.execute(sa.text(STATEMENT_TIMEOUT))
            # PostgreSQL chooses the order a scan meets rows in. Without
            # sequential and bitmap scans it reads them through the
            # (org_id, name) index, in name order: here the highest id first.
            await db.execute(sa.text("SET LOCAL enable_seqscan = off"))
            await db.execute(sa.text("SET LOCAL enable_bitmapscan = off"))
            pid = await db.scalar(sa.text("SELECT pg_backend_pid()"))
            pids["the change"].append(pid)
            if change == "saves":
                await ModelConfigRepo.upsert(
                    db, org_id, name="a-high", provider="ollama", model_id="m"
                )
            await ModelConfigRepo.set_default(db, org_id, high)
            await db.commit()

    starts = {"the session start": session_start, "the change": change_the_default}
    order = [first, *(name for name in starts if name != first)]
    tasks: list[asyncio.Task] = []
    async with engine.connect() as edit:
        await edit.execute(
            CONFIGS.update()
            .where(CONFIGS.c.id == middle)
            .values(max_tokens=CONFIGS.c.max_tokens + 1)
        )
        try:
            for name in order:
                tasks.append(asyncio.create_task(starts[name]()))
                await _until_waiting(engine, pids[name])
        finally:
            await edit.commit()
            results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), 30
            )

    failed = [result for result in results if isinstance(result, BaseException)]
    assert not failed, failed
    assert await _default_names(factory, org_id) == ["a-high"]
