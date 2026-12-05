"""M1-151 (E-05): a connection test proves the credential and the default.

One walk over every kind that has an adapter. For each kind, a mock of the
provider answers like the provider would:

(a) a wrong credential: every route refuses it with 401, except the routes
    the provider serves without a credential (a ping, a version, the
    anonymous user), which answer as usual; the test must fail;
(b) a page from a proxy or a sign-in screen answering 200 on every route:
    the test must fail;
(c) a credential that reaches the configured default: the test must pass,
    and must have read that default;
(d) a credential that cannot reach the default: the test must fail with the
    default named;
(e) with no default configured, a working credential passes.

The bodies follow the shapes the adapters and their older tests already
assume; they are not checked against the providers. The routes that answer
anyone come from the 2026-11-05 connector evaluation (IA-02 Ansible's
ping, IA-07 Kubernetes' version, TK-15 a Zendesk end user, here the
anonymous one) and, for Bitbucket Data Center's application properties,
from memory of its API.
"""

from __future__ import annotations

import base64
import dataclasses
import ssl
from typing import Any, Callable

import httpx
import pytest

from backend.db.models import IntegrationConnector
from backend.integrations.registry import get_adapter, list_kinds

GOOD = "good-secret-0000"
WRONG = "wrong-secret-0000"


@dataclasses.dataclass(frozen=True)
class Kind:
    id: str
    kind: str
    auth_type: str
    auth: Callable[[str], dict[str, Any]]
    # What the provider answers a working credential, by a piece of the
    # request's path (or GraphQL body).
    routes: dict[str, Any]
    base_url: str | None = None
    config: dict[str, Any] = dataclasses.field(default_factory=dict)
    # The configured default, the route that reads it, and how an error
    # names it.
    default: dict[str, Any] = dataclasses.field(default_factory=dict)
    default_route: str | None = None
    named: str | None = None
    # Routes the provider answers whatever the credential, with what it
    # shows anyone.
    public: dict[str, Any] = dataclasses.field(default_factory=dict)
    # The default always applies (a required setting or a fallback value).
    always_scoped: bool = False
    # How the provider says the default is missing.
    missing: httpx.Response | None = None


def _token(secret: str) -> dict[str, Any]:
    return {"token": secret}


def _api_key(secret: str) -> dict[str, Any]:
    return {"api_key": secret}


KINDS = [
    Kind(
        "github",
        "github",
        "pat",
        _token,
        {
            "/user": {"login": "octo"},
            "/repos/acme/service": {
                "full_name": "acme/service",
                "permissions": {"pull": True, "push": True},
            },
        },
        default={"owner": "acme", "repo": "service"},
        default_route="/repos/acme/service",
        named="acme/service",
    ),
    Kind(
        "gitlab",
        "gitlab",
        "pat",
        _token,
        {
            "/api/v4/user": {"username": "ops"},
            "/projects/acme%2Fpayments": {
                "id": 7,
                "path_with_namespace": "acme/payments",
            },
        },
        base_url="https://gitlab.example.test/api/v4",
        default={"project": "acme/payments"},
        default_route="/projects/acme%2Fpayments",
        named="acme/payments",
    ),
    Kind(
        "gitea",
        "gitea",
        "pat",
        _token,
        {
            "/api/v1/user": {"id": 1, "login": "ops"},
            "/repos/acme/service": {"full_name": "acme/service"},
        },
        base_url="https://gitea.example.test",
        default={"owner": "acme", "repo": "service"},
        default_route="/repos/acme/service",
        named="acme/service",
    ),
    Kind(
        "bitbucket-cloud",
        "bitbucket",
        "pat",
        _token,
        {
            "/2.0/user": {"uuid": "{u1}", "username": "ops"},
            "/repositories/acme/service": {"full_name": "acme/service", "uuid": "{r1}"},
        },
        config={"edition": "cloud"},
        default={"workspace": "acme", "repo": "service"},
        default_route="/repositories/acme/service",
        named="acme/service",
    ),
    Kind(
        "bitbucket-data-center",
        "bitbucket",
        "pat",
        _token,
        {
            "/rest/api/1.0/users": {"size": 1, "values": [{"name": "ops"}]},
            "/projects/OPS/repos/service": {
                "slug": "service",
                "project": {"key": "OPS"},
            },
        },
        base_url="https://bitbucket.example.test",
        config={"edition": "data_center"},
        default={"project": "OPS", "repo": "service"},
        default_route="/projects/OPS/repos/service",
        named="OPS/service",
        public={"/application-properties": {"version": "8.19.0"}},
    ),
    Kind(
        "azure_devops",
        "azure_devops",
        "pat",
        _token,
        {
            "/acme/_apis/projects/Operations": {"id": "p1", "name": "Operations"},
            "/acme/_apis/projects": {"count": 1, "value": [{"name": "Operations"}]},
            "/Operations/_apis/git/repositories/service": {
                "id": "r1",
                "name": "service",
            },
        },
        config={"organization": "acme"},
        default={"project": "Operations", "repository": "service"},
        default_route="/_apis/git/repositories/service",
        named="service",
    ),
    Kind(
        "jira",
        "jira",
        "basic",
        lambda secret: {"username": "ops@example.test", "password": secret},
        {
            "/rest/api/3/myself": {"accountId": "a1", "displayName": "Ops"},
            "/rest/api/3/project/OPS": {"id": "1", "key": "OPS", "name": "Operations"},
        },
        base_url="https://acme.atlassian.net",
        config={"edition": "cloud"},
        default={"project_key": "OPS"},
        default_route="/project/OPS",
        named="OPS",
    ),
    Kind(
        "confluence",
        "confluence",
        "basic",
        lambda secret: {"username": "ops@example.test", "password": secret},
        {
            "/wiki/api/v2/spaces/98765": {"id": "98765", "name": "INTG1"},
            "/wiki/api/v2/spaces": {"results": [{"id": "1"}]},
        },
        base_url="https://acme.atlassian.net/wiki",
        config={"edition": "cloud"},
        default={"space_id": "98765"},
        default_route="/spaces/98765",
        named="98765",
    ),
    Kind(
        "servicenow",
        "servicenow",
        "basic",
        lambda secret: {"username": "ops", "password": secret},
        {"/api/now/table/incident": {"result": [{"sys_id": "s1"}]}},
        base_url="https://acme.service-now.test",
        default={"table": "incident"},
        default_route="/api/now/table/incident",
        named="incident",
        always_scoped=True,
    ),
    Kind(
        "linear",
        "linear",
        "api_key",
        _api_key,
        {
            "viewer": {"data": {"viewer": {"id": "u1", "name": "Ops"}}},
            "team(": {"data": {"team": {"id": "TEAM1", "name": "Ops", "key": "OPS"}}},
        },
        default={"team_id": "TEAM1"},
        default_route="team(",
        named="TEAM1",
        missing=httpx.Response(
            200,
            json={"data": None, "errors": [{"message": "Entity not found: Team"}]},
        ),
    ),
    Kind(
        "notion",
        "notion",
        "api_key",
        _api_key,
        {
            "/v1/users/me": {"object": "user", "id": "b1", "type": "bot"},
            "/v1/pages/PAGE1": {"object": "page", "id": "PAGE1"},
        },
        default={"parent_page_id": "PAGE1"},
        default_route="/pages/PAGE1",
        named="PAGE1",
    ),
    Kind(
        "google_docs",
        "google_docs",
        "oauth",
        lambda secret: {"access_token": secret},
        {"/drive/v3/about": {"user": {"displayName": "Ops"}}},
    ),
    Kind(
        "jenkins",
        "jenkins",
        "pat",
        lambda secret: {"username": "ops", "api_token": secret},
        {
            "/job/folder/job/service/api/json": {"name": "service", "buildable": True},
            "/api/json": {"_class": "hudson.model.Hudson", "mode": "NORMAL"},
        },
        base_url="https://jenkins.example.test",
        default={"job": "folder/service"},
        default_route="/job/folder/job/service/api/json",
        named="folder/service",
    ),
    Kind(
        "circleci",
        "circleci",
        "api_key",
        _api_key,
        {
            "/api/v2/me": {"id": "u1", "login": "ops"},
            "/project/gh%2Facme%2Fservice": {"slug": "gh/acme/service", "id": "p1"},
        },
        default={"project_slug": "gh/acme/service"},
        default_route="/project/gh%2Facme%2Fservice",
        named="gh/acme/service",
    ),
    Kind(
        "azure_pipelines",
        "azure_pipelines",
        "pat",
        _token,
        {"/acme/Operations/_apis/pipelines": {"count": 0, "value": []}},
        config={"organization": "acme"},
        default={"project": "Operations"},
        default_route="/Operations/_apis/pipelines",
        named="Operations",
        always_scoped=True,
    ),
    Kind(
        "terraform_cloud",
        "terraform_cloud",
        "api_key",
        _api_key,
        {
            "/organizations/acme/workspaces": {"data": []},
            "/workspaces/ws-1": {"data": {"id": "ws-1", "type": "workspaces"}},
        },
        config={"organization": "acme"},
        default={"workspace_id": "ws-1"},
        default_route="/workspaces/ws-1",
        named="ws-1",
    ),
    Kind(
        "argocd",
        "argocd",
        "pat",
        _token,
        {
            "/api/v1/applications/payments": {"metadata": {"name": "payments"}},
            "/api/v1/applications": {"items": []},
        },
        base_url="https://argocd.example.test",
        default={"application": "payments"},
        default_route="/applications/payments",
        named="payments",
        public={"/api/version": {"Version": "v3.6.1"}},
    ),
    Kind(
        "ansible",
        "ansible",
        "pat",
        _token,
        {"/api/v2/job_templates/": {"count": 0, "results": []}},
        base_url="https://controller.example.test",
        public={"/api/v2/ping/": {"version": "24.6.1", "active_node": "awx-1"}},
    ),
    Kind(
        "statuspage",
        "statuspage",
        "api_key",
        _api_key,
        {"/v1/pages/PG1": {"id": "PG1", "name": "Status"}},
        default={"page_id": "PG1"},
        default_route="/pages/PG1",
        named="PG1",
        always_scoped=True,
    ),
    Kind(
        "kubernetes",
        "kubernetes",
        "pat",
        _token,
        {"/api/v1/namespaces/payments/pods": {"kind": "PodList", "items": []}},
        base_url="https://k8s.example.test:6443",
        default={"namespace": "payments"},
        default_route="/namespaces/payments/pods",
        named="payments",
        public={"/version": {"major": "1", "minor": "30", "gitVersion": "v1.30.0"}},
        always_scoped=True,
    ),
    Kind(
        "zendesk",
        "zendesk",
        "basic",
        lambda secret: {"email": "ops@example.test", "api_token": secret},
        {"/api/v2/users/me.json": {"user": {"id": 1, "name": "Ops", "role": "agent"}}},
        base_url="https://acme.zendesk.test",
        public={
            "/api/v2/users/me.json": {
                "user": {"id": None, "name": "Anonymous user", "role": "end-user"}
            }
        },
    ),
    Kind(
        "freshservice",
        "freshservice",
        "api_key",
        _api_key,
        {"/api/v2/tickets": {"tickets": []}},
        base_url="https://acme.freshservice.test",
    ),
    Kind(
        "asana",
        "asana",
        "pat",
        _token,
        {
            "/users/me": {"data": {"gid": "1", "name": "Ops"}},
            "/projects/1200": {"data": {"gid": "1200", "name": "Ops board"}},
        },
        default={"project_id": "1200"},
        default_route="/projects/1200",
        named="1200",
    ),
    Kind(
        "custom",
        "custom",
        "pat",
        _token,
        {"/ready": {"status": "ok"}},
        base_url="https://service.example.test",
        config={"health_path": "/ready"},
    ),
]
BY_ID = {item.id: item for item in KINDS}
SCOPED = [item.id for item in KINDS if item.default_route]
UNSCOPED = [item.id for item in KINDS if not item.always_scoped]
# A Custom HTTP connector probes whatever endpoint the operator names, and a
# health page may be HTML: there is no provider API to recognize.
HTML_CHECKED = [item.id for item in KINDS if item.kind != "custom"]


def _target(request: httpx.Request) -> str:
    return request.url.raw_path.decode("ascii") + " " + request.content.decode()


def _wrong(request: httpx.Request) -> bool:
    for value in request.headers.values():
        if value.startswith("Basic "):
            value = base64.b64decode(value[6:]).decode()
        if WRONG in value:
            return True
    return False


def _answer(table: dict[str, Any], request: httpx.Request) -> httpx.Response | None:
    target = _target(request)
    for key in sorted(table, key=len, reverse=True):
        if key in target:
            return httpx.Response(200, json=table[key])
    return None


async def _test(
    item: Kind,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    secret: str = GOOD,
    with_default: bool = True,
):
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    adapter = type(get_adapter(item.kind))(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(record)
        )
    )
    config = {**item.config, **(item.default if with_default else {})}
    connector = IntegrationConnector(
        kind=item.kind,
        name=item.id,
        base_url=item.base_url,
        auth_type=item.auth_type,
        config=config,
    )
    result = await adapter.safe_invoke("test_connection", connector, item.auth(secret))
    return result, requests


def _provider(item: Kind, *, missing_default: bool = False):
    def handler(request: httpx.Request) -> httpx.Response:
        if _wrong(request):
            return _answer(item.public, request) or httpx.Response(
                401, json={"message": "Bad credentials"}
            )
        if missing_default and item.default_route in _target(request):
            return item.missing or httpx.Response(404, json={"message": "Not Found"})
        return _answer(item.routes, request) or httpx.Response(
            404, json={"message": "Not Found"}
        )

    return handler


def test_the_walk_covers_every_kind_with_an_adapter():
    adapters = {kind.kind for kind in list_kinds() if get_adapter(kind.kind)}
    assert {item.kind for item in KINDS} == adapters


@pytest.mark.parametrize("kind_id", list(BY_ID))
@pytest.mark.parametrize("with_default", [False, True])
async def test_a_wrong_credential_fails(kind_id, with_default):
    item = BY_ID[kind_id]
    if not with_default and item.always_scoped:
        pytest.skip("the default always applies")
    result, requests = await _test(
        item, _provider(item), secret=WRONG, with_default=with_default
    )
    assert result.ok is False, result.data
    assert requests, "the test must ask the provider"


@pytest.mark.parametrize("kind_id", HTML_CHECKED)
@pytest.mark.parametrize("with_default", [False, True])
async def test_a_page_answering_200_fails(kind_id, with_default):
    item = BY_ID[kind_id]
    if not with_default and item.always_scoped:
        pytest.skip("the default always applies")

    def sign_in_page(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=b"<html><body><form>Sign in</form></body></html>",
        )

    result, _ = await _test(item, sign_in_page, with_default=with_default)
    assert result.ok is False, result.data
    assert "page" in result.error or "base URL" in result.error, result.error


@pytest.mark.parametrize("kind_id", SCOPED)
async def test_a_credential_that_reaches_the_default_passes(kind_id):
    item = BY_ID[kind_id]
    result, requests = await _test(item, _provider(item))
    assert result.ok is True, result.error
    assert any(item.default_route in _target(r) for r in requests)


@pytest.mark.parametrize("kind_id", SCOPED)
async def test_a_credential_that_cannot_reach_the_default_names_it(kind_id):
    item = BY_ID[kind_id]
    result, _ = await _test(item, _provider(item, missing_default=True))
    assert result.ok is False, result.data
    assert item.named in result.error


@pytest.mark.parametrize("kind_id", UNSCOPED)
async def test_a_working_credential_passes_without_a_default(kind_id):
    item = BY_ID[kind_id]
    result, _ = await _test(item, _provider(item), with_default=False)
    assert result.ok is True, result.error


# One message each for credential, permission, address and certificate.


async def test_the_messages_tell_the_failures_apart():
    item = BY_ID["gitea"]

    def status(code):
        return lambda request: httpx.Response(code, json={"message": "no"})

    rejected, _ = await _test(item, status(401))
    assert rejected.error == (
        "Gitea rejected the credential (Gitea HTTP 401: no). Check it, and "
        "the username or email where one is needed, and save it again."
    )
    refused, _ = await _test(item, status(403))
    assert refused.error == (
        "Gitea refused to show the repository 'acme/service' to this "
        "credential (Gitea HTTP 403: no). Give the credential access to it, "
        "or change the default."
    )
    unscoped, _ = await _test(item, status(403), with_default=False)
    assert unscoped.error == (
        "Gitea refused this read (Gitea HTTP 403: no): the credential lacks a "
        "permission or scope it needs."
    )
    nowhere, _ = await _test(item, status(404), with_default=False)
    assert nowhere.error == (
        "Gitea answered Gitea HTTP 404: no where its API should be. Check the base URL."
    )


async def test_a_certificate_and_an_unreachable_address_are_told_apart():
    item = BY_ID["gitea"]

    def untrusted(request):
        error = ssl.SSLCertVerificationError(1, "certificate verify failed")
        error.verify_code = 19
        raise httpx.ConnectError("certificate verify failed") from error

    def refused(request):
        raise httpx.ConnectError("[Errno 61] Connection refused")

    certificate, _ = await _test(item, untrusted)
    assert certificate.error.startswith(
        "Gitea's TLS certificate is not trusted by OpsMender"
    )
    unreachable, _ = await _test(item, refused)
    assert unreachable.error == (
        "OpsMender could not connect to Gitea at the base URL ([Errno 61] "
        "Connection refused). Check the address and that OpsMender can reach it."
    )


# Provider-specific refusals that read as success by status alone.


async def test_an_azure_devops_sign_in_page_is_a_rejected_credential():
    item = BY_ID["azure_devops"]

    def sign_in(request):
        return httpx.Response(
            203, headers={"Content-Type": "text/html"}, content=b"<html>Sign in</html>"
        )

    result, requests = await _test(item, sign_in, with_default=False)
    assert result.ok is False
    assert "did not accept the credential" in result.error
    # Azure DevOps is asked to answer 401 instead of its sign-in page.
    assert requests[0].headers["X-TFS-FedAuthRedirect"] == "Suppress"


async def test_a_zendesk_end_user_is_not_enough():
    item = BY_ID["zendesk"]

    def end_user(request):
        return httpx.Response(
            200, json={"user": {"id": 5, "name": "Customer", "role": "end-user"}}
        )

    result, _ = await _test(item, end_user)
    assert result.ok is False
    assert "end user" in result.error


async def test_kubernetes_needs_a_credential():
    item = BY_ID["kubernetes"]
    adapter = type(get_adapter("kubernetes"))(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(_provider(item))
        )
    )
    connector = IntegrationConnector(
        kind="kubernetes",
        name="k8s",
        base_url=item.base_url,
        auth_type="pat",
        config={"namespace": "payments"},
    )
    result = await adapter.safe_invoke("test_connection", connector, {"token": ""})
    assert result.ok is False
    assert "token" in result.error


async def test_a_bitbucket_token_limited_to_the_repository_passes():
    """AT-13: a repository or workspace token cannot read the account."""
    item = BY_ID["bitbucket-cloud"]

    def scoped(request):
        if item.default_route in _target(request):
            return httpx.Response(200, json=item.routes[item.default_route])
        return httpx.Response(403, json={"error": {"message": "Forbidden"}})

    result, requests = await _test(item, scoped)
    assert result.ok is True, result.error
    assert [r.url.path for r in requests] == ["/2.0/repositories/acme/service"]

    # Without a default repository the account is read, which such a token
    # may not do: the refusal says what to set.
    unscoped, _ = await _test(item, scoped, with_default=False)
    assert unscoped.ok is False
    assert unscoped.error.endswith(
        "If this credential is limited to a repository or workspace, set the "
        "connector's default repository and test again."
    )
