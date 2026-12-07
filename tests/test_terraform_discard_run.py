"""M1-200: a Terraform run that was queued and is not to be applied can be
discarded.

``discard_run`` is built like ``apply``: destructive and always asked, the
run's workspace read before anyone is asked (M1-152) and the run read again
just before the discard. Whether a run can be discarded is Terraform's own
``is-discardable`` flag, read both times; nothing here keeps a list of
statuses. Terraform is a mock transport; nothing is sent anywhere.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from backend.agent.workflow_executor import WorkflowExecutor
from backend.approvals.service import ApprovalService
from backend.audit.logger import AuditLogger
from backend.bots.dispatcher import _format_approval_list
from backend.integrations.tools import merge_integration_skill
from backend.skills.parser import loads
from tests import test_statuspage_jira_terraform_actions as actions
from tests.test_statuspage_jira_terraform_actions import (
    AUTH,
    TERRAFORM,
    _approve_once_asked,
    _asked_and_approved,
    _body,
    _capability,
    _connector,
    _mocked,
    _nobody_asked,
    _result,
    _session,
)

factory = actions.factory


class _Run:
    """One run, ``run-q``, of the workspace ``ws-1`` in ``acme``."""

    def __init__(self):
        self.status = "planned"
        self.discardable = True
        self.workspace = "ws-1"
        self.organization = "acme"
        self.discard_status = 202
        self.seen: list[httpx.Request] = []

    def handler(self, request):
        self.seen.append(request)
        path = request.url.path
        if request.method == "GET" and path.endswith("/runs/run-q"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "run-q",
                        "attributes": {
                            "status": self.status,
                            "actions": {
                                "is-discardable": self.discardable,
                                # Never what decides a discard.
                                "is-confirmable": not self.discardable,
                            },
                        },
                        "relationships": {
                            "workspace": {"data": {"id": self.workspace}}
                        },
                    }
                },
            )
        if request.method == "GET" and path.endswith(f"/workspaces/{self.workspace}"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": self.workspace,
                        "attributes": {"name": "api-prod"},
                        "relationships": {
                            "organization": {"data": {"id": self.organization}}
                        },
                    }
                },
            )
        if request.method == "POST" and path.endswith("/runs/run-q/actions/discard"):
            if self.discard_status != 202:
                return httpx.Response(
                    self.discard_status,
                    json={"errors": [{"status": str(self.discard_status)}]},
                )
            # Terraform answers an action with no body.
            return httpx.Response(202)
        return httpx.Response(404, json={"errors": [{"status": "404"}]})

    def discards(self):
        return [r for r in self.seen if r.url.path.endswith("/actions/discard")]


async def _discard_session(factory, monkeypatch, run):
    return await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        TERRAFORM,
        {"api_key": "fixture-token"},
        _mocked("terraform_cloud", run.handler),
        "discard_run",
    )


def test_a_discard_is_destructive_and_always_asked():
    capability = _capability("terraform_cloud", "discard_run")
    assert capability.classification == "destructive"
    assert capability.mutating and capability.always_requires_approval
    assert not capability.customer_facing
    # create_run's own description now says how a run is let go.
    assert "discard_run" in _capability("terraform_cloud", "create_run").description


async def test_the_approved_discard_discards_the_run_the_request_showed(
    factory,
    monkeypatch,
):
    run = _Run()
    org_id, session, runtime, tool, gate = await _discard_session(
        factory, monkeypatch, run
    )
    stored = await _asked_and_approved(
        factory, org_id, session, gate, tool, {"run_id": "run-q"}
    )
    # The approval names the run and its workspace, by id and by name.
    assert stored == {
        "run_id": "run-q",
        "run_workspace_id": "ws-1",
        "run_workspace_name": "api-prod",
    }
    call = await runtime.call_tool(None, tool, stored)
    assert not call.isError, _result(call)
    (sent,) = run.discards()
    assert sent.url.path == "/api/v2/runs/run-q/actions/discard"
    assert _body(sent) == {"comment": "Discarded through OpsMender"}
    result = _result(call)["data"]
    # Terraform queues the discard; the result does not say it is done.
    assert result["discard_queued"] is True and "discarded" not in result
    assert result["run_id"] == "run-q" and result["workspace_id"] == "ws-1"
    # Nothing was applied.
    assert not [r for r in run.seen if r.url.path.endswith("/actions/apply")]


async def test_the_chat_list_names_the_run_to_discard(factory, monkeypatch):
    run = _Run()
    org_id, session, _, tool, gate = await _discard_session(factory, monkeypatch, run)
    _, request = await asyncio.gather(
        gate(
            {
                "session_id": str(session.id),
                "plan": [{"tool_name": tool, "tool_parameters": {"run_id": "run-q"}}],
            }
        ),
        _approve_once_asked(factory, org_id),
    )
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert f"action `{tool}`" in line
    assert line.endswith(": `run run-q in workspace api-prod (ws-1)`")


@pytest.mark.parametrize("status", ["applying", "planning", "discarded", "applied"])
async def test_a_run_terraform_will_not_discard_is_not_put_to_anyone(
    factory,
    monkeypatch,
    status,
):
    run = _Run()
    run.status = status
    run.discardable = False
    _, session, _, tool, gate = await _discard_session(factory, monkeypatch, run)
    reason = await _nobody_asked(factory, session, gate, tool, {"run_id": "run-q"})
    assert f"Run run-q is {status} and cannot be discarded" in reason
    assert run.discards() == []


async def test_the_flag_decides_not_the_status():
    """A status this file has never heard of is discarded when Terraform says
    it can be, and a familiar one is refused when Terraform says it cannot."""
    connector = _connector("terraform_cloud", TERRAFORM)
    run = _Run()
    run.status = "some_future_status"
    adapter = _mocked("terraform_cloud", run.handler)
    pinned = await adapter.pin("discard_run", connector, AUTH, {"run_id": "run-q"})
    assert pinned.ok, pinned.error
    run.status, run.discardable = "planned", False
    refused = await adapter.pin("discard_run", connector, AUTH, {"run_id": "run-q"})
    assert not refused.ok and "planned and cannot be discarded" in refused.error


async def test_a_run_of_another_organization_is_not_put_to_anyone(
    factory,
    monkeypatch,
):
    run = _Run()
    run.organization = "someone-else"
    _, session, _, tool, gate = await _discard_session(factory, monkeypatch, run)
    reason = await _nobody_asked(factory, session, gate, tool, {"run_id": "run-q"})
    assert "someone-else" in reason and "not 'acme'" in reason
    assert run.discards() == []


async def test_a_workspace_the_model_named_that_is_not_the_runs_is_not_asked(
    factory,
    monkeypatch,
):
    run = _Run()
    _, session, _, tool, gate = await _discard_session(factory, monkeypatch, run)
    reason = await _nobody_asked(
        factory, session, gate, tool, {"run_id": "run-q", "run_workspace_id": "ws-2"}
    )
    assert "run_workspace_id 'ws-2'" in reason and "'ws-1'" in reason
    assert run.discards() == []


@pytest.mark.parametrize("change", ["workspace", "discardable"])
async def test_a_run_that_changed_after_the_approval_is_not_discarded(change):
    run = _Run()
    adapter = _mocked("terraform_cloud", run.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("discard_run", connector, AUTH, {"run_id": "run-q"})
    assert pinned.ok, pinned.error
    if change == "workspace":
        run.workspace = "ws-2"
    else:
        # Applied, or discarded by someone else, since the approval.
        run.status, run.discardable = "applying", False
    result = await adapter.safe_invoke(
        "discard_run", connector, AUTH, {"run_id": "run-q", **pinned.data}
    )
    assert not result.ok and "it was not discarded" in result.error
    if change == "workspace":
        assert "not ws-1 as approved" in result.error
    else:
        assert "is applying and cannot be discarded now" in result.error
    assert run.discards() == []


async def test_a_discard_without_the_run_read_for_its_approval_is_refused():
    run = _Run()
    result = await _mocked("terraform_cloud", run.handler).safe_invoke(
        "discard_run",
        _connector("terraform_cloud", TERRAFORM),
        AUTH,
        {"run_id": "run-q"},
    )
    assert not result.ok and "Ask for the action again" in result.error
    assert run.seen == []


async def test_a_discard_terraform_refuses_says_the_run_was_not_discarded():
    run = _Run()
    run.discard_status = 409
    adapter = _mocked("terraform_cloud", run.handler)
    connector = _connector("terraform_cloud", TERRAFORM)
    pinned = await adapter.pin("discard_run", connector, AUTH, {"run_id": "run-q"})
    result = await adapter.safe_invoke(
        "discard_run",
        connector,
        AUTH,
        {"run_id": "run-q", "comment": "Not needed", **pinned.data},
    )
    assert not result.ok and "409" in result.error
    assert "it was not discarded" in result.error
    (sent,) = run.discards()
    assert _body(sent) == {"comment": "Not needed"}


async def test_the_discard_a_workflow_step_runs_is_audited(
    factory,
    monkeypatch,
    tmp_path,
):
    run = _Run()
    org_id, session, runtime, tool, _ = await _discard_session(
        factory, monkeypatch, run
    )
    base = loads(
        '---\nversion: "1"\nenvironment: t\noperations: []\n---\n'
        "## Workflow\n```yaml\nsteps:\n  - id: discard\n"
        f"    description: Discard the queued run\n    tool: {tool}\n"
        "    inputs:\n      run_id: run-q\n```\n"
    )
    audit = AuditLogger(tmp_path / "audit.jsonl")
    executor = WorkflowExecutor(
        mcp_session=object(),
        skill_def=merge_integration_skill(base, runtime.descriptors),
        audit_logger=audit,
        tier=1,
        approval_service=ApprovalService(
            factory,
            org_id=org_id,
            poll_interval_seconds=0.02,
            pin_action=runtime.pin_action,
        ),
        tool_caller=runtime.call_tool,
    )
    result, _ = await asyncio.gather(
        executor.execute(session_id=str(session.id), incident={}),
        _approve_once_asked(factory, org_id),
    )
    assert [o.status for o in result.outcomes] == ["completed"]
    assert len(run.discards()) == 1
    started = [
        e
        for e in audit.read_all()
        if e.tool_name == tool and e.entry_type.value == "tool_call_start"
    ]
    # The record names the run that was discarded and its workspace.
    (entry,) = started
    assert entry.tool_parameters["run_id"] == "run-q"
    assert entry.tool_parameters["run_workspace_id"] == "ws-1"
    assert "fixture-token" not in json.dumps([e.to_dict() for e in audit.read_all()])
