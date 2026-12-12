"""M1-135: answering or expiring an approval never rewrites a stopped or
finished session.

Three paths wrote the session's status after an approval with no condition
on the session: ``decide()`` (the approvals route and the chat bots), the
``opsmender approvals`` command and the scheduler's approval-hold sweep. An
answer turned a stopped, cancelled, completed, failed or timed-out row back
to ``active``, and a late answer or the sweep wrote ``timed_out`` and a new
end time over it. Each path now writes the row only while it awaits
approval; a request whose session a person ended resolves as expired.
"""

# The app, client and auth fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.approvals.service import ApprovalService
from backend.db.models import ApprovalRequest, Base, Organization, Session
from backend.db.repos import ApprovalRequestRepo, SessionRepo
from backend.services.session_orchestration import sweep_approval_holds
from cli.opsmender import main
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401
from tests.test_bot_approval_audit import _connector, _link_admin, _send

# Every status a session ends in, and when it ended.
ENDED = ["stopped", "cancelled", "completed", "failed", "timed_out"]
ENDED_BY_A_PERSON = {"stopped", "cancelled"}
ENDED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

EXPIRED = "Approval request expired before it could be resolved"


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


async def _session_with_request(
    factory,
    org_id: uuid.UUID,
    *,
    status: str,
    expires_in: timedelta = timedelta(minutes=15),
    request_status: str = "pending",
) -> tuple[uuid.UUID, uuid.UUID]:
    """A session in ``status`` (ended at ENDED_AT unless it still waits) with
    one approval request in ``request_status``."""
    async with factory() as db:
        session = await SessionRepo.create(db, org_id, tier=1)
        await SessionRepo.set_status(
            db,
            org_id,
            session.id,
            status=status,
            ended_at=None if status == "awaiting_approval" else ENDED_AT,
        )
        request = await ApprovalRequestRepo.create(
            db,
            org_id,
            session_id=session.id,
            action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
            expires_at=datetime.now(timezone.utc) + expires_in,
        )
        if request_status != "pending":
            await db.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == request.id)
                .values(status=request_status, resolved_at=ENDED_AT)
            )
        await db.commit()
        return session.id, request.id


async def _row(factory, org_id, session_id) -> tuple[str, datetime | None]:
    async with factory() as db:
        row = await SessionRepo.get_by_id(db, org_id, session_id)
        return row.status, _utc(row.ended_at)


async def _request_status(factory, org_id, request_id) -> str:
    async with factory() as db:
        return (await ApprovalRequestRepo.get_by_id(db, org_id, request_id)).status


# ---------------------------------------------------------------------------
# decide(), through the approvals route
# ---------------------------------------------------------------------------

ROUTE_ANSWERS = [
    ("approve", None, "approved"),
    ("reject", None, "rejected"),
    ("redirect", {"guidance": "drain the node first"}, "redirected"),
]


@pytest.mark.parametrize("status", ENDED)
async def test_the_approvals_route_keeps_an_ended_session(
    client: AsyncClient, app, auth_headers, status
):
    factory = app.state.session_factory
    for action, body, decided in ROUTE_ANSWERS:
        session_id, request_id = await _session_with_request(
            factory, TEST_ORG_ID, status=status
        )
        resp = await client.post(
            f"/approvals/{request_id}/{action}", json=body, headers=auth_headers
        )

        assert await _row(factory, TEST_ORG_ID, session_id) == (status, ENDED_AT)
        if status in ENDED_BY_A_PERSON:
            # Never answered: the request ends as the Stop would have ended it.
            assert resp.status_code == 409, (action, resp.text)
            assert resp.json()["detail"] == EXPIRED
            assert await _request_status(factory, TEST_ORG_ID, request_id) == (
                "expired"
            )
        else:
            assert resp.status_code == 200, (action, resp.text)
            assert resp.json()["status"] == decided


@pytest.mark.parametrize("status", ENDED)
async def test_a_late_answer_through_the_approvals_route_keeps_an_ended_session(
    client: AsyncClient, app, auth_headers, status
):
    # The request expires, as on main; the row is left as it was.
    factory = app.state.session_factory
    session_id, request_id = await _session_with_request(
        factory, TEST_ORG_ID, status=status, expires_in=timedelta(minutes=-1)
    )
    resp = await client.post(f"/approvals/{request_id}/approve", headers=auth_headers)
    assert await _row(factory, TEST_ORG_ID, session_id) == (status, ENDED_AT)
    assert resp.status_code == 409
    assert resp.json()["detail"] == EXPIRED
    assert await _request_status(factory, TEST_ORG_ID, request_id) == "expired"


async def test_the_approvals_route_still_moves_a_waiting_session(
    client: AsyncClient, app, auth_headers
):
    factory = app.state.session_factory
    for action, body, decided in ROUTE_ANSWERS:
        session_id, request_id = await _session_with_request(
            factory, TEST_ORG_ID, status="awaiting_approval"
        )
        resp = await client.post(
            f"/approvals/{request_id}/{action}", json=body, headers=auth_headers
        )
        assert resp.status_code == 200, (action, resp.text)
        assert resp.json()["status"] == decided
        assert await _row(factory, TEST_ORG_ID, session_id) == ("active", None)

    session_id, request_id = await _session_with_request(
        factory,
        TEST_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    before = datetime.now(timezone.utc)
    resp = await client.post(f"/approvals/{request_id}/approve", headers=auth_headers)
    assert resp.status_code == 409
    assert resp.json()["detail"] == EXPIRED
    status, ended_at = await _row(factory, TEST_ORG_ID, session_id)
    assert status == "timed_out"
    assert ended_at is not None and ended_at >= before - timedelta(seconds=1)


async def test_an_answer_after_a_stop_that_missed_the_request_ends_the_wait(
    client: AsyncClient, app, auth_headers
):
    # A run the Stop cannot cancel (the CLI's, or one on a worker) wrote its
    # request as the Stop committed, so the Stop expired nothing. An answer
    # before that run's next read used to reopen the row and hand the run an
    # approval; now the request expires and the run ends its wait.
    factory = app.state.session_factory
    async with factory() as db:
        session = await SessionRepo.create(db, TEST_ORG_ID, tier=1)
        await db.commit()
        session_id = session.id
    polled = asyncio.Event()
    resume = asyncio.Event()

    async def held_sleep(_seconds: float) -> None:
        polled.set()
        await resume.wait()

    service = ApprovalService(
        factory, org_id=TEST_ORG_ID, timeout_seconds=900, sleep_fn=held_sleep
    )
    wait = asyncio.ensure_future(
        service.request_and_wait(
            session_id=session_id,
            action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
        )
    )
    await asyncio.wait_for(polled.wait(), timeout=10)
    async with factory() as db:
        await db.execute(
            update(Session)
            .where(Session.id == session_id)
            .values(status="stopped", ended_at=ENDED_AT)
        )
        await db.commit()
        (request,) = await ApprovalRequestRepo.list_pending(
            db, TEST_ORG_ID, session_id=session_id
        )

    resp = await client.post(f"/approvals/{request.id}/approve", headers=auth_headers)
    resume.set()
    resolution = await asyncio.wait_for(wait, timeout=10)

    assert resp.status_code == 409
    assert resp.json()["detail"] == EXPIRED
    assert resolution.request.status == "expired"
    assert resolution.block_reason == "the session was stopped during the approval wait"
    assert await _row(factory, TEST_ORG_ID, session_id) == ("stopped", ENDED_AT)


# ---------------------------------------------------------------------------
# decide(), through the chat bots' dispatcher
# ---------------------------------------------------------------------------


def _decided_in_chat(request_id: uuid.UUID, decided: str) -> str:
    # The dispatcher's reply as the Telegram connector renders it.
    return f"Approval request <code>{request_id}</code> {decided}."


async def _chat(client: AsyncClient, app, auth_headers) -> str:
    """A Telegram connector with the admin linked; its id."""
    from backend.bots.rate_limit import rate_limiter

    rate_limiter.reset()
    connector_id = await _connector(client, auth_headers)
    await _link_admin(client, app, auth_headers, connector_id)
    return connector_id


@pytest.mark.parametrize("status", ENDED)
async def test_a_chat_answer_keeps_an_ended_session(
    client: AsyncClient, app, auth_headers, status
):
    factory = app.state.session_factory
    connector_id = await _chat(client, app, auth_headers)
    for command, decided in (("/approve", "approved"), ("/reject", "rejected")):
        session_id, request_id = await _session_with_request(
            factory, TEST_ORG_ID, status=status
        )
        reply = await _send(client, connector_id, f"{command} {request_id}")

        assert await _row(factory, TEST_ORG_ID, session_id) == (status, ENDED_AT)
        if status in ENDED_BY_A_PERSON:
            assert reply == f"{EXPIRED}."
            assert await _request_status(factory, TEST_ORG_ID, request_id) == (
                "expired"
            )
        else:
            assert reply == _decided_in_chat(request_id, decided)
            assert await _request_status(factory, TEST_ORG_ID, request_id) == (decided)


@pytest.mark.parametrize("status", ENDED)
async def test_a_late_chat_answer_keeps_an_ended_session(
    client: AsyncClient, app, auth_headers, status
):
    factory = app.state.session_factory
    connector_id = await _chat(client, app, auth_headers)
    session_id, request_id = await _session_with_request(
        factory, TEST_ORG_ID, status=status, expires_in=timedelta(minutes=-1)
    )
    reply = await _send(client, connector_id, f"/approve {request_id}")
    assert await _row(factory, TEST_ORG_ID, session_id) == (status, ENDED_AT)
    assert reply == f"{EXPIRED}."
    assert await _request_status(factory, TEST_ORG_ID, request_id) == "expired"


async def test_a_chat_answer_still_moves_a_waiting_session(
    client: AsyncClient, app, auth_headers
):
    factory = app.state.session_factory
    connector_id = await _chat(client, app, auth_headers)
    for command, decided in (("/approve", "approved"), ("/reject", "rejected")):
        session_id, request_id = await _session_with_request(
            factory, TEST_ORG_ID, status="awaiting_approval"
        )
        reply = await _send(client, connector_id, f"{command} {request_id}")
        assert reply == _decided_in_chat(request_id, decided)
        assert await _row(factory, TEST_ORG_ID, session_id) == ("active", None)

    session_id, request_id = await _session_with_request(
        factory,
        TEST_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    reply = await _send(client, connector_id, f"/approve {request_id}")
    assert reply == f"{EXPIRED}."
    status, ended_at = await _row(factory, TEST_ORG_ID, session_id)
    assert status == "timed_out" and ended_at is not None


# ---------------------------------------------------------------------------
# opsmender approvals approve|reject
# ---------------------------------------------------------------------------

CLI_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")


class _CliDb:
    """A SQLite file the CLI reads through OPSMENDER_DATABASE_URL."""

    def __init__(self, tmp_path, monkeypatch):
        self.url = f"sqlite+aiosqlite:///{tmp_path / 'approvals.db'}"
        self.cfg = tmp_path / ".env"
        self.cfg.write_text("OPSMENDER_TIER=2\n")
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", self.url)
        asyncio.run(self._run(self._create_all))

    async def _run(self, work, *args, **kwargs):
        engine = create_async_engine(self.url)
        try:
            return await work(
                async_sessionmaker(engine, expire_on_commit=False), *args, **kwargs
            )
        finally:
            await engine.dispose()

    @staticmethod
    async def _create_all(factory):
        async with factory() as db:
            await (await db.connection()).run_sync(Base.metadata.create_all)
            await db.commit()

    def seed(self, **kwargs) -> tuple[uuid.UUID, uuid.UUID]:
        return asyncio.run(self._run(_session_with_request, CLI_ORG_ID, **kwargs))

    def row(self, session_id) -> tuple[str, datetime | None]:
        return asyncio.run(self._run(_row, CLI_ORG_ID, session_id))

    def request_status(self, request_id) -> str:
        return asyncio.run(self._run(_request_status, CLI_ORG_ID, request_id))

    def answer(self, command: str, request_id) -> int:
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(self.cfg), "approvals", command, str(request_id)])
        return exc_info.value.code


@pytest.mark.parametrize("status", ENDED)
def test_opsmender_approvals_keeps_an_ended_session(
    tmp_path, monkeypatch, capsys, status
):
    cli = _CliDb(tmp_path, monkeypatch)
    for command, decided in (("approve", "approved"), ("reject", "rejected")):
        session_id, request_id = cli.seed(status=status)
        code = cli.answer(command, request_id)
        err = capsys.readouterr().err

        assert cli.row(session_id) == (status, ENDED_AT)
        if status in ENDED_BY_A_PERSON:
            assert code == 1
            assert f"{EXPIRED}: {request_id}" in err
            assert cli.request_status(request_id) == "expired"
        else:
            assert code == 0, err
            assert cli.request_status(request_id) == decided


@pytest.mark.parametrize("status", ENDED)
def test_a_late_opsmender_answer_keeps_an_ended_session(
    tmp_path, monkeypatch, capsys, status
):
    cli = _CliDb(tmp_path, monkeypatch)
    session_id, request_id = cli.seed(status=status, expires_in=timedelta(minutes=-1))
    assert cli.answer("approve", request_id) == 1
    assert cli.row(session_id) == (status, ENDED_AT)
    assert f"{EXPIRED}: {request_id}" in capsys.readouterr().err
    assert cli.request_status(request_id) == "expired"


@pytest.mark.parametrize("status", ENDED)
@pytest.mark.parametrize("request_status", ["expired", "approved"])
def test_a_late_opsmender_answer_on_a_request_no_longer_pending_changes_nothing(
    tmp_path, monkeypatch, capsys, status, request_status
):
    # No race: one the Stop already expired, or one answered long ago, both
    # past their expiry. The late branch used to write timed_out and a new
    # end time over any such session.
    cli = _CliDb(tmp_path, monkeypatch)
    session_id, request_id = cli.seed(
        status=status,
        expires_in=timedelta(hours=-1),
        request_status=request_status,
    )

    assert cli.answer("approve", request_id) == 1

    assert cli.row(session_id) == (status, ENDED_AT)
    assert cli.request_status(request_id) == request_status
    err = capsys.readouterr().err
    assert f"Approval request is already {request_status}: {request_id}" in err


def test_opsmender_approvals_still_moves_a_waiting_session(
    tmp_path, monkeypatch, capsys
):
    cli = _CliDb(tmp_path, monkeypatch)
    for command, decided in (("approve", "approved"), ("reject", "rejected")):
        session_id, request_id = cli.seed(status="awaiting_approval")
        assert cli.answer(command, request_id) == 0
        assert cli.request_status(request_id) == decided
        assert cli.row(session_id) == ("active", None)

    session_id, request_id = cli.seed(
        status="awaiting_approval", expires_in=timedelta(minutes=-1)
    )
    assert cli.answer("approve", request_id) == 1
    assert f"{EXPIRED}: {request_id}" in capsys.readouterr().err
    assert cli.request_status(request_id) == "expired"
    status, ended_at = cli.row(session_id)
    assert status == "timed_out" and ended_at is not None


# ---------------------------------------------------------------------------
# The scheduler's approval-hold sweep
# ---------------------------------------------------------------------------

SWEEP_ORG_ID = uuid.UUID("10000000-0000-0000-0000-000000000135")


@pytest.fixture
async def sweep_app(monkeypatch):
    monkeypatch.setattr(
        "backend.services.session_orchestration.schedule_queue_drain",
        lambda *args, **kwargs: None,
    )
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(Organization(id=SWEEP_ORG_ID, name="Sweep", slug="sweep"))
        await db.commit()
    yield SimpleNamespace(
        state=SimpleNamespace(
            session_factory=factory,
            background_tasks=set(),
            config=SimpleNamespace(
                sessions=SimpleNamespace(approval_warning_seconds=60)
            ),
        )
    )
    await engine.dispose()


@pytest.mark.parametrize("status", ENDED)
async def test_the_sweep_keeps_an_ended_session(sweep_app, status):
    factory = sweep_app.state.session_factory
    session_id, request_id = await _session_with_request(
        factory, SWEEP_ORG_ID, status=status, expires_in=timedelta(minutes=-1)
    )

    await sweep_approval_holds(sweep_app)

    assert await _request_status(factory, SWEEP_ORG_ID, request_id) == "expired"
    assert await _row(factory, SWEEP_ORG_ID, session_id) == (status, ENDED_AT)


async def test_the_sweep_still_times_out_a_waiting_session(sweep_app):
    factory = sweep_app.state.session_factory
    session_id, request_id = await _session_with_request(
        factory,
        SWEEP_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    before = datetime.now(timezone.utc)

    await sweep_approval_holds(sweep_app)

    assert await _request_status(factory, SWEEP_ORG_ID, request_id) == "expired"
    status, ended_at = await _row(factory, SWEEP_ORG_ID, session_id)
    assert status == "timed_out"
    assert ended_at is not None and ended_at >= before - timedelta(seconds=1)
