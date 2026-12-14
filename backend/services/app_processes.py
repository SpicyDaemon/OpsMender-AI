"""The app processes that run AI sessions, and their heartbeats (M1-270).

An app process that runs AI sessions has an id, made when it starts, and a
row in ``app_processes``. It writes the row's ``last_seen_at`` with the
database's clock every ``HEARTBEAT_SECONDS`` in one loop, and deletes the
row when it shuts down in order, after its session tasks have ended. Each
session it makes active carries its id (``sessions.runner_id``), so a
session whose process is gone can be told from one another live process
runs: the process deleted its row, or its row was not written for
``STALE_SECONDS``.

A process judges another one's row stale only once its own writes have
come on time for at least ``STALE_SECONDS``, on its monotonic clock and on
the database's, and its own last write is fresh on the database's clock:
a database outage holds up every process's writes, its own included, and
a stalled loop or a host that slept its own, so none of them makes live
processes stop each other's sessions.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import AppProcess, Session

log = logging.getLogger(__name__)

# The statuses of a session whose run lives in a process.
RUNNING_STATUSES = ("active", "awaiting_approval")
# How often a process writes its row.
HEARTBEAT_SECONDS = 15.0
# How long a row may go unwritten before its process is judged gone.
STALE_SECONDS = 90.0
# How long an orderly shutdown waits for a write in flight, and then for
# the delete of the row.
STOP_WAIT_SECONDS = 5.0
# A row not written for a day is deleted: its sessions were released long
# before, and a crashed process's row is kept no longer.
FORGET_SECONDS = 24 * 3600.0


async def database_clock(
    db: AsyncSession, process_id: uuid.UUID
) -> tuple[datetime, datetime | None]:
    """The database's ``now()`` and, as the database holds it, when the
    process last wrote its row (None when it has no row), in one statement
    of the caller's transaction."""
    own = (
        select(AppProcess.last_seen_at)
        .where(AppProcess.id == process_id)
        .scalar_subquery()
    )
    db_now, seen = (await db.execute(select(func.now(), own))).one()
    return db_now, seen


class ProcessHeartbeat:
    """This process's row in ``app_processes`` and the loop that keeps it
    fresh."""

    def __init__(
        self,
        factory,
        *,
        kind: str,
        interval: float = HEARTBEAT_SECONDS,
        stale: float = STALE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        write_timeout: float | None = None,
        stop_wait: float = STOP_WAIT_SECONDS,
    ) -> None:
        self.id = uuid.uuid4()
        self.kind = kind
        self.interval = interval
        self.stale = stale
        self._factory = factory
        self._clock = clock
        # A write that has not finished in time counts as failed.
        self._write_timeout = interval if write_timeout is None else write_timeout
        self._stop_wait = stop_wait
        # On the local monotonic clock: the start of the current run of
        # writes that each came on time, and the last write that succeeded.
        self._on_time_since: float | None = None
        self._last_write: float | None = None
        self._stopping = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def write(self, db: AsyncSession) -> None:
        """Write this process's row with the database's clock, adding it when
        it is missing. The caller commits."""
        written = await db.execute(
            update(AppProcess)
            .where(AppProcess.id == self.id)
            .values(last_seen_at=func.now())
        )
        if not written.rowcount:
            await db.execute(
                insert(AppProcess).values(
                    id=self.id,
                    kind=self.kind,
                    started_at=func.now(),
                    last_seen_at=func.now(),
                )
            )

    async def _beat_once(self) -> float | None:
        """Write the row in its own transaction; how long it had gone
        unwritten on the database's clock (None when it had no row)."""
        async with self._factory() as db:
            db_now, seen = await database_clock(db, self.id)
            await self.write(db)
            await db.commit()
        return None if seen is None else (db_now - seen).total_seconds()

    async def beat(self) -> bool:
        """One heartbeat in its own transaction, given at most
        ``write_timeout`` seconds. A failed or timed-out write, or one that
        comes more than two intervals after the last on either the local
        monotonic clock or the database's, starts the run of on-time writes
        again: the monotonic clock stands still while the host sleeps, the
        database's does not."""
        try:
            gap = await asyncio.wait_for(self._beat_once(), self._write_timeout)
        except Exception:  # noqa: BLE001
            log.warning("app_process.heartbeat_failed id=%s", self.id, exc_info=True)
            self._on_time_since = None
            return False
        now = self._clock()
        if (
            self._on_time_since is None
            or self._last_write is None
            or now - self._last_write > 2 * self.interval
            or gap is None
            or gap > 2 * self.interval
        ):
            self._on_time_since = now
        self._last_write = now
        return True

    def on_time_for(self) -> float:
        """For how many seconds every write of this process has come on time,
        up to now, on the local monotonic clock: 0 after a failed or late
        write, and while a write is overdue."""
        if self._on_time_since is None or self._last_write is None:
            return 0.0
        now = self._clock()
        if now - self._last_write > 2 * self.interval:
            return 0.0
        return now - self._on_time_since

    def may_judge_stale(self, db_now: datetime, own_seen: datetime | None) -> bool:
        """Whether this process may judge another process's row stale: its
        writes have come on time for the stale period, and its own last
        write, as the database holds it (``own_seen``), is within two
        intervals of the database's ``now()`` read in the judging
        transaction. After the host slept, the second is false until the
        process writes again, and that write starts its count again."""
        return (
            self.on_time_for() >= self.stale
            and own_seen is not None
            and (db_now - own_seen).total_seconds() <= 2 * self.interval
        )

    async def start(self) -> None:
        """Write the row, then keep it fresh. Raises when the first write
        fails: sessions must not carry an id whose row was never written."""
        async with self._factory() as db:
            await self.write(db)
            await db.commit()
        self.keep_fresh()

    def keep_fresh(self) -> None:
        """Once the first write is committed: write the row every interval
        until ``stop``."""
        self._on_time_since = self._last_write = self._clock()
        self._task = asyncio.create_task(
            self._loop(), name=f"opsmender-app-process-heartbeat:{self.id}"
        )

    async def stop(self) -> None:
        """End the loop and delete the row: the sessions this process still
        has are then released at once by the others or by the next start. A
        write in flight gets ``stop_wait`` seconds to complete and is then
        cut off, and so does the delete: a database that does not answer
        cannot hold up a shutdown (the row is then judged stale later)."""
        self._stopping.set()
        task, self._task = self._task, None
        if task is not None:
            done, _ = await asyncio.wait({task}, timeout=self._stop_wait)
            if not done:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        try:
            await asyncio.wait_for(self._delete_row(), self._stop_wait)
        except Exception:  # noqa: BLE001
            log.warning("app_process.delete_failed id=%s", self.id, exc_info=True)

    async def _delete_row(self) -> None:
        async with self._factory() as db:
            await db.execute(delete(AppProcess).where(AppProcess.id == self.id))
            await db.commit()

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                await self.beat()


# The heartbeat of this process while it runs AI sessions here (a monolith).
_runner: ProcessHeartbeat | None = None


def runner() -> ProcessHeartbeat | None:
    """This process's heartbeat while it runs AI sessions, else None (a
    distributed deployment, a script)."""
    return _runner


def runner_id() -> uuid.UUID | None:
    """The id this process writes on the sessions it makes active, or None
    when it records none."""
    return None if _runner is None else _runner.id


async def start_runner(factory) -> ProcessHeartbeat:
    """Record this app process as the one that runs the AI sessions it makes
    active, before it runs any."""
    global _runner
    heartbeat = ProcessHeartbeat(factory, kind="server")
    await heartbeat.start()
    _runner = heartbeat
    return heartbeat


async def stop_runner() -> None:
    """On orderly shutdown, once the session tasks have ended: the heartbeat
    stops and the row goes. A session this process still makes active then
    carries an id with no row, so it is released at once."""
    if _runner is not None:
        await _runner.stop()


def forget_runner() -> None:
    """At the end of the shutdown: this process runs no more sessions."""
    global _runner
    _runner = None


async def record_runner(factory, session_id: uuid.UUID) -> None:
    """At the start of a run: a running session with no process recorded
    gets this one. Every path that makes a session active here records it
    in the same transaction; this is the backstop. It never replaces another
    process's id."""
    own_id = runner_id()
    if own_id is None:
        return
    async with factory() as db:
        await db.execute(
            update(Session)
            .where(
                Session.id == session_id,
                Session.runner_id.is_(None),
                Session.status.in_(RUNNING_STATUSES),
            )
            .values(runner_id=own_id)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
