"""M1-231: an answer a run reads after a Stop ends its wait as the Stop did.

Since M1-135 an answer and its session check are one write, so an answer
given after a Stop is refused. An answer given just before a Stop was still
handed to the run waiting on it: the approval service read it on its next
poll, found its own status write refused by the stopped session and
returned it with no block reason. The tier gate then approved the action (a
redirect re-planned), a Skill workflow ran the step, and a run the Stop
cannot cancel (one on a distributed worker) acted after the Stop.

The service now ends such a wait as the Stop did, whatever the answer was:
the request keeps the answer as it was given and the session stays as the
Stop left it. The tier gate and a Skill workflow block the action with the
Stop as the reason.
"""

# The app, client and auth fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.agent.nodes import _build_tier_gate
from backend.agent.workflow_executor import WorkflowExecutor
from backend.approvals.service import ApprovalService, answer_approval
from backend.audit.logger import AuditLogger
from backend.db.bootstrap import initialize_sqlite_schema
from backend.db.models import Organization, Session
from backend.db.repos import ApprovalRequestRepo, SessionRepo
from backend.skills.parser import loads
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401
from tests.test_cli_run import SKILL_T1, WORKFLOW_T1

ENDED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
STOPPED = "the session was stopped during the approval wait"
GUIDANCE = "drain the node first"

# The approvals route's answers: (path, body, the request's status, its note).
ROUTE_ANSWERS = [
    ("approve", None, "approved", None),
    ("reject", None, "rejected", None),
    ("redirect", {"guidance": GUIDANCE}, "redirected", GUIDANCE),
]


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


async def _row(factory, org_id, session_id) -> tuple[str, int, datetime | None]:
    async with factory() as db:
        row = await SessionRepo.get_by_id(db, org_id, session_id)
        return row.status, int(row.tier), _utc(row.ended_at)


async def _request(factory, org_id, request_id) -> tuple[str, str | None]:
    async with factory() as db:
        request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
        return request.status, request.resolution_note


async def _end(factory, session_id, **values) -> None:
    """A Stop, a cancel or an Override that came after the answer: the
    request was answered already, so only the row changes."""
    async with factory() as db:
        await db.execute(
            update(Session).where(Session.id == session_id).values(**values)
        )
        await db.commit()


async def _waiting(factory, org_id, wait_for, *, session_tier=None):
    """A session awaiting the approval ``wait_for(service, session_id)``
    asked for, parked before its next read of the request."""
    async with factory() as db:
        session = await SessionRepo.create(db, org_id, tier=1)
        await db.commit()
        session_id = session.id
    polled = asyncio.Event()
    resume = asyncio.Event()
    announced: list[str] = []

    async def held_sleep(_seconds: float) -> None:
        polled.set()
        await resume.wait()

    service = ApprovalService(
        factory,
        org_id=org_id,
        timeout_seconds=900,
        sleep_fn=held_sleep,
        session_tier=session_tier,
        status_notifier=lambda sid, status: announced.append(status),
    )
    wait = asyncio.ensure_future(wait_for(service, session_id))
    await asyncio.wait_for(polled.wait(), timeout=10)
    async with factory() as db:
        (request,) = await ApprovalRequestRepo.list_pending(
            db, org_id, session_id=session_id
        )
    return SimpleNamespace(
        session_id=session_id,
        request=request,
        wait=wait,
        resume=resume,
        announced=announced,
    )


def _ask(service, session_id):
    return service.request_and_wait(
        session_id=session_id,
        action={"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
    )


# ---------------------------------------------------------------------------
# The approval service, answered on the Approvals page
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "body", "decided", "note"), ROUTE_ANSWERS)
async def test_an_answer_read_after_the_stop_route_ends_the_wait(
    client: AsyncClient, app, auth_headers, path, body, decided, note
):
    factory = app.state.session_factory
    run = await _waiting(factory, TEST_ORG_ID, _ask)

    answered = await client.post(
        f"/approvals/{run.request.id}/{path}", json=body, headers=auth_headers
    )
    assert answered.status_code == 200, answered.text
    stopped = await client.post(
        f"/sessions/{run.session_id}/stop", headers=auth_headers
    )
    assert stopped.status_code == 200, stopped.text
    as_stopped = await _row(factory, TEST_ORG_ID, run.session_id)
    assert as_stopped[0] == "stopped"

    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert resolution.block_reason == STOPPED
    assert resolution.guidance is None
    # The operator's answer stays on record as it was given.
    assert resolution.request.status == decided
    assert await _request(factory, TEST_ORG_ID, run.request.id) == (decided, note)
    # The row stays as the Stop left it, and nothing new is announced.
    assert await _row(factory, TEST_ORG_ID, run.session_id) == as_stopped
    assert run.announced == ["awaiting_approval"]


@pytest.mark.parametrize(("path", "body", "decided", "note"), ROUTE_ANSWERS)
async def test_an_answer_read_after_a_cancel_ends_the_wait(
    client: AsyncClient, app, auth_headers, path, body, decided, note
):
    # No route cancels a session that runs (a queued one is cancelled); the
    # service treats a cancelled row as a Stop all the same.
    factory = app.state.session_factory
    run = await _waiting(factory, TEST_ORG_ID, _ask)

    answered = await client.post(
        f"/approvals/{run.request.id}/{path}", json=body, headers=auth_headers
    )
    assert answered.status_code == 200, answered.text
    await _end(factory, run.session_id, status="cancelled", ended_at=ENDED_AT)

    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert resolution.block_reason == (
        "the session was cancelled during the approval wait"
    )
    assert resolution.guidance is None
    assert await _request(factory, TEST_ORG_ID, run.request.id) == (decided, note)
    assert await _row(factory, TEST_ORG_ID, run.session_id) == (
        "cancelled",
        1,
        ENDED_AT,
    )
    assert run.announced == ["awaiting_approval"]


async def test_an_approval_read_after_an_override_ends_a_tier_bound_wait(
    client: AsyncClient, app, auth_headers
):
    # A run that drives the session at Tier 1 (the CLI's): the Override moved
    # the session to Tier 2 for the app to run, after the approval.
    factory = app.state.session_factory
    run = await _waiting(factory, TEST_ORG_ID, _ask, session_tier=1)

    answered = await client.post(
        f"/approvals/{run.request.id}/approve", headers=auth_headers
    )
    assert answered.status_code == 200, answered.text
    await _end(factory, run.session_id, status="active", tier=2)

    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert resolution.block_reason == (
        "the session was overridden to Tier 2 during the approval wait"
    )
    assert await _request(factory, TEST_ORG_ID, run.request.id) == ("approved", None)
    assert await _row(factory, TEST_ORG_ID, run.session_id) == ("active", 2, None)


@pytest.mark.parametrize(("path", "body", "decided", "note"), ROUTE_ANSWERS)
async def test_an_answer_with_no_stop_resolves_as_before(
    client: AsyncClient, app, auth_headers, path, body, decided, note
):
    factory = app.state.session_factory
    run = await _waiting(factory, TEST_ORG_ID, _ask)

    answered = await client.post(
        f"/approvals/{run.request.id}/{path}", json=body, headers=auth_headers
    )
    assert answered.status_code == 200, answered.text

    run.resume.set()
    resolution = await asyncio.wait_for(run.wait, timeout=10)

    assert resolution.request.status == decided
    assert resolution.block_reason == (
        "Approval rejected by human operator" if decided == "rejected" else None
    )
    assert resolution.guidance == note
    assert await _row(factory, TEST_ORG_ID, run.session_id) == ("active", 1, None)
    assert run.announced == ["awaiting_approval", "active"]


# ---------------------------------------------------------------------------
# What the run does with it: the tier gate and a Skill workflow
# ---------------------------------------------------------------------------


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'a.db').as_posix()}"
    )
    await initialize_sqlite_schema(engine)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def org_id(factory):
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Read after stop", slug="read-after"))
        await db.commit()
    return org_id


async def _answer_then_stop(factory, org_id, run, status, note=None) -> None:
    """The answer, as the approvals route and the chat bots write it, then
    a Stop before the run's next read."""
    async with factory() as db:
        assert await answer_approval(
            db, org_id, run.request, status=status, resolution_note=note
        ) == (True, None)
        await db.commit()
    await _end(factory, run.session_id, status="stopped", ended_at=ENDED_AT)


@pytest.mark.parametrize(
    ("decided", "note"), [("approved", None), ("redirected", GUIDANCE)]
)
async def test_the_tier_gate_blocks_an_answer_read_after_a_stop(
    factory, org_id, decided, note
):
    action = {"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}}

    def gate_once(service, session_id):
        gate = _build_tier_gate(1, loads(SKILL_T1), service)
        return gate({"session_id": str(session_id), "plan": [action]})

    run = await _waiting(factory, org_id, gate_once)
    await _answer_then_stop(factory, org_id, run, decided, note)

    run.resume.set()
    gated = await asyncio.wait_for(run.wait, timeout=10)

    # Nothing is approved and no redirect is planned: the action is blocked
    # with the Stop as the reason, and the request keeps its answer.
    assert gated["approved_actions"] == []
    assert gated["redirect_requested"] is False
    assert "operator_guidance" not in gated
    (blocked,) = gated["blocked_actions"]
    assert blocked["tool_name"] == "restart_pod"
    assert blocked["block_reason"] == STOPPED
    assert blocked["approval_request_id"] == str(run.request.id)
    assert [r["status"] for r in gated["approval_requests"]] == [decided]
    assert await _row(factory, org_id, run.session_id) == ("stopped", 1, ENDED_AT)


async def test_a_skill_workflow_step_approved_before_a_stop_is_not_run(
    factory, org_id, tmp_path
):
    calls: list[str] = []

    async def caller(_session, tool_name, _params):
        calls.append(tool_name)
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    def run_workflow(service, session_id):
        return WorkflowExecutor(
            mcp_session=object(),
            skill_def=loads(SKILL_T1 + WORKFLOW_T1),
            audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
            tier=1,
            approval_service=service,
            tool_caller=caller,
        ).execute(session_id=str(session_id), incident={})

    run = await _waiting(factory, org_id, run_workflow)
    await _answer_then_stop(factory, org_id, run, "approved")

    run.resume.set()
    result = await asyncio.wait_for(run.wait, timeout=10)

    fix = next(o for o in result.outcomes if o.step_id == "fix")
    assert fix.status == "blocked"
    assert fix.block_reason == STOPPED
    assert fix.approval_request_id == str(run.request.id)
    assert "restart_pod" not in calls
    assert await _request(factory, org_id, run.request.id) == ("approved", None)
