"""M1-270 on real PostgreSQL connections.

Releases that run at once (two processes starting together, periodic
checks of several processes) stop each session once and write one timeline
note for it, none failing: each session is stopped in its own transaction,
its requests first and then the session, with an UPDATE that repeats the
conditions it was chosen by, so a second release waits for the first and
then finds nothing to do. An answer to the request and a release of the same
session at once both finish, in either order, as they write in the same
order. The heartbeat and the stale judgement use the database's clock. The
migration adds the table and the column to a populated sessions table
without rewriting it, and its downgrade removes them. Run with PART4_PG_URL
pointed at a disposable database. The URL is not logged.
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
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.approvals.decisions import decide
from backend.db.models import (
    AppProcess,
    ApprovalRequest,
    Base,
    Incident,
    IncidentComment,
    Organization,
    Session,
    User,
)
from backend.services import session_orchestration
from backend.services.app_processes import ProcessHeartbeat
from backend.services.session_orchestration import (
    INTERRUPTED_NOTES,
    release_interrupted_sessions,
    release_sessions_of_gone_processes,
)

pytestmark = pytest.mark.integration

MIGRATION = (
    "backend.db.migrations.versions.09b7b422d190_app_processes_and_session_runner"
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def pg():
    url = os.environ.get("PART4_PG_URL")
    if not url:
        pytest.fail("PART4_PG_URL must target an isolated PostgreSQL database")
    engine = create_async_engine(url, pool_size=20)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        # Each test counts what it releases: nothing else is left running,
        # and no other process is recorded.
        await connection.execute(
            update(Session)
            .where(Session.status.in_(("active", "awaiting_approval")))
            .values(status="completed")
        )
        await connection.execute(sa.delete(AppProcess))
    try:
        yield engine, async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _workspace(factory) -> uuid.UUID:
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="M1-270", slug=f"m1-270-{org_id.hex}"))
        await db.commit()
    return org_id


async def _sessions(factory, org_id, statuses, runner_id, *, per_incident=1):
    """Sessions in ``statuses``, ``per_incident`` on each incident (none
    when 0); a waiting one has its pending request. Returns (session,
    incident, request)."""
    made = []
    async with factory() as db:
        incident = None
        for n, status in enumerate(statuses):
            if per_incident and n % per_incident == 0:
                incident = Incident(
                    org_id=org_id, title="M1-270", description="runs", priority="P1"
                )
                db.add(incident)
                await db.flush()
            session = Session(
                org_id=org_id,
                tier=1,
                status=status,
                incident_id=None if incident is None else incident.id,
                runner_id=runner_id,
            )
            db.add(session)
            await db.flush()
            request_id = None
            if status == "awaiting_approval":
                request = ApprovalRequest(
                    org_id=org_id,
                    session_id=session.id,
                    action={"tool": "restart_service"},
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                )
                db.add(request)
                await db.flush()
                request_id = request.id
            made.append(
                (session.id, None if incident is None else incident.id, request_id)
            )
        await db.commit()
    return made


async def _judge(factory) -> ProcessHeartbeat:
    """A heartbeat whose writes came on time for the stale period."""
    clock = Clock()
    heartbeat = ProcessHeartbeat(factory, kind="server", clock=clock)
    assert await heartbeat.beat()
    while not heartbeat.may_judge_stale():
        clock.now += heartbeat.interval
        assert await heartbeat.beat()
    return heartbeat


async def _notes(factory, incident_ids) -> dict[uuid.UUID, list[str]]:
    async with factory() as db:
        rows = (
            await db.execute(
                select(IncidentComment.incident_id, IncidentComment.body).where(
                    IncidentComment.incident_id.in_(incident_ids)
                )
            )
        ).all()
    found = {incident_id: [] for incident_id in incident_ids}
    for incident_id, body in rows:
        found[incident_id].append(body)
    return found


async def test_releases_at_once_stop_each_session_once(pg, caplog):
    _, factory = pg
    org_id = await _workspace(factory)
    statuses = ["active", "awaiting_approval"] * 12
    made = await _sessions(factory, org_id, statuses, uuid.uuid4(), per_incident=4)
    judges = [await _judge(factory) for _ in range(3)]

    results = await asyncio.gather(
        *(release_sessions_of_gone_processes(factory, judge) for judge in judges),
        release_interrupted_sessions(factory, own_id=uuid.uuid4()),
        release_interrupted_sessions(factory, own_id=uuid.uuid4()),
    )

    assert sum(results) == len(made)
    assert "session.release_failed" not in caplog.text
    async with factory() as db:
        for session_id, _, request_id in made:
            assert (await db.get(Session, session_id)).status == "stopped"
            if request_id is not None:
                assert (await db.get(ApprovalRequest, request_id)).status == "expired"
    incidents = sorted({incident_id for _, incident_id, _ in made})
    notes = await _notes(factory, incidents)
    for incident_id in incidents:
        expected = sorted(
            INTERRUPTED_NOTES[status]
            for (_, incident, _), status in zip(made, statuses)
            if incident == incident_id
        )
        assert sorted(notes[incident_id]) == expected


async def test_a_second_release_waits_for_the_first_and_stops_nothing(pg, monkeypatch):
    engine, factory = pg
    org_id = await _workspace(factory)
    [(session_id, incident_id, request_id)] = await _sessions(
        factory, org_id, ["awaiting_approval"], uuid.uuid4()
    )
    holding, go = asyncio.Event(), asyncio.Event()
    record = session_orchestration.record_lifecycle_comment

    async def hold_the_first(db, org, *, incident_id, body):
        if not holding.is_set():
            # The first release has stopped the session and not committed.
            holding.set()
            await go.wait()
        return await record(db, org, incident_id=incident_id, body=body)

    monkeypatch.setattr(
        session_orchestration, "record_lifecycle_comment", hold_the_first
    )
    first = asyncio.create_task(release_interrupted_sessions(factory))
    await asyncio.wait_for(holding.wait(), timeout=10)
    second = asyncio.create_task(release_interrupted_sessions(factory))

    async with engine.connect() as watcher:
        for _ in range(400):
            waiting = await watcher.scalar(
                sa.text("SELECT count(*) FROM pg_locks WHERE NOT granted")
            )
            if waiting:
                break
            await asyncio.sleep(0.025)
        else:
            pytest.fail("the second release never waited for the first")
    assert not second.done()
    go.set()

    assert await asyncio.wait_for(first, timeout=10) == 1
    assert await asyncio.wait_for(second, timeout=10) == 0
    async with factory() as db:
        assert (await db.get(Session, session_id)).status == "stopped"
        assert (await db.get(ApprovalRequest, request_id)).status == "expired"
    assert await _notes(factory, [incident_id]) == {
        incident_id: [INTERRUPTED_NOTES["awaiting_approval"]]
    }


async def test_an_answer_and_a_release_at_once_both_finish(pg):
    """Both write the request and then the session: whichever comes second
    waits and finishes, never a deadlock. A session answered first is active
    with its process gone, and the next release stops it."""
    _, factory = pg
    org_id = await _workspace(factory)
    async with factory() as db:
        resolver = User(
            username=f"m1-270-{org_id.hex[:8]}",
            email=f"m1-270-{org_id.hex[:8]}@example.test",
            password_hash="not-a-hash",
            role="admin",
            primary_org_id=org_id,
        )
        db.add(resolver)
        await db.commit()
    # No incident: anyone may answer.
    made = await _sessions(
        factory, org_id, ["awaiting_approval"] * 10, uuid.uuid4(), per_incident=0
    )

    async def answer(request_id):
        async with factory() as db:
            return (
                await decide(
                    db, org_id, request_id, decision="approved", resolver=resolver
                )
            ).outcome

    results = await asyncio.gather(
        release_interrupted_sessions(factory),
        *(answer(request_id) for _, _, request_id in made),
        return_exceptions=True,
    )
    assert not [r for r in results if isinstance(r, BaseException)], results
    released, outcomes = results[0], results[1:]
    answered_first = outcomes.count("decided")
    assert released == len(made) - answered_first
    assert await release_interrupted_sessions(factory) == answered_first
    async with factory() as db:
        for (session_id, _, request_id), outcome in zip(made, outcomes):
            # Released either way: its run is gone. The answer was recorded
            # before the release, or refused after it.
            assert (await db.get(Session, session_id)).status == "stopped"
            request = (await db.get(ApprovalRequest, request_id)).status
            assert (outcome, request) in {
                ("decided", "approved"),
                ("not_pending", "expired"),
                ("failed", "expired"),
            }


async def test_the_heartbeat_and_the_judgement_use_the_database_clock(pg):
    _, factory = pg
    heartbeat = ProcessHeartbeat(factory, kind="server")
    async with factory() as db:
        before = await db.scalar(select(func.now()))
    assert await heartbeat.beat()
    async with factory() as db:
        after = await db.scalar(select(func.now()))
        row = await db.get(AppProcess, heartbeat.id)
    assert before <= row.started_at == row.last_seen_at <= after

    org_id = await _workspace(factory)
    rows = {}
    async with factory() as db:
        for name, seconds in (("stale", 100.0), ("fresh", 60.0)):
            rows[name] = uuid.uuid4()
            await db.execute(
                sa.text(
                    "INSERT INTO app_processes (id, kind, started_at, last_seen_at) "
                    "VALUES (:id, 'server', now(), now() - make_interval(secs => :s))"
                ),
                {"id": rows[name], "s": seconds},
            )
        await db.commit()
    [stale] = await _sessions(factory, org_id, ["active"], rows["stale"])
    [fresh] = await _sessions(factory, org_id, ["active"], rows["fresh"])
    assert await release_sessions_of_gone_processes(factory, await _judge(factory)) == 1
    async with factory() as db:
        assert (await db.get(Session, stale[0])).status == "stopped"
        assert (await db.get(Session, fresh[0])).status == "active"


def _migrate(module, monkeypatch, step: str):
    def run(sync_connection) -> None:
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(sync_connection))
        )
        getattr(module, step)()

    return run


async def test_the_migration_on_a_populated_table(pg, monkeypatch):
    """Inside one transaction that is rolled back: the release before's
    schema, sessions in it, the upgrade, the downgrade."""
    engine, _ = pg
    module = importlib.import_module(MIGRATION)
    org_id = uuid.uuid4()

    async def runner_column(connection):
        return (
            await connection.execute(
                sa.text(
                    "SELECT data_type, is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'sessions' AND column_name = 'runner_id'"
                )
            )
        ).all()

    async def has_table(connection):
        return await connection.scalar(
            sa.text("SELECT to_regclass('app_processes') IS NOT NULL")
        )

    async def storage(connection):
        return await connection.scalar(
            sa.text("SELECT relfilenode FROM pg_class WHERE relname = 'sessions'")
        )

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(sa.text("DROP TABLE app_processes"))
            await connection.execute(
                sa.text("ALTER TABLE sessions DROP COLUMN runner_id")
            )
            await connection.execute(
                Organization.__table__.insert().values(
                    id=org_id, name="M1-270", slug=f"m1-270-{org_id.hex}"
                )
            )
            await connection.execute(
                sa.text(
                    "INSERT INTO sessions (id, org_id, tier, status, force_started, "
                    "started_at) SELECT gen_random_uuid(), :org, 1, 'active', false, "
                    "now() FROM generate_series(1, 2000)"
                ),
                {"org": org_id},
            )
            count = sa.text("SELECT count(*) FROM sessions WHERE org_id = :org")
            assert await connection.scalar(count, {"org": org_id}) == 2000
            stored = await storage(connection)

            await connection.run_sync(_migrate(module, monkeypatch, "upgrade"))

            assert await has_table(connection)
            assert await runner_column(connection) == [("uuid", "YES")]
            # No row rewritten: the table keeps its storage.
            assert await storage(connection) == stored
            assert await connection.scalar(count, {"org": org_id}) == 2000

            await connection.run_sync(_migrate(module, monkeypatch, "downgrade"))

            assert not await has_table(connection)
            assert await runner_column(connection) == []
            assert await connection.scalar(count, {"org": org_id}) == 2000
        finally:
            await transaction.rollback()
