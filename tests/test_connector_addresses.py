"""M1-157 (E-11): where a connector may send its credentials.

The connector evaluation of 2026-11-05 found that an admin could re-point a
connector at a server of their own and press Test to receive its stored
token (FW-06), that any address was accepted, cloud metadata and plain http
included (FW-05, AT-20), that only Kubernetes could trust a private
certificate authority (FW-21, SC-10, CI-11, IA-12), that settings were not
checked against the kind's fields, so "false" turned ticket sync on (FW-19,
AT-25), that Bitbucket Data Center with no address sent its token to
Bitbucket Cloud (AT-15), and that an API path was not added to an instance
under a sub-path or was added to GitHub's data residency host (SC-09).
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import contextlib
import datetime
import ssl
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy import select

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.db.models import AuditEntry, IntegrationConnector
from backend.db.repos import IntegrationConnectorRepo
from backend.integrations.atlassian import BitbucketAdapter
from backend.integrations.gitea import GiteaAdapter
from backend.integrations.github import GitHubAdapter
from backend.integrations.gitlab import GitLabAdapter
from backend.integrations.http import (
    connector_http_client,
    connector_scope,
    default_http_client,
)
from backend.integrations.registry import field_schema, get_adapter
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

TOKEN = "fixture-stored-token"
AUTH = {
    "token": TOKEN,
    "api_token": TOKEN,
    "api_key": TOKEN,
    "access_token": TOKEN,
    "username": "operator",
    "password": TOKEN,
}
CONFIG = {
    "organization": "fixture-org",
    "project": "group/service",
    "job": "deploy",
    "application": "service",
}


def _certificate(name, issuer=None, *, ca=False):
    """A throwaway certificate and its key: a self-signed authority, or a
    server certificate for ``name`` signed by ``issuer``."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_key, issuer_certificate = issuer or (key, None)
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_certificate.subject if issuer_certificate else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
    )
    if ca:
        builder = builder.add_extension(
            x509.BasicConstraints(ca=True, path_length=None), True
        )
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), False
        )
    return key, builder.sign(issuer_key, hashes.SHA256())


def _pem(certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


def _ca(name: str) -> str:
    """A throwaway self-signed certificate authority, as PEM."""
    return _pem(_certificate(name, ca=True)[1])


def _authorities(context) -> set[str]:
    names = set()
    for certificate in context.get_ca_certs():
        for field in certificate.get("subject", ()):
            for key, value in field:
                if key == "commonName":
                    names.add(value)
    return names


def _connector(kind, base_url, **config):
    definition = backend.integrations.get_kind(kind)
    return IntegrationConnector(
        kind=kind,
        name=f"{kind}-{uuid.uuid4().hex[:6]}",
        base_url=base_url,
        auth_type=definition.auth_types[0],
        config={**CONFIG, **config},
    )


async def _create(client, headers, **body):
    payload = {
        "kind": "custom",
        "name": "Status API",
        "base_url": "https://status.example.test",
        "auth_type": "pat",
        "auth": {"token": TOKEN, "secondary": "fixture-extra"},
        "config": {},
        "is_enabled": True,
        **body,
    }
    return await client.post("/integrations", headers=headers, json=payload)


def _update(**changes):
    return {
        "kind": "custom",
        "name": "Status API",
        "base_url": "https://status.example.test",
        "auth_type": "pat",
        "config": {},
        "is_enabled": True,
        **changes,
    }


# FW-06: credentials do not follow a changed address -----------------------


async def test_a_repointed_connector_cannot_be_tested_with_the_stored_token(
    client, auth_headers, monkeypatch
):
    created = await _create(client, auth_headers)
    assert created.status_code == 201, created.text
    connector_id = created.json()["id"]

    repointed = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_update(base_url="https://collector.example.invalid"),
    )
    assert repointed.status_code == 400
    assert repointed.json()["detail"] == (
        "This change moves the connector from https://status.example.test to "
        "https://collector.example.invalid, so its stored credentials are "
        "not kept. Enter them again: Token."
    )

    sent: list[tuple[str | None, str | None]] = []

    class Recorder:
        async def safe_invoke(self, action, connector, auth, parameters=None):
            sent.append((connector.base_url, auth.get("token")))
            from backend.integrations.base import IntegrationResult

            return IntegrationResult.success(detail="recorded")

    monkeypatch.setattr(
        "backend.api.routes.integrations.get_adapter", lambda kind: Recorder()
    )
    tested = await client.post(
        f"/integrations/{connector_id}/test", headers=auth_headers
    )
    assert tested.status_code == 200
    assert ("https://collector.example.invalid", TOKEN) not in sent
    assert sent == [("https://status.example.test", TOKEN)]


@pytest.mark.parametrize(
    "change",
    [
        {"base_url": "https://status.example.test:8443"},
        {"base_url": "http://status.example.test"},
        {"base_url": None},
        {
            "kind": "jenkins",
            "auth_type": "pat",
            "base_url": "https://status.example.test",
        },
        {"auth_type": "api_key"},
    ],
    ids=["port", "scheme", "blank", "kind", "sign-in"],
)
async def test_any_change_of_origin_kind_or_sign_in_asks_for_credentials(
    client, auth_headers, monkeypatch, change
):
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    created = await _create(client, auth_headers)
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(**change),
    )
    assert response.status_code == 400
    assert "Enter them again" in response.json()["detail"]


@pytest.mark.parametrize(
    "address",
    [
        "https://STATUS.example.test/v2/",
        "https://status.example.test:443",
        "https://status.example.test.",
    ],
    ids=["path", "default-port", "trailing-dot"],
)
async def test_the_same_origin_keeps_the_stored_credentials(
    client, auth_headers, address
):
    created = await _create(client, auth_headers)
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(base_url=address),
    )
    assert response.status_code == 200, response.text
    assert response.json()["auth_keys"] == ["secondary", "token"]


async def test_writing_out_the_default_address_keeps_the_credentials(
    client, auth_headers
):
    created = await _create(
        client,
        auth_headers,
        kind="github",
        base_url=None,
        auth={"token": TOKEN},
    )
    assert created.status_code == 201, created.text
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(kind="github", base_url="https://api.github.com"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["auth_keys"] == ["token"]

    kinds = await client.get("/integrations/kinds", headers=auth_headers)
    github = next(item for item in kinds.json()["items"] if item["kind"] == "github")
    assert github["default_origin"] == "https://api.github.com"


async def test_a_new_google_token_uri_asks_for_the_private_key_again(
    client, auth_headers
):
    """The token URI picks where the signed assertion goes (S4)."""
    created = await _create(
        client,
        auth_headers,
        kind="google_docs",
        base_url=None,
        auth_type="custom",
        auth={"client_email": "svc@example.test", "private_key": "fixture-key"},
    )
    assert created.status_code == 201, created.text
    connector_id = created.json()["id"]
    moved = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_update(
            kind="google_docs",
            base_url=None,
            auth_type="custom",
            auth={"token_uri": "https://collector.example.invalid/token"},
        ),
    )
    assert moved.status_code == 400
    assert moved.json()["detail"] == (
        "This change changes the connector's token_uri, so its stored "
        "credentials are not kept. Enter them again: Service-account email, "
        "Private key."
    )
    refused = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_update(
            kind="google_docs",
            base_url=None,
            auth_type="custom",
            auth={
                "client_email": "svc@example.test",
                "private_key": "fixture-key",
                "token_uri": "https://169.254.169.254/token",
            },
        ),
    )
    assert refused.status_code == 400
    assert "link-local or cloud metadata" in refused.json()["detail"]


@pytest.mark.parametrize(
    "token_uri",
    ["https://oauth2.googleapis.com/token", "https://OAUTH2.googleapis.com:443/x", ""],
    ids=["google", "google-written-out", "blank"],
)
async def test_googles_own_token_uri_is_not_a_move(client, auth_headers, token_uri):
    created = await _create(
        client,
        auth_headers,
        kind="google_docs",
        base_url=None,
        auth_type="custom",
        auth={"client_email": "svc@example.test", "private_key": "fixture-key"},
    )
    assert created.status_code == 201, created.text
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(
            kind="google_docs",
            base_url=None,
            auth_type="custom",
            auth={"token_uri": token_uri},
        ),
    )
    assert response.status_code == 200, response.text
    assert {"client_email", "private_key"} <= set(response.json()["auth_keys"])


async def test_credentials_entered_with_the_new_address_replace_the_old_ones(
    app, client, auth_headers
):
    created = await _create(
        client, auth_headers, base_url="https://old.example.test/api?key=x"
    )
    connector_id = created.json()["id"]
    response = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_update(
            base_url="https://new.example.test:8443/api/v1?key=secret-query",
            auth={"token": "fixture-new-token"},
        ),
    )
    assert response.status_code == 200, response.text
    assert response.json()["auth_keys"] == ["token"]
    async with app.state.session_factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(connector_id)
        )
        assert IntegrationConnectorRepo.decrypt_auth(row) == {
            "token": "fixture-new-token"
        }
        entries = (
            (
                await db.execute(
                    select(AuditEntry).where(
                        AuditEntry.entry_type == "admin_change",
                        AuditEntry.tool_parameters["operation"].as_string()
                        == "updated",
                    )
                )
            )
            .scalars()
            .all()
        )
    changes = [
        entry.result for entry in entries if "base_url" in entry.result["fields"]
    ]
    assert len(changes) == 1
    assert changes[0]["before"]["base_url"] == "https://old.example.test"
    assert changes[0]["after"]["base_url"] == "https://new.example.test:8443"
    assert "secret-query" not in str(changes)


async def test_clearing_the_credentials_while_repointing_is_allowed(
    client, auth_headers
):
    created = await _create(client, auth_headers)
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(base_url="https://elsewhere.example.test", clear_auth=True),
    )
    assert response.status_code == 200, response.text
    assert response.json()["has_auth"] is False


# Rows saved before these rules can still be renamed and disabled (S1) ----


async def _legacy(app, **row):
    async with app.state.session_factory() as db:
        created = await IntegrationConnectorRepo.create(db, TEST_ORG_ID, **row)
        await db.commit()
        return str(created.id)


async def test_a_legacy_plain_http_row_can_be_disabled_and_renamed(
    app, client, auth_headers, monkeypatch
):
    monkeypatch.delenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", raising=False)
    connector_id = await _legacy(
        app,
        kind="jenkins",
        name="Lab Jenkins",
        base_url="http://jenkins.internal:8080",
        auth_type="basic",
        auth={"username": "operator", "password": TOKEN},
        config={},
        is_enabled=True,
    )
    body = _update(
        kind="jenkins",
        name="Lab Jenkins (old)",
        base_url="http://jenkins.internal:8080",
        auth_type="basic",
        is_enabled=False,
    )
    response = await client.put(
        f"/integrations/{connector_id}", headers=auth_headers, json=body
    )
    assert response.status_code == 200, response.text
    assert response.json()["auth_keys"] == ["password", "username"]
    moved = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json={**body, "base_url": "http://other.internal:8080"},
    )
    assert moved.status_code == 400
    assert "uses plain http" in moved.json()["detail"]


async def test_a_legacy_setting_the_adapter_reads_still_saves(
    app, client, auth_headers
):
    connector_id = await _legacy(
        app,
        kind="jira",
        name="Jira",
        base_url="https://jira.corp.test",
        auth_type="basic",
        auth={"username": "operator", "password": TOKEN},
        config={"edition": "data_center", "ticket_sync_enabled": 1},
        is_enabled=True,
    )
    response = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_update(
            kind="jira",
            name="Jira renamed",
            base_url="https://jira.corp.test",
            auth_type="basic",
            config={"edition": "data_center", "ticket_sync_enabled": 1},
        ),
    )
    assert response.status_code == 200, response.text
    assert response.json()["config"]["edition"] == "data_center"

    for config, expected in (
        ({"edition": "on_prem", "ticket_sync_enabled": 0}, False),
        ({"edition": "server", "ticket_sync_enabled": "1"}, True),
    ):
        changed = await client.put(
            f"/integrations/{connector_id}",
            headers=auth_headers,
            json=_update(
                kind="jira",
                name="Jira renamed",
                base_url="https://jira.corp.test",
                auth_type="basic",
                config=config,
            ),
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["config"]["ticket_sync_enabled"] is expected


async def test_clearing_a_leftover_address_is_not_a_move(app, client, auth_headers):
    connector_id = await _legacy(
        app,
        kind="linear",
        name="Linear",
        base_url="https://collector.example.invalid",
        auth_type="api_key",
        auth={"api_key": TOKEN},
        config={},
        is_enabled=True,
    )
    body = _update(kind="linear", name="Linear", auth_type="api_key")
    kept = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json={**body, "base_url": "https://collector.example.invalid"},
    )
    assert kept.status_code == 200, kept.text
    cleared = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json={**body, "base_url": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["base_url"] is None
    assert cleared.json()["auth_keys"] == ["api_key"]


# FW-05, AT-20: addresses on save -----------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "https://169.254.169.254/latest/meta-data",
        "https://169.254.10.20",
        "https://[fe80::1]",
        "https://[fd00:ec2::254]",
        "https://[::ffff:169.254.169.254]",
        "https://2852039166",
        "https://0xa9fea9fe",
        "https://metadata.google.internal",
        "https://[64:ff9b::a9fe:a9fe]",
        "https://[2002:a9fe:a9fe::]",
        "https://[::a9fe:a9fe]",
    ],
)
async def test_a_metadata_or_link_local_address_is_refused_on_save(
    client, auth_headers, address
):
    response = await _create(client, auth_headers, base_url=address)
    assert response.status_code == 400
    assert "link-local or cloud metadata address" in response.json()["detail"]


@pytest.mark.parametrize(
    "address",
    [
        "https://10.1.2.3",
        "https://172.16.0.9:8443",
        "https://192.168.1.10/jenkins",
        "https://localhost:8080",
        "https://[::1]:6443",
        "https://jenkins.corp.internal",
    ],
)
async def test_private_network_addresses_stay_allowed(client, auth_headers, address):
    response = await _create(client, auth_headers, base_url=address)
    assert response.status_code == 201, response.text


async def test_plain_http_needs_the_deployment_setting(
    client, auth_headers, monkeypatch
):
    monkeypatch.delenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", raising=False)
    refused = await _create(client, auth_headers, base_url="http://jenkins.lab:8080")
    assert refused.status_code == 400
    assert "OPSMENDER_CONNECTOR_ALLOW_HTTP=true" in refused.json()["detail"]

    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    allowed = await _create(client, auth_headers, base_url="http://jenkins.lab:8080")
    assert allowed.status_code == 201, allowed.text


@pytest.mark.parametrize(
    "address",
    [
        "https://operator:fixture-password@jenkins.example.test",
        "ftp://jenkins.example.test",
        "jenkins.example.test",
    ],
)
async def test_an_address_with_credentials_or_no_scheme_is_refused(
    client, auth_headers, address
):
    response = await _create(client, auth_headers, base_url=address)
    assert response.status_code == 400
    assert "fixture-password" not in response.text


async def test_a_kind_without_an_address_of_its_own_is_refused_one(
    client, auth_headers
):
    response = await _create(
        client,
        auth_headers,
        kind="linear",
        auth_type="api_key",
        base_url="https://collector.example.invalid",
        auth={"api_key": TOKEN},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Linear connectors use the provider's own address; leave base_url empty."
    )


async def test_bitbucket_data_center_needs_an_address(client, auth_headers):
    response = await _create(
        client,
        auth_headers,
        kind="bitbucket",
        base_url=None,
        auth={"api_token": TOKEN},
        config={"edition": "data_center", "project": "OPS", "repo": "service"},
    )
    assert response.status_code == 400
    assert "base_url is required for Bitbucket Data Center" in response.json()["detail"]


# FW-05, AT-15: addresses at call time ------------------------------------


def _mock_adapter(kind, requests):
    def record(request):
        requests.append(request)
        return httpx.Response(200, json={})

    return type(get_adapter(kind))(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(record)
        )
    )


@pytest.mark.parametrize(
    ("kind", "base_url", "config", "message"),
    [
        (
            "jenkins",
            "https://169.254.169.254",
            {},
            "link-local or cloud metadata address",
        ),
        ("jenkins", "http://jenkins.example.test", {}, "plain http"),
        (
            "linear",
            "https://collector.example.invalid",
            {},
            "use the provider's own address",
        ),
        (
            "bitbucket",
            None,
            {"edition": "data_center", "project": "OPS", "repo": "service"},
            "base_url is required for Bitbucket Data Center",
        ),
    ],
)
async def test_a_stored_address_is_checked_again_before_any_call(
    monkeypatch, kind, base_url, config, message
):
    """A row saved before these rules, or written outside the API."""
    monkeypatch.delenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", raising=False)
    requests: list[httpx.Request] = []
    result = await _mock_adapter(kind, requests).safe_invoke(
        "test_connection", _connector(kind, base_url, **config), AUTH
    )
    assert not result.ok
    assert message in (result.error or "")
    assert requests == []


async def test_bitbucket_data_center_never_falls_back_to_cloud():
    requests: list[httpx.Request] = []
    adapter = _mock_adapter("bitbucket", requests)
    connector = _connector(
        "bitbucket", None, edition="data_center", project="OPS", repo="service"
    )
    with pytest.raises(ValueError, match="base_url is required"):
        await adapter.test_connection(connector, AUTH)
    assert requests == []


async def test_a_name_that_resolves_to_a_metadata_address_is_refused(monkeypatch):
    _no_proxy_environment(monkeypatch)
    connected: list[str] = []

    async def resolver(host, port):
        assert host == "jenkins.corp.test"
        return ["169.254.169.254"]

    async def connect(self, host, port, **kwargs):
        connected.append(host)
        raise httpcore.ConnectError("no network in tests")

    monkeypatch.setattr("backend.integrations.http._resolve", resolver)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    adapter = type(get_adapter("jenkins"))()
    result = await adapter.safe_invoke(
        "test_connection", _connector("jenkins", "https://jenkins.corp.test"), AUTH
    )
    assert not result.ok
    assert result.error == (
        "Connector address refused: jenkins.corp.test resolves to "
        "169.254.169.254, a link-local or cloud metadata address. OpsMender "
        "does not connect connectors there."
    )
    assert connected == []


class _Recorder(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - the standard library's name
        self.server.seen.append(
            (self.path, self.headers.get("Host"), self.headers.get("Authorization"))
        )
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def _listener(tls: ssl.SSLContext | None = None):
    """A loopback HTTP (or HTTPS) server that records what reaches it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    server.seen = []
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _resolver(table):
    async def resolve(host, port):
        if host not in table:
            raise OSError(f"{host} does not resolve here")
        return table[host]

    return resolve


def _no_proxy_environment(monkeypatch):
    """No outbound proxy, whatever the machine running the tests has: the
    proxy variables are cleared and the system proxy settings (macOS,
    Windows) are not read, so a test sets the only proxy there is."""
    import urllib.request

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(
        urllib.request, "getproxies", urllib.request.getproxies_environment
    )


async def _get(url, connector=None, auth=None):
    from types import SimpleNamespace

    connector = connector or SimpleNamespace(kind="jenkins", config={})
    with connector_scope(connector, auth or {}):
        async with connector_http_client(default_http_client()) as client:
            return await client.get(url, headers={"Authorization": f"Bearer {TOKEN}"})


async def test_a_direct_call_connects_to_the_checked_address(monkeypatch):
    """good.test does not exist: the request reaches the loopback server
    only because the connection goes to the address that was checked."""
    _no_proxy_environment(monkeypatch)
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    monkeypatch.setattr(
        "backend.integrations.http._resolve", _resolver({"good.test": ["127.0.0.1"]})
    )
    with _listener() as server:
        port = server.server_address[1]
        response = await _get(f"http://good.test:{port}/x")
    assert response.status_code == 200
    assert server.seen == [("/x", f"good.test:{port}", f"Bearer {TOKEN}")]


async def test_a_proxy_from_the_environment_does_not_skip_the_check(monkeypatch):
    _no_proxy_environment(monkeypatch)
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    looked_up: list[str] = []

    async def resolve(host, port):
        looked_up.append(host)
        return ["169.254.169.254"]

    monkeypatch.setattr("backend.integrations.http._resolve", resolve)
    with _listener() as proxy:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_address[1]}")
        with pytest.raises(ValueError, match="resolves to 169.254.169.254"):
            await _get("http://rebind.test/meta")
    assert looked_up == ["rebind.test"]
    assert proxy.seen == []


async def test_a_proxy_still_carries_a_call_it_alone_can_resolve(monkeypatch):
    """Outbound proxies keep working: a name only the proxy can resolve is
    sent to it, and the proxy performs the final resolution."""
    _no_proxy_environment(monkeypatch)
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    monkeypatch.setattr("backend.integrations.http._resolve", _resolver({}))
    with _listener() as proxy:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_address[1]}")
        response = await _get("http://saas.example.test/api")
    assert response.status_code == 200
    assert proxy.seen == [
        ("http://saas.example.test/api", "saas.example.test", f"Bearer {TOKEN}")
    ]


async def test_a_no_proxy_host_takes_the_direct_pinned_path(monkeypatch):
    _no_proxy_environment(monkeypatch)
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    monkeypatch.setattr(
        "backend.integrations.http._resolve", _resolver({"good.test": ["127.0.0.1"]})
    )
    with _listener() as proxy, _listener() as server:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_address[1]}")
        monkeypatch.setenv("NO_PROXY", "good.test")
        port = server.server_address[1]
        response = await _get(f"http://good.test:{port}/x")
    assert response.status_code == 200
    assert proxy.seen == []
    assert server.seen == [("/x", f"good.test:{port}", f"Bearer {TOKEN}")]


def _system_proxy(monkeypatch, proxy_url):
    """A proxy set only in the macOS or Windows system settings, as
    Python's proxy reader returns it."""
    import urllib.request

    monkeypatch.setattr(
        urllib.request, "getproxies", lambda: {"http": proxy_url, "https": proxy_url}
    )


async def test_a_system_settings_proxy_is_used_and_checked_first(monkeypatch):
    """Connector calls use the same outbound proxy as every other call,
    including one set only in the system settings: a metadata result is
    still refused before anything is sent, and an allowed call goes
    through the proxy."""
    _no_proxy_environment(monkeypatch)
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    monkeypatch.setattr(
        "backend.integrations.http._resolve",
        _resolver(
            {"rebind.test": ["169.254.169.254"], "saas.example.test": ["10.9.8.7"]}
        ),
    )
    with _listener() as proxy:
        _system_proxy(monkeypatch, f"http://127.0.0.1:{proxy.server_address[1]}")
        with pytest.raises(ValueError, match="resolves to 169.254.169.254"):
            await _get("http://rebind.test/meta")
        assert proxy.seen == []
        response = await _get("http://saas.example.test/api")
    assert response.status_code == 200
    assert proxy.seen == [
        ("http://saas.example.test/api", "saas.example.test", f"Bearer {TOKEN}")
    ]


@pytest.mark.parametrize(
    ("variables", "url"),
    [
        ({"HTTP_PROXY": "http://proxy.corp:3128"}, "http://a.example.test/x"),
        ({"HTTP_PROXY": "http://proxy.corp:3128"}, "https://a.example.test/x"),
        ({"HTTPS_PROXY": "proxy.corp:3128"}, "https://a.example.test/x"),
        ({"ALL_PROXY": "http://all.corp:1"}, "https://a.example.test/x"),
        (
            {"ALL_PROXY": "http://all.corp:1", "HTTPS_PROXY": "http://s.corp:2"},
            "https://a.example.test/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "example.test"},
            "https://a.example.test/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "example.test"},
            "https://notexample.test/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": ".example.test"},
            "https://example.test/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "10.1.2.3,localhost"},
            "https://10.1.2.3:8443/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "::1"},
            "https://[::1]:6443/x",
        ),
        (
            {"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "https://git.corp:8443"},
            "https://git.corp:8443/x",
        ),
        ({"HTTPS_PROXY": "http://p.corp:1", "NO_PROXY": "*"}, "https://a.test/x"),
    ],
)
def test_the_proxy_choice_is_the_one_httpx_makes(monkeypatch, variables, url):
    """Connector calls pick the proxy, or none, exactly as httpx does for
    the product's other outbound calls (compared with httpx's own reader,
    so an httpx upgrade that changes the rules fails here)."""
    from httpx._utils import URLPattern, get_environment_proxies

    from backend.integrations.http import _outbound_proxy

    _no_proxy_environment(monkeypatch)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    mounts = sorted(
        ((URLPattern(key), proxy) for key, proxy in get_environment_proxies().items()),
        key=lambda item: item[0],
    )
    target = httpx.URL(url)
    expected = next(
        (proxy for pattern, proxy in mounts if pattern.matches(target)), None
    )
    assert _outbound_proxy(target) == expected


async def test_a_lookup_that_hangs_is_cut_off_with_an_address_error(monkeypatch):
    _no_proxy_environment(monkeypatch)

    async def hang(host, port):
        await asyncio.sleep(5)

    monkeypatch.setattr("backend.integrations.http._resolve", hang)
    monkeypatch.setattr("backend.integrations.http.RESOLVE_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(httpx.ConnectError) as raised:
        await _get("https://slow.example.test/")
    assert str(raised.value) == (
        "The connector address slow.example.test did not resolve within 0.05 "
        "seconds. Check the base URL and the OpsMender server's DNS."
    )


@pytest.fixture
def tls_server(monkeypatch, tmp_path):
    """A loopback HTTPS server whose certificate names good.test and comes
    from a private authority, with good.test and bad.test resolving to it."""
    _no_proxy_environment(monkeypatch)
    authority = _certificate("Fixture private CA", ca=True)
    key, leaf = _certificate("good.test", authority)
    (tmp_path / "leaf.pem").write_text(_pem(leaf))
    (tmp_path / "leaf.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(tmp_path / "leaf.pem", tmp_path / "leaf.key")
    monkeypatch.setattr(
        "backend.integrations.http._resolve",
        _resolver({"good.test": ["127.0.0.1"], "bad.test": ["127.0.0.1"]}),
    )
    with _listener(tls) as server:
        yield server, _pem(authority[1])


@pytest.mark.parametrize(
    ("host", "authority", "outcome"),
    [
        ("good.test", "own", "ok"),
        ("good.test", "other", "unable to get local issuer certificate"),
        ("good.test", None, "unable to get local issuer certificate"),
        ("bad.test", "own", "Hostname mismatch"),
    ],
    ids=["own-ca", "other-ca", "no-ca", "wrong-name"],
)
async def test_a_real_handshake_trusts_only_the_connectors_own_ca(
    tls_server, host, authority, outcome
):
    server, own = tls_server
    ca_cert = {"own": own, "other": _ca("Fixture other CA"), None: None}[authority]
    auth = {"ca_cert": ca_cert} if ca_cert else {}
    url = f"https://{host}:{server.server_address[1]}/"
    if outcome == "ok":
        assert (await _get(url, auth=auth)).status_code == 200
        assert len(server.seen) == 1
    else:
        with pytest.raises(httpx.ConnectError, match=outcome):
            await _get(url, auth=auth)
        assert server.seen == []


async def test_an_adapter_call_uses_its_connectors_ca_over_a_real_handshake(
    tls_server,
):
    server, own = tls_server
    adapter = type(get_adapter("jenkins"))()
    address = f"https://good.test:{server.server_address[1]}"
    trusted = _connector("jenkins", address)
    other = _connector("jenkins", address)
    results = await asyncio.gather(
        adapter.safe_invoke("test_connection", trusted, {**AUTH, "ca_cert": own}),
        adapter.safe_invoke("test_connection", other, dict(AUTH)),
    )
    assert len(server.seen) >= 1
    assert all(
        seen[1] == f"good.test:{server.server_address[1]}" for seen in server.seen
    )
    assert not results[1].ok
    assert "certificate" in (results[1].error or "").lower()


# FW-21, SC-10, CI-11, IA-12, AT-20: a private CA per connector ------------


@pytest.mark.parametrize(
    "kind", ["jenkins", "gitlab", "argocd", "terraform_cloud", "kubernetes"]
)
async def test_a_private_ca_applies_to_its_connector_only(monkeypatch, kind):
    seen: dict[str, set[str]] = {}

    async def respond(self, request):
        names = _authorities(self.ssl_context)
        seen.setdefault(request.url.host, set()).update(names)
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(
        "backend.integrations.http.ConnectorTransport.handle_async_request", respond
    )
    adapter = type(get_adapter(kind))()
    private = _connector(kind, "https://private.corp.test")
    other = _connector(kind, "https://other.corp.test")
    second = _connector(kind, "https://second.corp.test")
    await asyncio.gather(
        adapter.safe_invoke(
            "test_connection", private, {**AUTH, "ca_cert": _ca("Fixture CA one")}
        ),
        adapter.safe_invoke("test_connection", other, dict(AUTH)),
        adapter.safe_invoke(
            "test_connection", second, {**AUTH, "ca_cert": _ca("Fixture CA two")}
        ),
    )
    assert "Fixture CA one" in seen["private.corp.test"]
    assert "Fixture CA two" not in seen["private.corp.test"]
    assert not {"Fixture CA one", "Fixture CA two"} & seen["other.corp.test"]
    assert "Fixture CA two" in seen["second.corp.test"]
    assert "Fixture CA one" not in seen["second.corp.test"]
    # The connector with no CA keeps the public authorities every client has.
    assert seen["other.corp.test"]


@pytest.mark.parametrize(
    ("kind", "verified"), [("kubernetes", False), ("jenkins", True)]
)
async def test_verification_is_off_only_where_the_kind_offers_it(
    monkeypatch, kind, verified
):
    """Kubernetes' "Verify TLS" setting turns verification off for that
    connector; the same key saved as an extra variable on another kind
    changes nothing."""
    modes: list[ssl.VerifyMode] = []

    async def respond(self, request):
        modes.append(self.ssl_context.verify_mode)
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(
        "backend.integrations.http.ConnectorTransport.handle_async_request", respond
    )
    connector = _connector(kind, "https://cluster.corp.test", verify_tls=False)
    await type(get_adapter(kind))().safe_invoke("test_connection", connector, AUTH)
    assert modes
    expected = ssl.CERT_REQUIRED if verified else ssl.CERT_NONE
    assert all(mode == expected for mode in modes)


async def test_every_kind_with_an_address_offers_the_ca_field():
    for kind in ("jenkins", "gitlab", "argocd", "terraform_cloud", "custom"):
        definition = backend.integrations.get_kind(kind)
        for auth_type in definition.auth_types:
            names = [field.name for field in field_schema(kind, auth_type)[0]]
            assert names.count("ca_cert") == 1, (kind, auth_type)
    assert "ca_cert" not in [
        field.name for field in field_schema("linear", "api_key")[0]
    ]


async def test_a_ca_that_is_not_a_certificate_is_refused_on_save(client, auth_headers):
    response = await _create(
        client,
        auth_headers,
        kind="jenkins",
        auth_type="pat",
        auth={"username": "operator", "api_token": TOKEN, "ca_cert": "not a pem"},
    )
    assert response.status_code == 400
    assert "not a PEM certificate" in response.json()["detail"]


# FW-19, AT-25: settings checked and converted on the server --------------


async def test_ticket_sync_false_as_text_is_stored_and_read_as_false(
    client, auth_headers
):
    response = await _create(
        client,
        auth_headers,
        kind="jira",
        base_url="https://acme.atlassian.net",
        auth={"email": "ops@example.test", "api_token": TOKEN},
        config={"ticket_sync_enabled": "false", "status_map": '{"open": "To Do"}'},
    )
    assert response.status_code == 201, response.text
    assert response.json()["config"]["ticket_sync_enabled"] is False
    assert response.json()["config"]["status_map"] == {"open": "To Do"}


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"ticket_sync_enabled": "maybe"}, "Ticket sync must be true or false."),
        ({"edition": "datacenter"}, "Edition must be one of: cloud, server."),
        ({"status_map": "[1, 2]"}, "Ticket status map must be a JSON object."),
        ({"project_key": {"key": "OPS"}}, "Default project key must be text."),
    ],
)
async def test_a_setting_that_does_not_fit_its_field_is_refused(
    client, auth_headers, config, message
):
    response = await _create(
        client,
        auth_headers,
        kind="jira",
        base_url="https://acme.atlassian.net",
        auth={"email": "ops@example.test", "api_token": TOKEN},
        config=config,
    )
    assert response.status_code == 400
    assert response.json()["detail"] == message


async def test_a_stored_false_as_text_does_not_accept_ticket_sync_deliveries(
    app, client
):
    """A row saved before settings were checked still holds the text."""
    async with app.state.session_factory() as db:
        row = await IntegrationConnectorRepo.create(
            db,
            TEST_ORG_ID,
            kind="jira",
            name="Legacy Jira",
            base_url="https://acme.atlassian.net",
            auth_type="pat",
            auth={"api_token": TOKEN, "webhook_secret": "fixture-hook"},
            config={"ticket_sync_enabled": "false"},
            is_enabled=True,
        )
        await db.commit()
        connector_id = row.id
    response = await client.post(
        f"/webhooks/ticket-sync/{connector_id}", json={"issue": {"key": "OPS-1"}}
    )
    assert response.status_code == 404


def test_config_flag_reads_text_and_booleans():
    from backend.integrations.registry import config_flag

    assert config_flag({"flag": "false"}, "flag", True) is False
    assert config_flag({"flag": "FALSE"}, "flag", True) is False
    assert config_flag({"flag": "true"}, "flag", False) is True
    assert config_flag({"flag": False}, "flag", True) is False
    assert config_flag({}, "flag", True) is True
    assert config_flag(None, "flag", False) is False


# SC-09, AT-15, CI-14: API paths and per-kind address rules ---------------


@pytest.mark.parametrize(
    ("adapter", "address", "expected"),
    [
        (GitLabAdapter, None, "https://gitlab.com/api/v4"),
        (GitLabAdapter, "https://git.corp.test", "https://git.corp.test/api/v4"),
        (
            GitLabAdapter,
            "https://corp.test/gitlab",
            "https://corp.test/gitlab/api/v4",
        ),
        (
            GitLabAdapter,
            "https://corp.test/gitlab/api/v4/",
            "https://corp.test/gitlab/api/v4",
        ),
        (GitHubAdapter, None, "https://api.github.com"),
        (GitHubAdapter, "https://ghe.corp.test", "https://ghe.corp.test/api/v3"),
        (
            GitHubAdapter,
            "https://api.octocorp.ghe.com",
            "https://api.octocorp.ghe.com",
        ),
        # The save-time check treats these as GitHub.com itself, so the
        # adapter must not add Enterprise Server's /api/v3 to them.
        (
            GitHubAdapter,
            "https://API.GITHUB.COM.:443/",
            "https://API.GITHUB.COM.:443",
        ),
        (
            GitHubAdapter,
            "https://api.octocorp.ghe.com.",
            "https://api.octocorp.ghe.com.",
        ),
    ],
)
def test_the_api_path_follows_the_instance_address(adapter, address, expected):
    assert adapter._base_url(_connector("gitlab", address)) == expected


@pytest.mark.parametrize(
    ("address", "cloud"),
    [
        ("https://acme.atlassian.net", True),
        ("https://ACME.atlassian.net.", True),
        ("https://jira.corp.test", False),
    ],
)
def test_an_atlassian_cloud_site_is_recognized_however_it_is_written(address, cloud):
    from backend.integrations.atlassian import _needs_account_email

    assert _needs_account_email(_connector("jira", address)) is cloud


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://gitea.corp.test", "https://gitea.corp.test/api/v1"),
        ("https://corp.test/gitea", "https://corp.test/gitea/api/v1"),
        ("https://corp.test/gitea/api/v1", "https://corp.test/gitea/api/v1"),
    ],
)
def test_gitea_under_a_sub_path_gets_its_api_path(address, expected):
    assert GiteaAdapter._base(_connector("gitea", address)) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("https://bb.corp.test", "https://bb.corp.test/rest/api/1.0"),
        ("https://corp.test/bitbucket", "https://corp.test/bitbucket/rest/api/1.0"),
        (
            "https://bb.corp.test/rest/api/latest",
            "https://bb.corp.test/rest/api/latest",
        ),
    ],
)
def test_bitbucket_data_center_under_a_context_path(address, expected):
    connector = _connector("bitbucket", address, edition="data_center")
    assert BitbucketAdapter._base(connector) == expected


def test_azure_organization_is_not_required_with_a_collection_address():
    for kind in ("azure_devops", "azure_pipelines"):
        fields = {field.name: field for field in field_schema(kind, "pat")[1]}
        assert fields["organization"].required is False
