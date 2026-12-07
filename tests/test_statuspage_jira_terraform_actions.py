"""M1-195: the actions an approval could not ask for before.

A Statuspage incident OpsMender posted can be updated and resolved; a Jira
comment can be public; a Terraform run can be queued so that a later apply
confirms it. Each is destructive and always asked, and each reads its
target before an operator is asked, as M1-152's actions do: the approval
request holds what was read, and the approved call sends exactly it.

Every provider is a mock transport; nothing is sent anywhere.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.agent.nodes import _build_tier_gate
from backend.approvals import ApprovalNotAsked
from backend.approvals.service import ApprovalService
from backend.db.bootstrap import initialize_sqlite_schema
from backend.db.models import ApprovalRequest, IntegrationConnector, Organization
from backend.db.repos import ApprovalRequestRepo, IntegrationConnectorRepo, SessionRepo
from backend.integrations.registry import _ADAPTERS, get_adapter, list_kinds
from backend.integrations.tools import IntegrationToolRuntime, merge_integration_skill
from backend.skills.parser import SkillDefinition

AUTH = {"api_key": "fixture-token", "token": "fixture-token"}
JIRA_AUTH = {"email": "operator@example.test", "api_token": "fixture-token"}
KINDS = {kind.kind: kind for kind in list_kinds()}
BASE_URLS = {
    "statuspage": "https://api.statuspage.io/v1",
    "jira": "https://acme.atlassian.net",
    "terraform_cloud": "https://app.terraform.io/api/v2",
}


def _connector(kind, config=None):
    return IntegrationConnector(
        id=uuid.uuid4(),
        kind=kind,
        name=kind,
        base_url=BASE_URLS[kind],
        auth_type=KINDS[kind].auth_types[0],
        config=config or {},
        is_enabled=True,
    )


def _mocked(kind, handler):
    return type(get_adapter(kind))(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )


def _body(request):
    return json.loads(request.content) if request.content else {}


def _capability(kind, action):
    return next(c for c in get_adapter(kind).capabilities if c.action == action)


# ─── The whole path: gate, approval request, call ───────────────────────────


@pytest.fixture
async def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "approval-pin-test-secret")

    async def emit(db, org, users, **fields):
        return None

    monkeypatch.setattr("backend.approvals.service.emit_to_users", emit)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'actions.db').as_posix()}"
    )
    await initialize_sqlite_schema(engine)
    made = async_sessionmaker(engine, expire_on_commit=False)
    yield made
    await engine.dispose()


async def _session(factory, monkeypatch, kind, config, auth, adapter, action):
    """A Tier 1 session with one connector of ``kind`` served by ``adapter``:
    the real runtime, approval service and gate."""
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Actions", slug="actions"))
        await db.flush()
        session = await SessionRepo.create(db, org_id, tier=1)
        await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind=kind,
            name=kind,
            base_url=BASE_URLS[kind],
            auth_type=KINDS[kind].auth_types[0],
            auth=auth,
            config=config,
            is_enabled=True,
        )
        await db.commit()
    monkeypatch.setitem(_ADAPTERS, kind, adapter)
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    tool = next(d.name for d in runtime.descriptors if d.capability.action == action)
    service = ApprovalService(
        factory,
        org_id=org_id,
        poll_interval_seconds=0.02,
        pin_action=runtime.pin_action,
    )
    skill = merge_integration_skill(
        SkillDefinition(version="1", environment="test", operations=[]),
        runtime.descriptors,
    )
    return org_id, session, runtime, tool, _build_tier_gate(1, skill, service)


async def _approve_once_asked(factory, org_id):
    while True:
        async with factory() as db:
            pending = (await db.execute(select(ApprovalRequest))).scalars().all()
            if pending:
                await ApprovalRequestRepo.resolve(
                    db, org_id, pending[0].id, status="approved"
                )
                await db.commit()
                return pending[0]
        await asyncio.sleep(0.02)


async def _asked_and_approved(factory, org_id, session, gate, tool, parameters):
    update, request = await asyncio.gather(
        gate(
            {
                "session_id": str(session.id),
                "plan": [{"tool_name": tool, "tool_parameters": parameters}],
            }
        ),
        _approve_once_asked(factory, org_id),
    )
    (approved,) = update["approved_actions"]
    assert approved["tool_parameters"] == request.action["tool_parameters"]
    return request.action["tool_parameters"]


async def _nobody_asked(factory, session, gate, tool, parameters):
    update = await gate(
        {
            "session_id": str(session.id),
            "plan": [{"tool_name": tool, "tool_parameters": parameters}],
        }
    )
    assert update["approved_actions"] == []
    (blocked,) = update["blocked_actions"]
    async with factory() as db:
        assert (await db.execute(select(ApprovalRequest))).scalars().all() == []
    return blocked["block_reason"]


def _result(call):
    return json.loads(call.content[0].text)


# ─── Statuspage: update and resolve an incident on the configured page ──────


class _StatusPage:
    def __init__(self):
        self.incident = {
            "id": "inc-1",
            "page_id": "page-1",
            "name": "Checkout is slow",
            "status": "investigating",
        }
        self.seen: list[httpx.Request] = []

    def handler(self, request):
        self.seen.append(request)
        # Served under any page: the adapter must check the page itself.
        if request.url.path.endswith("/incidents/inc-1"):
            if request.method == "GET":
                return httpx.Response(200, json=self.incident)
            if request.method == "PATCH":
                self.incident = {
                    **self.incident,
                    "status": _body(request)["incident"]["status"],
                }
                return httpx.Response(200, json=self.incident)
        return httpx.Response(404, json={"error": "not found"})

    def updates(self):
        return [r for r in self.seen if r.method == "PATCH"]


PAGE = {"page_id": "page-1"}


def test_an_incident_update_is_destructive_asked_and_customer_facing():
    capability = _capability("statuspage", "update_incident")
    assert capability.classification == "destructive"
    assert capability.mutating and capability.always_requires_approval
    assert capability.customer_facing


@pytest.mark.parametrize("notify", [None, True])
async def test_the_approved_update_is_the_update_the_request_showed(
    factory, monkeypatch, notify
):
    page = _StatusPage()
    org_id, session, runtime, tool, gate = await _session(
        factory,
        monkeypatch,
        "statuspage",
        PAGE,
        {"api_key": "fixture-token"},
        _mocked("statuspage", page.handler),
        "update_incident",
    )
    asked = {"incident_id": "inc-1", "status": "resolved", "body": "Fixed."}
    if notify is not None:
        asked["deliver_notifications"] = notify

    stored = await _asked_and_approved(factory, org_id, session, gate, tool, asked)

    # The operator sees the page, the incident's name and status as read,
    # and whether subscribers will be told, also when the model left that
    # out.
    assert stored == {
        "incident_id": "inc-1",
        "status": "resolved",
        "body": "Fixed.",
        "deliver_notifications": bool(notify),
        "configured_page_id": "page-1",
        "current_status": "investigating",
        "incident_name": "Checkout is slow",
    }
    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    (sent,) = page.updates()
    assert sent.url.path == "/v1/pages/page-1/incidents/inc-1"
    # Statuspage notifies on an update unless told not to: the flag is
    # always sent, and false unless the approval said otherwise.
    assert _body(sent) == {
        "incident": {
            "status": "resolved",
            "body": "Fixed.",
            "deliver_notifications": bool(notify),
        }
    }
    assert _result(call)["data"]["incident"]["status"] == "resolved"


async def test_an_incident_whose_status_changed_since_the_approval_is_not_updated():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", PAGE)
    asked = {"incident_id": "inc-1", "status": "monitoring"}
    pinned = await adapter.pin("update_incident", connector, AUTH, asked)
    assert pinned.ok, pinned.error
    page.incident["status"] = "identified"

    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert not result.ok and "identified" in result.error
    assert page.updates() == []


async def test_an_incident_resolved_by_someone_else_first_says_so():
    page = _StatusPage()
    page.incident["status"] = "monitoring"
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", PAGE)
    asked = {"incident_id": "inc-1", "status": "resolved", "body": "Fixed."}
    pinned = await adapter.pin("update_incident", connector, AUTH, asked)
    assert pinned.ok, pinned.error
    page.incident["status"] = "resolved"

    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert not result.ok
    assert "already resolved; nothing was sent" in result.error
    assert "reopen" not in result.error
    assert page.updates() == []


async def test_a_status_the_model_named_that_is_not_the_incidents_is_not_asked(
    factory, monkeypatch
):
    page = _StatusPage()
    _, _, runtime, tool, _ = await _session(
        factory,
        monkeypatch,
        "statuspage",
        PAGE,
        {"api_key": "fixture-token"},
        _mocked("statuspage", page.handler),
        "update_incident",
    )
    with pytest.raises(ApprovalNotAsked, match="identified"):
        await runtime.pin_action(
            {
                "tool_name": tool,
                "tool_parameters": {
                    "incident_id": "inc-1",
                    "status": "resolved",
                    "current_status": "identified",
                },
            }
        )


async def test_an_incident_of_another_page_is_not_put_to_anyone(factory, monkeypatch):
    page = _StatusPage()
    page.incident["page_id"] = "page-2"
    org_id, session, _, tool, gate = await _session(
        factory,
        monkeypatch,
        "statuspage",
        PAGE,
        {"api_key": "fixture-token"},
        _mocked("statuspage", page.handler),
        "update_incident",
    )
    reason = await _nobody_asked(
        factory, session, gate, tool, {"incident_id": "inc-1", "status": "resolved"}
    )
    assert "page-2" in reason and "page-1" in reason
    assert page.updates() == []


async def test_an_incident_moved_to_another_page_after_the_approval_is_not_updated():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", PAGE)
    asked = {"incident_id": "inc-1", "status": "resolved"}
    pinned = await adapter.pin("update_incident", connector, AUTH, asked)
    page.incident["page_id"] = "page-2"
    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert not result.ok and "page-2" in result.error
    assert page.updates() == []


@pytest.mark.parametrize(
    ("config", "arguments", "requests"),
    [
        # A status Statuspage does not have, or a scheduled one: the update
        # covers incidents, not scheduled maintenance.
        (PAGE, {"incident_id": "inc-1", "status": "fixed"}, 0),
        (PAGE, {"incident_id": "inc-1", "status": "completed"}, 0),
        # No page configured: an update goes to the configured page only.
        ({}, {"incident_id": "inc-1", "status": "resolved"}, 0),
        # The page is not the caller's to choose.
        (PAGE, {"incident_id": "inc-1", "status": "resolved", "page_id": "p2"}, 0),
    ],
)
async def test_an_update_its_neighbours_would_refuse_is_refused(
    config, arguments, requests
):
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", config)
    pinned = await adapter.pin("update_incident", connector, AUTH, arguments)
    assert not pinned.ok
    assert len(page.seen) == requests


async def test_a_scheduled_maintenance_is_not_updated_through_an_incident():
    page = _StatusPage()
    page.incident["status"] = "in_progress"
    adapter = _mocked("statuspage", page.handler)
    pinned = await adapter.pin(
        "update_incident",
        _connector("statuspage", PAGE),
        AUTH,
        {"incident_id": "inc-1", "status": "resolved"},
    )
    assert not pinned.ok and "maintenance" in pinned.error


@pytest.mark.parametrize(
    ("current", "said"),
    [
        ("resolved", "does not reopen or update a resolved incident"),
        ("postmortem", "has a postmortem"),
    ],
)
async def test_a_resolved_incident_is_not_reopened(factory, monkeypatch, current, said):
    """Update and resolve were asked for; reopening a resolved public
    incident was not, so nobody is asked about it."""
    page = _StatusPage()
    page.incident["status"] = current
    _, session, _, tool, gate = await _session(
        factory,
        monkeypatch,
        "statuspage",
        PAGE,
        {"api_key": "fixture-token"},
        _mocked("statuspage", page.handler),
        "update_incident",
    )
    reason = await _nobody_asked(
        factory,
        session,
        gate,
        tool,
        {"incident_id": "inc-1", "status": "investigating", "body": "Back."},
    )
    assert said in reason and "maintenance" not in reason
    assert page.updates() == []


async def test_an_update_that_would_change_nothing_is_not_asked(factory, monkeypatch):
    page = _StatusPage()
    _, session, _, tool, gate = await _session(
        factory,
        monkeypatch,
        "statuspage",
        PAGE,
        {"api_key": "fixture-token"},
        _mocked("statuspage", page.handler),
        "update_incident",
    )
    reason = await _nobody_asked(
        factory,
        session,
        gate,
        tool,
        {"incident_id": "inc-1", "status": "investigating"},
    )
    assert "would change nothing" in reason
    assert page.updates() == []


async def test_an_update_that_would_change_nothing_is_not_sent():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", PAGE)
    asked = {"incident_id": "inc-1", "status": "investigating", "body": "Still on it."}
    pinned = await adapter.pin("update_incident", connector, AUTH, asked)
    assert pinned.ok, pinned.error
    # The same status with a body is an update; without one it is nothing.
    result = await adapter.safe_invoke(
        "update_incident",
        connector,
        AUTH,
        {"incident_id": "inc-1", "status": "investigating", **pinned.data},
    )
    assert not result.ok and "would change nothing" in result.error
    assert page.updates() == []
    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert result.ok, result.error
    assert len(page.updates()) == 1


async def test_a_page_changed_on_the_connector_after_the_approval_gets_no_update():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    connector = _connector("statuspage", PAGE)
    asked = {"incident_id": "inc-1", "status": "resolved"}
    pinned = await adapter.pin("update_incident", connector, AUTH, asked)
    assert pinned.data["configured_page_id"] == "page-1"
    connector.config = {"page_id": "page-2"}
    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert not result.ok and "page-2" in result.error
    # Even when the incident read under the new page is that page's.
    page.incident["page_id"] = "page-2"
    result = await adapter.safe_invoke(
        "update_incident", connector, AUTH, {**asked, **pinned.data}
    )
    assert not result.ok and "not 'page-1' as approved" in result.error
    assert page.updates() == []


async def test_an_update_body_over_the_limit_is_refused_before_anyone_is_asked():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    pinned = await adapter.pin(
        "update_incident",
        _connector("statuspage", PAGE),
        AUTH,
        {"incident_id": "inc-1", "status": "resolved", "body": "x" * 20_001},
    )
    assert not pinned.ok and "20,000" in pinned.error
    assert page.seen == []


async def test_an_update_without_the_incident_read_for_its_approval_is_refused():
    page = _StatusPage()
    adapter = _mocked("statuspage", page.handler)
    result = await adapter.safe_invoke(
        "update_incident",
        _connector("statuspage", PAGE),
        AUTH,
        {"incident_id": "inc-1", "status": "resolved"},
    )
    assert not result.ok and "Ask for the action again" in result.error
    assert page.seen == []


# ─── Jira: a public comment is its own action ───────────────────────────────


def test_a_public_jira_comment_is_destructive_asked_and_customer_facing():
    capability = _capability("jira", "public_comment_issue")
    assert capability.classification == "destructive"
    assert capability.mutating and capability.always_requires_approval
    assert capability.customer_facing
    # The ordinary comment stays internal and below destructive.
    assert not _capability("jira", "comment_issue").customer_facing


class _Issues:
    """OPS-1 is issue 10042, "Checkout fails" in project OPS."""

    def __init__(self, status=200):
        self.status = status
        self.seen: list[httpx.Request] = []

    def handler(self, request):
        self.seen.append(request)
        if request.method == "GET" and request.url.path.endswith("/issue/OPS-1"):
            if self.status != 200:
                return httpx.Response(self.status, json={"errorMessages": ["No"]})
            return httpx.Response(
                200,
                json={
                    "id": "10042",
                    "key": "OPS-1",
                    "fields": {
                        "summary": "Checkout fails",
                        "project": {"key": "OPS", "name": "Operations"},
                    },
                },
            )
        if request.method == "POST":
            return httpx.Response(201, json={"id": "10"})
        return httpx.Response(404, json={"errorMessages": ["No"]})

    def comments(self):
        return [r for r in self.seen if r.method == "POST"]


async def test_the_approved_public_comment_is_the_comment_the_request_showed(
    factory, monkeypatch
):
    issues = _Issues()
    org_id, session, runtime, tool, gate = await _session(
        factory,
        monkeypatch,
        "jira",
        {"edition": "cloud"},
        JIRA_AUTH,
        _mocked("jira", issues.handler),
        "public_comment_issue",
    )
    asked = {"issue_key": "OPS-1", "body": "We have restored checkout."}
    stored = await _asked_and_approved(factory, org_id, session, gate, tool, asked)
    # The approver sees which request the reply goes to.
    assert stored == {
        **asked,
        "issue_id": "10042",
        "issue_summary": "Checkout fails",
        "issue_project": "OPS (Operations)",
    }
    assert issues.comments() == []

    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    (sent,) = issues.comments()
    # Sent to the issue read for the approval, by its id: a key moved to
    # another issue since cannot retarget it.
    assert sent.url.path == "/rest/api/3/issue/10042/comment"
    body = _body(sent)
    assert body["body"]["content"][0]["content"][0]["text"] == asked["body"]
    assert body["properties"] == [
        {"key": "sd.public.comment", "value": {"internal": False}}
    ]


async def test_an_issue_that_cannot_be_read_gets_no_public_comment(
    factory, monkeypatch
):
    issues = _Issues(status=404)
    _, session, _, tool, gate = await _session(
        factory,
        monkeypatch,
        "jira",
        {"edition": "cloud"},
        JIRA_AUTH,
        _mocked("jira", issues.handler),
        "public_comment_issue",
    )
    reason = await _nobody_asked(
        factory, session, gate, tool, {"issue_key": "OPS-1", "body": "Hello."}
    )
    assert "could not be read" in reason
    assert issues.comments() == []


async def test_a_public_comment_without_the_issue_read_for_its_approval_is_refused():
    issues = _Issues()
    result = await _mocked("jira", issues.handler).safe_invoke(
        "public_comment_issue",
        _connector("jira", {"edition": "cloud"}),
        JIRA_AUTH,
        {"issue_key": "OPS-1", "body": "Hello."},
    )
    assert not result.ok and "Ask for the action again" in result.error
    assert issues.seen == []


async def test_a_public_comment_over_the_limit_is_refused_before_anyone_is_asked():
    issues = _Issues()
    pinned = await _mocked("jira", issues.handler).pin(
        "public_comment_issue",
        _connector("jira", {"edition": "cloud"}),
        JIRA_AUTH,
        {"issue_key": "OPS-1", "body": "x" * 32_768},
    )
    assert not pinned.ok and "32,767" in pinned.error
    assert issues.seen == []


@pytest.mark.parametrize(
    ("body", "allowed"),
    [
        # An emoji is one code point but two UTF-16 code units, which is
        # what the limit is counted in.
        ("a" + "\U0001f600" * 16_383, True),  # 32,767 units
        ("\U0001f600" * 16_384, False),  # 32,768 units, 16,384 code points
        ("\U0001f600" * 20_000, False),  # 40,000 units, 20,000 code points
    ],
    ids=["32767-units", "32768-units", "40000-units"],
)
async def test_the_public_comment_limit_counts_as_jira_does(body, allowed):
    issues = _Issues()
    pinned = await _mocked("jira", issues.handler).pin(
        "public_comment_issue",
        _connector("jira", {"edition": "cloud"}),
        JIRA_AUTH,
        {"issue_key": "OPS-1", "body": body},
    )
    assert pinned.ok is allowed, pinned.error
    if not allowed:
        assert "UTF-16 code units" in pinned.error and issues.seen == []


async def test_a_data_center_public_comment_is_plain_text_and_public():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"id": "10"})

    connector = _connector("jira", {"edition": "data_center"})
    connector.base_url = "https://jira.example.test"
    result = await _mocked("jira", handler).safe_invoke(
        "public_comment_issue",
        connector,
        JIRA_AUTH,
        {"issue_key": "OPS-1", "body": "Restored.", "issue_id": "10042"},
    )
    assert result.ok, result.error
    (sent,) = seen
    assert sent.url.path == "/rest/api/2/issue/10042/comment"
    assert _body(sent) == {
        "body": "Restored.",
        "properties": [{"key": "sd.public.comment", "value": {"internal": False}}],
    }


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        ({"issue_key": "../../admin", "body": "x"}, "issue_key cannot be"),
        ({"issue_key": "OPS-1", "body": ""}, "body is required"),
        ({"issue_key": "OPS-1", "body": "x", "internal": False}, "'internal'"),
    ],
)
async def test_a_public_comment_its_neighbour_would_refuse_is_refused(arguments, said):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"id": "10"})

    result = await _mocked("jira", handler).safe_invoke(
        "public_comment_issue",
        _connector("jira", {"edition": "cloud"}),
        JIRA_AUTH,
        arguments,
    )
    assert not result.ok and said in result.error
    assert seen == []


# ─── Terraform: a run that waits for confirmation, then its apply ───────────


class _Workspaces:
    def __init__(self):
        self.organization = "acme"
        self.auto_apply = False
        self.workspace = "ws-1"
        self.confirmable = True
        self.locked = False
        self.current_run = None
        # How the current run's read answers: "json", "refused" (a 500 with
        # provider text), "text" (a 200 that is not JSON) or "connection".
        self.current_run_answer = "json"
        self.create_status = 201
        self.seen: list[httpx.Request] = []

    def handler(self, request):
        self.seen.append(request)
        path = request.url.path
        if request.method == "GET" and path.endswith("/workspaces/ws-1"):
            relationships = {"organization": {"data": {"id": self.organization}}}
            if self.current_run:
                relationships["current-run"] = {
                    "data": {"id": self.current_run, "type": "runs"}
                }
            attributes = {"name": "api-prod", "auto-apply": self.auto_apply}
            if self.locked is not None:
                attributes["locked"] = self.locked
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "ws-1",
                        "type": "workspaces",
                        "attributes": attributes,
                        "relationships": relationships,
                    }
                },
            )
        if request.method == "GET" and path.endswith("/runs/run-old"):
            if self.current_run_answer == "connection":
                raise httpx.ConnectError("provider-secret-detail", request=request)
            if self.current_run_answer == "text":
                return httpx.Response(200, text="<html>provider-secret-detail</html>")
            if self.current_run_answer == "refused":
                return httpx.Response(
                    500, json={"errors": [{"title": "provider-secret-detail"}]}
                )
            return httpx.Response(
                200,
                json={"data": {"id": "run-old", "attributes": {"status": "planning"}}},
            )
        if request.method == "POST" and path.endswith("/runs"):
            if self.create_status != 201:
                return httpx.Response(
                    self.create_status,
                    json={"errors": [{"status": str(self.create_status)}]},
                )
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "run-new",
                        "type": "runs",
                        "attributes": {
                            "status": "pending",
                            "auto-apply": False,
                            "plan-only": False,
                            "actions": {"is-confirmable": False},
                        },
                    }
                },
            )
        if request.method == "GET" and path.endswith("/runs/run-new"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "run-new",
                        "attributes": {
                            "status": "planned",
                            "actions": {"is-confirmable": self.confirmable},
                        },
                        "relationships": {
                            "workspace": {"data": {"id": self.workspace}}
                        },
                    }
                },
            )
        if request.method == "POST" and path.endswith("/runs/run-new/actions/apply"):
            return httpx.Response(202)
        return httpx.Response(404, json={"errors": [{"status": "404"}]})

    def created(self):
        return [
            r for r in self.seen if r.method == "POST" and r.url.path.endswith("/runs")
        ]

    def applies(self):
        return [r for r in self.seen if r.url.path.endswith("/actions/apply")]


TERRAFORM = {"organization": "acme", "workspace_id": "ws-1"}


def test_a_run_that_can_be_applied_is_destructive_and_asked():
    capability = _capability("terraform_cloud", "create_run")
    assert capability.classification == "destructive"
    assert capability.mutating and capability.always_requires_approval
    assert not capability.customer_facing


async def test_the_approved_run_is_the_run_the_request_showed_and_its_apply_follows(
    factory, monkeypatch
):
    terraform = _Workspaces()
    org_id, session, runtime, tool, gate = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        TERRAFORM,
        {"api_key": "fixture-token"},
        _mocked("terraform_cloud", terraform.handler),
        "create_run",
    )
    stored = await _asked_and_approved(
        factory, org_id, session, gate, tool, {"message": "Roll out the fix"}
    )
    # The workspace the run goes to is named on the approval, also when the
    # model left it to the connector's default, with its organization and
    # its queue.
    assert stored == {
        "message": "Roll out the fix",
        "workspace_id": "ws-1",
        "workspace_name": "api-prod",
        "workspace_organization": "acme",
        "workspace_locked": False,
        "current_run": "none",
    }
    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    (sent,) = terraform.created()
    data = _body(sent)["data"]
    assert data["relationships"]["workspace"]["data"]["id"] == "ws-1"
    assert data["attributes"] == {
        "message": "Roll out the fix",
        "plan-only": False,
        "auto-apply": False,
    }
    result = _result(call)["data"]
    assert result["run_id"] == "run-new" and result["workspace_id"] == "ws-1"
    assert result["needs_confirmation"] is True
    # An apply straight away is expected to be refused: the run plans first.
    assert "planned and confirmable" in result["next_step"]

    # The run it queued is the one a later apply confirms, pinned as before.
    adapter = _ADAPTERS["terraform_cloud"]
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("apply", connector, AUTH, {"run_id": "run-new"})
    # With the workspace's name shown beside its id (M1-192).
    assert pinned.data == {"run_workspace_id": "ws-1", "run_workspace_name": "api-prod"}
    applied = await adapter.safe_invoke(
        "apply", connector, AUTH, {"run_id": "run-new", **pinned.data}
    )
    assert applied.ok and applied.data["apply_queued"] is True


async def test_an_apply_of_a_run_that_moved_workspace_after_the_approval_fails():
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("apply", connector, AUTH, {"run_id": "run-new"})
    terraform.workspace = "ws-2"
    result = await adapter.safe_invoke(
        "apply", connector, AUTH, {"run_id": "run-new", **pinned.data}
    )
    assert not result.ok and terraform.applies() == []


@pytest.mark.parametrize(
    ("change", "said"),
    [("auto_apply", "is not confirmed"), ("organization", "someone-else")],
)
async def test_a_workspace_that_would_apply_or_is_outside_the_organization_is_not_asked(
    factory, monkeypatch, change, said
):
    terraform = _Workspaces()
    if change == "auto_apply":
        terraform.auto_apply = True
    else:
        terraform.organization = "someone-else"
    org_id, session, _, tool, gate = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        TERRAFORM,
        {"api_key": "fixture-token"},
        _mocked("terraform_cloud", terraform.handler),
        "create_run",
    )
    reason = await _nobody_asked(factory, session, gate, tool, {})
    assert said in reason
    assert terraform.created() == []


@pytest.mark.parametrize("change", ["auto_apply", "organization"])
async def test_a_workspace_that_changed_after_the_approval_gets_no_run(change):
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("create_run", connector, AUTH, {})
    assert pinned.data["workspace_name"] == "api-prod"
    if change == "auto_apply":
        terraform.auto_apply = True
    else:
        terraform.organization = "someone-else"
    result = await adapter.safe_invoke("create_run", connector, AUTH, pinned.data)
    assert not result.ok and "no run was queued" in result.error.lower()
    assert terraform.created() == []


async def test_the_approval_shows_a_locked_workspace_and_the_run_it_waits_behind(
    factory, monkeypatch
):
    terraform = _Workspaces()
    terraform.locked = True
    terraform.current_run = "run-old"
    org_id, session, runtime, tool, gate = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        TERRAFORM,
        {"api_key": "fixture-token"},
        _mocked("terraform_cloud", terraform.handler),
        "create_run",
    )
    stored = await _asked_and_approved(factory, org_id, session, gate, tool, {})
    # Shown, not refused: the new run waits behind the current one.
    assert stored["workspace_locked"] is True
    assert stored["current_run"] == "run-old (planning)"
    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    assert len(terraform.created()) == 1


@pytest.mark.parametrize("answer", ["refused", "text", "connection"])
async def test_a_current_run_that_cannot_be_read_is_shown_not_refused(answer):
    terraform = _Workspaces()
    terraform.current_run = "run-old"
    terraform.current_run_answer = answer
    adapter = _mocked("terraform_cloud", terraform.handler)
    pinned = await adapter.pin(
        "create_run", _connector("terraform_cloud", TERRAFORM), AUTH, {}
    )
    assert pinned.ok, pinned.error
    # No provider text reaches the approval.
    assert pinned.data["current_run"] == "run-old (status not read)"
    assert "provider-secret-detail" not in json.dumps(pinned.data)


async def test_a_lock_the_workspace_does_not_report_is_not_shown_as_unlocked(
    factory, monkeypatch
):
    terraform = _Workspaces()
    terraform.locked = None
    org_id, session, runtime, tool, gate = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        TERRAFORM,
        {"api_key": "fixture-token"},
        _mocked("terraform_cloud", terraform.handler),
        "create_run",
    )
    stored = await _asked_and_approved(factory, org_id, session, gate, tool, {})
    assert stored["workspace_locked"] == "not reported"
    # The approved call takes what the approval showed.
    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    assert len(terraform.created()) == 1


@pytest.mark.parametrize(
    ("status", "named"), [(401, True), (403, True), (409, False), (422, False)]
)
async def test_only_a_refused_token_names_the_organization_token(status, named):
    terraform = _Workspaces()
    terraform.create_status = status
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("create_run", connector, AUTH, {})
    result = await adapter.safe_invoke("create_run", connector, AUTH, pinned.data)
    assert not result.ok
    assert str(status) in result.error and "No run was queued" in result.error
    assert ("organization tokens" in result.error) is named


async def test_a_connector_organization_change_is_refused_by_the_older_check():
    """The connector's organization changed, the workspace's did not: the
    read before queuing refuses a workspace outside the connector's
    organization, before the check of the approved organization."""
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("create_run", connector, AUTH, {})
    connector.config = {**TERRAFORM, "organization": "other"}
    result = await adapter.safe_invoke("create_run", connector, AUTH, pinned.data)
    assert not result.ok and "not 'other', the connector's" in result.error
    assert terraform.created() == []


async def test_a_workspace_moved_with_the_connector_to_another_organization_gets_no_run():
    """Both the connector and the workspace now name another organization
    than the approval showed: only the check of the approved organization
    can refuse it."""
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("create_run", connector, AUTH, {})
    assert pinned.data["workspace_organization"] == "acme"
    connector.config = {**TERRAFORM, "organization": "other"}
    terraform.organization = "other"
    result = await adapter.safe_invoke("create_run", connector, AUTH, pinned.data)
    assert not result.ok
    assert "now in the organization 'other', not 'acme' as approved" in result.error
    assert terraform.created() == []


async def test_a_run_message_over_the_limit_is_refused_before_anyone_is_asked():
    terraform = _Workspaces()
    pinned = await _mocked("terraform_cloud", terraform.handler).pin(
        "create_run",
        _connector("terraform_cloud", TERRAFORM),
        AUTH,
        {"message": "x" * 2_001},
    )
    assert not pinned.ok and "2,000" in pinned.error
    assert terraform.seen == []


async def test_a_run_without_the_workspace_read_for_its_approval_is_refused():
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    result = await adapter.safe_invoke(
        "create_run",
        _connector("terraform_cloud", TERRAFORM),
        AUTH,
        {"workspace_id": "ws-1"},
    )
    assert not result.ok and "Ask for the action again" in result.error
    assert terraform.seen == []


@pytest.mark.parametrize(
    "arguments",
    [
        # Neither a destroy, nor variables, nor auto-apply can be asked for.
        {"is_destroy": True},
        {"variables": {"replicas": "0"}},
        {"auto_apply": True},
        {"workspace_id": "../organizations/acme"},
    ],
)
async def test_a_run_its_neighbours_would_refuse_is_refused(arguments):
    terraform = _Workspaces()
    adapter = _mocked("terraform_cloud", terraform.handler)
    pinned = await adapter.pin(
        "create_run", _connector("terraform_cloud", TERRAFORM), AUTH, arguments
    )
    assert not pinned.ok and terraform.created() == []


async def test_a_speculative_plan_is_still_speculative():
    terraform = _Workspaces()
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"data": {"id": "run-spec"}})

    result = await _mocked("terraform_cloud", handler).safe_invoke(
        "plan", _connector("terraform_cloud", TERRAFORM), AUTH, {}
    )
    assert result.ok and terraform.seen == []
    assert _body(seen[-1])["data"]["attributes"]["plan-only"] is True


# ─── The chat approvals list names what each new action is about ───────────


def _listed(tool, parameters):
    return type(
        "Request",
        (),
        {
            "id": uuid.UUID(int=1),
            "session_id": uuid.UUID(int=2),
            "evidence": None,
            "action": {"tool_name": tool, "tool_parameters": parameters},
        },
    )()


@pytest.mark.parametrize(
    ("tool", "parameters", "facts"),
    [
        (
            "integration__statuspage__update_incident__x",
            {
                "incident_id": "inc-1",
                "status": "resolved",
                "body": "Fixed.",
                "configured_page_id": "page-1",
                "current_status": "investigating",
                "incident_name": "Checkout is slow",
                "deliver_notifications": False,
            },
            "page page-1 incident Checkout is slow: investigating to resolved",
        ),
        (
            "integration__jira__public_comment_issue__x",
            {
                "issue_key": "OPS-1",
                "body": "We are on it.",
                "issue_id": "10042",
                "issue_summary": "Checkout fails",
                "issue_project": "OPS (Operations)",
            },
            "issue OPS-1 (10042) in OPS (Operations) public comment",
        ),
        (
            "integration__terraform_cloud__create_run__x",
            {
                "workspace_id": "ws-1",
                "message": "Apply the fix",
                "workspace_name": "api-prod",
                "workspace_organization": "acme",
                "workspace_locked": False,
                "current_run": "none",
            },
            "workspace api-prod (ws-1) in acme",
        ),
    ],
)
def test_the_chat_list_names_the_page_the_issue_and_the_workspace(
    tool, parameters, facts
):
    from backend.bots.dispatcher import _format_approval_list

    (line,) = _format_approval_list([_listed(tool, parameters)]).splitlines()[1:]
    assert line.endswith(f": `{facts}`")
    # The texts to be sent are not shown in the list.
    assert parameters.get("body", parameters.get("message")) not in line


def test_the_new_facts_in_the_chat_list_are_inert_masked_and_capped():
    from backend.bots.dispatcher import _format_approval_list

    secret = "ghp_" + "a" * 36
    name = f"<!channel> @here `x` ‮{secret} " + "y" * 200
    (line,) = _format_approval_list(
        [
            _listed(
                "integration__statuspage__update_incident__x",
                {
                    "incident_id": "inc-1",
                    "status": "resolved",
                    "configured_page_id": "page-1",
                    "current_status": "investigating",
                    "incident_name": name,
                },
            )
        ]
    ).splitlines()[1:]
    assert secret not in line
    assert "<!channel>" not in line and "@here" not in line
    assert "‮" not in line and line.count("`") == 8
    assert "y" * 61 not in line
