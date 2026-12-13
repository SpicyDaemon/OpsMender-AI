"""M1-231: the app's run sends no tool call once a person stopped its session.

The dashboard's Stop cancels the app's run on a single-process install. A
run on a distributed worker is not cancelled by it, and nothing in that run
read the session before a tool call: a call after the Stop was sent, an
approved Tier 1 action included (a CLI run reads its row before every
call). The runner now gives the graph a tool caller that reads the
session's row before every call, at every tier, and refuses the call once
a person stopped or cancelled the session, or deleted it, as a CLI run's
does; the audit log records the call's end as not sent, and no rollback, the
Tier 0 automatic one or an administrator's, undoes a call that was not sent.

These run the real runner and graph with only the model, the MCP server and
the publisher faked, and never cancel the run, as on a worker.
"""

# The app fixture comes from the tool-source tests.
# ruff: noqa: F811

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from mcp.types import CallToolResult, TextContent, Tool
from sqlalchemy import event, select, update

from backend.api import session_runner
from backend.api.deps import get_mcp_pool
from backend.approvals.service import SessionStoppedError, answer_approval
from backend.db.models import AuditEntry, Session
from backend.db.repos import (
    IncidentRepo,
    IntegrationConnectorRepo,
    MCPServerRepo,
    ServiceRepo,
    SessionRepo,
    SkillRepo,
    TeamRepo,
)
from backend.integrations import tools as integration_tools
from backend.integrations.atlassian import JiraAdapter
from tests.test_tool_source_overlap import (  # noqa: F401
    TEST_ORG_ID,
    _FakePool,
    admin_headers,
    app,
    client,
)

NOT_SENT = "the session was stopped; the call was not sent"
READS = [
    {"tool_name": "get_pods", "tool_parameters": {"namespace": "shop"}},
    {"tool_name": "get_logs", "tool_parameters": {"pod": "api"}},
]
RESTART = [{"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}}]
# Two changes a rollback undoes: cordon_node by uncordon_node, restart_pod by
# itself.
CHANGES = [
    {"tool_name": "cordon_node", "tool_parameters": {"node": "n1"}},
    {"tool_name": "restart_pod", "tool_parameters": {"pod": "api"}},
]

_AUTONOMOUS = """    tiers:
      T0: {enabled: true, mode: autonomous}
      T1: {enabled: true, mode: autonomous}
      T2: {enabled: true, mode: autonomous}
"""
SKILL = f"""---
version: "1"
environment: stop-test
operations:
  - tool: get_pods
    classification: safe
{_AUTONOMOUS}  - tool: get_logs
    classification: safe
{_AUTONOMOUS}  - tool: restart_pod
    classification: caution
    reversible: true
    compensating_inverse: restart_pod
    tiers:
      T0: {{enabled: true, mode: autonomous, require_reversible: true}}
      T1: {{enabled: true, mode: approval}}
      T2: {{enabled: false, mode: blocked}}
  - tool: cordon_node
    classification: caution
    reversible: true
    compensating_inverse: uncordon_node
    tiers:
      T0: {{enabled: true, mode: autonomous, require_reversible: true}}
      T1: {{enabled: true, mode: approval}}
      T2: {{enabled: false, mode: blocked}}
  - tool: uncordon_node
    classification: caution
    reversible: true
    compensating_inverse: cordon_node
    tiers:
      T0: {{enabled: true, mode: autonomous, require_reversible: true}}
      T1: {{enabled: true, mode: approval}}
      T2: {{enabled: false, mode: blocked}}
---
"""
WORKFLOW = """## Workflow
```yaml
steps:
  - id: look
    description: List the pods
    tool: get_pods
    inputs:
      namespace: shop
  - id: logs
    description: Read the logs
    tool: get_logs
    inputs:
      pod: api
```
"""


class _Server:
    """The MCP server: lists the skill's tools and records each call, by
    name and with its arguments."""

    def __init__(self, on_call=None) -> None:
        self.calls: list[str] = []
        self.args: list[tuple[str, dict]] = []
        self.on_call = on_call

    async def list_tools(self):
        return SimpleNamespace(
            tools=[
                Tool(name=name, description=name, inputSchema={"type": "object"})
                for name in (
                    "get_pods",
                    "get_logs",
                    "restart_pod",
                    "cordon_node",
                    "uncordon_node",
                )
            ]
        )

    async def call_tool(self, name, arguments=None):
        self.calls.append(name)
        self.args.append((name, dict(arguments or {})))
        if self.on_call is not None:
            await self.on_call(name)
        return CallToolResult(
            isError=False, content=[TextContent(type="text", text="ok")]
        )


class _Planner:
    """A model that answers the first plan prompt with ``plan`` and every
    other prompt with no actions."""

    def __init__(self, plan) -> None:
        self.plan = json.dumps(plan)
        self.planned = False

    def invoke(self, prompt: str) -> str:
        if "planning remediation" in prompt and not self.planned:
            self.planned = True
            return self.plan
        return "[]"


class _SlowVerifier(_Planner):
    """A planner whose answer to the verify prompt takes longer than the
    Tier 0 node clock (two seconds here, ``_tier0_clock``), so the run ends
    timed out and the automatic rollback runs."""

    def invoke(self, prompt: str) -> str:
        if "verifying incident remediation" in prompt:
            time.sleep(2.5)
        return super().invoke(prompt)


async def _stop(factory, session_id) -> None:
    """The Stop route's write, from another process: the run is not
    cancelled, as on a distributed worker."""
    async with factory() as db:
        await db.execute(
            update(Session)
            .where(Session.id == session_id)
            .values(status="stopped", ended_at=datetime.now(timezone.utc))
        )
        await db.commit()


async def _session(app, *, tier, skill=SKILL):
    """A session of an incident whose service has one MCP server, ``lab``,
    governed by ``skill``. Its id."""
    async with app.state.session_factory() as db:
        team = await TeamRepo.create(db, TEST_ORG_ID, name="Team", slug="team")
        mcp = await MCPServerRepo.create(
            db, TEST_ORG_ID, name="lab", transport="stdio", command="npx"
        )
        await SkillRepo.create(
            db, TEST_ORG_ID, name="Lab policy", content_md=skill, mcp_server_id=mcp.id
        )
        service = await ServiceRepo.create(
            db,
            TEST_ORG_ID,
            team_id=team.id,
            name="svc",
            slug="svc",
            mcp_server_ids=[str(mcp.id)],
        )
        incident = await IncidentRepo.create(
            db,
            TEST_ORG_ID,
            title="Checkout 500s",
            description="d",
            service_id=service.id,
        )
        session = await SessionRepo.create(
            db, TEST_ORG_ID, tier=tier, incident_id=incident.id
        )
        await db.commit()
        return session.id


async def _run(
    app, monkeypatch, session_id, *, plan, server, on_publish=None, planner=None
):
    """Run the session to its end with the real runner and graph."""
    planner = planner or _Planner(plan)

    async def _llm(_factory, _session):
        return planner

    async def _publish(sid, message):
        if on_publish is not None:
            await on_publish(message)

    monkeypatch.setattr(session_runner, "_resolve_llm", _llm)
    monkeypatch.setattr(session_runner, "publish", _publish)
    app.state.mcp_pool = _FakePool(server, "lab")
    app.state.workflow_start_delay_seconds = 0

    await session_runner._run_session_workflow_inner(app, session_id=session_id)


async def _ends(factory, session_id) -> dict[str, str]:
    """Each tool call's end in the audit log, by tool name, as text."""
    async with factory() as db:
        rows = (
            (
                await db.execute(
                    select(AuditEntry)
                    .where(AuditEntry.session_id == session_id)
                    .where(AuditEntry.entry_type == "tool_call_end")
                )
            )
            .scalars()
            .all()
        )
    return {row.tool_name: json.dumps(row.result) for row in rows}


def _stop_after(factory, session_id, tool_name):
    """A server hook: the Stop lands once ``tool_name`` has been called."""

    async def hook(name):
        if name == tool_name:
            await _stop(factory, session_id)

    return hook


@pytest.mark.parametrize("tier", [0, 1, 2])
async def test_a_stop_between_two_calls_sends_no_second_call(app, monkeypatch, tier):
    factory = app.state.session_factory
    session_id = await _session(app, tier=tier)

    async def stop_after_the_first(name):
        if name == "get_pods":
            await _stop(factory, session_id)

    server = _Server(stop_after_the_first)
    await _run(app, monkeypatch, session_id, plan=READS, server=server)

    assert server.calls == ["get_pods"]
    ends = await _ends(factory, session_id)
    assert NOT_SENT not in ends["get_pods"]
    assert NOT_SENT in ends["get_logs"]


async def test_an_approval_read_before_a_stop_does_not_call_the_tool(app, monkeypatch):
    # The operator approves; the run reads the approval, then the Stop lands
    # before the call. Nothing cancels the run.
    factory = app.state.session_factory
    resolved: list[str] = []

    async def answer_then_stop(message):
        if message.type == "approval_requested":
            request = SimpleNamespace(
                id=uuid.UUID(message.data["id"]),
                session_id=uuid.UUID(message.data["session_id"]),
            )
            async with factory() as db:
                assert await answer_approval(
                    db, TEST_ORG_ID, request, status="approved"
                ) == (True, None)
                await db.commit()
        elif message.type == "approval_resolved":
            resolved.append(message.data["status"])
            await _stop(factory, uuid.UUID(message.data["session_id"]))

    server = _Server()
    session_id = await _session(app, tier=1)
    await _run(
        app,
        monkeypatch,
        session_id,
        plan=RESTART,
        server=server,
        on_publish=answer_then_stop,
    )

    assert resolved == ["approved"]
    assert server.calls == []
    assert NOT_SENT in (await _ends(factory, session_id))["restart_pod"]


async def test_a_skill_workflow_step_after_a_stop_is_not_sent(app, monkeypatch):
    # The Skill's own workflow runs its steps through the same tool caller.
    factory = app.state.session_factory
    session_id = await _session(app, tier=1, skill=SKILL + WORKFLOW)

    async def stop_after_the_first(name):
        if name == "get_pods":
            await _stop(factory, session_id)

    server = _Server(stop_after_the_first)
    await _run(app, monkeypatch, session_id, plan=[], server=server)

    assert server.calls == ["get_pods"]
    assert NOT_SENT in (await _ends(factory, session_id))["get_logs"]


async def test_with_no_stop_every_call_runs_after_one_read_of_the_session(
    app, monkeypatch
):
    factory = app.state.session_factory
    statements: list[str] = []
    at_call: list[int] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    async def mark(_name):
        at_call.append(len(statements))

    session_id = await _session(app, tier=1)
    engine = factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        server = _Server(mark)
        await _run(app, monkeypatch, session_id, plan=READS, server=server)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert server.calls == ["get_pods", "get_logs"]
    for index in at_call:
        # What ran between the call's start in the audit log and the call:
        # exactly one read of the session's row.
        before = statements[:index]
        start = max(i for i, s in enumerate(before) if "audit_entries" in s)
        between = before[start + 1 :]
        assert len(between) == 1, between
        assert re.search(r"\bFROM sessions\b", between[0]), between[0]
    ends = await _ends(factory, session_id)
    assert all(NOT_SENT not in end for end in ends.values())


async def test_a_read_that_fails_lets_the_call_run_and_logs_a_warning(
    app, monkeypatch, caplog
):
    async def unreadable(_factory, _org_id, _session_id):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(session_runner, "_session_row", unreadable)
    server = _Server()
    session_id = await _session(app, tier=1)
    with caplog.at_level(logging.WARNING, logger=session_runner.log.name):
        await _run(app, monkeypatch, session_id, plan=READS, server=server)

    assert server.calls == ["get_pods", "get_logs"]
    warnings = [
        r.getMessage()
        for r in caplog.records
        if "could not be read before a tool call" in r.getMessage()
    ]
    assert (
        warnings
        == [
            f"session {session_id}: its status could not be read before a tool "
            "call; the call runs"
        ]
        * 2
    )


@pytest.mark.parametrize(
    "status",
    ["queued", "active", "awaiting_approval", "completed", "failed", "timed_out"],
)
async def test_only_a_session_a_person_ended_is_refused(app, status):
    factory = app.state.session_factory
    async with factory() as db:
        session = await SessionRepo.create(db, TEST_ORG_ID, tier=1)
        await SessionRepo.set_status(db, TEST_ORG_ID, session.id, status=status)
        await db.commit()
    sent: list[str] = []

    async def inner(_active, tool_name, _params):
        sent.append(tool_name)
        return "ok"

    caller = session_runner._refused_once_ended(inner, factory, TEST_ORG_ID, session.id)
    assert await caller(object(), "get_pods", {}) == "ok"
    assert sent == ["get_pods"]

    for ended in ("stopped", "cancelled"):
        async with factory() as db:
            await SessionRepo.set_status(db, TEST_ORG_ID, session.id, status=ended)
            await db.commit()
        with pytest.raises(SessionStoppedError) as exc_info:
            await caller(object(), "get_logs", {})
        assert str(exc_info.value) == f"the session was {ended}; the call was not sent"
    assert sent == ["get_pods"]


async def test_a_session_whose_row_is_gone_is_refused(app):
    # The incident was deleted with its session while a worker's run went
    # on: the read finds no row, so the call is not sent.
    sent: list[str] = []

    async def inner(_active, tool_name, _params):
        sent.append(tool_name)

    caller = session_runner._refused_once_ended(
        inner, app.state.session_factory, TEST_ORG_ID, uuid.uuid4()
    )
    with pytest.raises(SessionStoppedError) as exc_info:
        await caller(object(), "get_pods", {})
    assert str(exc_info.value) == (
        "the session no longer exists; the call was not sent"
    )
    assert sent == []


async def test_a_connector_call_after_a_stop_is_not_sent(app, monkeypatch):
    # A session whose service has connectors and no MCP server.
    factory = app.state.session_factory
    async with factory() as db:
        team = await TeamRepo.create(db, TEST_ORG_ID, name="Team", slug="team")
        jira = await IntegrationConnectorRepo.create(
            db,
            TEST_ORG_ID,
            kind="jira",
            name="Jira",
            base_url="https://jira.example.test",
            auth_type="pat",
            auth={"token": "fixture-token"},
            config={"project_key": "DOT"},
            is_enabled=True,
        )
        service = await ServiceRepo.create(
            db,
            TEST_ORG_ID,
            team_id=team.id,
            name="svc",
            slug="svc",
            mcp_server_ids=[],
            allowed_integration_connector_ids=[str(jira.id)],
        )
        incident = await IncidentRepo.create(
            db,
            TEST_ORG_ID,
            title="Checkout 500s",
            description="d",
            service_id=service.id,
        )
        session = await SessionRepo.create(
            db, TEST_ORG_ID, tier=1, incident_id=incident.id
        )
        await db.commit()
        session_id, connector_id = session.id, jira.id

    requests: list[str] = []

    async def jira_api(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        await _stop(factory, session_id)
        return httpx.Response(200, json={"key": "DOT-1"})

    adapter = JiraAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(jira_api)
        )
    )
    monkeypatch.setattr(
        integration_tools,
        "get_adapter",
        lambda kind: adapter if kind == "jira" else None,
    )
    get_issue = f"integration__jira__get_issue__{connector_id.hex}"
    plan = [
        {"tool_name": get_issue, "tool_parameters": {"issue_key": "DOT-1"}},
        {"tool_name": get_issue, "tool_parameters": {"issue_key": "DOT-2"}},
    ]
    await _run(app, monkeypatch, session_id, plan=plan, server=_Server())

    assert len(requests) == 1 and requests[0].endswith("/issue/DOT-1"), requests
    async with factory() as db:
        ends = (
            (
                await db.execute(
                    select(AuditEntry)
                    .where(AuditEntry.session_id == session_id)
                    .where(AuditEntry.entry_type == "tool_call_end")
                    .where(AuditEntry.tool_name == get_issue)
                )
            )
            .scalars()
            .all()
        )
    assert sorted(NOT_SENT in json.dumps(end.result) for end in ends) == [False, True]


# ---------------------------------------------------------------------------
# A rollback undoes only the calls that were sent
# ---------------------------------------------------------------------------


def _tier0_clock(app) -> None:
    app.state.config.tier0.max_node_seconds = 2
    app.state.config.tier0.max_session_seconds = 60


async def test_the_tier0_rollback_after_a_stop_undoes_only_what_was_sent(
    app, monkeypatch
):
    # Stopped after cordon_node; restart_pod is not sent. The run then times
    # out, and the automatic rollback undoes cordon_node only: restart_pod's
    # undo (restart_pod again) would act on a pod the run never touched.
    factory = app.state.session_factory
    _tier0_clock(app)
    session_id = await _session(app, tier=0)
    server = _Server(_stop_after(factory, session_id, "cordon_node"))
    await _run(
        app,
        monkeypatch,
        session_id,
        plan=CHANGES,
        server=server,
        planner=_SlowVerifier(CHANGES),
    )

    assert server.calls == ["cordon_node", "uncordon_node"]
    assert NOT_SENT in (await _ends(factory, session_id))["restart_pod"]


async def test_the_tier0_rollback_with_no_stop_undoes_every_call(app, monkeypatch):
    # As before: each call that was sent is undone, in reverse order.
    _tier0_clock(app)
    session_id = await _session(app, tier=0)
    server = _Server()
    await _run(
        app,
        monkeypatch,
        session_id,
        plan=CHANGES,
        server=server,
        planner=_SlowVerifier(CHANGES),
    )

    assert server.calls == [
        "cordon_node",
        "restart_pod",
        "restart_pod",
        "uncordon_node",
    ]


async def test_the_rollback_route_after_a_stop_undoes_only_what_was_sent(
    app, client, admin_headers, monkeypatch
):
    factory = app.state.session_factory
    session_id = await _session(app, tier=0)
    server = _Server(_stop_after(factory, session_id, "cordon_node"))
    await _run(app, monkeypatch, session_id, plan=CHANGES, server=server)
    assert server.calls == ["cordon_node"]

    app.dependency_overrides[get_mcp_pool] = lambda: _FakePool(server, "lab")
    dry = await client.post(
        f"/sessions/{session_id}/rollback",
        json={"dry_run": True, "mcp_server": "lab"},
        headers=admin_headers,
    )
    assert dry.status_code == 200, dry.text
    assert [step["original_tool"] for step in dry.json()["steps"]] == ["cordon_node"]
    live = await client.post(
        f"/sessions/{session_id}/rollback",
        json={"dry_run": False, "mcp_server": "lab"},
        headers=admin_headers,
    )
    assert live.status_code == 200, live.text
    assert live.json()["attempted"] == 1
    assert server.calls == ["cordon_node", "uncordon_node"]


# A run stopped after cordon_node(n1): uncordon_node(n2) is held back. Node n2
# is never touched by the AI, so no rollback may send cordon_node(n2).
PAIR = [
    {"tool_name": "cordon_node", "tool_parameters": {"node": "n1"}},
    {"tool_name": "uncordon_node", "tool_parameters": {"node": "n2"}},
]
# An undo call's arguments, as the rollbacks write them to the audit log and
# a later rollback sends them again.
N1_UNDONE = {"node": "n1", "_rollback_of": "cordon_node"}


async def _route(client, admin_headers, session_id, server) -> list:
    """The administrator's rollback; the calls it sent."""
    before = len(server.args)
    response = await client.post(
        f"/sessions/{session_id}/rollback",
        json={"dry_run": False, "mcp_server": "lab"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    return server.args[before:]


async def test_the_rollback_route_after_the_automatic_one_never_touches_n2(
    app, client, admin_headers, monkeypatch
):
    factory = app.state.session_factory
    _tier0_clock(app)
    session_id = await _session(app, tier=0)
    server = _Server(_stop_after(factory, session_id, "cordon_node"))
    await _run(
        app,
        monkeypatch,
        session_id,
        plan=PAIR,
        server=server,
        planner=_SlowVerifier(PAIR),
    )
    # The run, then the automatic rollback of what it sent.
    assert server.args == [
        ("cordon_node", {"node": "n1"}),
        ("uncordon_node", {"node": "n1"}),
    ]

    app.dependency_overrides[get_mcp_pool] = lambda: _FakePool(server, "lab")
    # The route rebuilds the run's cordon_node(n1) and the automatic undo
    # uncordon_node(n1) and undoes both, as on main for any call that was
    # sent (a rollback undoing an earlier undo predates M1-231). The held
    # uncordon_node(n2) is not rebuilt.
    assert await _route(client, admin_headers, session_id, server) == [
        ("cordon_node", N1_UNDONE),
        ("uncordon_node", {"node": "n1"}),
    ]


async def test_the_rollback_route_twice_after_a_stop_never_touches_n2(
    app, client, admin_headers, monkeypatch
):
    factory = app.state.session_factory
    session_id = await _session(app, tier=0)
    server = _Server(_stop_after(factory, session_id, "cordon_node"))
    await _run(app, monkeypatch, session_id, plan=PAIR, server=server)
    assert server.args == [("cordon_node", {"node": "n1"})]

    app.dependency_overrides[get_mcp_pool] = lambda: _FakePool(server, "lab")
    assert await _route(client, admin_headers, session_id, server) == [
        ("uncordon_node", {"node": "n1"})
    ]
    # The second call also undoes the first call's undo, as on main.
    assert await _route(client, admin_headers, session_id, server) == [
        ("cordon_node", N1_UNDONE),
        ("uncordon_node", {"node": "n1"}),
    ]


async def test_the_rollback_route_twice_with_no_stop_is_as_before(
    app, client, admin_headers, monkeypatch
):
    # Both calls were sent: the route undoes both, and a second call undoes
    # the first call's undo calls too, exactly as on main.
    session_id = await _session(app, tier=0)
    server = _Server()
    await _run(app, monkeypatch, session_id, plan=PAIR, server=server)
    assert server.args == [
        ("cordon_node", {"node": "n1"}),
        ("uncordon_node", {"node": "n2"}),
    ]

    app.dependency_overrides[get_mcp_pool] = lambda: _FakePool(server, "lab")
    assert await _route(client, admin_headers, session_id, server) == [
        ("cordon_node", {"node": "n2"}),
        ("uncordon_node", {"node": "n1"}),
    ]
    assert await _route(client, admin_headers, session_id, server) == [
        ("cordon_node", N1_UNDONE),
        ("uncordon_node", {"node": "n2", "_rollback_of": "uncordon_node"}),
        ("cordon_node", {"node": "n2"}),
        ("uncordon_node", {"node": "n1"}),
    ]
