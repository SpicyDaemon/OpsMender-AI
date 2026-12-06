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
(e) with no default configured, a working credential passes;
(f) a provider that serves a wrong credential as an anonymous caller (Jira
    does: Atlassian's trackers JRACLOUD-94680, JRASERVER-78126,
    JRACLOUD-97088), so its default answers that caller 200 when public and
    404 when not, while its account route refuses it or names it
    anonymous: the test must fail and blame the credential, never the
    default. A kind skips this case only with ``refuses_everywhere`` saying
    how we know the provider answers a wrong credential 401 even there;
    every other kind proves the credential on an account route first.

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
    # Why this kind may read only its default: how we know the provider
    # refuses a wrong credential with 401 even on a public default. Empty
    # for a kind whose test proves the credential on its own route first.
    refuses_everywhere: str = ""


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
        refuses_everywhere=(
            "GitHub's REST authentication docs: 'Authenticating with invalid "
            "credentials will initially return a 401'"
        ),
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
        refuses_everywhere=(
            "GitLab's REST authentication docs: 'If authentication information "
            "is not valid or is missing, GitLab returns ... 401'"
        ),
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
            "/acme/_apis/connectionData": {
                "authenticatedUser": {"id": "u1", "providerDisplayName": "Ops"}
            },
            "/acme/_apis/projects/Operations": {
                "id": "p1",
                "name": "Operations",
                "visibility": "private",
            },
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
        public={
            "/_apis/connectionData": {
                # A public organization's answer to an anonymous caller.
                "authenticatedUser": {
                    "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "descriptor": "System:PublicAccess;aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "providerDisplayName": "Anonymous",
                }
            }
        },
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
            "/wiki/rest/api/user/current": {"type": "known", "accountId": "a1"},
            "/wiki/api/v2/spaces/98765": {"id": "98765", "name": "INTG1"},
            "/wiki/api/v2/spaces": {"results": [{"id": "1"}]},
        },
        base_url="https://acme.atlassian.net/wiki",
        config={"edition": "cloud"},
        default={"space_id": "98765"},
        default_route="/spaces/98765",
        named="98765",
        public={
            "/wiki/rest/api/user/current": {"type": "anonymous"},
            # The public spaces, as an anonymous caller sees them.
            "/wiki/api/v2/spaces": {"results": [{"id": "1"}]},
        },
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
        refuses_everywhere=(
            "from memory, not confirmed in Jenkins' docs: a bad API token "
            "draws 401 even with anonymous read on"
        ),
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
        {
            "/acme/_apis/connectionData": {
                "authenticatedUser": {"id": "u1", "providerDisplayName": "Ops"}
            },
            "/acme/_apis/projects/Operations": {
                "id": "p1",
                "name": "Operations",
                "visibility": "private",
            },
            "/acme/Operations/_apis/pipelines": {"count": 0, "value": []},
        },
        config={"organization": "acme"},
        default={"project": "Operations"},
        default_route="/Operations/_apis/pipelines",
        named="Operations",
        public={
            "/_apis/connectionData": {
                # A public organization's answer to an anonymous caller.
                "authenticatedUser": {
                    "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "descriptor": "System:PublicAccess;aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "providerDisplayName": "Anonymous",
                }
            }
        },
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
        refuses_everywhere=(
            "the HCP Terraform API docs: 'All requests must be authenticated "
            "with a bearer token', an invalid one draws 401"
        ),
    ),
    Kind(
        "argocd",
        "argocd",
        "pat",
        _token,
        {
            "/api/v1/session/userinfo": {
                "loggedIn": True,
                "username": "ops",
                "iss": "argocd",
            },
            "/api/v1/applications/payments": {"metadata": {"name": "payments"}},
            "/api/v1/applications": {"items": []},
        },
        base_url="https://argocd.example.test",
        default={"application": "payments"},
        default_route="/applications/payments",
        named="payments",
        public={
            "/api/version": {"Version": "v3.6.1"},
            # Argo CD answers the user info whatever the token (M1-191);
            # ``loggedIn`` false is left out of its JSON.
            "/api/v1/session/userinfo": {},
        },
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
        {"/v1/pages/PG1": {"id": "PG1", "name": "Status"}, "/v1/pages": []},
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
        refuses_everywhere=(
            "the Kubernetes authentication docs: a request with an invalid "
            "bearer token gets 401, it is not made anonymous"
        ),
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
        # A Custom HTTP connector probes whatever endpoint the operator
        # names; with the answer it is told to expect (M1-193), a page from
        # a proxy or a sign-in screen fails like any other kind's.
        config={"health_path": "/ready", "expected_json_key": "status"},
    ),
]
BY_ID = {item.id: item for item in KINDS}
SCOPED = [item.id for item in KINDS if item.default_route]
UNSCOPED = [item.id for item in KINDS if not item.always_scoped]
HTML_CHECKED = list(BY_ID)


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


def _anonymous_default(item: Kind, *, public: bool):
    """A provider that serves a wrong credential as an anonymous caller.

    Its account and identity routes refuse that caller (or name it as
    anonymous); the default answers it as it answers anyone: 200 when the
    default is public, 404 when it is not.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if not _wrong(request):
            return _answer(item.routes, request) or httpx.Response(404, json={})
        if item.default_route in _target(request):
            answer = (
                _answer(item.routes, request) or httpx.Response(200, json={})
                if public
                else httpx.Response(404, json={"message": "Not Found"})
            )
            # The marker ServiceNow sets for a caller who is not signed in;
            # other providers ignore it.
            answer.headers["X-Is-Logged-In"] = "false"
            return answer
        return _answer(item.public, request) or httpx.Response(
            401, json={"message": "You are not authenticated."}
        )

    return handler


# A kind whose test reads only its default must know the provider refuses a
# wrong credential with 401 there too; every other kind proves the
# credential first.
ANONYMOUS_DEFAULT = [item.id for item in KINDS if item.default_route]


@pytest.mark.parametrize("kind_id", ANONYMOUS_DEFAULT)
@pytest.mark.parametrize("public", [True, False])
async def test_a_wrong_credential_fails_on_a_default_anyone_may_read(kind_id, public):
    item = BY_ID[kind_id]
    if item.refuses_everywhere:
        pytest.skip(item.refuses_everywhere)
    result, _ = await _test(item, _anonymous_default(item, public=public), secret=WRONG)
    assert result.ok is False, result.data
    # The credential is blamed, never the default.
    assert "credential" in result.error, result.error
    assert item.named not in result.error, result.error


def _scope_error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"code": status, "message": message})


# A valid credential granted only what the connector's real calls need may
# be refused the identity route; with a default set, the default's read
# decides. Each kind's identity route and how its provider says so.
NARROW_IDENTITY = {
    "gitea": ("/api/v1/user", _scope_error(403, "token does not have the user scope")),
    "bitbucket-cloud": ("/2.0/user", _scope_error(403, "Forbidden")),
    "bitbucket-data-center": ("/rest/api/1.0/users", _scope_error(403, "Forbidden")),
    "azure_devops": ("/_apis/connectionData", _scope_error(401, "Unauthorized")),
    "azure_pipelines": ("/_apis/connectionData", _scope_error(401, "Unauthorized")),
    "jira": ("/myself", _scope_error(401, "Unauthorized; scope does not match")),
    "confluence": (
        "/user/current",
        _scope_error(401, "Unauthorized; scope does not match"),
    ),
    "notion": ("/v1/users/me", _scope_error(403, "restricted_resource")),
    "asana": ("/users/me", _scope_error(403, "Forbidden: missing scope users:read")),
    "statuspage": ("/v1/pages", _scope_error(403, "Forbidden")),
}


@pytest.mark.parametrize("kind_id", list(NARROW_IDENTITY))
async def test_a_credential_refused_only_its_identity_passes_on_its_default(kind_id):
    item = BY_ID[kind_id]
    route, refusal = NARROW_IDENTITY[kind_id]

    def narrow(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(route):
            return httpx.Response(refusal.status_code, json=refusal.json())
        return _answer(item.routes, request) or httpx.Response(404, json={})

    result, requests = await _test(item, narrow)
    assert result.ok is True, result.error
    assert any(item.default_route in _target(r) for r in requests)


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
    # The address is blamed, not the credential or the default.
    assert result.error.startswith("The base URL "), result.error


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
    assert result.error == (
        "Azure DevOps rejected the credential (Azure DevOps HTTP 203: it "
        "answered with its sign-in page). Check it, and the username or email "
        "where one is needed, and save it again."
    )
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
    # The account's 403 says Bitbucket knows the token; the repository
    # proves its reach.
    assert [r.url.path for r in requests] == [
        "/2.0/user",
        "/2.0/repositories/acme/service",
    ]

    # Refused the account outright (401), a token reading a private
    # repository is still known: an anonymous caller never reads one. On a
    # public repository it cannot be told from a wrong credential.
    for hidden, passes in ((True, True), (False, False)):

        def refused(request, hidden=hidden):
            if item.default_route in _target(request):
                body = {**item.routes[item.default_route], "is_private": hidden}
                return httpx.Response(200, json=body)
            return httpx.Response(401, json={"error": {"message": "Unauthorized"}})

        outcome, _ = await _test(item, refused)
        assert outcome.ok is passes, outcome
    assert "cannot tell it from a wrong credential" in outcome.error

    # Without a default repository the account is read, which such a token
    # may not do: the refusal says what to set.
    unscoped, _ = await _test(item, scoped, with_default=False)
    assert unscoped.ok is False
    assert unscoped.error.endswith(
        "If this credential is limited to a repository or workspace, set the "
        "connector's default repository and test again."
    )


async def test_a_rate_limit_is_not_blamed_on_the_credential_or_the_default():
    item = BY_ID["github"]

    def limited(request):
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0"},
            json={"message": "API rate limit exceeded for user ID 1."},
        )

    result, _ = await _test(item, limited)
    assert result.error == (
        "GitHub is rate limiting this credential (GitHub HTTP 403 (rate "
        "limited): API rate limit exceeded for user ID 1). Wait, and test "
        "again: the credential and the default were not checked."
    )
    too_many, _ = await _test(
        BY_ID["asana"], lambda request: httpx.Response(429, json={})
    )
    assert too_many.error.startswith("Asana is rate limiting this credential")


@pytest.mark.parametrize("status", [200, 400])
async def test_a_linear_authentication_error_blames_the_key_not_the_team(status):
    item = BY_ID["linear"]

    def unauthenticated(request):
        return httpx.Response(
            status,
            json={
                "errors": [
                    {
                        "message": "Authentication required, not authenticated",
                        "extensions": {"type": "authentication error"},
                    }
                ]
            },
        )

    result, _ = await _test(item, unauthenticated)
    assert result.error == (
        f"Linear rejected the credential (Linear HTTP {status}: Authentication "
        "required, not authenticated). Check it, and the username or email "
        "where one is needed, and save it again."
    )


async def test_without_a_default_a_scope_mismatch_is_not_called_a_wrong_credential():
    item = BY_ID["jira"]

    def narrow(request):
        if request.url.path.endswith("/myself"):
            return _scope_error(401, "Unauthorized; scope does not match")
        return httpx.Response(404, json={})

    result, _ = await _test(item, narrow, with_default=False)
    assert result.error == (
        "Jira knows the credential, but it was not granted a scope this read "
        "needs (Jira HTTP 401: Unauthorized; scope does not match). Grant the "
        "scope, or set the connector's default so Test reads that instead."
    )


ANONYMOUS_AZURE = {
    "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    "descriptor": "System:PublicAccess;aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    "providerDisplayName": "Anonymous",
}


def _azure(identity: httpx.Response | None, visibility: str | None):
    """An Azure DevOps organization: how the connection data answers this
    token, and the project's visibility on every other route (``None``:
    every other route answers 401, as the connection data does)."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/_apis/connectionData"):
            if identity is None:
                return httpx.Response(401, json={"message": "Unauthorized"})
            return httpx.Response(identity.status_code, json=identity.json())
        if visibility is None:
            return httpx.Response(401, json={"message": "Unauthorized"})
        if path.endswith("/_apis/pipelines"):
            return httpx.Response(200, json={"count": 0, "value": []})
        return httpx.Response(
            200, json={"id": "p1", "name": "Operations", "visibility": visibility}
        )

    return handler


@pytest.mark.parametrize("kind_id", ["azure_devops", "azure_pipelines"])
@pytest.mark.parametrize("status", [401, 403])
async def test_azure_refused_the_connection_data_needs_a_private_project(
    kind_id, status
):
    """With the connection data refused, a public project's 200 may be an
    anonymous answer and proves nothing; a private project answers no
    anonymous caller."""
    item = BY_ID[kind_id]
    provider = "Azure DevOps" if kind_id == "azure_devops" else "Azure Pipelines"
    refused = httpx.Response(status, json={"message": "Unauthorized"})
    public, _ = await _test(item, _azure(refused, "public"))
    assert public.ok is False
    assert public.error.startswith(
        f"{provider} could not prove the token: it may not read the connection "
        "data, and the project 'Operations' is public"
    )
    private, requests = await _test(item, _azure(refused, "private"))
    assert private.ok is True, private.error
    assert any(r.url.path.endswith("/_apis/projects/Operations") for r in requests)


@pytest.mark.parametrize("kind_id", ["azure_devops", "azure_pipelines"])
async def test_azure_wrong_tokens_as_a_public_organization_answers_them(kind_id):
    """Observed on a public organization: a malformed token is served as an
    anonymous caller on every route, and a well formed wrong PAT draws 401
    on every route. Both fail as a rejected credential."""
    item = BY_ID[kind_id]
    anonymous = httpx.Response(
        200,
        json={"authenticatedUser": ANONYMOUS_AZURE, "authorizedUser": ANONYMOUS_AZURE},
    )
    served, _ = await _test(item, _azure(anonymous, "public"), secret=WRONG)
    assert served.ok is False
    assert "rejected the credential" in served.error
    refused, _ = await _test(item, _azure(None, None), secret=WRONG)
    assert refused.ok is False
    assert "rejected the credential" in refused.error
