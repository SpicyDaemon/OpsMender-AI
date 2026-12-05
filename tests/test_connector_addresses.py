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
import datetime
import ssl
import uuid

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


def _ca(name: str) -> str:
    """A throwaway self-signed certificate authority, as PEM."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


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


async def test_the_same_origin_keeps_the_stored_credentials(client, auth_headers):
    created = await _create(client, auth_headers)
    response = await client.put(
        f"/integrations/{created.json()['id']}",
        headers=auth_headers,
        json=_update(base_url="https://STATUS.example.test/v2/"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["auth_keys"] == ["secondary", "token"]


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


async def test_a_private_address_is_connected_to_as_resolved(monkeypatch):
    """The connection goes to the address that was checked, so the name
    cannot resolve to another one in between."""
    connected: list[str] = []

    async def resolver(host, port):
        return ["10.20.30.40"]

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
    assert connected == ["10.20.30.40"]


# FW-21, SC-10, CI-11, IA-12, AT-20: a private CA per connector ------------


@pytest.mark.parametrize(
    "kind", ["jenkins", "gitlab", "argocd", "terraform_cloud", "kubernetes"]
)
async def test_a_private_ca_applies_to_its_connector_only(monkeypatch, kind):
    seen: dict[str, set[str]] = {}

    async def respond(self, request):
        names = _authorities(self._pool._ssl_context)
        seen.setdefault(request.url.host, set()).update(names)
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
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
        modes.append(self._pool._ssl_context.verify_mode)
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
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
    ],
)
def test_the_api_path_follows_the_instance_address(adapter, address, expected):
    assert adapter._base_url(_connector("gitlab", address)) == expected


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
