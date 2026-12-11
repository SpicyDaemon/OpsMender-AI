"""M1-152 (E-06): what an approval shows is what runs.

An action whose target can change between the approval and the call reads
that target before an operator is asked. The request carries what was read
(a head commit, a pod's UID, a run's workspace), so the approval card shows
it, and the approved call sends exactly those parameters, so the provider
(or the adapter, where the provider has no such check) refuses a target that
moved. Customer-facing actions are destructive, always asked and quiet by
default; free-form ``fields`` objects and ServiceNow tables are allow-listed;
an Ansible launch that the template would partly ignore is refused.

Every provider is a mock transport; nothing is sent anywhere.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.agent.nodes import _build_tier_gate
from backend.agent.workflow_executor import WorkflowExecutor
from backend.approvals import ApprovalNotAsked, ApprovalResolution
from backend.approvals.service import ApprovalService
from backend.audit.logger import AuditLogger
from backend.db.bootstrap import initialize_sqlite_schema
from backend.db.models import ApprovalRequest, IntegrationConnector, Organization
from backend.db.repos import ApprovalRequestRepo, IntegrationConnectorRepo, SessionRepo
from backend.integrations.registry import _ADAPTERS, get_adapter, list_kinds
from backend.integrations.tools import IntegrationToolRuntime, merge_integration_skill
from backend.skills.parser import SkillDefinition, loads
from tests.test_cli_run import SKILL_T1, WORKFLOW_T1

AUTH = {
    "token": "fixture-token",
    "api_token": "fixture-token",
    "access_token": "fixture-token",
    "api_key": "fixture-token",
    "username": "operator",
    "password": "fixture-password",
    "email": "operator@example.test",
}
KINDS = {kind.kind: kind for kind in list_kinds()}


def _connector(kind, config=None, base_url="https://vendor.example.test"):
    return IntegrationConnector(
        id=uuid.uuid4(),
        kind=kind,
        name=kind,
        # A kind that takes no address uses the provider's own (M1-157).
        base_url=base_url if KINDS[kind].supports_base_url else None,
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


# ─── Merges are pinned to the commit the approver saw ───────────────────────


# kind, action, arguments, config, the pull request's path, its answer for a
# head commit, the merge request (method, path), the pinned argument, where
# the merge body carries it, and whether the provider itself refuses a moved
# head (409) or the adapter reads the head again before merging.
MERGES = [
    (
        "github",
        "merge_pull_request",
        {"pull_number": 7},
        {"owner": "acme", "repo": "api"},
        "/repos/acme/api/pulls/7",
        lambda head, base: {"head": {"sha": head}, "base": {"ref": base}},
        ("PUT", "/repos/acme/api/pulls/7/merge"),
        "sha",
        lambda body: body.get("sha"),
        True,
    ),
    (
        "gitlab",
        "merge_merge_request",
        {"merge_request_iid": 7},
        {"project": "acme/api"},
        "/merge_requests/7",
        lambda head, base: {"sha": head, "target_branch": base},
        ("PUT", "/merge_requests/7/merge"),
        "sha",
        lambda body: body.get("sha"),
        True,
    ),
    (
        "gitea",
        "merge_pull_request",
        {"pull_number": 7},
        {"owner": "acme", "repo": "api"},
        "/repos/acme/api/pulls/7",
        lambda head, base: {"head": {"sha": head}, "base": {"ref": base}},
        ("POST", "/repos/acme/api/pulls/7/merge"),
        "head_commit_id",
        lambda body: body.get("head_commit_id"),
        True,
    ),
    (
        "bitbucket",
        "merge_pull_request",
        {"pull_request_id": 7},
        {"workspace": "acme", "repo": "api"},
        "/repositories/acme/api/pullrequests/7",
        lambda head, base: {
            "source": {"commit": {"hash": head}},
            "destination": {"branch": {"name": base}},
        },
        ("POST", "/repositories/acme/api/pullrequests/7/merge"),
        "source_commit",
        lambda body: None,
        False,
    ),
    (
        "bitbucket",
        "merge_pull_request",
        {"pull_request_id": 7},
        {"edition": "data_center", "project": "OPS", "repo": "api"},
        "/projects/OPS/repos/api/pull-requests/7",
        lambda head, base: {
            "fromRef": {"latestCommit": head},
            "toRef": {"id": f"refs/heads/{base}", "displayId": base},
            "version": 3 if head == "c0ffee1" else 4,
        },
        ("POST", "/projects/OPS/repos/api/pull-requests/7/merge"),
        "source_commit",
        lambda body: None,
        False,
    ),
    (
        "azure_devops",
        "merge_pull_request",
        {"pull_request_id": 7},
        {"organization": "acme", "project": "Ops", "repository": "api"},
        "/pullrequests/7",
        lambda head, base: {
            "lastMergeSourceCommit": {"commitId": head},
            "targetRefName": f"refs/heads/{base}",
        },
        ("PATCH", "/pullrequests/7"),
        "last_merge_source_commit",
        lambda body: (body.get("lastMergeSourceCommit") or {}).get("commitId"),
        False,
    ),
]


MERGE_IDS = [
    case[0] + ("-data-center" if case[3].get("edition") else "") for case in MERGES
]


class _Repository:
    """A pull request whose head a test can move, behind a mock transport."""

    def __init__(self, case):
        (
            self.kind,
            self.action,
            self.arguments,
            self.config,
            self.pull_path,
            self.answer,
            self.merge,
            self.pinned,
            self.sent_pin,
            self.provider_checks,
        ) = case
        self.head = "c0ffee1"
        # The branch the pull request merges into; a test can retarget it.
        self.base = "main"
        # What a read reports, when a test makes it lag behind the head (a
        # push between the adapter's last read and the merge).
        self.shown: str | None = None
        self.merges: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        method, path = self.merge
        if request.method == method and request.url.path.endswith(path):
            self.merges.append(request)
            sent = self.sent_pin(_body(request))
            if self.provider_checks and sent != self.head:
                return httpx.Response(409, json={"message": "Head branch was modified"})
            version = self.answer(self.head, self.base).get("version")
            if version is not None and request.url.params.get("version") != str(
                version
            ):
                # Bitbucket Data Center refuses a stale pull request version.
                return httpx.Response(409, json={"errors": [{"message": "stale"}]})
            return httpx.Response(200, json={"merged": True, "status": "completed"})
        if request.method == "GET" and request.url.path.endswith(self.pull_path):
            return httpx.Response(
                200, json=self.answer(self.shown or self.head, self.base)
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    def adapter(self):
        return _mocked(self.kind, self.handler)

    def connector(self):
        return _connector(self.kind, self.config)

    def where(self):
        """The repository the pin names: the connector's, as configured."""
        return {
            key: value
            for key, value in self.config.items()
            if key not in {"edition", "organization"}
        }


@pytest.mark.parametrize("case", MERGES, ids=MERGE_IDS)
async def test_a_merge_sends_the_head_commit_read_for_its_approval(case):
    repository = _Repository(case)
    adapter, connector = repository.adapter(), repository.connector()

    pinned = await adapter.pin(repository.action, connector, AUTH, repository.arguments)
    assert pinned.ok, pinned.error
    # The head commit, the base branch and the repository, as the approval
    # card shows them (M1-152, M1-192).
    assert pinned.data == {
        **repository.where(),
        repository.pinned: "c0ffee1",
        "base_branch": "main",
    }

    asked = {**repository.arguments, **pinned.data}
    result = await adapter.safe_invoke(repository.action, connector, AUTH, asked)
    assert result.ok, result.error
    (merge,) = repository.merges
    if repository.provider_checks or repository.kind == "azure_devops":
        # The request carries the commit the approval card showed.
        assert repository.sent_pin(_body(merge)) == asked[repository.pinned]


@pytest.mark.parametrize("case", MERGES, ids=MERGE_IDS)
async def test_a_commit_pushed_after_the_approval_fails_the_merge(case):
    repository = _Repository(case)
    adapter, connector = repository.adapter(), repository.connector()
    pinned = await adapter.pin(repository.action, connector, AUTH, repository.arguments)
    asked = {**repository.arguments, **pinned.data}

    repository.head = "beef002"
    result = await adapter.safe_invoke(repository.action, connector, AUTH, asked)

    assert not result.ok
    if repository.provider_checks:
        # Sent with the approved commit, refused by the provider.
        (merge,) = repository.merges
        assert repository.sent_pin(_body(merge)) == "c0ffee1"
    else:
        # Read again by the adapter: nothing was merged.
        assert repository.merges == []
        assert "c0ffee1" in result.error and "beef002" in result.error


async def test_a_data_center_merge_sends_the_version_it_read():
    """Bitbucket Data Center refuses a merge whose pull request version is
    stale, which also covers a push between the adapter's read and the
    merge (Cloud has no such check: a known limit)."""
    repository = _Repository(next(c for c in MERGES if c[3].get("edition")))
    adapter, connector = repository.adapter(), repository.connector()
    pinned = await adapter.pin(repository.action, connector, AUTH, repository.arguments)
    asked = {**repository.arguments, **pinned.data}

    assert (await adapter.safe_invoke(repository.action, connector, AUTH, asked)).ok
    assert repository.merges[-1].url.params["version"] == "3"

    repository.head, repository.shown = "beef002", "c0ffee1"
    result = await adapter.safe_invoke(repository.action, connector, AUTH, asked)
    assert not result.ok and "409" in result.error
    assert repository.merges[-1].url.params["version"] == "3"


@pytest.mark.parametrize(
    ("given", "same"),
    [
        ("c0ffee1a2b3c", True),
        ("C0FFEE1A2B3C" + "4" * 28, True),
        ("c0ffee1a2b3d" + "4" * 28, False),
        ("c0ffee", False),
    ],
)
def test_a_bitbucket_cloud_commit_matches_its_full_hash(given, same):
    adapter = get_adapter("bitbucket")
    assert adapter.same_pin("source_commit", given, "c0ffee1a2b3c") is same


@pytest.mark.parametrize("case", MERGES, ids=MERGE_IDS)
async def test_a_merge_without_the_commit_read_for_its_approval_is_refused(case):
    repository = _Repository(case)
    result = await repository.adapter().safe_invoke(
        repository.action, repository.connector(), AUTH, repository.arguments
    )
    assert not result.ok
    assert "read when the approval was asked" in result.error
    assert repository.merges == []


# ─── The whole path: gate, approval request, call ───────────────────────────


@pytest.fixture
async def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "approval-pin-test-secret")

    async def emit(db, org, users, **fields):
        return None

    monkeypatch.setattr("backend.approvals.service.emit_to_users", emit)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'pins.db').as_posix()}"
    )
    await initialize_sqlite_schema(engine)
    made = async_sessionmaker(engine, expire_on_commit=False)
    yield made
    await engine.dispose()


async def _github_session(factory, monkeypatch, repository):
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Pins", slug="pins"))
        await db.flush()
        session = await SessionRepo.create(db, org_id, tier=1)
        await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="github",
            name="GitHub",
            base_url="https://api.github.com",
            auth_type="pat",
            auth={"token": "fixture-token"},
            config={"owner": "acme", "repo": "api"},
            is_enabled=True,
        )
        await db.commit()
    monkeypatch.setitem(_ADAPTERS, "github", repository.adapter())
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    tool = next(
        d.name
        for d in runtime.descriptors
        if d.capability.action == "merge_pull_request"
    )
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
    gate = _build_tier_gate(1, skill, service)
    return org_id, session, runtime, tool, gate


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


@pytest.mark.parametrize("moved", [False, True])
async def test_the_approved_merge_is_the_merge_the_request_showed(
    factory, monkeypatch, moved
):
    repository = _Repository(MERGES[0])
    org_id, session, runtime, tool, gate = await _github_session(
        factory, monkeypatch, repository
    )
    action = {
        "tool_name": tool,
        "tool_parameters": {"pull_number": 7},
        "justification": "Ship the fix",
    }

    update, request = await asyncio.gather(
        gate({"session_id": str(session.id), "plan": [action]}),
        _approve_once_asked(factory, org_id),
    )

    # The request the operator saw names the head commit read before asking.
    assert request.action["tool_parameters"] == {
        "pull_number": 7,
        "owner": "acme",
        "repo": "api",
        "sha": "c0ffee1",
        "base_branch": "main",
    }
    (approved,) = update["approved_actions"]
    assert approved["tool_parameters"] == request.action["tool_parameters"]

    if moved:
        repository.head = "beef002"
    result = await runtime.call_tool(None, tool, approved["tool_parameters"])
    (merge,) = repository.merges
    assert _body(merge)["sha"] == "c0ffee1"
    assert result.isError is moved


async def test_an_unreadable_target_is_blocked_and_nobody_is_asked(
    factory, monkeypatch
):
    repository = _Repository(MERGES[0])
    repository.answer = lambda head: {"head": {}}
    org_id, session, _, tool, gate = await _github_session(
        factory, monkeypatch, repository
    )

    update = await gate(
        {
            "session_id": str(session.id),
            "plan": [{"tool_name": tool, "tool_parameters": {"pull_number": 7}}],
        }
    )

    assert update["approved_actions"] == []
    (blocked,) = update["blocked_actions"]
    assert "could not be read" in blocked["block_reason"]
    async with factory() as db:
        assert (await db.execute(select(ApprovalRequest))).scalars().all() == []


async def test_a_commit_the_model_named_that_is_not_the_head_is_not_asked(
    factory, monkeypatch
):
    repository = _Repository(MERGES[0])
    org_id, _, runtime, tool, _ = await _github_session(
        factory, monkeypatch, repository
    )
    with pytest.raises(ApprovalNotAsked, match="beef002"):
        await runtime.pin_action(
            {
                "tool_name": tool,
                "tool_parameters": {"pull_number": 7, "sha": "beef002"},
            }
        )


async def test_an_action_of_another_tool_source_is_asked_as_it_was(
    factory, monkeypatch
):
    repository = _Repository(MERGES[0])
    _, _, runtime, _, _ = await _github_session(factory, monkeypatch, repository)
    action = {"tool_name": "restart_pod", "tool_parameters": {"pod": "a"}}
    assert await runtime.pin_action(action) is action
    assert repository.merges == []


@pytest.mark.parametrize("empty", ["", "   "])
async def test_an_empty_pinned_value_is_left_out_and_the_read_value_used(
    factory, monkeypatch, empty
):
    repository = _Repository(MERGES[0])
    _, _, runtime, tool, _ = await _github_session(factory, monkeypatch, repository)
    pinned = await runtime.pin_action(
        {"tool_name": tool, "tool_parameters": {"pull_number": 7, "sha": empty}}
    )
    assert pinned["tool_parameters"] == {
        "pull_number": 7,
        "owner": "acme",
        "repo": "api",
        "sha": "c0ffee1",
        "base_branch": "main",
    }


async def test_a_call_that_does_not_fit_a_pinned_action_says_so(factory, monkeypatch):
    repository = _Repository(MERGES[0])
    _, _, runtime, tool, _ = await _github_session(factory, monkeypatch, repository)
    with pytest.raises(ApprovalNotAsked) as raised:
        await runtime.pin_action(
            {"tool_name": tool, "tool_parameters": {"pull_number": 7, "colour": "red"}}
        )
    assert "does not fit the action" in str(raised.value)
    assert "could not be read" not in str(raised.value)


async def test_unreadable_credentials_block_only_the_pinned_action(
    factory, monkeypatch
):
    """The reviewer's case: a Tier 1 plan with a Jira create_issue (no
    target to read) and a merge, on connectors whose stored credentials
    cannot be decrypted. The session goes on: the create is asked as on
    main, and its credentials are not touched before asking; the merge is
    blocked with a reason that holds no secret."""
    repository = _Repository(MERGES[0])
    org_id, session, _, _, _ = await _github_session(factory, monkeypatch, repository)
    async with factory() as db:
        await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="jira",
            name="Jira",
            base_url="https://acme.atlassian.net",
            auth_type="basic",
            auth={"email": "a@example.test", "api_token": "fixture-token"},
            config={"project_key": "OPS"},
            is_enabled=True,
        )
        await db.execute(
            update(IntegrationConnector).values(auth_encrypted="not-a-ciphertext")
        )
        await db.commit()
    decrypted: list[str] = []
    real_decrypt = IntegrationConnectorRepo.decrypt_auth

    def counting(row):
        decrypted.append(row.kind)
        return real_decrypt(row)

    monkeypatch.setattr(
        IntegrationConnectorRepo, "decrypt_auth", staticmethod(counting)
    )
    runtime = await IntegrationToolRuntime.create(factory, org_id)
    by_action = {d.capability.action: d.name for d in runtime.descriptors}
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
    gate = _build_tier_gate(1, skill, service)
    create = {"tool_name": by_action["create_issue"], "tool_parameters": {}}
    merge = {
        "tool_name": by_action["merge_pull_request"],
        "tool_parameters": {"pull_number": 7},
    }

    update_, _ = await asyncio.gather(
        gate({"session_id": str(session.id), "plan": [create, merge]}),
        _approve_once_asked(factory, org_id),
    )

    assert [a["tool_name"] for a in update_["approved_actions"]] == [
        create["tool_name"]
    ]
    (blocked,) = update_["blocked_actions"]
    assert blocked["tool_name"] == merge["tool_name"]
    assert "credentials could not be read" in blocked["block_reason"]
    assert "not-a-ciphertext" not in blocked["block_reason"]
    assert decrypted == ["github"]
    async with factory() as db:
        assert len((await db.execute(select(ApprovalRequest))).scalars().all()) == 1


async def test_a_workflow_step_request_shows_one_parameter_set_the_one_that_runs(
    factory, monkeypatch, tmp_path
):
    repository = _Repository(MERGES[0])
    org_id, session, runtime, tool, _ = await _github_session(
        factory, monkeypatch, repository
    )
    base = loads(
        '---\nversion: "1"\nenvironment: t\noperations: []\n---\n'
        "## Workflow\n```yaml\nsteps:\n  - id: merge\n"
        f"    description: Merge the fix\n    tool: {tool}\n"
        "    inputs:\n      pull_number: 7\n```\n"
    )
    service = ApprovalService(
        factory,
        org_id=org_id,
        poll_interval_seconds=0.02,
        pin_action=runtime.pin_action,
    )
    executor = WorkflowExecutor(
        mcp_session=object(),
        skill_def=merge_integration_skill(base, runtime.descriptors),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        tier=1,
        approval_service=service,
        tool_caller=runtime.call_tool,
    )

    result, request = await asyncio.gather(
        executor.execute(session_id=str(session.id), incident={}),
        _approve_once_asked(factory, org_id),
    )

    assert "inputs" not in request.action
    assert request.action["tool_parameters"] == {
        "pull_number": 7,
        "owner": "acme",
        "repo": "api",
        "sha": "c0ffee1",
        "base_branch": "main",
    }
    assert [o.status for o in result.outcomes] == ["completed"]
    (merge,) = repository.merges
    assert _body(merge)["sha"] == "c0ffee1"


class _ApprovesWithPin:
    """An approval service whose stored request holds a parameter the plan
    did not, as one with a target read before asking does."""

    def __init__(self) -> None:
        self.asked: list[dict] = []

    async def request_and_wait(self, *, action, **_):
        self.asked.append(action)
        stored = {
            **action,
            "tool_parameters": {**action["tool_parameters"], "pinned": "uid-1"},
        }
        return ApprovalResolution(
            request=SimpleNamespace(
                id=uuid.uuid4(),
                status="approved",
                action=stored,
                expires_at=SimpleNamespace(isoformat=lambda: "2026-12-05T00:00:00"),
            )
        )


async def test_the_gate_runs_the_parameters_the_request_holds():
    gate = _build_tier_gate(1, loads(SKILL_T1), _ApprovesWithPin())
    update = await gate(
        {
            "session_id": str(uuid.uuid4()),
            "plan": [{"tool_name": "restart_pod", "tool_parameters": {"pod": "a"}}],
        }
    )
    (approved,) = update["approved_actions"]
    assert approved["tool_parameters"] == {"pod": "a", "pinned": "uid-1"}


async def test_a_workflow_step_runs_the_parameters_the_request_holds(tmp_path):
    calls: list[tuple[str, dict]] = []

    async def caller(_session, tool_name, params):
        calls.append((tool_name, params))
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    executor = WorkflowExecutor(
        mcp_session=object(),
        skill_def=loads(SKILL_T1 + WORKFLOW_T1),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        tier=1,
        approval_service=_ApprovesWithPin(),
        tool_caller=caller,
    )
    await executor.execute(session_id=str(uuid.uuid4()), incident={})
    assert ("restart_pod", {"pod": "ratings-1", "pinned": "uid-1"}) in calls


# ─── Customer-facing actions: destructive, always asked, quiet ──────────────


# The actions known to reach people outside the team, written down here and
# not read from the flags under test, each with the reason.
REACHES_OUTSIDE = {
    # Posts on the public status page; with notifications, emails and texts
    # every subscriber.
    ("statuspage", "create_incident"),
    # Posts an update (or the close) of that public incident; with
    # notifications, emails and texts every subscriber (M1-195).
    ("statuspage", "update_incident"),
    # Shown to the customer of a Jira Service Management request, who may be
    # emailed (M1-195).
    ("jira", "public_comment_issue"),
    # A public comment emails the ticket's requester.
    ("zendesk", "public_comment_ticket"),
    # A public note is shown to the requester.
    ("freshservice", "public_comment_ticket"),
    # The requester is an email the call names; Freshservice adds an unknown
    # one as a contact and its notification rules may email them.
    ("freshservice", "create_ticket"),
}
# Looked at and left off, with the reason: Jira comment_issue is sent as an
# internal comment (see the test below); Zendesk create_ticket names no
# requester (the API user is it); Zendesk and Freshservice update_ticket
# take no comment field.


def test_no_action_that_reaches_outside_the_team_is_below_destructive():
    for kind, action in REACHES_OUTSIDE:
        capability = next(
            c for c in get_adapter(kind).capabilities if c.action == action
        )
        assert capability.classification == "destructive", (kind, action)
        assert capability.mutating and capability.always_requires_approval
        assert capability.customer_facing
    flagged = {
        (kind, c.action)
        for kind in KINDS
        if get_adapter(kind)
        for c in get_adapter(kind).capabilities
        if c.customer_facing
    }
    assert flagged == REACHES_OUTSIDE


def test_the_flags_are_aligned_across_kinds():
    for kind in KINDS:
        adapter = get_adapter(kind)
        for capability in adapter.capabilities if adapter else ():
            if capability.classification == "destructive":
                # FW-22, IA-26: destructive always asks.
                assert capability.always_requires_approval, (kind, capability)
            if capability.mutating:
                assert capability.classification != "safe", (kind, capability)


async def test_a_jira_comment_is_internal_on_a_service_management_request():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"id": "1"})

    adapter = _mocked("jira", handler)
    connector = _connector("jira", {"edition": "cloud"}, "https://acme.atlassian.net")
    result = await adapter.safe_invoke(
        "comment_issue", connector, AUTH, {"issue_key": "OPS-1", "body": "Looking"}
    )
    assert result.ok, result.error
    assert _body(seen[-1])["properties"] == [
        {"key": "sd.public.comment", "value": {"internal": True}}
    ]


@pytest.mark.parametrize(
    ("kind", "action"),
    [
        ("jenkins", "trigger_build"),
        ("circleci", "trigger_pipeline"),
        ("azure_pipelines", "run_pipeline"),
        ("kubernetes", "restart_deployment"),
        ("kubernetes", "delete_pod"),
    ],
)
def test_runs_against_live_systems_always_ask(kind, action):
    """CI triggers and Kubernetes remediation ask like Terraform, Argo CD and
    Ansible launches do (CI-23, IA-26)."""
    capability = next(c for c in get_adapter(kind).capabilities if c.action == action)
    assert capability.mutating and capability.always_requires_approval


async def test_a_status_page_post_is_quiet_and_on_the_configured_page():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201, json={"id": "incident-1"})

    adapter = _mocked("statuspage", handler)
    connector = _connector("statuspage", {"page_id": "page-1"})
    result = await adapter.safe_invoke(
        "create_incident", connector, AUTH, {"name": "Checkout", "body": "Looking."}
    )
    assert result.ok
    assert _body(seen[-1])["incident"]["deliver_notifications"] is False
    assert seen[-1].url.path.endswith("/pages/page-1/incidents")

    refused = await adapter.safe_invoke(
        "create_incident",
        connector,
        AUTH,
        {"name": "Checkout", "body": "Looking.", "page_id": "page-2"},
    )
    assert not refused.ok and "page-1" in refused.error
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("kind", "quiet", "loud", "read"),
    [
        (
            "zendesk",
            {"body": "x", "public": False},
            {"body": "x", "public": True},
            lambda body: body["ticket"]["comment"],
        ),
        (
            "freshservice",
            {"body": "x", "private": True},
            {"body": "x", "private": False},
            lambda body: body,
        ),
    ],
)
async def test_a_ticket_comment_is_private_and_a_public_one_is_its_own_action(
    kind, quiet, loud, read
):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ticket": {"id": 5}, "note": {"id": 6}})

    adapter = _mocked(kind, handler)
    connector = _connector(kind)
    arguments = {"ticket_id": 5, "body": "x"}
    assert (await adapter.safe_invoke("comment_ticket", connector, AUTH, arguments)).ok
    assert read(_body(seen[-1])) == quiet
    assert (
        await adapter.safe_invoke("public_comment_ticket", connector, AUTH, arguments)
    ).ok
    assert read(_body(seen[-1])) == loud
    # The private note takes no switch that would make it public.
    refused = await adapter.safe_invoke(
        "comment_ticket",
        connector,
        AUTH,
        {**arguments, "public" if kind == "zendesk" else "private": True},
    )
    assert not refused.ok and len(seen) == 2


# ─── Fields objects and ServiceNow tables are allow-listed ──────────────────


@pytest.mark.parametrize(
    ("kind", "action", "arguments", "refused", "allowed"),
    [
        (
            "zendesk",
            "update_ticket",
            {"ticket_id": 5},
            {"comment": {"body": "Hi", "public": True}},
            {"status": "pending"},
        ),
        (
            "zendesk",
            "update_ticket",
            {"ticket_id": 5},
            {"tags": []},
            {"priority": "high"},
        ),
        (
            "freshservice",
            "update_ticket",
            {"ticket_id": 5},
            {"description": "x"},
            {"status": 3},
        ),
        (
            "asana",
            "update_task",
            {"task_id": "12"},
            {"projects": []},
            {"completed": True},
        ),
        (
            "linear",
            "update_issue",
            {"issue_id": "OPS-1"},
            {"trashed": True},
            {"title": "x"},
        ),
        (
            "servicenow",
            "update_record",
            {"sys_id": "abc"},
            {"comments": "Seen by the caller"},
            {"work_notes": "Internal"},
        ),
        # On Hold needs a reason on the stock incident table.
        (
            "servicenow",
            "update_record",
            {"sys_id": "abc"},
            {"caller_id": "someone"},
            {"state": "3", "hold_reason": "1", "cmdb_ci": "db-1"},
        ),
        (
            "servicenow",
            "create_record",
            {},
            {"comments": "Seen by the caller"},
            {"short_description": "x", "category": "database"},
        ),
        (
            "freshservice",
            "update_ticket",
            {"ticket_id": 5},
            {"tags": ["a"]},
            {"category": "Hardware", "custom_fields": {"impact_area": "eu"}},
        ),
        (
            "zendesk",
            "update_ticket",
            {"ticket_id": 5},
            {"requester_id": 9},
            {"custom_fields": [{"id": 1, "value": "x"}]},
        ),
        (
            "azure_devops",
            "update_work_item",
            {"work_item_id": 8},
            {"System.Tags": "a"},
            {"System.State": "Active"},
        ),
    ],
)
async def test_an_update_changes_only_the_fields_its_kind_allows(
    kind, action, arguments, refused, allowed
):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "ticket": {},
                "data": {"issueUpdate": {"success": True, "issue": {}}},
                "result": {},
            },
        )

    adapter = _mocked(kind, handler)
    connector = _connector(kind, {"organization": "acme", "project": "Ops"})
    result = await adapter.safe_invoke(
        action, connector, AUTH, {**arguments, "fields": refused}
    )
    assert not result.ok and next(iter(refused)) in result.error
    assert seen == []
    result = await adapter.safe_invoke(
        action, connector, AUTH, {**arguments, "fields": allowed}
    )
    assert result.ok, result.error
    assert len(seen) == 1

    # An admin, not the model, lets the connector change more fields.
    wider = _connector(
        kind,
        {
            "organization": "acme",
            "project": "Ops",
            "updatable_fields": f" {next(iter(refused))}, u_other ",
        },
    )
    result = await adapter.safe_invoke(
        action, wider, AUTH, {**arguments, "fields": refused}
    )
    assert result.ok, result.error
    assert len(seen) == 2


def test_each_kind_with_a_fields_update_has_the_admin_setting():
    from backend.integrations.registry import config_fields

    for kind in (
        "zendesk",
        "freshservice",
        "asana",
        "linear",
        "servicenow",
        "azure_devops",
    ):
        assert "updatable_fields" in {f.name for f in config_fields(kind)}, kind
    assert "replacing_owner_kinds" in {f.name for f in config_fields("kubernetes")}


async def test_servicenow_uses_only_the_tables_its_connector_allows():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"result": {"sys_id": "abc"}})

    adapter = _mocked("servicenow", handler)
    plain = _connector("servicenow")
    refused = await adapter.safe_invoke(
        "get_record", plain, AUTH, {"sys_id": "abc", "table": "sys_user"}
    )
    assert not refused.ok and "sys_user" in refused.error and seen == []
    assert (await adapter.safe_invoke("get_record", plain, AUTH, {"sys_id": "abc"})).ok
    assert seen[-1].url.path.endswith("/api/now/table/incident/abc")

    wider = _connector("servicenow", {"allowed_tables": "problem, change_request"})
    for action, arguments in (
        ("get_record", {"sys_id": "abc"}),
        ("create_record", {"fields": {"short_description": "x"}}),
        ("update_record", {"sys_id": "abc", "fields": {"state": "2"}}),
    ):
        assert (
            await adapter.safe_invoke(
                action, wider, AUTH, {**arguments, "table": "problem"}
            )
        ).ok
        assert "/api/now/table/problem" in seen[-1].url.path
        refused = await adapter.safe_invoke(
            action, wider, AUTH, {**arguments, "table": "sys_user"}
        )
        assert not refused.ok


# ─── Ansible: a launch the template would partly ignore is refused ──────────


def _controller(prompts, survey=(), survey_status=200):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        path = request.url.path
        if path.endswith("/launch/") and request.method == "GET":
            return httpx.Response(200, json=prompts)
        if path.endswith("/survey_spec/"):
            return httpx.Response(
                survey_status,
                json={"spec": [{"variable": name} for name in survey]}
                if survey_status == 200
                else {"detail": "You do not have permission."},
            )
        if path.endswith("/launch/") and request.method == "POST":
            return httpx.Response(201, json={"job": 19, "ignored_fields": {}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    adapter = _mocked("ansible", handler)
    return adapter, _connector("ansible"), seen


def _launched(seen):
    return [r for r in seen if r.method == "POST"]


async def test_a_limit_the_template_does_not_prompt_for_is_refused():
    adapter, connector, seen = _controller({"ask_limit_on_launch": False})
    result = await adapter.safe_invoke(
        "launch", connector, AUTH, {"template_id": 4, "limit": "web01"}
    )
    assert not result.ok and "limit" in result.error
    assert _launched(seen) == []


async def test_a_launch_the_template_would_ignore_is_not_put_to_anyone():
    """The prompts are read when the approval is asked (pin_launch), so no
    operator approves a launch that will be refused."""
    adapter, connector, seen = _controller({"ask_limit_on_launch": False})
    pinned = await adapter.pin(
        "launch", connector, AUTH, {"template_id": 4, "limit": "web01"}
    )
    assert not pinned.ok and "limit" in pinned.error
    assert _launched(seen) == []
    adapter, connector, seen = _controller({"ask_limit_on_launch": True})
    pinned = await adapter.pin(
        "launch", connector, AUTH, {"template_id": 4, "limit": "web01"}
    )
    assert pinned.ok and pinned.data == {}


@pytest.mark.parametrize("status", [403, 404])
async def test_a_survey_that_cannot_be_read_refuses_the_variables_clearly(status):
    adapter, connector, seen = _controller(
        {"survey_enabled": True}, survey_status=status
    )
    result = await adapter.safe_invoke(
        "launch", connector, AUTH, {"template_id": 4, "extra_vars": {"release": "1"}}
    )
    assert not result.ok
    assert "survey could not be read" in result.error and str(status) in result.error
    assert _launched(seen) == []


async def test_a_limit_the_template_prompts_for_is_sent_as_approved():
    adapter, connector, seen = _controller({"ask_limit_on_launch": True})
    result = await adapter.safe_invoke(
        "launch", connector, AUTH, {"template_id": 4, "limit": "web01"}
    )
    assert result.ok, result.error
    (launch,) = _launched(seen)
    assert _body(launch) == {"limit": "web01"}


@pytest.mark.parametrize(
    ("prompts", "survey", "extra_vars", "launches"),
    [
        ({"ask_variables_on_launch": True}, (), {"release": "1"}, True),
        ({"survey_enabled": True}, ("release",), {"release": "1"}, True),
        ({"survey_enabled": True}, ("release",), '{"release": "1"}', True),
        ({"survey_enabled": True}, ("release",), {"release": "1", "x": 2}, False),
        ({"survey_enabled": True}, ("release",), "release: 1", False),
        ({}, (), {"release": "1"}, False),
    ],
)
async def test_variables_reach_the_job_only_where_the_template_takes_them(
    prompts, survey, extra_vars, launches
):
    adapter, connector, seen = _controller(prompts, survey)
    result = await adapter.safe_invoke(
        "launch", connector, AUTH, {"template_id": 4, "extra_vars": extra_vars}
    )
    assert result.ok is launches, result.error
    assert bool(_launched(seen)) is launches


async def test_a_launch_without_fields_reads_nothing_first():
    adapter, connector, seen = _controller({})
    assert (await adapter.safe_invoke("launch", connector, AUTH, {"template_id": 4})).ok
    assert [r.method for r in seen] == ["POST"]


# ─── Terraform: the apply is pinned to the run the approver saw ─────────────


class _Terraform:
    def __init__(self):
        self.workspace = "ws-1"
        self.organization = "acme"
        self.confirmable = True
        self.seen: list[httpx.Request] = []

    def handler(self, request):
        self.seen.append(request)
        path = request.url.path
        if path.endswith("/runs/run-9") and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "run-9",
                        "attributes": {
                            "status": "planned" if self.confirmable else "applied",
                            "actions": {"is-confirmable": self.confirmable},
                        },
                        "relationships": {
                            "workspace": {"data": {"id": self.workspace}}
                        },
                    }
                },
            )
        if path.endswith(f"/workspaces/{self.workspace}"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "relationships": {
                            "organization": {"data": {"id": self.organization}}
                        }
                    }
                },
            )
        if path.endswith("/runs/run-9/actions/apply"):
            return httpx.Response(202)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    def applies(self):
        return [r for r in self.seen if r.url.path.endswith("/actions/apply")]


async def test_an_apply_runs_the_run_of_the_workspace_the_approval_named():
    terraform = _Terraform()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", {"organization": "acme"})
    pinned = await adapter.pin("apply", connector, AUTH, {"run_id": "run-9"})
    assert pinned.data == {"run_workspace_id": "ws-1", "run_workspace_name": None}

    result = await adapter.safe_invoke(
        "apply", connector, AUTH, {"run_id": "run-9", **pinned.data}
    )
    assert result.ok, result.error
    # Terraform queues the apply; the result does not say it applied.
    assert result.data["apply_queued"] is True and "applied" not in result.data
    assert len(terraform.applies()) == 1


async def test_a_run_of_another_organization_is_not_put_to_anyone():
    terraform = _Terraform()
    terraform.organization = "someone-else"
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", {"organization": "acme"})
    pinned = await adapter.pin("apply", connector, AUTH, {"run_id": "run-9"})
    assert not pinned.ok and "someone-else" in pinned.error


@pytest.mark.parametrize("change", ["workspace", "confirmable"])
async def test_a_run_that_changed_after_the_approval_is_not_applied(change):
    terraform = _Terraform()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", {"organization": "acme"})
    pinned = await adapter.pin("apply", connector, AUTH, {"run_id": "run-9"})
    if change == "workspace":
        terraform.workspace = "ws-2"
    else:
        terraform.confirmable = False

    result = await adapter.safe_invoke(
        "apply", connector, AUTH, {"run_id": "run-9", **pinned.data}
    )
    assert not result.ok
    assert terraform.applies() == []


async def test_an_apply_without_the_run_read_for_its_approval_is_refused():
    terraform = _Terraform()
    adapter = _mocked("terraform_cloud", terraform.handler)
    connector = _connector("terraform_cloud", {"organization": "acme"})
    result = await adapter.safe_invoke("apply", connector, AUTH, {"run_id": "run-9"})
    assert not result.ok and terraform.seen == []


# ─── delete_pod: pinned to the pod's UID, refused for a pod nobody replaces ─


def _cluster(owners, uid="uid-1", config=None):
    state = {"uid": uid}
    deletes: list[httpx.Request] = []

    def handler(request):
        path = request.url.path
        if request.method == "GET" and path.endswith("/pods/ratings-1"):
            return httpx.Response(
                200,
                json={
                    "metadata": {
                        "name": "ratings-1",
                        "uid": state["uid"],
                        "ownerReferences": owners,
                    },
                    # The API server's default; the approval shows it (M1-192).
                    "spec": {"terminationGracePeriodSeconds": 30},
                },
            )
        if request.method == "DELETE" and path.endswith("/pods/ratings-1"):
            deletes.append(request)
            sent = _body(request).get("preconditions", {}).get("uid")
            if sent != state["uid"]:
                return httpx.Response(409, json={"message": "Precondition failed"})
            return httpx.Response(200, json={"status": "Success"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    adapter = _mocked("kubernetes", handler)
    connector = _connector("kubernetes", {"namespace": "shop", **(config or {})})
    return adapter, connector, state, deletes


# As the API server writes it: a built-in owner matches in its own API
# group only (M1-202).
REPLICA = [
    {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "name": "ratings-7d9",
        "controller": True,
    }
]


@pytest.mark.parametrize("recreated", [False, True])
async def test_delete_pod_sends_the_uid_its_approval_showed(recreated):
    adapter, connector, state, deletes = _cluster(REPLICA)
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.data == {
        "namespace": "shop",
        "uid": "uid-1",
        "grace_period_seconds": 30,
    }
    if recreated:
        # Another pod took the name between the approval and the call.
        state["uid"] = "uid-2"

    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {"pod": "ratings-1", **pinned.data}
    )
    (delete,) = deletes
    assert _body(delete)["preconditions"] == {"uid": "uid-1"}
    assert result.ok is not recreated


@pytest.mark.parametrize(
    ("owners", "named"),
    [
        ([], "has no controller"),
        ([{"kind": "Job", "name": "backup", "controller": True}], "Job 'backup'"),
        ([{"kind": "ReplicaSet", "name": "x", "controller": False}], "no controller"),
    ],
)
async def test_a_pod_no_controller_will_replace_is_not_put_to_anyone(owners, named):
    adapter, connector, _, deletes = _cluster(owners)
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok and named in pinned.error
    assert deletes == []


OPERATOR = [{"kind": "Cluster", "name": "pg-main", "controller": True}]


async def test_an_operators_pod_is_refused_without_a_false_claim():
    """OpsMender does not know whether an operator's controller replaces
    its pods: the refusal says so, and does not say the pod is gone for
    good."""
    adapter, connector, _, deletes = _cluster(OPERATOR)
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok
    assert "does not know whether the kind Cluster replaces" in pinned.error
    assert "for good" not in pinned.error
    assert deletes == []


async def test_an_admin_names_the_owners_that_replace_their_pods():
    adapter, connector, _, deletes = _cluster(
        OPERATOR, config={"replacing_owner_kinds": "StrimziPodSet, Cluster"}
    )
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok and pinned.data == {
        "namespace": "shop",
        "uid": "uid-1",
        "grace_period_seconds": 30,
    }
    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {"pod": "ratings-1", **pinned.data}
    )
    assert result.ok and len(deletes) == 1
