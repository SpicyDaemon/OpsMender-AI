"""M1-202: Azure DevOps ``get_file`` without a ref reads the repository's
default branch, as Bitbucket's does since M1-192, and the built-in owner
kinds that replace their pods match only in their own API group.

Every provider is a mock transport through the real adapter; nothing is
sent anywhere.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from backend.integrations.base import INVALID_HEADER
from backend.integrations.http import provider_answers
from backend.integrations.tools import _credential_verdict
from tests.test_approval_remedies import _cluster
from tests.test_approval_shows_what_runs import AUTH, _connector, _mocked

# ─── Azure DevOps get_file reads the repository's default branch ───────────

AZURE = {"project": "Ops", "repository": "api"}
REPOSITORY = "/Ops/_apis/git/repositories/api"


def _azure(repository_answer, config=None):
    """An Azure DevOps double: the repository read answers
    ``repository_answer`` (a status and a body, or a function of the
    request), the items read the file."""
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        path = request.url.path
        if path.endswith(REPOSITORY):
            if callable(repository_answer):
                return repository_answer(request)
            status, body = repository_answer
            return httpx.Response(status, json=body)
        if path.endswith(f"{REPOSITORY}/items"):
            return httpx.Response(200, json={"path": "/README.md", "content": "hello"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    connector = _connector("azure_devops", {**AZURE, **(config or {})})
    return _mocked("azure_devops", handler), connector, seen


def _items(seen):
    return [r for r in seen if r.url.path.endswith("/items")]


async def _read(adapter, connector, arguments):
    """The call's result and what it says about the credential (M1-190)."""
    with provider_answers() as answers:
        result = await adapter.safe_invoke("get_file", connector, AUTH, arguments)
    verdict, _ = _credential_verdict("azure_devops", result, answers)
    return result, verdict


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


@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        ({"path": ""}, "path"),
        ({"path": "   "}, "path"),
        ({"path": "/README.md", "project": ".."}, "project"),
        ({"path": "/README.md", "repository": "a/b"}, "repository"),
    ],
)
async def test_an_invalid_azure_file_read_sends_nothing(arguments, named):
    """Every argument is checked before the default branch is read, as on
    main, where an invalid call sent no request either."""
    adapter, connector, seen = _azure((500, {"message": "not to be read"}))
    result = await adapter.safe_invoke("get_file", connector, AUTH, arguments)
    assert not result.ok and named in result.error
    assert seen == []


async def test_an_empty_azure_repository_says_it_may_have_no_branch():
    """An empty repository has no branch, and Azure DevOps names no
    default branch for it: the read fails saying so instead of trying a
    branch named ``main``; a ref helps only where there is a branch."""
    adapter, connector, seen = _azure((200, {"id": "repo-id", "name": "api"}))
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "/README.md"}
    )
    assert not result.ok
    assert result.error == (
        "Azure DevOps names no default branch for the repository Ops/api: it "
        "may have no branch yet. If it has one, give the ref to read."
    )
    assert _items(seen) == []


def _sign_in(request):
    return httpx.Response(
        203, headers={"Content-Type": "text/html"}, content=b"<html>Sign In</html>"
    )


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ((401, {"message": "Unauthorized"}), "Azure DevOps HTTP 401: Unauthorized"),
        (_sign_in, "Azure DevOps rejected the credential (Azure DevOps HTTP 203"),
    ],
    ids=["401", "203"],
)
async def test_a_rejected_credential_on_the_repository_read_reads_as_one(
    answer, expected
):
    """Reported as every action reports it, and counted as a rejected
    credential by the connector's health (M1-190)."""
    adapter, connector, seen = _azure(answer)
    result, verdict = await _read(adapter, connector, {"path": "/README.md"})
    assert not result.ok and result.error.startswith(expected)
    assert "default branch" not in result.error
    assert verdict is True
    assert _items(seen) == []


def _timeout(request):
    raise httpx.ReadTimeout("timed out", request=request)


def _not_json(request):
    return httpx.Response(200, text="<html>a proxy page</html>")


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        ((403, {"message": "Forbidden"}), "Azure DevOps HTTP 403: Forbidden"),
        ((404, {"message": "Not found"}), "Azure DevOps HTTP 404: Not found"),
        ((500, {"message": "Boom"}), "Azure DevOps HTTP 500: Boom"),
        (_timeout, "timed out"),
        (_not_json, "it answered 200 without JSON"),
    ],
    ids=["403", "404", "500", "timeout", "not-json"],
)
async def test_another_failed_repository_read_says_it_was_that_read(answer, cause):
    """The cause is named with the read it came from, and says nothing
    about the credential."""
    adapter, connector, seen = _azure(answer)
    result, verdict = await _read(adapter, connector, {"path": "/README.md"})
    assert not result.ok
    assert result.error.startswith(
        "Azure DevOps could not read the default branch of the repository Ops/api: "
    )
    assert cause in result.error
    assert verdict is None
    assert _items(seen) == []


HEADER_SECRET = "fake-header-secret-value"


def _bad_header(request):
    # What the HTTP library raises for a header it cannot send: its text
    # quotes the header value (M1-193).
    raise httpx.LocalProtocolError(f"Illegal header value b'Basic {HEADER_SECRET}\\n'")


async def test_a_transport_error_on_the_repository_read_keeps_the_credential_masked():
    adapter, connector, seen = _azure(_bad_header)
    result, verdict = await _read(adapter, connector, {"path": "/README.md"})
    assert result.error == (
        "Azure DevOps could not read the default branch of the repository "
        f"Ops/api: {INVALID_HEADER}"
    )
    assert HEADER_SECRET not in result.error
    assert verdict is None


@pytest.mark.parametrize(
    ("auth", "config", "named"),
    [({}, {}, "token"), (AUTH, {"api_version": "x y z"}, "API version")],
    ids=["no-token", "invalid-api-version"],
)
async def test_a_configuration_error_reads_as_it_does_with_a_ref(auth, config, named):
    """Raised before anything is sent: no request, and not taken for a
    failed default branch read."""
    errors = []
    for ref in ({}, {"ref": "main"}):
        adapter, connector, seen = _azure(
            (200, {"defaultBranch": "refs/heads/trunk"}), config
        )
        result = await adapter.safe_invoke(
            "get_file", connector, auth, {"path": "/README.md", **ref}
        )
        assert not result.ok and named in result.error
        assert seen == []
        errors.append(result.error)
    assert errors[0] == errors[1]
    assert "default branch" not in errors[0]


def _bug(request):
    raise RuntimeError("a fault in the transport")


async def test_an_error_that_is_no_transport_failure_is_not_relabelled():
    adapter, connector, _ = _azure(_bug)
    result = await adapter.safe_invoke(
        "get_file", connector, AUTH, {"path": "/README.md"}
    )
    assert not result.ok and "a fault in the transport" in result.error
    assert "default branch" not in result.error


def _cancelled(request):
    raise asyncio.CancelledError()


async def test_a_cancelled_repository_read_is_not_caught():
    adapter, connector, _ = _azure(_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await adapter.safe_invoke("get_file", connector, AUTH, {"path": "/README.md"})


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
    assert f"does not know whether the kind {group}/{kind} replaces" in pinned.error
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
    assert not pinned.ok
    assert f"does not know whether the kind {named} replaces" in pinned.error
    assert deletes == []
