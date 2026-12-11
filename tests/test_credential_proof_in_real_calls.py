"""M1-191: Azure DevOps and Argo CD prove the credential in real calls.

Azure DevOps answers a token it does not accept with its sign-in page and
HTTP 203 unless the request carries ``X-TFS-FedAuthRedirect: Suppress``
(Microsoft's community answers; not in its REST reference). M1-151 sent the
header and read a 203 as a rejected credential in Test only, so a real
``get_file`` with a bad token returned the sign-in page as the file, and the
other actions failed on parsing it. Argo CD with anonymous access on serves a
wrong token as the anonymous user, who may read applications; its user info
route answers whatever the token, with ``loggedIn`` only for a token it
signed in, and gives no reason for one it did not (Argo CD's
``server/session`` and ``server/server.go``). A
Kubernetes connector with custom auth took any request header as a
credential.
"""

from __future__ import annotations

import httpx
import pytest

from backend.db.models import IntegrationConnector
from backend.integrations.automation import ArgoCDAdapter
from backend.integrations.azure_devops import AzureDevOpsAdapter
from backend.integrations.cicd import AzurePipelinesAdapter
from backend.integrations.kubernetes import KubernetesAdapter

SIGN_IN = b"<html><head><title>Azure DevOps Services | Sign In</title></head></html>"

# One call of every action each Azure adapter offers. The walk below fails
# when an action is added without an entry here, so none can miss the header
# or the sign-in check.
AZURE_CALLS = {
    "azure_devops": {
        "test_connection": {},
        "get_repository": {},
        "get_file": {"path": "docs/index.html"},
        "list_pull_requests": {},
        "create_pull_request": {
            "title": "Fix",
            "source_branch": "fix",
            "target_branch": "main",
        },
        "merge_pull_request": {
            "pull_request_id": 7,
            "last_merge_source_commit": "abc123",
            "base_branch": "main",
        },
        "get_work_item": {"work_item_id": 5},
        "create_work_item": {"title": "Investigate"},
        "update_work_item": {"work_item_id": 5, "fields": {"System.State": "Active"}},
    },
    "azure_pipelines": {
        "test_connection": {},
        "list_pipelines": {},
        "get_pipeline": {"pipeline_id": 3},
        "list_runs": {"pipeline_id": 3},
        "get_run": {"pipeline_id": 3, "run_id": 9},
        "run_pipeline": {"pipeline_id": 3},
    },
}
ADAPTERS = {
    "azure_devops": (AzureDevOpsAdapter, "Azure DevOps"),
    "azure_pipelines": (AzurePipelinesAdapter, "Azure Pipelines"),
}
CASES = [(kind, action) for kind, calls in AZURE_CALLS.items() for action in calls]


def _azure(kind: str, handler):
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    adapter = ADAPTERS[kind][0](
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(record)
        )
    )
    connector = IntegrationConnector(
        kind=kind,
        name=kind,
        auth_type="pat",
        config={"organization": "acme", "project": "Operations", "repository": "svc"},
    )
    return adapter, connector, requests


async def _call(adapter, connector, action, parameters):
    """Run an action as a session would: its pin first, where it has one."""
    auth = {"token": "fake-pat-0000"}
    if adapter.pins(action):
        pinned = await adapter.pin(action, connector, auth, parameters)
        if not pinned.ok:
            return pinned
    return await adapter.safe_invoke(action, connector, auth, parameters)


def _working(request: httpx.Request) -> httpx.Response:
    """An organization that accepts the token and answers every route."""
    if request.url.path.endswith("/_apis/connectionData"):
        return httpx.Response(200, json={"authenticatedUser": {"id": "u1"}})
    return httpx.Response(
        200,
        json={
            "id": 1,
            "value": [],
            "content": "file",
            "visibility": "private",
            "lastMergeSourceCommit": {"commitId": "abc123"},
            # The merge pins the target branch and reads its result (M1-192).
            "targetRefName": "refs/heads/main",
            "status": "completed",
            # A file read without a ref reads the default branch (M1-202).
            "defaultBranch": "refs/heads/main",
        },
    )


def test_the_walk_covers_every_azure_action():
    for kind, calls in AZURE_CALLS.items():
        offered = {item.action for item in ADAPTERS[kind][0].capabilities}
        assert set(calls) == offered, kind


@pytest.mark.parametrize(("kind", "action"), CASES)
async def test_every_azure_request_asks_for_a_401_not_the_sign_in_page(kind, action):
    adapter, connector, requests = _azure(kind, _working)
    result = await _call(adapter, connector, action, AZURE_CALLS[kind][action])
    assert result.ok is True, result.error
    assert requests
    for request in requests:
        assert request.headers.get("X-TFS-FedAuthRedirect") == "Suppress", (
            request.method,
            request.url.path,
        )


@pytest.mark.parametrize(("kind", "action"), CASES)
async def test_a_sign_in_page_is_a_rejected_credential_in_every_action(kind, action):
    provider = ADAPTERS[kind][1]

    def sign_in(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            203, headers={"Content-Type": "text/html; charset=utf-8"}, content=SIGN_IN
        )

    adapter, connector, requests = _azure(kind, sign_in)
    result = await _call(adapter, connector, action, AZURE_CALLS[kind][action])
    assert result.ok is False
    assert result.error == (
        f"{provider} rejected the credential ({provider} HTTP 203: it answered "
        "with its sign-in page). Check it, and the username or email where one "
        "is needed, and save it again."
    )
    # No page is returned as content, and nothing past the first answer ran.
    assert result.data == {}
    assert len(requests) == 1


async def test_a_real_html_file_is_returned_as_the_file():
    page = b"<html><body><form>Sign in</form></body></html>"

    def html_file(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=page)

    adapter, connector, requests = _azure("azure_devops", html_file)
    # With a ref the file read is the only request (M1-202).
    result = await _call(
        adapter, connector, "get_file", {"path": "docs/index.html", "ref": "main"}
    )
    assert result.ok is True, result.error
    assert result.data["file"]["content"] == page.decode()
    assert requests[0].headers["X-TFS-FedAuthRedirect"] == "Suppress"


# Argo CD: the user info says whether the token was signed in; the
# application read says why not, when Argo CD refuses it.

GOOD = "fake-argocd-token"
NOT_SIGNED_IN = (
    "Argo CD did not sign the token in and served the request as it serves "
    "one without a credential, which it does when anonymous access is on or "
    "authentication is turned off on the server: the token is not proven. "
    "Create a new token and save it in the connector; on a server with "
    "authentication turned off, Test cannot prove a token."
)


def _argocd(anonymous_userinfo: dict, *, anonymous_access: bool = True):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        known = request.headers.get("authorization") == f"Bearer {GOOD}"
        if request.url.path == "/api/v1/session/userinfo":
            # Answered whatever the token, anonymous access on or off.
            if known:
                return httpx.Response(
                    200, json={"loggedIn": True, "username": "ops", "iss": "argocd"}
                )
            return httpx.Response(200, json=anonymous_userinfo)
        if not known and not anonymous_access:
            return httpx.Response(
                401,
                json={
                    "error": "token is expired",
                    "code": 16,
                    "message": "token is expired",
                },
            )
        # The anonymous user's role may read the applications.
        if request.url.path == "/api/v1/applications/payments":
            return httpx.Response(200, json={"metadata": {"name": "payments"}})
        if request.url.path.startswith("/api/v1/applications/"):
            return httpx.Response(
                403,
                json={
                    "error": "permission denied",
                    "code": 7,
                    "message": "permission denied",
                },
            )
        return httpx.Response(200, json={"items": [{"metadata": {"name": "a"}}]})

    adapter = ArgoCDAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    return adapter, requests


def _argocd_connector(**config) -> IntegrationConnector:
    return IntegrationConnector(
        kind="argocd",
        name="Argo CD",
        base_url="https://argocd.example.test",
        auth_type="pat",
        config=config,
    )


@pytest.mark.parametrize(
    ("config", "read"),
    [
        ({"application": "payments"}, "/api/v1/applications/payments"),
        # The anonymous role may not read this one: still not its fault.
        ({"application": "billing"}, "/api/v1/applications/billing"),
        ({}, "/api/v1/applications"),
    ],
)
@pytest.mark.parametrize("anonymous", [{}, {"loggedIn": False}])
async def test_argocd_with_anonymous_access_fails_a_wrong_token(
    config, read, anonymous
):
    adapter, requests = _argocd(anonymous)
    result = await adapter.safe_invoke(
        "test_connection", _argocd_connector(**config), {"token": "wrong"}
    )
    assert result.ok is False
    assert result.error == NOT_SIGNED_IN
    assert [r.url.path for r in requests] == ["/api/v1/session/userinfo", read]


@pytest.mark.parametrize("config", [{"application": "payments"}, {}])
async def test_argocd_says_why_it_refused_a_token_with_anonymous_access_off(config):
    adapter, requests = _argocd({}, anonymous_access=False)
    result = await adapter.safe_invoke(
        "test_connection", _argocd_connector(**config), {"token": "expired"}
    )
    assert result.ok is False
    assert result.error == (
        "Argo CD rejected the token (Argo CD HTTP 401: token is expired). "
        "Create a new token and save it in the connector."
    )
    assert len(requests) == 2
    assert requests[0].url.path == "/api/v1/session/userinfo"


async def test_argocd_proves_the_token_before_reading_the_application():
    adapter, requests = _argocd({})
    result = await adapter.safe_invoke(
        "test_connection", _argocd_connector(application="payments"), {"token": GOOD}
    )
    assert result.ok is True, result.error
    assert [r.url.path for r in requests] == [
        "/api/v1/session/userinfo",
        "/api/v1/applications/payments",
    ]


# Kubernetes custom auth.


def _kubernetes():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        # A cluster whose anonymous user may list pods: only the rule
        # before the request can fail a header that proves nothing.
        requests.append(request)
        return httpx.Response(200, json={"kind": "PodList", "items": []})

    adapter = KubernetesAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    connector = IntegrationConnector(
        kind="kubernetes",
        name="k8s",
        base_url="https://k8s.example.test:6443",
        auth_type="custom",
        config={"namespace": "payments"},
    )
    return adapter, connector, requests


@pytest.mark.parametrize(
    "headers",
    [
        {"Accept": "application/json"},
        {"User-Agent": "opsmender", "Content-Type": "application/json"},
        {"X-Remote-Group": "sre", "X-Remote-Extra-Scopes": "all"},
        {"Impersonate-User": "admin", "Impersonate-Group": "system:masters"},
        {"Authorization": "  "},
    ],
)
async def test_kubernetes_headers_that_prove_nobody_are_no_credential(headers):
    adapter, connector, requests = _kubernetes()
    result = await adapter.safe_invoke(
        "test_connection", connector, {"headers": headers}
    )
    assert result.ok is False
    assert result.error.startswith("Kubernetes needs a credential")
    assert requests == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer fake-token"},
        # An authenticating proxy's username header, with its group header.
        {"X-Remote-User": "ops", "X-Remote-Group": "sre"},
        # Whatever a proxy in front of the API server checks.
        {"X-Api-Key": "fake-key", "Accept": "application/json"},
    ],
)
async def test_kubernetes_headers_that_may_carry_a_credential_still_test(headers):
    adapter, connector, requests = _kubernetes()
    result = await adapter.safe_invoke(
        "test_connection", connector, {"headers": headers}
    )
    assert result.ok is True, result.error
    assert len(requests) == 1
