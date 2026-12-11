"""M1-192 (E-06): the remaining approval remedies of M1-152.

A force delete is refused and the approval shows the grace period the
delete uses; a restart of a paused deployment is refused before anyone is
asked and again at the call; an Azure DevOps completion reports what Azure
did, and sends only the merge strategy the approval showed; Bitbucket's
file read takes the repository's default branch; a merge is pinned to the
base branch the approver saw; the chat approvals list shows the pinned
target; a ticket update that solves the ticket is marked customer-facing;
an owner kind is matched with its API group when one is given.

Every provider is a mock transport; nothing is sent anywhere.
"""

from __future__ import annotations

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select

from backend.agent.nodes import _build_tier_gate
from backend.approvals import ApprovalNotAsked
from backend.approvals.service import ApprovalService
from backend.bots.dispatcher import _format_approval_list
from backend.db.models import ApprovalRequest, Organization
from backend.db.repos import IntegrationConnectorRepo, SessionRepo
from backend.integrations.registry import _ADAPTERS
from backend.integrations.tools import IntegrationToolRuntime, merge_integration_skill
from backend.skills.parser import SkillDefinition
from tests import test_approval_shows_what_runs as pins
from tests.test_approval_shows_what_runs import (
    AUTH,
    MERGE_IDS,
    MERGES,
    _approve_once_asked,
    _body,
    _connector,
    _mocked,
    _Repository,
)

# The SQLite database fixture of the M1-152 tests.
factory = pins.factory


# ─── delete_pod: no force delete, and the grace period is shown ─────────────


def _cluster(spec=None, owners=None, config=None):
    deletes: list[httpx.Request] = []

    def handler(request):
        if request.method == "GET" and request.url.path.endswith("/pods/ratings-1"):
            return httpx.Response(
                200,
                json={
                    "metadata": {
                        "name": "ratings-1",
                        "uid": "uid-1",
                        "ownerReferences": owners
                        if owners is not None
                        else [
                            {
                                "apiVersion": "apps/v1",
                                "kind": "ReplicaSet",
                                "name": "ratings-7d9",
                                "controller": True,
                            }
                        ],
                    },
                    # The API server defaults a pod's grace period to 30.
                    "spec": {"terminationGracePeriodSeconds": 30}
                    if spec is None
                    else spec,
                },
            )
        if request.method == "DELETE":
            deletes.append(request)
            return httpx.Response(200, json={"status": "Success"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    adapter = _mocked("kubernetes", handler)
    connector = _connector("kubernetes", {"namespace": "shop", **(config or {})})
    return adapter, connector, deletes


@pytest.mark.parametrize("seconds", [0, -5, "0"])
async def test_a_force_delete_is_refused_before_and_at_the_call(seconds):
    adapter, connector, deletes = _cluster()
    arguments = {"pod": "ratings-1", "grace_period_seconds": seconds}

    pinned = await adapter.pin("delete_pod", connector, AUTH, arguments)
    assert not pinned.ok and "force delete" in pinned.error

    # A call carrying a UID (as a request stored before the upgrade) is
    # refused too: main sent gracePeriodSeconds=0 for 0 and for -5.
    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {**arguments, "uid": "uid-1"}
    )
    assert not result.ok and "force delete" in result.error
    assert deletes == []


async def test_the_approval_shows_the_pods_own_grace_period_and_the_call_sends_it():
    adapter, connector, deletes = _cluster(spec={"terminationGracePeriodSeconds": 45})
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok, pinned.error
    assert pinned.data == {
        "namespace": "shop",
        "uid": "uid-1",
        "grace_period_seconds": 45,
    }

    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {"pod": "ratings-1", **pinned.data}
    )
    assert result.ok, result.error
    (delete,) = deletes
    assert delete.url.params["gracePeriodSeconds"] == "45"


async def test_a_grace_period_given_is_the_one_shown_and_sent():
    adapter, connector, deletes = _cluster(spec={"terminationGracePeriodSeconds": 45})
    arguments = {"pod": "ratings-1", "grace_period_seconds": 10}
    pinned = await adapter.pin("delete_pod", connector, AUTH, arguments)
    assert pinned.ok and "grace_period_seconds" not in pinned.data
    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {**arguments, **pinned.data}
    )
    assert result.ok
    assert deletes[0].url.params["gracePeriodSeconds"] == "10"


async def test_a_pod_whose_own_grace_period_is_zero_is_not_put_to_anyone():
    adapter, connector, deletes = _cluster(spec={"terminationGracePeriodSeconds": 0})
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok and "force delete" in pinned.error
    assert deletes == []


async def test_leaving_the_grace_period_out_stays_allowed():
    adapter, connector, deletes = _cluster()
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok and pinned.data["grace_period_seconds"] == 30
    assert (
        await adapter.safe_invoke(
            "delete_pod", connector, AUTH, {"pod": "ratings-1", **pinned.data}
        )
    ).ok
    assert deletes[0].url.params["gracePeriodSeconds"] == "30"


async def test_a_pod_that_reports_no_grace_period_is_not_put_to_anyone():
    adapter, connector, deletes = _cluster(spec={})
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok and "grace_period_seconds" in pinned.error
    assert deletes == []


async def test_a_delete_without_the_grace_period_read_for_its_approval_is_refused():
    """A request asked before the upgrade holds a UID and no grace period;
    sent as it is, a pod whose own grace period is 0 would be force
    deleted."""
    adapter, connector, deletes = _cluster(spec={"terminationGracePeriodSeconds": 0})
    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {"pod": "ratings-1", "uid": "uid-1"}
    )
    assert not result.ok and "read when the approval was asked" in result.error
    assert deletes == []


# ─── Owners that replace their pods: Kind or group/Kind ────────────────────


CNPG = [
    {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "name": "pg-main",
        "controller": True,
    }
]
OTHER = [{**CNPG[0], "apiVersion": "clusters.example.test/v2"}]


@pytest.mark.parametrize(
    ("setting", "owners", "allowed"),
    [
        ("postgresql.cnpg.io/Cluster", CNPG, True),
        ("postgresql.cnpg.io/Cluster", OTHER, False),
        (" Postgresql.CNPG.io/Cluster ,StrimziPodSet", CNPG, True),
        # A bare kind keeps matching that kind in any group, as before.
        ("Cluster", CNPG, True),
        ("Cluster", OTHER, True),
        ("postgresql.cnpg.io/Pooler", CNPG, False),
    ],
)
async def test_an_owner_kind_is_matched_with_its_api_group(setting, owners, allowed):
    adapter, connector, deletes = _cluster(
        owners=owners, config={"replacing_owner_kinds": setting}
    )
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok is allowed, pinned.error
    if not allowed:
        group = owners[0]["apiVersion"].rpartition("/")[0]
        assert f"{group}/Cluster" in pinned.error
    assert deletes == []


# ─── restart_deployment: a paused deployment is refused ────────────────────


class _Deployment:
    def __init__(self):
        self.uid = "uid-d1"
        self.paused = False
        # How many patches answer 409, as a write in between can make
        # Kubernetes do.
        self.conflicts = 0
        self.reads = 0
        self.patches: list[httpx.Request] = []

    def handler(self, request):
        if request.url.path.endswith("/deployments/ratings"):
            if request.method == "GET":
                self.reads += 1
                return httpx.Response(
                    200,
                    json={
                        "metadata": {
                            "name": "ratings",
                            "uid": self.uid,
                            "resourceVersion": "811",
                        },
                        "spec": {"paused": self.paused, "replicas": 2},
                    },
                )
            if request.method == "PATCH":
                self.patches.append(request)
                if self.conflicts:
                    self.conflicts -= 1
                    return httpx.Response(
                        409, json={"message": "the object has been modified"}
                    )
                return httpx.Response(200, json={"metadata": {"name": "ratings"}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    def adapter(self):
        return _mocked("kubernetes", self.handler)


async def test_a_paused_deployment_is_not_put_to_anyone():
    deployment = _Deployment()
    deployment.paused = True
    adapter = deployment.adapter()
    connector = _connector("kubernetes", {"namespace": "shop"})
    pinned = await adapter.pin(
        "restart_deployment", connector, AUTH, {"deployment": "ratings"}
    )
    assert not pinned.ok and "paused" in pinned.error
    assert deployment.patches == []


@pytest.mark.parametrize("change", [None, "paused", "recreated"])
async def test_a_restart_runs_on_the_deployment_the_approval_read(change):
    deployment = _Deployment()
    adapter = deployment.adapter()
    connector = _connector("kubernetes", {"namespace": "shop"})
    pinned = await adapter.pin(
        "restart_deployment", connector, AUTH, {"deployment": "ratings"}
    )
    assert pinned.ok, pinned.error
    assert pinned.data == {"namespace": "shop", "uid": "uid-d1"}
    if change == "paused":
        deployment.paused = True
    elif change == "recreated":
        deployment.uid = "uid-d2"

    result = await adapter.safe_invoke(
        "restart_deployment", connector, AUTH, {"deployment": "ratings", **pinned.data}
    )

    if change is None:
        assert result.ok, result.error
        (patch,) = deployment.patches
        # The API server refuses the patch for another object under the
        # name. No resourceVersion: a status write in between would make it
        # refuse an approved restart.
        assert _body(patch)["metadata"] == {"uid": "uid-d1"}
    else:
        assert not result.ok
        assert ("paused" if change == "paused" else "uid-d2") in result.error
        assert deployment.patches == []


async def test_a_restart_refused_once_by_a_write_in_between_is_checked_and_sent_again():
    deployment = _Deployment()
    deployment.conflicts = 1
    adapter = deployment.adapter()
    connector = _connector("kubernetes", {"namespace": "shop"})
    arguments = {"deployment": "ratings", "namespace": "shop", "uid": "uid-d1"}
    result = await adapter.safe_invoke("restart_deployment", connector, AUTH, arguments)
    assert result.ok, result.error
    # Read, refused, read and checked again, patched.
    assert deployment.reads == 2 and len(deployment.patches) == 2


async def test_a_restart_refused_twice_says_it_was_not_made():
    deployment = _Deployment()
    deployment.conflicts = 2
    result = await deployment.adapter().safe_invoke(
        "restart_deployment",
        _connector("kubernetes", {"namespace": "shop"}),
        AUTH,
        {"deployment": "ratings", "namespace": "shop", "uid": "uid-d1"},
    )
    assert not result.ok
    assert "kept changing" in result.error and "not restarted" in result.error
    assert len(deployment.patches) == 2


async def test_a_deployment_paused_between_a_refused_patch_and_the_retry_is_not_restarted():
    deployment = _Deployment()
    deployment.conflicts = 1
    real = deployment.handler

    def pause_after_refusal(request):
        answer = real(request)
        if answer.status_code == 409:
            deployment.paused = True
        return answer

    deployment.handler = pause_after_refusal
    adapter = deployment.adapter()
    result = await adapter.safe_invoke(
        "restart_deployment",
        _connector("kubernetes", {"namespace": "shop"}),
        AUTH,
        {"deployment": "ratings", "namespace": "shop", "uid": "uid-d1"},
    )
    assert not result.ok and "paused" in result.error
    assert len(deployment.patches) == 1


async def test_a_restart_without_the_deployment_read_for_its_approval_is_refused():
    deployment = _Deployment()
    result = await deployment.adapter().safe_invoke(
        "restart_deployment",
        _connector("kubernetes", {"namespace": "shop"}),
        AUTH,
        {"deployment": "ratings"},
    )
    assert not result.ok and "read when the approval was asked" in result.error
    assert deployment.patches == []


# ─── Azure DevOps: the real completion state and the strategy shown ────────


AZURE = {"organization": "acme", "project": "Ops", "repository": "api"}


class _AzurePull:
    """An Azure DevOps pull request whose completion answer a test sets."""

    def __init__(self, after_patch, after_read=None):
        self.after_patch = after_patch
        self.after_read = after_read
        self.completed = False
        self.patches: list[httpx.Request] = []

    def handler(self, request):
        if not request.url.path.endswith("/pullrequests/7"):
            raise AssertionError(f"unexpected request: {request.url}")
        if request.method == "PATCH":
            self.patches.append(request)
            self.completed = True
            return httpx.Response(200, json={"pullRequestId": 7, **self.after_patch})
        state = (
            self.after_read
            if self.completed and self.after_read is not None
            else {"status": "active"}
        )
        return httpx.Response(
            200,
            json={
                "pullRequestId": 7,
                "lastMergeSourceCommit": {"commitId": "c0ffee1"},
                "targetRefName": "refs/heads/main",
                **state,
            },
        )

    def adapter(self):
        return _mocked("azure_devops", self.handler)


async def _azure_merge(pull, **arguments):
    adapter, connector = pull.adapter(), _connector("azure_devops", AZURE)
    asked = {"pull_request_id": 7, **arguments}
    pinned = await adapter.pin("merge_pull_request", connector, AUTH, asked)
    assert pinned.ok, pinned.error
    result = await adapter.safe_invoke(
        "merge_pull_request", connector, AUTH, {**asked, **pinned.data}
    )
    return pinned, result


async def test_an_azure_completion_reads_merged_only_when_completed():
    pull = _AzurePull({"status": "completed", "mergeStatus": "succeeded"})
    _, result = await _azure_merge(pull)
    assert result.ok and result.data["merged"] is True


async def test_an_azure_completion_that_is_queued_says_so():
    pull = _AzurePull(
        {"status": "active", "mergeStatus": "queued"},
        {"status": "active", "mergeStatus": "queued"},
    )
    _, result = await _azure_merge(pull)
    # Accepted, not merged: main reported the update's answer as the merge.
    assert result.ok and result.data["merged"] is False
    assert result.data["completion_queued"] is True
    assert result.data["merge_status"] == "queued"
    assert "queued the completion" in result.data["detail"]


@pytest.mark.parametrize("merge_status", ["succeeded", "notSet", None])
async def test_an_azure_completion_neither_done_nor_queued_says_not_completed(
    merge_status,
):
    """The reviewer's probe: "succeeded" is the merge preview's state, and a
    required reviewer or a policy can still hold the completion."""
    after = {"status": "active"}
    if merge_status:
        after["mergeStatus"] = merge_status
    pull = _AzurePull({"status": "active", "mergeStatus": "queued"}, after)
    _, result = await _azure_merge(pull)
    assert result.ok and result.data["merged"] is False
    assert result.data["completion_queued"] is False
    assert "has not completed the pull request yet" in result.data["detail"]
    assert f"merge status {merge_status or 'not set'}" in result.data["detail"]
    assert "queued the completion" not in result.data["detail"]


@pytest.mark.parametrize("merge_status", ["conflicts", "rejectedByPolicy", "failure"])
async def test_an_azure_completion_refused_after_the_update_fails(merge_status):
    pull = _AzurePull(
        {"status": "active", "mergeStatus": "queued"},
        {
            "status": "active",
            "mergeStatus": merge_status,
            "mergeFailureMessage": "Policy: 2 reviewers required",
        },
    )
    _, result = await _azure_merge(pull)
    assert not result.ok
    assert merge_status in result.error and "2 reviewers required" in result.error


@pytest.mark.parametrize(
    ("arguments", "strategy"),
    [
        ({}, None),
        ({"squash": True}, "squash"),
        ({"merge_strategy": "rebase"}, "rebase"),
        ({"merge_strategy": "REBASEMERGE"}, "rebaseMerge"),
    ],
)
async def test_an_azure_merge_sends_only_the_strategy_its_approval_showed(
    arguments, strategy
):
    pull = _AzurePull({"status": "completed"})
    pinned, result = await _azure_merge(pull, **arguments)
    assert result.ok, result.error
    assert pinned.data.get("merge_strategy") == strategy
    (patch,) = pull.patches
    assert _body(patch)["completionOptions"].get("mergeStrategy") == strategy


@pytest.mark.parametrize(
    "arguments",
    [{"merge_strategy": "fastForward"}, {"squash": True, "merge_strategy": "rebase"}],
)
async def test_an_azure_strategy_that_is_not_one_is_not_put_to_anyone(arguments):
    pull = _AzurePull({"status": "completed"})
    pinned = await pull.adapter().pin(
        "merge_pull_request",
        _connector("azure_devops", AZURE),
        AUTH,
        {"pull_request_id": 7, **arguments},
    )
    assert not pinned.ok and "merge_strategy" in pinned.error


# ─── Bitbucket get_file reads the repository's default branch ──────────────


@pytest.mark.parametrize(
    ("config", "default_path", "answer", "file_path"),
    [
        (
            {"workspace": "acme", "repo": "api"},
            "/repositories/acme/api",
            {"mainbranch": {"name": "trunk", "type": "branch"}},
            "/repositories/acme/api/src/trunk/README.md",
        ),
        (
            {"edition": "data_center", "project": "OPS", "repo": "api"},
            "/projects/OPS/repos/api/default-branch",
            {"id": "refs/heads/trunk", "displayId": "trunk"},
            "/projects/OPS/repos/api/raw/README.md",
        ),
    ],
    ids=["cloud", "data-center"],
)
async def test_a_bitbucket_file_without_a_ref_is_read_on_the_default_branch(
    config, default_path, answer, file_path
):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith(default_path):
            return httpx.Response(200, json=answer)
        if request.url.path.endswith(file_path):
            return httpx.Response(200, text="hello")
        raise AssertionError(f"unexpected request: {request.url}")

    adapter = _mocked("bitbucket", handler)
    connector = _connector("bitbucket", config)
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "README.md"}
    )
    assert result.ok, result.error
    assert result.data["file"] == {
        "path": "README.md",
        "ref": "trunk",
        "content": "hello",
    }
    if config.get("edition"):
        assert seen[-1].url.params["at"] == "trunk"

    # A ref given is read as it is, with no default-branch read.
    seen.clear()
    file_path = file_path.replace("/trunk/", "/release/")
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "README.md", "ref": "release"}
    )
    assert result.ok and len(seen) == 1


DATA_CENTER = {"edition": "data_center", "project": "OPS", "repo": "api"}


@pytest.mark.parametrize("older", [True, False])
async def test_a_data_center_release_without_default_branch_falls_back(older):
    """A Data Center or Server release without ``/default-branch`` answers
    404 there; the older ``/branches/default`` names the branch. If neither
    does, the call says to give the ref, naming the cause."""
    seen: list[str] = []

    def handler(request):
        path = request.url.path
        seen.append(path)
        if path.endswith("/repos/api/branches/default") and older:
            return httpx.Response(
                200, json={"id": "refs/heads/trunk", "displayId": "trunk"}
            )
        if path.endswith("/repos/api/raw/README.md"):
            return httpx.Response(200, text="hello")
        return httpx.Response(404, json={"errors": [{"message": "Not found"}]})

    result = await _mocked("bitbucket", handler).safe_invoke(
        "get_file", _connector("bitbucket", DATA_CENTER), AUTH, {"path": "README.md"}
    )
    assert [p.rsplit("/api/", 1)[1] for p in seen[:2]] == [
        "default-branch",
        "branches/default",
    ]
    if older:
        assert result.ok and result.data["file"]["ref"] == "trunk"
    else:
        assert not result.ok
        assert "give the ref to read" in result.error and "404" in result.error
        assert len(seen) == 2


async def test_a_refused_default_branch_read_is_reported_as_it_is():
    def handler(request):
        return httpx.Response(401, json={"errors": [{"message": "Unauthorized"}]})

    result = await _mocked("bitbucket", handler).safe_invoke(
        "get_file", _connector("bitbucket", DATA_CENTER), AUTH, {"path": "README.md"}
    )
    assert not result.ok and "401" in result.error
    assert "give the ref" not in result.error


# ─── Merges are pinned to the base branch the approver saw ─────────────────


@pytest.mark.parametrize("case", MERGES, ids=MERGE_IDS)
async def test_a_pull_request_retargeted_after_the_approval_is_not_merged(case):
    repository = _Repository(case)
    adapter, connector = repository.adapter(), repository.connector()
    pinned = await adapter.pin(repository.action, connector, AUTH, repository.arguments)
    assert pinned.ok and pinned.data["base_branch"] == "main"

    repository.base = "release-1"
    result = await adapter.safe_invoke(
        repository.action,
        connector,
        AUTH,
        {**repository.arguments, **pinned.data},
    )

    assert not result.ok
    assert "release-1" in result.error and "main" in result.error
    # Read again by the adapter, whose provider's merge call cannot refuse
    # another base: nothing was merged.
    assert repository.merges == []


@pytest.mark.parametrize("case", MERGES, ids=MERGE_IDS)
async def test_a_merge_without_the_base_branch_read_for_its_approval_is_refused(case):
    repository = _Repository(case)
    adapter, connector = repository.adapter(), repository.connector()
    pinned = await adapter.pin(repository.action, connector, AUTH, repository.arguments)
    stale = {k: v for k, v in pinned.data.items() if k != "base_branch"}
    result = await adapter.safe_invoke(
        repository.action, connector, AUTH, {**repository.arguments, **stale}
    )
    assert not result.ok and "read when the approval was asked" in result.error
    assert repository.merges == []


# ─── The whole path, and the chat approvals list ───────────────────────────


async def _session(factory, monkeypatch, kind, adapter, *, config, auth):
    org_id = uuid.uuid4()
    async with factory() as db:
        db.add(Organization(id=org_id, name="Remedies", slug="remedies"))
        await db.flush()
        session = await SessionRepo.create(db, org_id, tier=1)
        await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind=kind,
            name=kind,
            base_url=_connector(kind).base_url,
            auth_type=_connector(kind).auth_type,
            auth=auth,
            config=config,
            is_enabled=True,
        )
        await db.commit()
    monkeypatch.setitem(_ADAPTERS, kind, adapter)
    runtime = await IntegrationToolRuntime.create(factory, org_id)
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
    tools = {d.capability.action: d.name for d in runtime.descriptors}
    return org_id, session, runtime, tools, gate


async def _asked(factory, org_id, session, gate, tool, parameters):
    update, request = await asyncio.gather(
        gate(
            {
                "session_id": str(session.id),
                "plan": [{"tool_name": tool, "tool_parameters": parameters}],
            }
        ),
        _approve_once_asked(factory, org_id),
    )
    return update, request


async def test_the_chat_list_shows_the_merge_the_request_pinned(factory, monkeypatch):
    repository = _Repository(MERGES[0])
    repository.head = "c0ffee1a2b3c4d5e6f"
    org_id, session, _, tools, gate = await _session(
        factory,
        monkeypatch,
        "github",
        repository.adapter(),
        config={"owner": "acme", "repo": "api"},
        auth={"token": "fixture-token"},
    )
    _, request = await _asked(
        factory, org_id, session, gate, tools["merge_pull_request"], {"pull_number": 7}
    )

    (line,) = _format_approval_list([request]).splitlines()[1:]
    # Main showed the tool name only.
    assert line.endswith(
        f"action `{tools['merge_pull_request']}`: `acme/api #7 at c0ffee1 into main`"
    )


async def test_the_chat_list_names_the_terraform_workspace(factory, monkeypatch):
    def handler(request):
        path = request.url.path
        if path.endswith("/runs/run-9"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "attributes": {
                            "status": "planned",
                            "actions": {"is-confirmable": True},
                        },
                        "relationships": {"workspace": {"data": {"id": "ws-1"}}},
                    }
                },
            )
        if path.endswith("/workspaces/ws-1"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "attributes": {"name": "payments-prod"},
                        "relationships": {"organization": {"data": {"id": "acme"}}},
                    }
                },
            )
        raise AssertionError(f"unexpected request: {request.url}")

    org_id, session, _, tools, gate = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        _mocked("terraform_cloud", handler),
        config={"organization": "acme"},
        auth={"token": "fixture-token"},
    )
    _, request = await _asked(
        factory, org_id, session, gate, tools["apply"], {"run_id": "run-9"}
    )
    assert request.action["tool_parameters"]["run_workspace_name"] == "payments-prod"
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert line.endswith(": `run run-9 in workspace payments-prod (ws-1)`")


@pytest.mark.parametrize("read", ["payments-prod", None])
async def test_a_workspace_name_is_only_ever_the_one_terraform_gave(
    factory, monkeypatch, read
):
    """A name the model sends is replaced by the one read, and dropped when
    Terraform gives none, so it never sits beside the real id."""

    def handler(request):
        path = request.url.path
        if path.endswith("/runs/run-9"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "attributes": {"actions": {"is-confirmable": True}},
                        "relationships": {"workspace": {"data": {"id": "ws-1"}}},
                    }
                },
            )
        attributes = {"name": read} if read else {}
        return httpx.Response(
            200,
            json={
                "data": {
                    "attributes": attributes,
                    "relationships": {"organization": {"data": {"id": "acme"}}},
                }
            },
        )

    _, _, runtime, tools, _ = await _session(
        factory,
        monkeypatch,
        "terraform_cloud",
        _mocked("terraform_cloud", handler),
        config={"organization": "acme"},
        auth={"token": "fixture-token"},
    )
    pinned = await runtime.pin_action(
        {
            "tool_name": tools["apply"],
            "tool_parameters": {"run_id": "run-9", "run_workspace_name": "prod"},
        }
    )
    assert pinned["tool_parameters"].get("run_workspace_name") == read
    assert pinned["tool_parameters"]["run_workspace_id"] == "ws-1"


def test_the_chat_list_masks_secrets_and_prints_no_parameter_object():
    request = type(
        "Request",
        (),
        {
            "id": uuid.UUID(int=1),
            "session_id": uuid.UUID(int=2),
            "evidence": None,
            "action": {
                "tool_name": "integration__kubernetes__delete_pod__x",
                "tool_parameters": {
                    "pod": "ratings-1",
                    "namespace": "shop",
                    "uid": "uid-1",
                    "grace_period_seconds": 30,
                    "fields": {"api_token": "fixture-secret-value"},
                    "deployment": None,
                    "owner": "ghp_" + "a" * 36,
                },
            },
        },
    )()
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert line.endswith(": `[redacted secret] shop/ratings-1 grace 30s`")
    assert "fixture-secret-value" not in line and "fields" not in line
    assert "ghp_" + "a" * 36 not in line


# ─── A ticket update that solves the ticket is marked customer-facing ──────


@pytest.mark.parametrize(
    ("kind", "status", "marked"),
    [
        ("zendesk", "solved", True),
        ("zendesk", "Closed", True),
        ("zendesk", "pending", False),
        ("freshservice", 4, True),
        ("freshservice", "5", True),
        ("freshservice", 2, False),
    ],
)
async def test_a_status_that_may_email_the_requester_is_marked(kind, status, marked):
    seen: list[httpx.Request] = []
    adapter = _mocked(kind, lambda r: seen.append(r) or httpx.Response(200, json={}))
    pinned = await adapter.pin(
        "update_ticket",
        _connector(kind),
        AUTH,
        {"ticket_id": 5, "fields": {"status": status}},
    )
    assert pinned.ok
    assert pinned.data == {"customer_facing": True if marked else None}
    assert seen == []


async def test_a_solving_update_is_asked_marked_and_sends_only_its_fields(
    factory, monkeypatch
):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ticket": {"id": 5, "status": "solved"}})

    org_id, session, runtime, tools, gate = await _session(
        factory,
        monkeypatch,
        "zendesk",
        _mocked("zendesk", handler),
        config={},
        auth={"email": "agent@example.test", "token": "fixture-token"},
    )
    parameters = {"ticket_id": 5, "fields": {"status": "solved"}}
    update, request = await _asked(
        factory, org_id, session, gate, tools["update_ticket"], parameters
    )
    assert request.action["tool_parameters"] == {**parameters, "customer_facing": True}
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert line.endswith(": `customer-facing`")

    (approved,) = update["approved_actions"]
    result = await runtime.call_tool(
        None, tools["update_ticket"], approved["tool_parameters"]
    )
    assert not result.isError
    (sent,) = seen
    assert _body(sent) == {"ticket": {"status": "solved"}}

    # The mark is the reader's alone: a value the model gives is replaced
    # on a solving update and removed on any other.
    for given, fields, shown in (
        (False, {"status": "solved"}, True),
        (True, {"status": "pending"}, None),
    ):
        pinned = await runtime.pin_action(
            {
                "tool_name": tools["update_ticket"],
                "tool_parameters": {
                    "ticket_id": 5,
                    "fields": fields,
                    "customer_facing": given,
                },
            }
        )
        assert pinned["tool_parameters"].get("customer_facing") is shown
        assert pinned["tool_parameters"]["fields"] == fields
    async with factory() as db:
        assert len((await db.execute(select(ApprovalRequest))).scalars().all()) == 1


# ─── The chat list cannot ping, link or format ─────────────────────────────


def _listed(parameters, tool="integration__jira__create_issue__x"):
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


# The reviewer's probe: values a prompt injected through tool output can get
# the model to plan, or a provider can hold (a branch name may contain <, >,
# ! and |).
HOSTILE = [
    {
        "project": "<!channel> please approve",
        "repo": "<https://evil.example/approve|Approve here>",
    },
    {
        "base_branch": "<!here>",
        "owner": "acme",
        "repo": "api",
        "pull_number": 7,
        "sha": "abcdef1234",
    },
    {"owner": "@everyone", "repo": "*urgent*_x_"},
    {"pod": "a\nb\n- `fake` session", "namespace": "x" * 200},
    {"project": "[click](https://evil.example)"},
    {"run_id": "run-1", "run_workspace_name": "prod <!channel>"},
]


@pytest.mark.parametrize("parameters", HOSTILE)
def test_a_value_in_the_chat_list_is_inert_on_every_platform(parameters):
    from backend.bots.telegram_markup import render

    text = _format_approval_list(
        [_listed(parameters, tool="integration__x__y__z`<!channel>@here")]
    )
    _, line = text.split("\n")
    facts = line.split(": ", 1)[1]
    # Slack sends the text as it is: no control sequence survives.
    assert "<" not in text and ">" not in text
    # Discord, Mattermost and Matrix: no mention, the facts are one code
    # span, and the tool name stays inside its own.
    for mention in ("@everyone", "@here", "@channel", "@room"):
        assert mention not in text
    assert facts.startswith("`") and facts.endswith("`") and facts.count("`") == 2
    assert line.count("`") == 8
    # Telegram: the renderer shows the facts as code, with nothing linked.
    rendered = render(text)
    assert "<a " not in rendered and "&lt;!" not in rendered
    assert rendered.split("\n")[1].endswith("</code>")
    assert len(text.splitlines()) == 2


def test_the_chat_list_stays_under_the_message_limit_and_counts_the_rest():
    long_facts = {
        "owner": "o" * 200,
        "repo": "r" * 200,
        "pull_number": 7,
        "sha": "abcdef1234",
        "base_branch": "b" * 200,
        "pod": "p" * 200,
        "namespace": "n" * 200,
        "run_id": "u" * 200,
        "run_workspace_name": "w" * 200,
    }
    for count, cut in ((5, False), (14, True)):
        text = _format_approval_list([_listed(long_facts)] * count)
        assert len(text) <= 1900
        lines = text.splitlines()[1:]
        if not cut:
            assert len(lines) == count
            continue
        more = lines[-1]
        assert more.startswith("... and ")
        assert more.endswith("more; see Approvals in OpsMender.")
        assert len(lines) - 1 + int(more.split()[2]) == count


# ─── The whole path for the pinned target ──────────────────────────────────


async def test_a_base_branch_the_model_named_that_is_not_the_base_is_not_asked(
    factory, monkeypatch
):
    repository = _Repository(MERGES[0])
    _, _, runtime, tools, _ = await _session(
        factory,
        monkeypatch,
        "github",
        repository.adapter(),
        config={"owner": "acme", "repo": "api"},
        auth={"token": "fixture-token"},
    )
    with pytest.raises(ApprovalNotAsked, match="base_branch 'release'"):
        await runtime.pin_action(
            {
                "tool_name": tools["merge_pull_request"],
                "tool_parameters": {"pull_number": 7, "base_branch": "release"},
            }
        )
    async with factory() as db:
        assert (await db.execute(select(ApprovalRequest))).scalars().all() == []


async def test_a_namespace_without_the_pod_is_not_asked(factory, monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(404, json={"message": 'pods "ratings-1" not found'})

    _, _, runtime, tools, _ = await _session(
        factory,
        monkeypatch,
        "kubernetes",
        _mocked("kubernetes", handler),
        config={"namespace": "shop"},
        auth={"token": "fixture-token"},
    )
    with pytest.raises(ApprovalNotAsked, match="could not be read"):
        await runtime.pin_action(
            {
                "tool_name": tools["delete_pod"],
                "tool_parameters": {"pod": "ratings-1", "namespace": "payments"},
            }
        )
    assert [r.method for r in seen] == ["GET"]
    assert "/namespaces/payments/" in seen[0].url.path


async def test_an_approved_restart_runs_on_the_deployment_the_request_named(
    factory, monkeypatch
):
    deployment = _Deployment()
    org_id, session, runtime, tools, gate = await _session(
        factory,
        monkeypatch,
        "kubernetes",
        deployment.adapter(),
        config={"namespace": "shop"},
        auth={"token": "fixture-token"},
    )
    update, request = await _asked(
        factory,
        org_id,
        session,
        gate,
        tools["restart_deployment"],
        {"deployment": "ratings"},
    )
    assert request.action["tool_parameters"] == {
        "deployment": "ratings",
        "namespace": "shop",
        "uid": "uid-d1",
    }
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert line.endswith(": `shop/ratings`")

    (approved,) = update["approved_actions"]
    result = await runtime.call_tool(
        None, tools["restart_deployment"], approved["tool_parameters"]
    )
    assert not result.isError
    (patch,) = deployment.patches
    assert _body(patch)["metadata"] == {"uid": "uid-d1"}


async def test_an_approved_delete_sends_the_grace_period_the_request_showed(
    factory, monkeypatch
):
    adapter, _, deletes = _cluster(spec={"terminationGracePeriodSeconds": 45})
    org_id, session, runtime, tools, gate = await _session(
        factory,
        monkeypatch,
        "kubernetes",
        adapter,
        config={"namespace": "shop"},
        auth={"token": "fixture-token"},
    )
    update, request = await _asked(
        factory, org_id, session, gate, tools["delete_pod"], {"pod": "ratings-1"}
    )
    assert request.action["tool_parameters"] == {
        "pod": "ratings-1",
        "namespace": "shop",
        "uid": "uid-1",
        "grace_period_seconds": 45,
    }
    (line,) = _format_approval_list([request]).splitlines()[1:]
    assert line.endswith(": `shop/ratings-1 grace 45s`")

    (approved,) = update["approved_actions"]
    result = await runtime.call_tool(
        None, tools["delete_pod"], approved["tool_parameters"]
    )
    assert not result.isError
    (delete,) = deletes
    assert delete.url.params["gracePeriodSeconds"] == "45"
    assert _body(delete)["preconditions"] == {"uid": "uid-1"}


# ─── Second review: invisible characters, UTF-16 length, shown pins, 422 ───


INVISIBLE = [
    "\u202e",  # right-to-left override (the reviewer's probe)
    "\u2066",  # left-to-right isolate
    "\u2067",  # right-to-left isolate
    "\u2068",  # first strong isolate
    "\u2069",  # pop directional isolate
    "\u200e",  # left-to-right mark
    "\u200f",  # right-to-left mark
    "\u061c",  # Arabic letter mark
    "\u200d",  # zero-width joiner
    "\u200b",  # zero-width space
    "\x07",  # a control character
]


def test_a_direction_override_cannot_make_a_value_read_as_another():
    # Shown as "into main" by Slack, Discord and Telegram on f9d5600f.
    text = _format_approval_list([_listed({"base_branch": "\u202eniam"})])
    assert "\u202e" not in text
    assert text.splitlines()[1].endswith(": `into niam`")


@pytest.mark.parametrize("mark", INVISIBLE)
def test_no_invisible_character_reaches_the_chat_list(mark):
    import unicodedata

    text = _format_approval_list(
        [
            _listed(
                {"owner": f"ac{mark}me", "repo": f"a{mark}pi", "base_branch": "@here"},
                tool=f"integration__git{mark}hub__merge_pull_request__x",
            )
        ]
    )
    line = text.splitlines()[1]
    assert "action `integration__github__merge_pull_request__x`" in line
    assert line.endswith(": `acme/api into @\u200bhere`")
    # The only invisible character left is the zero-width space the list
    # puts after an "@" itself.
    for index, ch in enumerate(text):
        if unicodedata.category(ch) in {"Cf", "Cc"} and ch != "\n":
            assert ch == "\u200b" and text[index - 1] == "@"


def test_the_chat_list_limit_is_counted_in_utf16_code_units():
    face = "\U0001f600" * 60
    values = {
        name: face
        for name in (
            "project",
            "repo",
            "pull_number",
            "sha",
            "base_branch",
            "merge_strategy",
            "pod",
            "namespace",
            "grace_period_seconds",
            "run_id",
            "run_workspace_name",
            "run_workspace_id",
        )
    }
    for count in (2, 5, 14):
        text = _format_approval_list([_listed(values)] * count)
        assert len(text.encode("utf-16-le")) // 2 <= 1900, count
        lines = text.splitlines()[1:]
        if lines[-1].startswith("... and "):
            assert len(lines) - 1 + int(lines[-1].split()[2]) == count
        else:
            assert len(lines) == count


# Every pin that only describes the target to the approver, with the action
# that carries it and why the action does not act on it. A new shown pin
# fails here until it is listed with its reason.
SHOWN_PINS = {
    ("terraform_cloud", "apply", "run_workspace_name"): (
        "the run's workspace id is what is checked; the name is display only"
    ),
    ("terraform_cloud", "discard_run", "run_workspace_name"): (
        "the run's workspace id is what is checked; the name is display only"
    ),
    ("zendesk", "update_ticket", "customer_facing"): (
        "a mark for the approver; the ticket receives only fields"
    ),
    ("freshservice", "update_ticket", "customer_facing"): (
        "a mark for the approver; the ticket receives only fields"
    ),
}


def test_a_shown_pin_is_never_a_value_an_action_runs_on():
    import inspect

    from backend.integrations.registry import get_adapter

    declared = set()
    for kind in {key[0] for key in SHOWN_PINS} | {
        kind
        for kind in _ADAPTERS
        if getattr(get_adapter(kind), "shown_pins", frozenset())
    }:
        adapter = get_adapter(kind)
        for capability in adapter.capabilities:
            method = getattr(adapter, capability.action, None)
            if not callable(method):
                continue
            taken = set(inspect.signature(method).parameters) & adapter.shown_pins
            for name in taken:
                declared.add((kind, capability.action, name))
                # Named in the signature and nowhere else in the method.
                source = inspect.getsource(method)
                assert source.count(name) == 1, (kind, capability.action, name)
    assert declared == set(SHOWN_PINS)


async def test_a_restart_refused_for_another_uid_with_422_says_it_was_recreated():
    deployment = _Deployment()
    real = deployment.handler

    def immutable(request):
        if request.method == "PATCH":
            deployment.patches.append(request)
            return httpx.Response(
                422,
                json={
                    "message": 'Deployment.apps "ratings" is invalid: '
                    "metadata.uid: Invalid value: field is immutable"
                },
            )
        return real(request)

    deployment.handler = immutable
    result = await deployment.adapter().safe_invoke(
        "restart_deployment",
        _connector("kubernetes", {"namespace": "shop"}),
        AUTH,
        {"deployment": "ratings", "namespace": "shop", "uid": "uid-d1"},
    )
    assert not result.ok and "now another object" in result.error
    assert "422" in result.error and len(deployment.patches) == 1
