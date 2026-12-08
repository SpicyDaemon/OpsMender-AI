"""M1-213: the required-credential check accepts the other names an
adapter reads.

M1-198 refused a connector while a credential its sign-in method lists as
required was empty, counting only the listed names, so a setup main saved
and the adapter can use (a GitLab ``access_token`` under the token method,
a GitHub App with a cached installation token) was refused. The registry
now declares, per kind and sign-in method, the other names each adapter
reads in place of a required credential. The tests below prove every
declared name through the real adapter, so the list cannot drift from the
adapters, and that a setup with nothing the adapter reads is still refused
under the listed field's label.
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import base64
import json
import uuid
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.db.models import IntegrationConnector
from backend.db.repos import IntegrationConnectorRepo
from backend.integrations.registry import (
    _CREDENTIAL_ALTERNATIVES,
    field_schema,
    get_adapter,
    get_kind,
    list_kinds,
)
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

PRIVATE_KEY = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    .decode()
)
_CONFIG = {
    "azure_pipelines": {"project": "Operations"},
    "terraform_cloud": {"organization": "acme"},
    "statuspage": {"page_id": "page"},
}


def _value(name: str):
    if name == "headers":
        return {"Authorization": "Bearer fixture-headers"}
    if name == "private_key":
        return PRIVATE_KEY
    return f"fixture-{name}"


def _shown(name: str) -> str:
    """How a credential's value appears in the request the adapter sends."""
    return "Bearer fixture-headers" if name == "headers" else f"fixture-{name}"


def _names(option: str | tuple[str, ...]) -> tuple[str, ...]:
    return (option,) if isinstance(option, str) else option


def _required(kind: str, auth_type: str) -> list[str]:
    return [field.name for field in field_schema(kind, auth_type)[0] if field.required]


def _auth(kind: str, auth_type: str, missing: str, names: tuple[str, ...]) -> dict:
    """The sign-in method's required credentials under their listed names,
    except ``missing``, which is sent as ``names`` instead."""
    auth = {
        name: _value(name) for name in _required(kind, auth_type) if name != missing
    }
    auth.update({name: _value(name) for name in names})
    return auth


def _base_url(kind: str) -> str | None:
    definition = get_kind(kind)
    if definition is None or not definition.supports_base_url:
        return None
    return f"https://{kind.replace('_', '-')}.example.test"


def _sent_text(requests: list[httpx.Request]) -> str:
    """Every header value the adapter sent, a Basic credential decoded, and
    the claims of a signed assertion it exchanged for a token."""
    texts: list[str] = []
    for request in requests:
        for value in request.headers.values():
            texts.append(value)
            scheme, _, rest = value.partition(" ")
            if scheme.lower() == "basic":
                texts.append(base64.b64decode(rest).decode())
        form = parse_qs(request.content.decode(errors="replace"))
        for assertion in form.get("assertion", []):
            claims = jwt.decode(assertion, options={"verify_signature": False})
            texts.append(json.dumps(claims))
    return "\n".join(texts)


async def _adapter_sends(kind: str, auth_type: str, auth: dict) -> str:
    """Run the kind's real adapter's Test over a mock transport and return
    what its requests carried."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    adapter = type(get_adapter(kind))(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    connector = IntegrationConnector(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        kind=kind,
        name=f"{kind}-test",
        base_url=_base_url(kind),
        auth_type=auth_type,
        config=dict(_CONFIG.get(kind, {})),
        is_enabled=True,
    )
    await adapter.safe_invoke("test_connection", connector, auth)
    return _sent_text(sent)


_DECLARED = [
    pytest.param(
        kind,
        auth_type,
        field,
        option,
        id=f"{kind}-{auth_type}-{field}-" + "+".join(_names(option)),
    )
    for kind, methods in _CREDENTIAL_ALTERNATIVES.items()
    for auth_type, fields in methods.items()
    for field, options in fields.items()
    for option in options
]
_REQUIRED = [
    pytest.param(item.kind, auth_type, name, id=f"{item.kind}-{auth_type}-{name}")
    for item in list_kinds()
    if get_adapter(item.kind) is not None
    for auth_type in item.auth_types
    for name in _required(item.kind, auth_type)
]


def test_each_declared_alternative_stands_for_a_required_credential():
    for kind, methods in _CREDENTIAL_ALTERNATIVES.items():
        assert get_adapter(kind) is not None, kind
        for auth_type, fields in methods.items():
            required = _required(kind, auth_type)
            for field, options in fields.items():
                assert field in required, (kind, auth_type, field)
                for option in options:
                    assert field not in _names(option), (kind, auth_type, field)


@pytest.mark.parametrize("kind, auth_type, field, option", _DECLARED)
async def test_the_adapter_reads_each_declared_alternative(
    kind, auth_type, field, option
):
    """With the listed credential left out and the alternative sent, the
    real adapter sends the alternative's value. An alternative the adapter
    does not read fails here."""
    names = _names(option)
    sent = await _adapter_sends(kind, auth_type, _auth(kind, auth_type, field, names))
    for name in names:
        assert _shown(name) in sent, (kind, auth_type, field, name)


@pytest.mark.parametrize("kind, auth_type, field", _REQUIRED)
async def test_a_name_the_adapter_does_not_read_is_not_sent(kind, auth_type, field):
    """The check above can fail: a credential under a name no adapter
    reads, in place of the listed one, never reaches a request."""
    auth = _auth(kind, auth_type, field, ())
    auth["not_read_by_any_adapter"] = "fixture-unread"
    sent = await _adapter_sends(kind, auth_type, auth)
    assert "fixture-unread" not in sent


def _body(kind: str, auth_type: str, auth: dict, name: str = "Connector") -> dict:
    return {
        "kind": kind,
        "name": name,
        "base_url": _base_url(kind),
        "auth_type": auth_type,
        "auth": auth,
        "config": dict(_CONFIG.get(kind, {})),
    }


@pytest.mark.parametrize("kind, auth_type, field, option", _DECLARED)
async def test_a_connector_with_a_declared_alternative_is_saved(
    app, client, auth_headers, kind, auth_type, field, option
):
    auth = _auth(kind, auth_type, field, _names(option))
    response = await client.post(
        "/integrations", headers=auth_headers, json=_body(kind, auth_type, auth)
    )
    assert response.status_code == 201, response.text
    assert field not in response.json()["auth_keys"]
    async with app.state.session_factory() as db:
        row = await IntegrationConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(response.json()["id"])
        )
        assert set(IntegrationConnectorRepo.decrypt_auth(row)) == set(auth)


# The setups M1-198 listed as saved by main and refused by it, which the
# adapter can use.
_SAVED_ON_MAIN = [
    pytest.param("gitlab", "pat", {"access_token": "fixture-token"}, id="gitlab"),
    pytest.param(
        "jira", "pat", {"token": "fixture-token"}, id="jira-token-for-api-token"
    ),
    pytest.param("linear", "api_key", {"access_token": "fixture-token"}, id="linear"),
    pytest.param(
        "freshservice", "api_key", {"token": "fixture-token"}, id="freshservice"
    ),
    pytest.param(
        "google_docs",
        "custom",
        {"service_account_email": "bot@example.test", "private_key": PRIVATE_KEY},
        id="google-service-account-email",
    ),
    pytest.param(
        "kubernetes", "custom", {"token": "fixture-token"}, id="kubernetes-token"
    ),
    pytest.param(
        "kubernetes",
        "pat",
        {"headers": {"Authorization": "Bearer fixture-token"}},
        id="kubernetes-headers",
    ),
    pytest.param(
        "github",
        "app",
        {"installation_token": "fixture-token"},
        id="github-installation-token",
    ),
    pytest.param(
        "ansible",
        "pat",
        {"username": "operator", "password": "fixture-password"},
        id="ansible-password-under-token-method",
    ),
    pytest.param(
        "ansible", "basic", {"token": "fixture-token"}, id="ansible-token-under-basic"
    ),
    pytest.param(
        "jenkins",
        "basic",
        {"username": "operator", "api_token": "fixture-token"},
        id="jenkins-api-token-under-basic",
    ),
    pytest.param(
        "jenkins",
        "pat",
        {"username": "operator", "password": "fixture-password"},
        id="jenkins-password-under-token-method",
    ),
]


@pytest.mark.parametrize("kind, auth_type, auth", _SAVED_ON_MAIN)
async def test_a_setup_main_saved_and_the_adapter_uses_is_saved(
    client, auth_headers, kind, auth_type, auth
):
    response = await client.post(
        "/integrations", headers=auth_headers, json=_body(kind, auth_type, auth)
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    "kind, auth_type, auth, detail",
    [
        pytest.param(
            "gitlab",
            "pat",
            {"api_key": "fixture-token"},
            "GitLab needs these credentials: Token.",
            id="gitlab-unread-name",
        ),
        pytest.param(
            "kubernetes",
            "custom",
            {"headers": {}},
            "Kubernetes needs these credentials: Request headers.",
            id="kubernetes-empty-headers",
        ),
        pytest.param(
            "kubernetes",
            "pat",
            {"headers": {}},
            "Kubernetes needs these credentials: Token.",
            id="kubernetes-no-token",
        ),
        pytest.param(
            "github",
            "app",
            {"installation_id": "42", "installation_token": "  "},
            "GitHub needs these credentials: App ID, Private key.",
            id="github-blank-installation-token",
        ),
        pytest.param(
            "ansible",
            "pat",
            {"username": "operator"},
            "Ansible Automation needs these credentials: Token.",
            id="ansible-username-alone",
        ),
        pytest.param(
            "custom",
            "pat",
            {"headers": {"X-Service-Token": "fixture-token"}},
            "Custom HTTP needs these credentials: Token.",
            id="custom-headers-for-a-token",
        ),
    ],
)
async def test_a_setup_with_nothing_the_adapter_reads_is_still_refused(
    client, auth_headers, kind, auth_type, auth, detail
):
    response = await client.post(
        "/integrations", headers=auth_headers, json=_body(kind, auth_type, auth)
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == detail
    assert "fixture-token" not in response.text


async def test_a_moved_connector_takes_an_alternative_entered_again(
    client, auth_headers
):
    """Moving a connector to another address keeps no stored credential
    (M1-157); one entered again under a name the adapter reads is taken."""
    created = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body("gitlab", "pat", {"token": "fixture-token"}),
    )
    assert created.status_code == 201, created.text
    url = f"/integrations/{created.json()['id']}"
    moved = {**_body("gitlab", "pat", None), "base_url": "https://moved.example.test"}
    refused = await client.put(url, headers=auth_headers, json=moved)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"].endswith("Enter them again: Token.")
    saved = await client.put(
        url,
        headers=auth_headers,
        json={**moved, "auth": {"access_token": "fixture-new-token"}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["auth_keys"] == ["access_token"]
