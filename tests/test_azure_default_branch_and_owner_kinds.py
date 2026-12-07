"""M1-202: Azure DevOps ``get_file`` without a ref reads the repository's
default branch, as Bitbucket's does since M1-192, and the built-in owner
kinds that replace their pods match only in their own API group.

Every provider is a mock transport through the real adapter; nothing is
sent anywhere.
"""

from __future__ import annotations

import httpx
import pytest

from tests.test_approval_remedies import _cluster
from tests.test_approval_shows_what_runs import AUTH, _connector, _mocked

# ─── Azure DevOps get_file reads the repository's default branch ───────────

AZURE = {"project": "Ops", "repository": "api"}
REPOSITORY = "/Ops/_apis/git/repositories/api"


def _azure(repository_answer):
    """An Azure DevOps double: the repository read answers
    ``repository_answer`` (a status and a body), the items read the file."""
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        path = request.url.path
        if path.endswith(REPOSITORY):
            status, body = repository_answer
            return httpx.Response(status, json=body)
        if path.endswith(f"{REPOSITORY}/items"):
            return httpx.Response(200, json={"path": "/README.md", "content": "hello"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return _mocked("azure_devops", handler), _connector("azure_devops", AZURE), seen


def _items(seen):
    return [r for r in seen if r.url.path.endswith("/items")]


@pytest.mark.parametrize(
    ("default_branch", "branch"),
    [("refs/heads/trunk", "trunk"), ("refs/heads/release/2026", "release/2026")],
)
@pytest.mark.parametrize("ref", [None, "", "  "])
async def test_an_azure_file_without_a_ref_is_read_on_the_default_branch(
    default_branch, branch, ref
):
    adapter, connector, seen = _azure(
        (200, {"id": "repo-id", "name": "api", "defaultBranch": default_branch})
    )
    arguments = {"path": "/README.md"}
    if ref is not None:
        arguments["ref"] = ref
    result = await adapter.safe_invoke("get_file", connector, AUTH, arguments)
    assert result.ok, result.error
    assert result.data["file"] == {
        "path": "/README.md",
        "ref": branch,
        "content": "hello",
    }
    (items,) = _items(seen)
    assert items.url.params["versionDescriptor.version"] == branch
    assert items.url.params["versionDescriptor.versionType"] == "branch"
    assert [r.url.path for r in seen][0].endswith(REPOSITORY)


async def test_an_azure_file_with_a_ref_is_read_there_with_no_other_request():
    adapter, connector, seen = _azure((500, {"message": "not to be read"}))
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "/README.md", "ref": "main"}
    )
    assert result.ok, result.error
    assert result.data["file"]["ref"] == "main"
    (items,) = seen
    assert items.url.params["versionDescriptor.version"] == "main"


async def test_an_empty_azure_repository_asks_for_the_ref():
    """An empty repository has no branch, and Azure DevOps names no
    default branch for it: the read fails asking for the ref instead of
    trying a branch named ``main``."""
    adapter, connector, seen = _azure((200, {"id": "repo-id", "name": "api"}))
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "/README.md"}
    )
    assert not result.ok
    assert "did not name a default branch for Ops/api" in result.error
    assert "give the ref to read" in result.error
    assert _items(seen) == []


@pytest.mark.parametrize("status", [401, 404])
async def test_a_refused_azure_repository_read_is_reported_as_it_is(status):
    adapter, connector, seen = _azure((status, {"message": "Refused"}))
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "/README.md"}
    )
    assert not result.ok and f"HTTP {status}" in result.error
    assert "give the ref" not in result.error
    assert _items(seen) == []


# ─── The built-in owner kinds match in their own API group only ────────────


def _owner(api_version, kind):
    owner = {"kind": kind, "name": "owner-1", "controller": True}
    if api_version is not None:
        owner["apiVersion"] = api_version
    return [owner]


# The owner references Kubernetes' own controllers write: the group of each
# kind's current version and of the earlier versions it was served in.
@pytest.mark.parametrize(
    ("api_version", "kind"),
    [
        ("apps/v1", "ReplicaSet"),
        ("apps/v1", "StatefulSet"),
        ("apps/v1", "DaemonSet"),
        ("v1", "ReplicationController"),
        ("apps/v1beta2", "StatefulSet"),
        ("apps/v1beta1", "StatefulSet"),
        ("extensions/v1beta1", "ReplicaSet"),
        ("extensions/v1beta1", "DaemonSet"),
    ],
)
async def test_a_pod_of_a_built_in_owner_can_still_be_deleted(api_version, kind):
    adapter, connector, deletes = _cluster(owners=_owner(api_version, kind))
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok, pinned.error
    result = await adapter.safe_invoke(
        "delete_pod", connector, AUTH, {"pod": "ratings-1", **pinned.data}
    )
    assert result.ok and len(deletes) == 1


# An operator's own kind named like a built-in one: OpsMender does not know
# that it replaces a deleted pod.
@pytest.mark.parametrize(
    ("api_version", "kind"),
    [
        ("apps.kruise.io/v1beta1", "StatefulSet"),
        ("apps.kruise.io/v1alpha1", "DaemonSet"),
        ("workloads.example.test/v1", "ReplicaSet"),
        ("workloads.example.test/v1", "ReplicationController"),
    ],
)
async def test_a_custom_kind_named_like_a_built_in_one_is_refused(api_version, kind):
    adapter, connector, deletes = _cluster(owners=_owner(api_version, kind))
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok
    group = api_version.rpartition("/")[0]
    assert f"does not know whether a {group}/{kind} replaces" in pinned.error
    assert f"can add {group}/{kind} to the connector's" in pinned.error
    assert deletes == []


@pytest.mark.parametrize("setting", ["apps.kruise.io/StatefulSet", "StatefulSet"])
async def test_an_admin_can_still_allow_the_custom_kind(setting):
    """Listed by its group, or as a bare kind (any group), the custom kind
    is allowed as before."""
    adapter, connector, deletes = _cluster(
        owners=_owner("apps.kruise.io/v1beta1", "StatefulSet"),
        config={"replacing_owner_kinds": setting},
    )
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert pinned.ok, pinned.error


@pytest.mark.parametrize(
    ("api_version", "kind", "named"),
    [("batch/v1", "Job", "batch/Job"), (None, "ReplicaSet", "ReplicaSet")],
    ids=["job", "no-api-version"],
)
async def test_other_owners_stay_refused(api_version, kind, named):
    """A Job's pod stays refused. An owner reference always carries its
    apiVersion from the API server; one without it reads as the core
    group, so a ReplicaSet without it is not taken for the ``apps`` one."""
    adapter, connector, deletes = _cluster(owners=_owner(api_version, kind))
    pinned = await adapter.pin("delete_pod", connector, AUTH, {"pod": "ratings-1"})
    assert not pinned.ok and f"does not know whether a {named} " in pinned.error
    assert deletes == []
