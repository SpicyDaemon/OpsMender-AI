"""M1-135: answering or expiring an approval never rewrites a stopped or
finished session.

Three paths wrote the session's status after an approval with no condition
on the session: ``decide()`` (the approvals route and the chat bots), the
``opsmender approvals`` command and the scheduler's approval-hold sweep. An
answer turned a stopped, cancelled, completed, failed or timed-out row back
to ``active``, and a late answer or the sweep wrote ``timed_out`` and a new
end time over it. Each path now writes the row only while it awaits
approval, and a late path only when its own expiry changed the request. An
answer is recorded only if its session was not stopped or cancelled when it
was written; otherwise the request expires with that reason.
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

import backend.approvals.decisions as decisions
import cli.opsmender as cli_module
from backend.approvals.service import ApprovalService
from backend.config_loader import Config
from backend.db.models import ApprovalRequest, Base, Organization, Session
from backend.db.repos import ApprovalRequestRepo, SessionRepo
from backend.services.session_orchestration import sweep_approval_holds
from cli.opsmender import _parse_args, _run_approvals
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401
from tests.test_bot_approval_audit import _connector, _link_admin, _send

# Every status a session ends in, and when it ended.
ENDED = ["stopped", "cancelled", "completed", "failed", "timed_out"]
ENDED_BY_A_PERSON = {"stopped", "cancelled"}
ENDED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

# What a late answer is told; a person's end of the session is named instead.
EXPIRED = "Approval request expired before it could be resolved"


def _ended(status: str) -> str:
    return f"Approval request expired because the session was {status}"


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
    """A session in ``status`` (ended at ENDED_AT, unless it still waits or
    runs) with one approval request in ``request_status``."""
    async with factory() as db:
        session = await SessionRepo.create(db, org_id, tier=1)
        await SessionRepo.set_status(
            db,
            org_id,
            session.id,
            status=status,
            ended_at=ENDED_AT if status in ENDED else None,
        )
        request_id = await _add_request(db, org_id, session.id, expires_in)
        if request_status != "pending":
            await db.execute(
                update(ApprovalRequest)
                .where(ApprovalRequest.id == request_id)
                .values(status=request_status, resolved_at=ENDED_AT)
            )
        await db.commit()
        return session.id, request_id


async def _add_request(db, org_id, session_id, expires_in: timedelta) -> uuid.UUID:
    request = await ApprovalRequestRepo.create(
        db,
        org_id,
        session_id=session_id,
        action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
        expires_at=datetime.now(timezone.utc) + expires_in,
    )
    return request.id


async def _row(factory, org_id, session_id) -> tuple[str, datetime | None]:
    async with factory() as db:
        row = await SessionRepo.get_by_id(db, org_id, session_id)
        return row.status, _utc(row.ended_at)


async def _request(factory, org_id, request_id) -> tuple[str, str | None]:
    async with factory() as db:
        request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
        return request.status, request.resolution_note


async def _request_status(factory, org_id, request_id) -> str:
    return (await _request(factory, org_id, request_id))[0]


async def _stop(factory, session_id) -> None:
    """A Stop that did not see the request: the row only."""
    async with factory() as db:
        await db.execute(
            update(Session)
            .where(Session.id == session_id)
            .values(status="stopped", ended_at=ENDED_AT)
        )
        await db.commit()


def _after_first_read(repo, then):
    """``repo`` whose ``get_by_id`` runs ``then()`` once, right after its
    first read, so what ``then`` commits lands between that read and the
    caller's next write."""
    done: list[bool] = []

    class AfterFirstRead(repo):
        @staticmethod
        async def get_by_id(db, org_id, row_id):
            row = await repo.get_by_id(db, org_id, row_id)
            if not done:
                done.append(True)
                await then()
            return row

    return AfterFirstRead


async def _waiting_run(factory, org_id):
    """A run waiting on its approval, parked before its next read of it."""
    async with factory() as db:
        session = await SessionRepo.create(db, org_id, tier=1)
        await db.commit()
        session_id = session.id
    polled = asyncio.Event()
    resume = asyncio.Event()

    async def held_sleep(_seconds: float) -> None:
        polled.set()
        await resume.wait()

    service = ApprovalService(
        factory, org_id=org_id, timeout_seconds=900, sleep_fn=held_sleep
    )
    wait = asyncio.ensure_future(
        service.request_and_wait(
            session_id=session_id,
            action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
        )
    )
    await asyncio.wait_for(polled.wait(), timeout=10)
    async with factory() as db:
        (request,) = await ApprovalRequestRepo.list_pending(
            db, org_id, session_id=session_id
        )
    return SimpleNamespace(
        session_id=session_id, request_id=request.id, wait=wait, resume=resume
    )


async def _run_moved_on(factory, org_id, session_id, old_request_id):
    """The run expired its old request itself and asked a new one: the
    session awaits approval again, on the new request."""
    async with factory() as db:
        await ApprovalRequestRepo.resolve(db, org_id, old_request_id, status="expired")
        new_id = await _add_request(db, org_id, session_id, timedelta(minutes=10))
        await db.commit()
    return new_id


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
            # Not answered: the request expires with the reason.
            assert resp.status_code == 409, (action, resp.text)
            assert resp.json()["detail"] == _ended(status)
            assert await _request(factory, TEST_ORG_ID, request_id) == (
                "expired",
                f"Expired because the session was {status}.",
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


async def test_a_stopped_session_does_not_block_another_session_s_answer(
    client: AsyncClient, app, auth_headers
):
    # The answer's check is on the request's own session: a stopped session
    # with its own pending request elsewhere changes nothing for this one.
    factory = app.state.session_factory
    stopped_id, stopped_request_id = await _session_with_request(
        factory, TEST_ORG_ID, status="stopped"
    )
    session_id, request_id = await _session_with_request(
        factory, TEST_ORG_ID, status="awaiting_approval"
    )

    resp = await client.post(f"/approvals/{request_id}/approve", headers=auth_headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "approved"
    assert await _row(factory, TEST_ORG_ID, session_id) == ("active", None)
    assert await _request_status(factory, TEST_ORG_ID, stopped_request_id) == "pending"
    assert await _row(factory, TEST_ORG_ID, stopped_id) == ("stopped", ENDED_AT)


async def test_the_approvals_route_leaves_a_running_session_running(
    client: AsyncClient, app, auth_headers
):
    # An old request a run left behind (after an Override, say) on a session
    # that runs: an answer leaves it active as on main, and a late answer
    # no longer times it out.
    factory = app.state.session_factory
    session_id, request_id = await _session_with_request(
        factory, TEST_ORG_ID, status="active"
    )
    resp = await client.post(f"/approvals/{request_id}/approve", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert await _row(factory, TEST_ORG_ID, session_id) == ("active", None)

    session_id, request_id = await _session_with_request(
        factory, TEST_ORG_ID, status="active", expires_in=timedelta(minutes=-1)
    )
    resp = await client.post(f"/approvals/{request_id}/approve", headers=auth_headers)
    assert await _row(factory, TEST_ORG_ID, session_id) == ("active", None)
    assert resp.status_code == 409
    assert resp.json()["detail"] == EXPIRED


async def test_an_answer_after_a_stop_that_missed_the_request_ends_the_wait(
    client: AsyncClient, app, auth_headers
):
    # A run the Stop cannot cancel (the CLI's, or one on a worker) wrote its
    # request as the Stop committed, so the Stop expired nothing. An answer
    # before that run's next read used to reopen the row and hand the run an
    # approval; now the request expires and the run ends its wait.
    factory = app.state.session_factory
    run = await _waiting_run(factory, TEST_ORG_ID)
    await _stop(factory, run.session_id)

    resp = await client.post(
        f"/approvals/{run.request_id}/approve", headers=auth_headers
    )
    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert resp.status_code == 409
    assert resp.json()["detail"] == _ended("stopped")
    assert resolution.request.status == "expired"
    assert resolution.block_reason == "the session was stopped during the approval wait"
    assert await _row(factory, TEST_ORG_ID, run.session_id) == ("stopped", ENDED_AT)


async def test_a_stop_between_the_read_and_the_answer_is_seen_by_the_answer(
    client: AsyncClient, app, auth_headers, monkeypatch
):
    # The Stop commits right after decide() last read the session, before
    # it writes the answer. The answer's own write sees it: nothing is
    # approved, and the run waiting on the request is not handed one.
    factory = app.state.session_factory
    run = await _waiting_run(factory, TEST_ORG_ID)
    monkeypatch.setattr(
        decisions,
        "SessionRepo",
        _after_first_read(SessionRepo, lambda: _stop(factory, run.session_id)),
    )

    resp = await client.post(
        f"/approvals/{run.request_id}/approve", headers=auth_headers
    )
    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert await _row(factory, TEST_ORG_ID, run.session_id) == ("stopped", ENDED_AT)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == _ended("stopped")
    assert await _request_status(factory, TEST_ORG_ID, run.request_id) == "expired"
    assert resolution.request.status == "expired"
    assert resolution.block_reason == "the session was stopped during the approval wait"


async def test_a_late_answer_on_a_request_the_run_already_expired_keeps_its_wait(
    client: AsyncClient, app, auth_headers, monkeypatch
):
    # decide() read the request pending; before its own expiry the run
    # expired it and asked again. The late answer changed nothing, so it
    # does not time out the session waiting on the new request.
    factory = app.state.session_factory
    session_id, old_id = await _session_with_request(
        factory,
        TEST_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    new_ids: list[uuid.UUID] = []

    async def run_moves_on():
        new_ids.append(await _run_moved_on(factory, TEST_ORG_ID, session_id, old_id))

    monkeypatch.setattr(
        decisions, "SessionRepo", _after_first_read(SessionRepo, run_moves_on)
    )
    resp = await client.post(f"/approvals/{old_id}/approve", headers=auth_headers)

    assert await _row(factory, TEST_ORG_ID, session_id) == ("awaiting_approval", None)
    assert resp.status_code == 409
    assert await _request_status(factory, TEST_ORG_ID, new_ids[0]) == "pending"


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
            assert reply == f"{_ended(status)}."
            assert await _request_status(factory, TEST_ORG_ID, request_id) == (
                "expired"
            )
        else:
            assert reply == _decided_in_chat(request_id, decided)
            assert await _request_status(factory, TEST_ORG_ID, request_id) == decided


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


@pytest.fixture
async def cli(tmp_path, monkeypatch):
    """A SQLite file the command reads through OPSMENDER_DATABASE_URL, and
    ``answer(command, request_id)``, the command's exit code."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'approvals.db'}"
    cfg = tmp_path / ".env"
    cfg.write_text("OPSMENDER_TIER=2\n")
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def answer(command: str, request_id) -> int:
        args = _parse_args(
            ["--config", str(cfg), "approvals", command, str(request_id)]
        )
        return await _run_approvals(Config.load(cfg), args)

    yield SimpleNamespace(
        factory=async_sessionmaker(engine, expire_on_commit=False), answer=answer
    )
    await engine.dispose()


@pytest.mark.parametrize("status", ENDED)
async def test_opsmender_approvals_keeps_an_ended_session(cli, capsys, status):
    for command, decided in (("approve", "approved"), ("reject", "rejected")):
        session_id, request_id = await _session_with_request(
            cli.factory, CLI_ORG_ID, status=status
        )
        code = await cli.answer(command, request_id)
        err = capsys.readouterr().err

        assert await _row(cli.factory, CLI_ORG_ID, session_id) == (status, ENDED_AT)
        if status in ENDED_BY_A_PERSON:
            assert code == 1
            assert f"{_ended(status)}: {request_id}" in err
            assert await _request(cli.factory, CLI_ORG_ID, request_id) == (
                "expired",
                f"Expired because the session was {status}.",
            )
        else:
            assert code == 0, err
            assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == (
                decided
            )


@pytest.mark.parametrize("status", ENDED)
async def test_a_late_opsmender_answer_keeps_an_ended_session(cli, capsys, status):
    session_id, request_id = await _session_with_request(
        cli.factory, CLI_ORG_ID, status=status, expires_in=timedelta(minutes=-1)
    )
    assert await cli.answer("approve", request_id) == 1
    assert await _row(cli.factory, CLI_ORG_ID, session_id) == (status, ENDED_AT)
    assert f"{EXPIRED}: {request_id}" in capsys.readouterr().err
    assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == "expired"


@pytest.mark.parametrize("status", [*ENDED, "awaiting_approval"])
@pytest.mark.parametrize("request_status", ["expired", "approved"])
async def test_a_late_opsmender_answer_on_a_request_no_longer_pending_changes_nothing(
    cli, capsys, status, request_status
):
    # No race: one the Stop already expired, or one answered long ago, both
    # past their expiry. The late branch used to write timed_out and a new
    # end time over any such session, one waiting on a newer request too.
    session_id, request_id = await _session_with_request(
        cli.factory,
        CLI_ORG_ID,
        status=status,
        expires_in=timedelta(hours=-1),
        request_status=request_status,
    )

    assert await cli.answer("approve", request_id) == 1

    expected_end = ENDED_AT if status in ENDED else None
    assert await _row(cli.factory, CLI_ORG_ID, session_id) == (status, expected_end)
    assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == (
        request_status
    )
    err = capsys.readouterr().err
    assert f"Approval request is already {request_status}: {request_id}" in err


async def test_opsmender_approvals_still_moves_a_waiting_session(cli, capsys):
    for command, decided in (("approve", "approved"), ("reject", "rejected")):
        session_id, request_id = await _session_with_request(
            cli.factory, CLI_ORG_ID, status="awaiting_approval"
        )
        assert await cli.answer(command, request_id) == 0
        assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == decided
        assert await _row(cli.factory, CLI_ORG_ID, session_id) == ("active", None)

    session_id, request_id = await _session_with_request(
        cli.factory,
        CLI_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    assert await cli.answer("approve", request_id) == 1
    assert f"{EXPIRED}: {request_id}" in capsys.readouterr().err
    assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == "expired"
    status, ended_at = await _row(cli.factory, CLI_ORG_ID, session_id)
    assert status == "timed_out" and ended_at is not None


async def test_opsmender_approvals_leaves_a_running_session_running(cli, capsys):
    session_id, request_id = await _session_with_request(
        cli.factory, CLI_ORG_ID, status="active", expires_in=timedelta(minutes=-1)
    )
    assert await cli.answer("approve", request_id) == 1
    assert await _row(cli.factory, CLI_ORG_ID, session_id) == ("active", None)
    assert f"{EXPIRED}: {request_id}" in capsys.readouterr().err


async def test_a_stop_between_the_command_s_read_and_its_answer_is_seen(
    cli, capsys, monkeypatch
):
    # The Stop commits right after the command read the request, before it
    # writes the answer: nothing is approved, and the waiting run ends its
    # wait as stopped.
    run = await _waiting_run(cli.factory, CLI_ORG_ID)
    monkeypatch.setattr(
        cli_module,
        "ApprovalRequestRepo",
        _after_first_read(
            ApprovalRequestRepo, lambda: _stop(cli.factory, run.session_id)
        ),
    )

    code = await cli.answer("approve", run.request_id)
    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert await _row(cli.factory, CLI_ORG_ID, run.session_id) == (
        "stopped",
        ENDED_AT,
    )
    assert code == 1
    assert f"{_ended('stopped')}: {run.request_id}" in capsys.readouterr().err
    assert await _request_status(cli.factory, CLI_ORG_ID, run.request_id) == "expired"
    assert resolution.request.status == "expired"
    assert resolution.block_reason == "the session was stopped during the approval wait"


async def test_a_late_opsmender_answer_the_run_beat_keeps_its_wait(
    cli, capsys, monkeypatch
):
    # The command read the request pending; before its own expiry the run
    # expired it and asked again. The session keeps waiting on the new one.
    session_id, old_id = await _session_with_request(
        cli.factory,
        CLI_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    new_ids: list[uuid.UUID] = []

    async def run_moves_on():
        new_ids.append(await _run_moved_on(cli.factory, CLI_ORG_ID, session_id, old_id))

    monkeypatch.setattr(
        cli_module,
        "ApprovalRequestRepo",
        _after_first_read(ApprovalRequestRepo, run_moves_on),
    )
    assert await cli.answer("approve", old_id) == 1

    assert await _row(cli.factory, CLI_ORG_ID, session_id) == (
        "awaiting_approval",
        None,
    )
    assert await _request_status(cli.factory, CLI_ORG_ID, new_ids[0]) == "pending"


@pytest.mark.parametrize("answered", ["rejected", "expired"])
async def test_an_opsmender_answer_that_lost_the_race_names_what_won(
    cli, capsys, monkeypatch, answered
):
    # The command read the request pending; before its answer another
    # operator rejected it, or the run expired it. The command says which,
    # not the status it read.
    session_id, request_id = await _session_with_request(
        cli.factory, CLI_ORG_ID, status="awaiting_approval"
    )

    async def someone_else_answers():
        async with cli.factory() as db:
            await ApprovalRequestRepo.resolve(
                db, CLI_ORG_ID, request_id, status=answered
            )
            await db.commit()

    monkeypatch.setattr(
        cli_module,
        "ApprovalRequestRepo",
        _after_first_read(ApprovalRequestRepo, someone_else_answers),
    )
    assert await cli.answer("approve", request_id) == 1

    err = capsys.readouterr().err
    assert f"Approval request is already {answered}: {request_id}" in err
    assert await _request_status(cli.factory, CLI_ORG_ID, request_id) == answered
    assert await _row(cli.factory, CLI_ORG_ID, session_id) == (
        "awaiting_approval",
        None,
    )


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


async def test_the_sweep_leaves_a_running_session_running(sweep_app):
    # An Override gave the session to the app at another tier; an old
    # request it missed expires in the sweep without timing the run out.
    factory = sweep_app.state.session_factory
    session_id, request_id = await _session_with_request(
        factory, SWEEP_ORG_ID, status="active", expires_in=timedelta(minutes=-1)
    )

    await sweep_approval_holds(sweep_app)

    assert await _request_status(factory, SWEEP_ORG_ID, request_id) == "expired"
    assert await _row(factory, SWEEP_ORG_ID, session_id) == ("active", None)


async def test_a_sweep_the_run_beat_keeps_its_wait(sweep_app, monkeypatch):
    # The sweep listed request 1 as pending; before its own expiry the run
    # expired it and asked request 2. The session keeps waiting on it.
    factory = sweep_app.state.session_factory
    session_id, old_id = await _session_with_request(
        factory,
        SWEEP_ORG_ID,
        status="awaiting_approval",
        expires_in=timedelta(minutes=-1),
    )
    async with factory() as db:
        listed = await ApprovalRequestRepo.list_pending(db, SWEEP_ORG_ID)
    new_id = await _run_moved_on(factory, SWEEP_ORG_ID, session_id, old_id)

    async def listed_before_the_run_moved_on(db, org_id, **kwargs):
        return [request for request in listed if request.org_id == org_id]

    monkeypatch.setattr(
        ApprovalRequestRepo,
        "list_pending",
        staticmethod(listed_before_the_run_moved_on),
    )
    await sweep_approval_holds(sweep_app)

    assert await _row(factory, SWEEP_ORG_ID, session_id) == ("awaiting_approval", None)
    assert await _request_status(factory, SWEEP_ORG_ID, new_id) == "pending"
