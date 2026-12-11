"""M1-198: a connector is refused while a credential its sign-in method
requires is empty.

M1-193 enforced required settings on the server; required credentials were
checked by the connector form only, so a Custom HTTP connector with the
Custom headers sign-in method and no headers was saved through the API. A
connector saved before this can still be renamed, enabled and disabled.
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import uuid

import httpx
import pytest

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.db.repos import IntegrationConnectorRepo
from backend.integrations.atlassian import _CLOUD_EMAIL_NEEDED, ConfluenceAdapter
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

TOKEN = "fixture-token"
PRIVATE_KEY = "fixture-private-key"


def _custom(**changes):
    return {
        "kind": "custom",
        "name": "Status API",
        "base_url": "https://status.example.test",
        "auth_type": "custom",
        "config": {"health_path": "/ready"},
        "is_enabled": True,
        **changes,
    }


async def _count(client, auth_headers) -> int:
    response = await client.get("/integrations", headers=auth_headers)
    assert response.status_code == 200, response.text
    return response.json()["total"]


async def _row(app, connector_id: str):
    async with app.state.session_factory() as db:
        return await IntegrationConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(connector_id)
        )


async def _legacy(app, **row) -> str:
    """A connector as saved before this card, written past the API."""
    values = {
        "kind": "github",
        "name": "Old GitHub",
        "base_url": None,
        "auth_type": "pat",
        "auth": None,
        "config": {},
        "is_enabled": True,
        **row,
    }
    async with app.state.session_factory() as db:
        created = await IntegrationConnectorRepo.create(db, TEST_ORG_ID, **values)
        await db.commit()
        return str(created.id)


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"auth": {"headers": {}}},
        {"auth": {"headers": "{}"}},
        {"config": {"health_path": "/ready", "headers": {}}},
    ],
    ids=["no-auth", "empty-object", "empty-text", "empty-setting"],
)
async def test_custom_headers_without_headers_is_refused(client, auth_headers, changes):
    response = await client.post(
        "/integrations", headers=auth_headers, json=_custom(**changes)
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == (
        "Custom HTTP needs these credentials: Request headers."
    )
    assert await _count(client, auth_headers) == 0


async def test_each_empty_required_credential_is_named_and_no_value_quoted(
    client, auth_headers
):
    github = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": "github",
            "name": "GitHub App",
            "auth_type": "app",
            "auth": {"app_id": "12345", "private_key": PRIVATE_KEY},
        },
    )
    assert github.status_code == 400, github.text
    assert github.json()["detail"] == (
        "GitHub needs these credentials: Installation ID."
    )
    assert PRIVATE_KEY not in github.text
    jenkins = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": "jenkins",
            "name": "Jenkins",
            "base_url": "https://jenkins.example.test",
            "auth_type": "pat",
            "auth": {"username": "  ", "api_token": None},
        },
    )
    assert jenkins.status_code == 400, jenkins.text
    assert jenkins.json()["detail"] == (
        "Jenkins needs these credentials: Username, API token."
    )
    assert await _count(client, auth_headers) == 0


async def test_a_connector_with_its_required_credentials_is_saved(client, auth_headers):
    for body in (
        _custom(auth={"headers": {"X-Service-Token": TOKEN}}),
        # No credential is required without a sign-in method.
        _custom(name="Open API", auth_type="none"),
        # Jira's account email is optional (Server and Data Center tokens).
        {
            "kind": "jira",
            "name": "Jira",
            "base_url": "https://jira.example.test",
            "auth_type": "pat",
            "auth": {"api_token": TOKEN},
        },
    ):
        response = await client.post("/integrations", headers=auth_headers, json=body)
        assert response.status_code == 201, response.text
    assert await _count(client, auth_headers) == 3


async def test_an_older_row_without_its_credential_can_be_renamed_and_disabled(
    app, client, auth_headers
):
    connector_id = await _legacy(app)
    body = {
        "kind": "github",
        "name": "Old GitHub",
        "base_url": None,
        "auth_type": "pat",
        "config": {},
        "is_enabled": True,
    }
    for change, expected in (
        ({"name": "Old GitHub renamed"}, ("Old GitHub renamed", True)),
        ({"is_enabled": False}, ("Old GitHub", False)),
        ({"is_enabled": True}, ("Old GitHub", True)),
    ):
        response = await client.put(
            f"/integrations/{connector_id}",
            headers=auth_headers,
            json={**body, **change},
        )
        assert response.status_code == 200, (change, response.text)
        row = await _row(app, connector_id)
        assert (row.name, row.is_enabled) == expected, change
        assert row.auth_encrypted is None


@pytest.mark.parametrize(
    "change, missing",
    [
        ({"auth_type": "app"}, "GitHub needs these credentials: App ID, "),
        (
            {"kind": "gitea", "base_url": "https://gitea.example.test"},
            "Gitea needs these credentials: Token.",
        ),
        (
            {
                "kind": "jenkins",
                "base_url": "https://jenkins.example.test",
                "auth_type": "basic",
            },
            "Jenkins needs these credentials: Username, Password.",
        ),
    ],
    ids=["sign-in-method", "kind", "kind-and-sign-in-method"],
)
async def test_a_new_sign_in_method_needs_its_credentials(
    app, client, auth_headers, change, missing
):
    """A row with no stored credentials has none to keep, so main saved the
    change; the merged result is judged, as on create."""
    connector_id = await _legacy(app)
    body = {
        "kind": "github",
        "name": "Old GitHub",
        "base_url": None,
        "auth_type": "pat",
        "config": {},
        "is_enabled": True,
        **change,
    }
    refused = await client.put(
        f"/integrations/{connector_id}", headers=auth_headers, json=body
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"].startswith(missing)


async def test_a_new_sign_in_method_cannot_clear_its_credentials(
    app, client, auth_headers
):
    connector_id = await _legacy(
        app, kind="custom", base_url="https://status.example.test", auth_type="pat"
    )
    entered = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_custom(auth_type="pat", auth={"token": TOKEN}),
    )
    assert entered.status_code == 200, entered.text
    cleared = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_custom(auth_type="basic", clear_auth=True),
    )
    assert cleared.status_code == 400, cleared.text
    assert cleared.json()["detail"] == (
        "Custom HTTP needs these credentials: Username, Password."
    )
    switched = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_custom(auth_type="none", clear_auth=True),
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["has_auth"] is False


def _confluence(base_url: str, edition: str) -> dict:
    return {
        "kind": "confluence",
        "name": f"Wiki {edition}",
        "base_url": base_url,
        "auth_type": "pat",
        "auth": {"api_token": TOKEN},
        "config": {"edition": edition},
    }


async def test_a_confluence_data_center_token_needs_no_email(client, auth_headers):
    """A Server or Data Center token is sent alone as a bearer token, as
    Jira's is, so the email is not a required credential."""
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_confluence("https://wiki.example.test", "data_center"),
    )
    assert response.status_code == 201, response.text


async def test_a_confluence_cloud_token_without_email_is_refused_at_its_first_call(
    app, client, auth_headers
):
    """Saved, as Jira's is; Test and every call then refuse it with the
    reason before anything is sent (M1-140)."""
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_confluence("https://opsmender.atlassian.net/wiki", "cloud"),
    )
    assert response.status_code == 201, response.text
    row = await _row(app, response.json()["id"])
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"accountId": "1"})

    adapter = ConfluenceAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    result = await adapter.safe_invoke(
        "test_connection", row, IntegrationConnectorRepo.decrypt_auth(row)
    )
    assert (result.ok, result.error) == (False, _CLOUD_EMAIL_NEEDED)
    assert sent == []
