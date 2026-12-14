"""Which app process runs each AI session, and the release of the sessions
whose process is gone (M1-270).

A process that runs sessions writes its row in ``app_processes`` with the
database's clock and deletes it when it shuts down in order; each session
it makes active carries its id. A session whose process deleted its row is
released at startup and by the periodic check; one whose process's row went
stale only by the periodic check, and only in a process whose own writes
came on time for the stale period. Sessions of a live process, this
process's own and those with no process recorded are left to it. The
interleavings SQLite can run are here; the PostgreSQL ones are in
``test_session_run_ownership_postgres.py``.
"""

# The app, client and auth fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import importlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.db.models import (
    AppProcess,
    ApprovalRequest,
    Base,
    Incident,
    IncidentComment,
    ModelConfig,
    Organization,
    Service,
    Session,
)
from backend.db.repos import ModelConfigRepo, SessionRepo
from backend.services import app_processes
from backend.services.app_processes import (
    ProcessHeartbeat,
    database_clock,
    record_runner,
)
from backend.services.session_orchestration import (
    INTERRUPTED_NOTES,
    admit_session,
    drain_session_queue,
    release_interrupted_sessions,
    release_sessions_of_gone_processes,
)
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

ORG_ID = uuid.UUID("10000000-0000-0000-0000-000000000270")
MIGRATION = (
    "backend.db.migrations.versions.09b7b422d190_app_processes_and_session_runner"
)


class Clock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def engine(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'runs.db').as_posix()}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def factory(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(Organization(id=ORG_ID, name="Runs", slug="runs"))
        await db.commit()
    return maker


async def _process(factory, *, seen_ago: float) -> uuid.UUID:
    """Another process's row, last written ``seen_ago`` seconds ago by the
    database's clock."""
    process_id = uuid.uuid4()
    async with factory() as db:
        now = await db.scalar(select(func.now()))
        seen = now - timedelta(seconds=seen_ago)
        db.add(
            AppProcess(id=process_id, kind="server", started_at=seen, last_seen_at=seen)
        )
        await db.commit()
    return process_id


async def _session(
    factory, status: str, runner_id: uuid.UUID | None
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID | None]:
    """A session on its own incident; one waiting for an approval has its
    pending request. Returns the session, its incident and the request."""
    async with factory() as db:
        incident = Incident(
            org_id=ORG_ID, title="Runs", description="runs", priority="P1"
        )
        db.add(incident)
        await db.flush()
        session = Session(
            org_id=ORG_ID,
            tier=1,
            status=status,
            incident_id=incident.id,
            runner_id=runner_id,
        )
        db.add(session)
        await db.flush()
        request_id = None
        if status == "awaiting_approval":
            request = ApprovalRequest(
                org_id=ORG_ID,
                session_id=session.id,
                action={"tool": "restart_service"},
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            db.add(request)
            await db.flush()
            request_id = request.id
        await db.commit()
        return session.id, incident.id, request_id


async def _state(factory, session) -> tuple[str, str | None, list[str]]:
    """The session's status, its request's status and its incident's notes."""
    session_id, incident_id, request_id = session
    async with factory() as db:
        status = (await db.get(Session, session_id)).status
        request = None
        if request_id is not None:
            request = (await db.get(ApprovalRequest, request_id)).status
        notes = (
            await db.execute(
                select(IncidentComment.body).where(
                    IncidentComment.incident_id == incident_id
                )
            )
        ).scalars()
        return status, request, list(notes)


async def _judge(factory, *, on_time_for: float) -> ProcessHeartbeat:
    """This process's heartbeat, its writes on time for ``on_time_for``."""
    clock = Clock()
    heartbeat = ProcessHeartbeat(factory, kind="server", clock=clock)
    assert await heartbeat.beat()
    while heartbeat.on_time_for() < on_time_for:
        clock.now += heartbeat.interval
        assert await heartbeat.beat()
    return heartbeat


async def _may_judge(factory, heartbeat: ProcessHeartbeat) -> bool:
    """Whether ``heartbeat`` may judge staleness now, by the database's
    clock, as the periodic check asks it."""
    async with factory() as db:
        db_now, own_seen = await database_clock(db, heartbeat.id)
    return heartbeat.may_judge_stale(db_now, own_seen)


async def _sleep_host(factory, seconds: float) -> None:
    """The host sleeps for ``seconds``: the database's clock moves on, the
    monotonic clock of the processes on it does not. Modelled by moving
    every row's last write back by that long."""
    async with factory() as db:
        for row in (await db.execute(select(AppProcess))).scalars().all():
            row.last_seen_at = row.last_seen_at - timedelta(seconds=seconds)
        await db.commit()


LEFT_RUNNING = ("active", None, [])
LEFT_WAITING = ("awaiting_approval", "pending", [])
RELEASED_RUNNING = ("stopped", None, [INTERRUPTED_NOTES["active"]])
RELEASED_WAITING = ("stopped", "expired", [INTERRUPTED_NOTES["awaiting_approval"]])


# ---------------------------------------------------------------------------
# The heartbeat
# ---------------------------------------------------------------------------


async def test_the_heartbeat_writes_its_row_with_the_database_clock(factory, engine):
    sent: list[tuple[str, object]] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "app_processes" in statement:
            sent.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    heartbeat = ProcessHeartbeat(factory, kind="server")
    try:
        assert await heartbeat.beat()  # adds the row
        assert await heartbeat.beat()  # writes it again
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    writes = [(s, p) for s, p in sent if s.startswith(("INSERT", "UPDATE"))]
    assert [s.split()[0] for s, _ in writes] == ["UPDATE", "INSERT", "UPDATE"]
    for statement, parameters in writes:
        # The time is the database's: no time is sent from this host.
        assert "CURRENT_TIMESTAMP" in statement
        assert not any(isinstance(value, datetime) for value in parameters)
    async with factory() as db:
        row = await db.get(AppProcess, heartbeat.id)
        now = await db.scalar(select(func.now()))
    assert row.kind == "server"
    assert abs((now - row.last_seen_at).total_seconds()) <= 2


async def test_writes_count_as_on_time_until_one_fails_or_comes_late(
    factory, monkeypatch
):
    clock = Clock()
    heartbeat = ProcessHeartbeat(factory, kind="server", clock=clock)
    assert (heartbeat.interval, heartbeat.stale) == (15.0, 90.0)
    assert await heartbeat.beat()
    for _ in range(5):
        clock.now += 15
        assert await heartbeat.beat()
    assert heartbeat.on_time_for() == 75
    assert not await _may_judge(factory, heartbeat)
    clock.now += 15
    assert await heartbeat.beat()
    assert heartbeat.on_time_for() == 90
    assert await _may_judge(factory, heartbeat)

    # A write overdue by more than an interval: nothing is judged meanwhile,
    # and when it comes, late, the count starts again.
    clock.now += 31
    assert heartbeat.on_time_for() == 0
    assert await heartbeat.beat()
    assert heartbeat.on_time_for() == 0
    clock.now += 15
    assert await heartbeat.beat()
    assert heartbeat.on_time_for() == 15

    # A failed write starts it again too.
    async def unreachable(db):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(heartbeat, "write", unreachable)
    clock.now += 15
    assert not await heartbeat.beat()
    assert heartbeat.on_time_for() == 0
    monkeypatch.undo()
    clock.now += 15
    assert await heartbeat.beat()
    clock.now += 15
    assert await heartbeat.beat()
    assert heartbeat.on_time_for() == 15


async def test_the_loop_writes_every_interval_and_stop_deletes_the_row(factory):
    heartbeat = ProcessHeartbeat(factory, kind="server", interval=0.05)
    beats = 0
    beat = heartbeat.beat

    async def counted() -> bool:
        nonlocal beats
        beats += 1
        return await beat()

    heartbeat.beat = counted
    await heartbeat.start()
    async with factory() as db:
        assert await db.get(AppProcess, heartbeat.id) is not None
    await asyncio.sleep(0.3)
    assert beats >= 3

    await heartbeat.stop()
    stopped_at = beats
    await asyncio.sleep(0.15)
    assert beats == stopped_at
    async with factory() as db:
        assert await db.get(AppProcess, heartbeat.id) is None


async def test_a_missing_row_is_written_again(factory):
    heartbeat = ProcessHeartbeat(factory, kind="server")
    assert await heartbeat.beat()
    async with factory() as db:
        await db.execute(delete(AppProcess))
        await db.commit()
    assert await heartbeat.beat()
    async with factory() as db:
        assert (await db.get(AppProcess, heartbeat.id)).kind == "server"


@pytest.mark.parametrize("own_write_first", [False, True])
async def test_a_host_that_slept_judges_nothing_until_on_time_again(
    factory, own_write_first
):
    """The monotonic clock stands still while the host sleeps and the
    database's clock moves on. On waking, the judge's own last write is old
    on the database's clock, and its next write, late on that clock, starts
    its count again: it releases nothing of a live process on the same host
    and deletes no row, even after two days, until it has written on time
    for the stale period again."""
    clock = Clock()
    judge = ProcessHeartbeat(factory, kind="server", clock=clock)
    assert await judge.beat()
    for _ in range(6):
        clock.now += 15
        assert await judge.beat()
    assert await _may_judge(factory, judge)
    # A Tier 1 run on the same host, running a session.
    other = ProcessHeartbeat(factory, kind="cli", clock=Clock())
    assert await other.beat()
    running = await _session(factory, "active", other.id)

    await _sleep_host(factory, 2 * 24 * 3600)
    clock.now += 5
    assert judge.on_time_for() == 95  # the monotonic count alone is fooled
    if own_write_first:
        assert await judge.beat()
        assert judge.on_time_for() == 0
    assert not await _may_judge(factory, judge)
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await _state(factory, running) == LEFT_RUNNING
    async with factory() as db:
        assert await db.get(AppProcess, other.id) is not None

    # The judge writes on time again for the stale period; the other
    # process never wrote again, so now it is gone.
    if not own_write_first:
        assert await judge.beat()
        assert judge.on_time_for() == 0
    for _ in range(6):
        clock.now += 15
        assert await judge.beat()
    assert await _may_judge(factory, judge)
    assert await release_sessions_of_gone_processes(factory, judge) == 1
    assert await _state(factory, running) == RELEASED_RUNNING


async def test_judging_needs_its_own_last_write_fresh_on_the_database_clock():
    heartbeat = ProcessHeartbeat(None, kind="server", clock=Clock())
    heartbeat._on_time_since, heartbeat._last_write = 900.0, 1000.0
    now = datetime(2026, 12, 14, 12, 0, 0)
    assert heartbeat.on_time_for() == 100
    assert heartbeat.may_judge_stale(now, now - timedelta(seconds=30))
    assert not heartbeat.may_judge_stale(now, now - timedelta(seconds=31))
    assert not heartbeat.may_judge_stale(now, None)


async def test_a_write_that_hangs_counts_as_failed(factory, monkeypatch):
    clock = Clock()
    heartbeat = ProcessHeartbeat(
        factory, kind="server", clock=clock, write_timeout=0.05
    )
    assert await heartbeat.beat()
    never = asyncio.Event()

    async def hangs(db):
        await never.wait()

    monkeypatch.setattr(heartbeat, "write", hangs)
    clock.now += 15
    started = asyncio.get_running_loop().time()
    assert not await heartbeat.beat()
    assert asyncio.get_running_loop().time() - started < 0.5
    assert heartbeat.on_time_for() == 0


async def test_stop_does_not_wait_on_a_hung_write_or_delete(factory, monkeypatch):
    """An orderly shutdown, and the CLI's exit, are not held up by a
    database that stopped answering."""
    heartbeat = ProcessHeartbeat(
        factory, kind="server", interval=0.02, write_timeout=60, stop_wait=0.1
    )
    await heartbeat.start()
    never = asyncio.Event()

    async def hangs(*args):
        await never.wait()

    monkeypatch.setattr(heartbeat, "write", hangs)
    await asyncio.sleep(0.1)  # the loop is now in a write that never ends
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(heartbeat.stop(), timeout=1)
    assert asyncio.get_running_loop().time() - started < 0.5
    async with factory() as db:
        assert await db.get(AppProcess, heartbeat.id) is None

    # A delete that never ends is cut off too; the row then goes stale.
    second = ProcessHeartbeat(factory, kind="server", stop_wait=0.1)
    await second.start()
    monkeypatch.setattr(second, "_delete_row", hangs)
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(second.stop(), timeout=1)
    assert asyncio.get_running_loop().time() - started < 0.5


async def test_a_session_admitted_as_the_process_shuts_down_is_released(
    factory, monkeypatch
):
    """At shutdown the row goes once the session tasks have ended, while the
    schedulers still run: a session the queue drain admits then carries the
    process's id with no row, so any process releases it at once."""
    monkeypatch.setattr(app_processes, "_runner", None)
    heartbeat = await app_processes.start_runner(factory)
    await app_processes.stop_runner()
    async with factory() as db:
        assert await db.get(AppProcess, heartbeat.id) is None
    assert app_processes.runner_id() == heartbeat.id
    late = await _session(factory, "active", app_processes.runner_id())
    assert await release_interrupted_sessions(factory) == 1
    assert await _state(factory, late) == RELEASED_RUNNING
    app_processes.forget_runner()
    assert app_processes.runner_id() is None


async def test_the_first_write_must_succeed(factory, monkeypatch):
    """A process never records an id on a session whose row it could not
    write: the start fails instead."""
    heartbeat = ProcessHeartbeat(factory, kind="server")

    async def unreachable(db):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(heartbeat, "write", unreachable)
    with pytest.raises(ConnectionError):
        await heartbeat.start()
    assert heartbeat._task is None


# ---------------------------------------------------------------------------
# Which sessions are released
# ---------------------------------------------------------------------------


async def test_another_live_processs_sessions_are_left(factory):
    live = await _process(factory, seen_ago=0)
    running = await _session(factory, "active", live)
    waiting = await _session(factory, "awaiting_approval", live)
    judge = await _judge(factory, on_time_for=90)

    assert await release_interrupted_sessions(factory, own_id=judge.id) == 0
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await _state(factory, running) == LEFT_RUNNING
    assert await _state(factory, waiting) == LEFT_WAITING


async def test_a_process_that_shut_down_has_its_sessions_released_at_once(factory):
    """No row: released at startup, and by the periodic check of a process
    that has only just started."""
    gone = uuid.uuid4()
    running = await _session(factory, "active", gone)
    waiting = await _session(factory, "awaiting_approval", gone)
    assert await release_interrupted_sessions(factory, own_id=uuid.uuid4()) == 2
    assert await _state(factory, running) == RELEASED_RUNNING
    assert await _state(factory, waiting) == RELEASED_WAITING

    later_gone = uuid.uuid4()
    later = await _session(factory, "awaiting_approval", later_gone)
    just_started = await _judge(factory, on_time_for=0)
    assert not await _may_judge(factory, just_started)
    assert await release_sessions_of_gone_processes(factory, just_started) == 1
    assert await _state(factory, later) == RELEASED_WAITING


async def test_a_stale_process_is_released_only_by_the_check_after_the_period(
    factory,
):
    stale = await _process(factory, seen_ago=100)
    fresh = await _process(factory, seen_ago=60)
    running = await _session(factory, "active", stale)
    waiting = await _session(factory, "awaiting_approval", stale)
    recent = await _session(factory, "active", fresh)

    # A starting process never judges a row stale.
    assert await release_interrupted_sessions(factory, own_id=uuid.uuid4()) == 0
    # Nor does the check, until this process's writes came on time for the
    # whole stale period.
    clock = Clock()
    judge = ProcessHeartbeat(factory, kind="server", clock=clock)
    assert await judge.beat()
    for _ in range(5):
        clock.now += 15
        assert await judge.beat()
        assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await _state(factory, running) == LEFT_RUNNING
    assert await _state(factory, waiting) == LEFT_WAITING

    clock.now += 15
    assert await judge.beat()
    assert await release_sessions_of_gone_processes(factory, judge) == 2
    assert await _state(factory, running) == RELEASED_RUNNING
    assert await _state(factory, waiting) == RELEASED_WAITING
    # Seen 60 seconds ago: alive.
    assert await _state(factory, recent) == LEFT_RUNNING
    # The stale row stays; only a row not seen for a day is deleted.
    async with factory() as db:
        assert await db.get(AppProcess, stale) is not None


async def test_sessions_with_no_process_recorded_are_treated_as_before(factory):
    """Rows from an earlier release, or the demo seed's: at startup the
    running one stops and the waiting one is left; the periodic check
    touches neither."""
    running = await _session(factory, "active", None)
    waiting = await _session(factory, "awaiting_approval", None)
    judge = await _judge(factory, on_time_for=90)

    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await _state(factory, running) == LEFT_RUNNING
    assert await release_interrupted_sessions(factory, own_id=judge.id) == 1
    assert await _state(factory, running) == RELEASED_RUNNING
    assert await _state(factory, waiting) == LEFT_WAITING
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await _state(factory, waiting) == LEFT_WAITING


async def test_a_process_never_releases_its_own_sessions(factory):
    judge = await _judge(factory, on_time_for=90)
    running = await _session(factory, "active", judge.id)
    waiting = await _session(factory, "awaiting_approval", judge.id)

    # Even with its own row stale, or deleted.
    async with factory() as db:
        await db.execute(
            update(AppProcess)
            .where(AppProcess.id == judge.id)
            .values(last_seen_at=datetime(2026, 1, 1))
        )
        await db.commit()
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    async with factory() as db:
        await db.execute(delete(AppProcess))
        await db.commit()
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert await release_interrupted_sessions(factory, own_id=judge.id) == 0
    assert await _state(factory, running) == LEFT_RUNNING
    assert await _state(factory, waiting) == LEFT_WAITING


async def test_a_row_not_seen_for_a_day_is_deleted(factory):
    old = await _process(factory, seen_ago=2 * 24 * 3600)
    stale = await _process(factory, seen_ago=3600)
    not_yet = await _judge(factory, on_time_for=75)
    assert await release_sessions_of_gone_processes(factory, not_yet) == 0
    async with factory() as db:
        assert await db.get(AppProcess, old) is not None

    judge = await _judge(factory, on_time_for=90)
    await release_sessions_of_gone_processes(factory, judge)
    async with factory() as db:
        remaining = set((await db.execute(select(AppProcess.id))).scalars())
    assert remaining == {stale, not_yet.id, judge.id}


# ---------------------------------------------------------------------------
# Releases that meet
# ---------------------------------------------------------------------------


async def test_two_releases_that_chose_the_same_sessions_stop_each_once(
    factory, monkeypatch
):
    """A second release runs to its end between the first one's choice and
    its first write: the first then stops nothing and writes no note."""
    from backend.services import session_orchestration

    gone = uuid.uuid4()
    sessions = [
        await _session(factory, status, gone)
        for status in ("active", "awaiting_approval", "active", "awaiting_approval")
    ]
    list_pending = session_orchestration.ApprovalRequestRepo.list_pending
    second: list[int] = []

    async def other_release_first(*args, **kwargs):
        if not second:
            second.append(0)
            second[0] = await release_interrupted_sessions(factory)
        return await list_pending(*args, **kwargs)

    monkeypatch.setattr(
        session_orchestration.ApprovalRequestRepo,
        "list_pending",
        staticmethod(other_release_first),
    )
    judge = await _judge(factory, on_time_for=0)
    assert await release_sessions_of_gone_processes(factory, judge) == 0
    assert second == [4]
    for session, released in zip(
        sessions,
        (RELEASED_RUNNING, RELEASED_WAITING, RELEASED_RUNNING, RELEASED_WAITING),
    ):
        assert await _state(factory, session) == released


async def test_a_session_taken_over_meanwhile_is_left_with_its_request(
    factory, monkeypatch
):
    """Between the choice and the write, a live process took the session
    over: the release rolls back, and its request stays pending."""
    from backend.services import session_orchestration

    gone = uuid.uuid4()
    live = await _process(factory, seen_ago=0)
    waiting = await _session(factory, "awaiting_approval", gone)
    list_pending = session_orchestration.ApprovalRequestRepo.list_pending

    async def taken_over_first(*args, **kwargs):
        async with factory() as db:
            await db.execute(
                update(Session).where(Session.id == waiting[0]).values(runner_id=live)
            )
            await db.commit()
        return await list_pending(*args, **kwargs)

    monkeypatch.setattr(
        session_orchestration.ApprovalRequestRepo,
        "list_pending",
        staticmethod(taken_over_first),
    )
    assert await release_interrupted_sessions(factory) == 0
    assert await _state(factory, waiting) == LEFT_WAITING


async def test_a_failure_on_one_session_leaves_the_others_released(
    factory, monkeypatch, caplog
):
    from backend.services import session_orchestration

    gone = uuid.uuid4()
    # Released in id order: the first one fails.
    broken, released = sorted(
        [await _session(factory, "active", gone) for _ in range(2)]
    )
    record = session_orchestration.record_lifecycle_comment

    async def fails_for_the_first(db, org_id, *, incident_id, body):
        if incident_id == broken[1]:
            raise RuntimeError("lock timeout")
        return await record(db, org_id, incident_id=incident_id, body=body)

    monkeypatch.setattr(
        session_orchestration, "record_lifecycle_comment", fails_for_the_first
    )
    assert await release_interrupted_sessions(factory) == 1
    assert f"session.release_failed session={broken[0]}" in caplog.text
    assert await _state(factory, broken) == LEFT_RUNNING
    assert await _state(factory, released) == RELEASED_RUNNING


# ---------------------------------------------------------------------------
# The periodic check in the queue sweep
# ---------------------------------------------------------------------------


def _sweeping_app(factory):
    return SimpleNamespace(
        state=SimpleNamespace(
            session_factory=factory,
            background_tasks=set(),
            session_tasks=set(),
            config=SimpleNamespace(
                deployment=SimpleNamespace(mode="monolith", service_role="all"),
                sessions=SimpleNamespace(approval_warning_seconds=60),
            ),
        )
    )


async def _sweep_until(scheduler, done, *, seconds: float = 2.0) -> None:
    await scheduler.start()
    try:
        for _ in range(int(seconds / 0.02)):
            if await done():
                return
            await asyncio.sleep(0.02)
    finally:
        await scheduler.stop()


async def test_the_queue_sweep_runs_the_periodic_check(factory, monkeypatch):
    """The only path that releases a crashed process's sessions while the
    app is up."""
    from backend.services.session_orchestration import SessionQueueScheduler

    heartbeat = ProcessHeartbeat(factory, kind="server")
    assert await heartbeat.beat()
    monkeypatch.setattr(app_processes, "_runner", heartbeat)
    orphan = await _session(factory, "awaiting_approval", uuid.uuid4())

    async def released() -> bool:
        return (await _state(factory, orphan))[0] == "stopped"

    await _sweep_until(
        SessionQueueScheduler(_sweeping_app(factory), poll_interval_seconds=0.02),
        released,
    )
    assert await _state(factory, orphan) == RELEASED_WAITING


async def test_a_failing_check_leaves_the_drain_and_the_hold_sweep(
    factory, monkeypatch, caplog
):
    from backend.services import session_orchestration

    monkeypatch.setattr(app_processes, "_runner", SimpleNamespace(id=uuid.uuid4()))
    calls: list[str] = []

    async def fails(*args):
        raise RuntimeError("release failed")

    async def drain(app, **kwargs):
        calls.append("drain")
        return 0

    async def sweep(app):
        calls.append("sweep")
        return 0

    monkeypatch.setattr(
        session_orchestration, "release_sessions_of_gone_processes", fails
    )
    monkeypatch.setattr(session_orchestration, "drain_session_queue", drain)
    monkeypatch.setattr(session_orchestration, "sweep_approval_holds", sweep)

    async def swept() -> bool:
        return "sweep" in calls

    await _sweep_until(
        session_orchestration.SessionQueueScheduler(
            _sweeping_app(factory), poll_interval_seconds=0.02
        ),
        swept,
    )
    assert calls[:2] == ["drain", "sweep"]
    assert "session release check failed" in caplog.text


async def test_the_choice_binds_no_parameter_per_workspace(factory, engine):
    """More workspaces than a statement can take parameters for (SQLite
    32,766, asyncpg 32,767): the check still runs and releases."""
    orgs = [uuid.uuid4() for _ in range(33_000)]
    async with engine.begin() as conn:
        await conn.execute(
            Organization.__table__.insert(),
            [{"id": org, "name": "w", "slug": f"w-{org.hex}"} for org in orgs],
        )
    gone = await _session(factory, "active", uuid.uuid4())
    judge = await _judge(factory, on_time_for=0)
    assert await release_sessions_of_gone_processes(factory, judge) == 1
    assert await _state(factory, gone) == RELEASED_RUNNING


# ---------------------------------------------------------------------------
# The process a session records
# ---------------------------------------------------------------------------


def _app(factory):
    return SimpleNamespace(
        state=SimpleNamespace(
            session_factory=factory,
            background_tasks=set(),
            session_tasks=set(),
            config=SimpleNamespace(
                deployment=SimpleNamespace(mode="monolith", service_role="all"),
            ),
        )
    )


def _running_here(monkeypatch) -> uuid.UUID:
    process_id = uuid.uuid4()
    monkeypatch.setattr(app_processes, "_runner", SimpleNamespace(id=process_id))
    return process_id


async def _runner_of(factory, session_id) -> uuid.UUID | None:
    async with factory() as db:
        return (await db.get(Session, session_id)).runner_id


async def test_admission_records_the_process_that_runs_the_session(
    factory, monkeypatch
):
    monkeypatch.setattr(
        "backend.services.session_orchestration.dispatch_session_ready",
        lambda *args, **kwargs: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        "backend.services.session_orchestration.schedule_session_chat_event",
        lambda *args, **kwargs: None,
    )
    async with factory() as db:
        model = ModelConfig(
            org_id=ORG_ID,
            name="only",
            provider="ollama",
            model_id="only",
            max_concurrent_sessions=1,
            is_default=True,
        )
        db.add(model)
        await db.flush()
        service = Service(
            org_id=ORG_ID,
            team_id=uuid.uuid4(),
            name="Runs",
            slug="runs",
            priority="P2",
            model_config_ids=[str(model.id)],
        )
        db.add(service)
        await db.flush()
        incidents = []
        for title in ("first", "second", "third"):
            incident = Incident(
                org_id=ORG_ID,
                title=title,
                description=title,
                priority="P1",
                service_id=service.id,
            )
            db.add(incident)
            incidents.append(incident)
        await db.commit()

    # Started here: this process. Queued: none yet.
    creator = _running_here(monkeypatch)
    async with factory() as db:
        first = await admit_session(db, ORG_ID, incident=incidents[0], tier=0)
        second = await admit_session(db, ORG_ID, incident=incidents[1], tier=0)
        await db.commit()
    assert second.queued
    assert await _runner_of(factory, first.session.id) == creator
    assert await _runner_of(factory, second.session.id) is None

    # Admitted from the queue: the process that drains it.
    async with factory() as db:
        await SessionRepo.set_status(db, ORG_ID, first.session.id, status="completed")
        await db.commit()
    drainer = _running_here(monkeypatch)
    assert await drain_session_queue(_app(factory), org_id=ORG_ID) == 1
    assert await _runner_of(factory, second.session.id) == drainer

    # A forced start from the queue, and a takeover: the process doing it.
    async with factory() as db:
        third = await admit_session(db, ORG_ID, incident=incidents[2], tier=0)
        await db.commit()
    assert third.queued
    forcer = _running_here(monkeypatch)
    async with factory() as db:
        forced = await admit_session(
            db,
            ORG_ID,
            incident=incidents[2],
            tier=0,
            force=True,
            actor_user_id=uuid.uuid4(),
        )
        await db.commit()
    assert forced.started_from_queue
    assert await _runner_of(factory, third.session.id) == forcer

    taker = _running_here(monkeypatch)
    async with factory() as db:
        kept = await admit_session(db, ORG_ID, incident=incidents[1], tier=0)
        await db.commit()
    assert not kept.start_required
    assert await _runner_of(factory, second.session.id) == drainer
    async with factory() as db:
        taken = await admit_session(
            db, ORG_ID, incident=incidents[1], tier=0, takeover_existing=True
        )
        await db.commit()
    assert taken.start_required
    assert await _runner_of(factory, second.session.id) == taker


async def test_a_process_that_records_none_writes_none(factory, monkeypatch):
    """A distributed process, or a script: as before."""
    monkeypatch.setattr(app_processes, "_runner", None)
    async with factory() as db:
        admission = await admit_session(db, ORG_ID, incident=None, tier=2)
        await db.commit()
    assert await _runner_of(factory, admission.session.id) is None


async def test_the_start_of_a_run_records_a_session_none_recorded(factory, monkeypatch):
    unrecorded = await _session(factory, "active", None)
    elsewhere = await _session(factory, "active", uuid.uuid4())
    ended = await _session(factory, "stopped", None)

    monkeypatch.setattr(app_processes, "_runner", None)
    await record_runner(factory, unrecorded[0])
    assert await _runner_of(factory, unrecorded[0]) is None

    here = _running_here(monkeypatch)
    for session in (unrecorded, elsewhere, ended):
        await record_runner(factory, session[0])
    assert await _runner_of(factory, unrecorded[0]) == here
    # Another process's id is never replaced, and an ended session is left.
    assert await _runner_of(factory, elsewhere[0]) not in (None, here)
    assert await _runner_of(factory, ended[0]) is None


async def test_a_run_records_this_process_as_it_starts(factory, monkeypatch):
    from backend.api import session_runner

    here = _running_here(monkeypatch)
    session = await _session(factory, "active", None)
    seen: list[uuid.UUID | None] = []

    async def no_model(_factory, row):
        seen.append(await _runner_of(factory, row.id))
        raise RuntimeError("no model provider here")

    monkeypatch.setattr(session_runner, "_resolve_llm", no_model)
    monkeypatch.setattr(
        session_runner, "schedule_session_chat_event", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "backend.services.session_orchestration.schedule_queue_drain",
        lambda *a, **k: None,
    )
    app = _app(factory)
    app.state.workflow_start_delay_seconds = 0
    app.state.mcp_pool = None
    await session_runner.run_session_workflow(app, session_id=session[0])
    assert seen == [here]
    async with factory() as db:
        row = await db.get(Session, session[0])
    assert (row.status, row.runner_id) == ("failed", here)


async def test_override_and_force_start_record_the_process_that_runs_it(
    client: AsyncClient, app, auth_headers, monkeypatch
):
    async def no_run(*args, **kwargs):
        return None

    monkeypatch.setattr("backend.api.routes.sessions.dispatch_session_ready", no_run)
    monkeypatch.setattr(
        "backend.api.routes.sessions.schedule_session_workflow",
        lambda *args, **kwargs: None,
    )
    factory = app.state.session_factory

    creator = _running_here(monkeypatch)
    created = await client.post("/sessions", json={"tier": 0}, headers=auth_headers)
    assert created.status_code == 201, created.text
    session_id = uuid.UUID(created.json()["id"])
    await asyncio.gather(*list(app.state.background_tasks))
    assert await _runner_of(factory, session_id) == creator

    overrider = _running_here(monkeypatch)
    resp = await client.post(
        f"/sessions/{session_id}/override", json={"tier": 1}, headers=auth_headers
    )
    assert resp.status_code == 200, resp.text
    assert await _runner_of(factory, session_id) == overrider

    async with factory() as db:
        await ModelConfigRepo.create(
            db,
            TEST_ORG_ID,
            name="forced",
            provider="ollama",
            model_id="forced",
            is_default=True,
        )
        queued = await SessionRepo.create(db, TEST_ORG_ID, tier=2, status="queued")
        await db.commit()
    forcer = _running_here(monkeypatch)
    resp = await client.post(
        f"/sessions/{queued.id}/queue/force-start", headers=auth_headers
    )
    assert resp.status_code == 200, resp.text
    assert await _runner_of(factory, queued.id) == forcer


# ---------------------------------------------------------------------------
# The migration on SQLite
# ---------------------------------------------------------------------------


@pytest.fixture
def before(tmp_path):
    """A database as the release before left it, with sessions."""
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'before.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE app_processes")
        connection.exec_driver_sql("ALTER TABLE sessions DROP COLUMN runner_id")
        connection.execute(
            Organization.__table__.insert().values(id=ORG_ID, name="Old", slug="old")
        )
        connection.execute(
            sa.text(
                "INSERT INTO sessions (id, org_id, tier, status, force_started, "
                "started_at) VALUES (:id, :org, 1, :status, 0, :at)"
            ),
            [
                {
                    "id": uuid.UUID(int=0x270 + n).hex,
                    "org": ORG_ID.hex,
                    "status": status,
                    "at": "2026-12-01 00:00:00.000000",
                }
                for n, status in enumerate(("active", "awaiting_approval", "stopped"))
            ],
        )
    yield engine
    engine.dispose()


def _migrate(engine, monkeypatch, step: str) -> None:
    module = importlib.import_module(MIGRATION)
    with engine.begin() as connection:
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(connection))
        )
        getattr(module, step)()


def _schema(engine) -> dict[str, object]:
    with engine.connect() as connection:
        inspector = sa.inspect(connection)
        tables = set(inspector.get_table_names())
        return {
            "app_processes": (
                [
                    (c["name"], str(c["type"]), c["nullable"])
                    for c in inspector.get_columns("app_processes")
                ]
                if "app_processes" in tables
                else None
            ),
            "app_processes_key": (
                inspector.get_pk_constraint("app_processes")["constrained_columns"]
                if "app_processes" in tables
                else None
            ),
            "runner_id": [
                (c["name"], str(c["type"]), c["nullable"])
                for c in inspector.get_columns("sessions")
                if c["name"] == "runner_id"
            ],
        }


def _sessions(engine) -> list[tuple]:
    with engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT id, status FROM sessions ORDER BY id")
        ).all()


def test_the_migration_follows_the_release_before_and_is_the_one_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    module = importlib.import_module(MIGRATION)
    assert (module.revision, module.down_revision) == ("09b7b422d190", "66f330764b86")
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    assert heads == ["09b7b422d190"]


def test_the_upgrade_adds_the_table_and_the_column_and_changes_no_row(
    before, tmp_path, monkeypatch
):
    rows = _sessions(before)
    assert _schema(before) == {
        "app_processes": None,
        "app_processes_key": None,
        "runner_id": [],
    }

    _migrate(before, monkeypatch, "upgrade")

    assert _sessions(before) == rows
    with before.connect() as connection:
        assert (
            connection.execute(
                sa.text("SELECT count(*) FROM sessions WHERE runner_id IS NOT NULL")
            ).scalar()
            == 0
        )
    # As the models build it.
    built = sa.create_engine(f"sqlite:///{(tmp_path / 'built.db').as_posix()}")
    Base.metadata.create_all(built)
    try:
        assert _schema(before) == _schema(built)
    finally:
        built.dispose()
    assert _schema(before)["runner_id"] == [("runner_id", "CHAR(32)", True)]


def test_the_downgrade_drops_what_the_upgrade_adds(before, monkeypatch):
    rows = _sessions(before)
    _migrate(before, monkeypatch, "upgrade")
    _migrate(before, monkeypatch, "downgrade")
    assert _schema(before) == {
        "app_processes": None,
        "app_processes_key": None,
        "runner_id": [],
    }
    assert _sessions(before) == rows
    _migrate(before, monkeypatch, "upgrade")
    assert _schema(before)["runner_id"] == [("runner_id", "CHAR(32)", True)]
