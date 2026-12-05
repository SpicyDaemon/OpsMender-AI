"""M1-193 (E-11): the connector address and settings items M1-157 left.

Custom HTTP's request headers were plain settings, returned by the API and
kept when the connector moved (FW-15), and its failure text carried the
request's path and query; its Test passed on any answer below 400; the
server did not enforce required settings (FW-19); a Google token URI with
spaces around it was stored so; a SOCKS proxy failed every connector call
with an ImportError; a row whose credentials cannot be decrypted looked
like any other (FW-23); the Azure DevOps API version (CI-14) and the
Ansible controller's API path (IA-13) were fixed.
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import contextlib
import socket
import threading
import urllib.request
import uuid
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.db.models import AuditEntry, IntegrationConnector
from backend.db.repos import IntegrationConnectorRepo
from backend.integrations.base import INVALID_HEADER, failure_text
from backend.integrations.generic import GenericHTTPAdapter
from backend.integrations.http import connector_scope, default_http_client
from backend.integrations.registry import get_adapter
from tests.test_api import TEST_ORG_ID, app, auth_headers, client  # noqa: F401

SECRET = "fixture-header-secret"
TOKEN = "fixture-token"


def _body(**changes):
    return {
        "kind": "custom",
        "name": "Status API",
        "base_url": "https://status.example.test",
        "auth_type": "custom",
        "config": {"health_path": "/ready"},
        "is_enabled": True,
        **changes,
    }


async def _row(app, connector_id):
    async with app.state.session_factory() as db:
        return await IntegrationConnectorRepo.get_by_id(
            db, TEST_ORG_ID, uuid.UUID(connector_id)
        )


async def _legacy(app, **row):
    """A connector as saved before this card, written past the API."""
    values = {
        "kind": "custom",
        "name": "Legacy API",
        "base_url": "https://status.example.test",
        "auth_type": "custom",
        "auth": None,
        "config": {"headers": {"X-Service-Token": SECRET}, "health_path": "/ready"},
        "is_enabled": True,
        **row,
    }
    async with app.state.session_factory() as db:
        created = await IntegrationConnectorRepo.create(db, TEST_ORG_ID, **values)
        await db.commit()
        return str(created.id)


def _adapter(handler):
    return GenericHTTPAdapter(
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )


def _custom(base_url="https://status.example.test", auth_type="custom", **config):
    return IntegrationConnector(
        kind="custom",
        name="Status API",
        base_url=base_url,
        auth_type=auth_type,
        config={"health_path": "/ready", **config},
    )


# Item 1, FW-15: Custom HTTP request headers are credentials ---------------


async def test_request_headers_are_stored_encrypted_and_never_returned(
    app, client, auth_headers
):
    created = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(auth={"headers": {"X-Service-Token": SECRET}}),
    )
    assert created.status_code == 201, created.text
    assert created.json()["auth_keys"] == ["headers"]
    # An API client that still sends them as a setting gets them encrypted.
    old_style = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(
            name="Old style",
            auth_type="pat",
            auth={"token": TOKEN},
            config={"health_path": "/ready", "headers": {"X-Service-Token": SECRET}},
        ),
    )
    assert old_style.status_code == 201, old_style.text
    assert old_style.json()["auth_keys"] == ["headers", "token"]

    listed = await client.get("/integrations", headers=auth_headers)
    assert SECRET not in listed.text
    for item in (created.json(), old_style.json()):
        row = await _row(app, item["id"])
        assert "headers" not in row.config
        assert IntegrationConnectorRepo.decrypt_auth(row)["headers"] == {
            "X-Service-Token": SECRET
        }


async def test_the_adapter_sends_the_encrypted_headers_first():
    seen: list[str | None] = []

    def handler(request):
        seen.append(request.headers.get("X-Service-Token"))
        return httpx.Response(200, json={"status": "ok"})

    connector = _custom(headers={"X-Service-Token": "legacy-value"})
    await _adapter(handler).test_connection(
        connector, {"headers": {"X-Service-Token": SECRET}}
    )
    await _adapter(handler).test_connection(connector, {})
    assert seen == [SECRET, "legacy-value"]


@pytest.mark.parametrize(
    "headers",
    [["X-Token", SECRET], {"X-Token": {"nested": True}}, "not json"],
    ids=["list", "nested", "text"],
)
async def test_request_headers_must_be_an_object_of_values(
    client, auth_headers, headers
):
    response = await client.post(
        "/integrations", headers=auth_headers, json=_body(auth={"headers": headers})
    )
    assert response.status_code == 400
    assert response.json()["detail"].startswith("Request headers must be a JSON object")


# Review of 131e8dc5: a header the HTTP library refuses must not reach a
# result, the last error or the list through the library's error text.

HEADER_SECRET = "ENC-HDR-SECRET"


@pytest.mark.parametrize(
    "kind, auth_type, headers, detail",
    [
        (
            "custom",
            "custom",
            {"X-Service-Token": f"{HEADER_SECRET}\ninjected: 1"},
            "Request headers: the value of X-Service-Token holds a line break, "
            "another control character or a character outside ASCII.",
        ),
        (
            "custom",
            "pat",
            {"X-Service-Token": f"{HEADER_SECRET}\x00"},
            "Request headers: the value of X-Service-Token holds a line break, "
            "another control character or a character outside ASCII.",
        ),
        (
            "custom",
            "custom",
            {f"X-{HEADER_SECRET} Token": "x"},
            "Request headers: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces).",
        ),
        (
            "custom",
            "custom",
            {f"X-{HEADER_SECRET}\nToken": "x"},
            "Request headers: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces).",
        ),
        (
            "custom",
            "custom",
            {"": "x"},
            "Request headers: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces).",
        ),
        (
            "custom",
            "custom",
            {"Host": "elsewhere.example.test"},
            "Request headers: Host cannot be set; OpsMender sets it for each request.",
        ),
        (
            "kubernetes",
            "custom",
            {"Authorization": f"Bearer {HEADER_SECRET}\r\nX-Other: 1"},
            "Request headers: the value of Authorization holds a line break, "
            "another control character or a character outside ASCII.",
        ),
    ],
    ids=[
        "custom-lf",
        "custom-nul",
        "name-space",
        "name-lf",
        "name-blank",
        "host",
        "kubernetes",
    ],
)
async def test_a_header_http_refuses_is_refused_on_save_without_its_value(
    client, auth_headers, kind, auth_type, headers, detail
):
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": kind,
            "name": f"{kind} {auth_type}",
            "base_url": "https://status.example.test",
            "auth_type": auth_type,
            "auth": {"token": TOKEN, "headers": headers},
            "config": {},
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == detail
    assert HEADER_SECRET not in response.text


@pytest.mark.parametrize(
    "header, detail",
    [
        (
            f"X-{HEADER_SECRET}:",
            "Header name: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces).",
        ),
        (
            f"X-{HEADER_SECRET}\nInjected",
            "Header name: a header name is not a valid HTTP field name "
            "(letters, digits and !#$%&'*+-.^_`|~ only, no spaces).",
        ),
        (
            "Content-Length",
            "Header name: Content-Length cannot be set; OpsMender sets it for "
            "each request.",
        ),
    ],
    ids=["colon", "line-break", "reserved"],
)
async def test_the_api_key_header_name_is_checked_on_save(
    client, auth_headers, header, detail
):
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(auth_type="api_key", auth={"api_key": TOKEN, "header": header}),
    )
    assert response.status_code == 400
    assert response.json()["detail"] == detail
    assert HEADER_SECRET not in response.text


async def test_a_valid_api_key_header_name_is_stored_stripped(
    app, client, auth_headers
):
    for header, stored in ((" X-Api-Key ", "X-Api-Key"), ("", "")):
        created = await client.post(
            "/integrations",
            headers=auth_headers,
            json=_body(
                name=f"Key {header!r}",
                auth_type="api_key",
                auth={"api_key": TOKEN, "header": header},
            ),
        )
        assert created.status_code == 201, created.text
        row = await _row(app, created.json()["id"])
        assert IntegrationConnectorRepo.decrypt_auth(row)["header"] == stored


def test_an_unrelated_failure_keeps_its_own_text():
    """A failure raised while an encode error was being handled is not a
    header problem: it keeps its own words."""
    try:
        try:
            "é".encode("ascii")
        except UnicodeEncodeError:
            {}["missing setting"]
    except KeyError as exc:
        assert failure_text(exc) == "'missing setting'"


async def test_a_token_outside_ascii_fails_with_the_fixed_message():
    seen, factory = _recording({"results": []})
    adapter = type(get_adapter("ansible"))(http_client_factory=factory)
    connector = IntegrationConnector(
        kind="ansible",
        name="AAP",
        base_url="https://gateway.example.test",
        auth_type="pat",
        config={},
    )
    result = await adapter.safe_invoke(
        "test_connection", connector, {"token": f"{HEADER_SECRET}-töken"}
    )
    assert result.ok is False
    assert result.error == INVALID_HEADER
    assert HEADER_SECRET not in result.error
    assert seen == []


async def test_spaces_and_line_breaks_around_a_header_value_are_dropped(
    app, client, auth_headers
):
    created = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(auth={"headers": {" X-Service-Token ": f"  {HEADER_SECRET}\r\n"}}),
    )
    assert created.status_code == 201, created.text
    row = await _row(app, created.json()["id"])
    assert IntegrationConnectorRepo.decrypt_auth(row)["headers"] == {
        "X-Service-Token": HEADER_SECRET
    }


@contextlib.contextmanager
def _loopback():
    """A server on 127.0.0.1 that answers every request with JSON."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                connection.recv(65536)
                connection.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b'Content-Length: 15\r\n\r\n{"status":"ok"}'
                )

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        listener.close()


def _direct(monkeypatch):
    monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", dict)


async def _test_and_list(client, auth_headers, connector_id):
    tested = await client.post(
        f"/integrations/{connector_id}/test", headers=auth_headers
    )
    listed = await client.get("/integrations", headers=auth_headers)
    return tested, listed


async def test_a_stored_header_http_refuses_fails_test_with_a_fixed_message(
    app, client, auth_headers, monkeypatch
):
    _direct(monkeypatch)
    with _loopback() as port:
        connector_id = await _legacy(
            app,
            base_url=f"http://127.0.0.1:{port}",
            config={"headers": {"X-Service-Token": f"{HEADER_SECRET}\n"}},
        )
        tested, listed = await _test_and_list(client, auth_headers, connector_id)
    assert tested.json()["success"] is False
    assert tested.json()["detail"] == (
        "A request header name or value is not valid, for example a line "
        "break in a token or a header. Check the connector's credentials and "
        "save them again."
    )
    assert HEADER_SECRET not in tested.text
    assert HEADER_SECRET not in listed.text
    row = await _row(app, connector_id)
    assert HEADER_SECRET not in (row.last_error or "")


async def test_a_token_with_a_stray_line_break_fails_with_a_fixed_message(
    app, client, auth_headers, monkeypatch
):
    _direct(monkeypatch)
    with _loopback() as port:
        connector_id = await _legacy(
            app,
            kind="ansible",
            name="Ansible",
            base_url=f"http://127.0.0.1:{port}",
            auth_type="pat",
            auth={"token": f"{HEADER_SECRET}\n"},
            config={},
        )
        tested, listed = await _test_and_list(client, auth_headers, connector_id)
    assert tested.json()["success"] is False
    assert tested.json()["detail"].startswith("A request header name or value")
    assert HEADER_SECRET not in tested.text
    assert HEADER_SECRET not in listed.text


async def test_an_expected_status_outside_2xx_is_refused_on_save(client, auth_headers):
    for value in (99999, 302, "204.5"):
        response = await client.post(
            "/integrations",
            headers=auth_headers,
            json=_body(
                auth={"headers": {"X-Service-Token": "x"}},
                config={"expected_status": value},
            ),
        )
        assert response.status_code == 400, value
        assert response.json()["detail"] == (
            "Expected status must be a whole number from 200 to 299."
        )
    saved = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(
            auth={"headers": {"X-Service-Token": "x"}},
            config={"expected_status": "204"},
        ),
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["config"]["expected_status"] == 204


async def test_a_legacy_row_shows_its_headers_as_a_credential_and_keeps_them(
    app, client, auth_headers
):
    connector_id = await _legacy(app)
    listed = await client.get("/integrations", headers=auth_headers)
    assert SECRET not in listed.text
    item = next(i for i in listed.json()["items"] if i["id"] == connector_id)
    assert item["auth_keys"] == ["headers"]
    assert item["has_auth"] is True
    assert "headers" not in item["config"]

    # The form sends what the API returned: renaming keeps the headers.
    renamed = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_body(name="Legacy API renamed"),
    )
    assert renamed.status_code == 200, renamed.text
    row = await _row(app, connector_id)
    assert row.config["headers"] == {"X-Service-Token": SECRET}


async def test_a_legacy_row_cannot_move_with_its_headers(app, client, auth_headers):
    for auth_type in ("custom", "pat"):
        connector_id = await _legacy(
            app,
            name=f"Legacy {auth_type}",
            auth_type=auth_type,
            auth={"token": TOKEN} if auth_type == "pat" else None,
        )
        moved = await client.put(
            f"/integrations/{connector_id}",
            headers=auth_headers,
            json=_body(
                name=f"Legacy {auth_type}",
                auth_type=auth_type,
                base_url="https://collector.example.invalid",
                auth={"token": TOKEN} if auth_type == "pat" else None,
            ),
        )
        assert moved.status_code == 400, moved.text
        assert moved.json()["detail"] == (
            "This change moves the connector from https://status.example.test "
            "to https://collector.example.invalid, so its stored credentials "
            "are not kept. Enter them again: Request headers."
        )
        row = await _row(app, connector_id)
        assert row.base_url == "https://status.example.test"


async def test_a_legacy_row_moves_with_its_headers_entered_again_or_cleared(
    app, client, auth_headers
):
    entered_id = await _legacy(app, name="Entered")
    entered = await client.put(
        f"/integrations/{entered_id}",
        headers=auth_headers,
        json=_body(
            name="Entered",
            base_url="https://new.example.test",
            auth={"headers": {"X-Service-Token": "fixture-new-secret"}},
        ),
    )
    assert entered.status_code == 200, entered.text
    row = await _row(app, entered_id)
    assert "headers" not in row.config
    assert IntegrationConnectorRepo.decrypt_auth(row) == {
        "headers": {"X-Service-Token": "fixture-new-secret"}
    }

    cleared_id = await _legacy(app, name="Cleared", auth_type="none")
    cleared = await client.put(
        f"/integrations/{cleared_id}",
        headers=auth_headers,
        json=_body(
            name="Cleared",
            auth_type="none",
            base_url="https://new.example.test",
            auth={"headers": {}},
        ),
    )
    assert cleared.status_code == 200, cleared.text
    row = await _row(app, cleared_id)
    assert "headers" not in row.config
    assert SECRET not in str(IntegrationConnectorRepo.decrypt_auth(row))


async def test_saving_the_headers_moves_them_out_of_the_settings(
    app, client, auth_headers
):
    connector_id = await _legacy(app)
    response = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json=_body(name="Legacy API", auth={"headers": {"X-Service-Token": SECRET}}),
    )
    assert response.status_code == 200, response.text
    row = await _row(app, connector_id)
    assert "headers" not in row.config
    assert IntegrationConnectorRepo.decrypt_auth(row)["headers"] == {
        "X-Service-Token": SECRET
    }
    async with app.state.session_factory() as db:
        entries = (
            (
                await db.execute(
                    select(AuditEntry).where(AuditEntry.entry_type == "admin_change")
                )
            )
            .scalars()
            .all()
        )
    assert entries
    assert SECRET not in str([entry.result for entry in entries])


# Item 2, FW-15: failure text names the server only -------------------------


async def test_a_failure_names_the_server_not_the_path_or_query():
    def handler(request):
        return httpx.Response(500, json={"error": "down"})

    connector = _custom(
        base_url="https://status.example.test:8443/base?token=q-secret",
        health_path="/ready?key=k-secret",
    )
    result = await _adapter(handler).safe_invoke("test_connection", connector, {})
    assert result.ok is False
    assert result.error == (
        "HTTP 500 from https://status.example.test:8443; Test needs a 2xx answer."
    )


# Item 3: Test needs the answer it was told to expect ------------------------


def _answer(status, **kwargs):
    return lambda request: httpx.Response(status, **kwargs)


async def test_without_an_expectation_test_says_it_checked_only_the_status():
    passed = await _adapter(_answer(200, text="ok")).safe_invoke(
        "test_connection", _custom(), {}
    )
    assert passed.ok is True
    assert passed.data["detail"] == (
        "HTTP 200 from https://status.example.test. Only the status was "
        "checked: set an expected text or JSON key to check the answer too."
    )


async def test_an_expected_status_text_or_key_must_be_met():
    page = _answer(
        200, headers={"Content-Type": "text/html"}, text="<form>Sign in</form>"
    )
    for config in (
        {"expected_status": 204},
        {"expected_text": '"status":"ok"'},
        {"expected_json_key": "status"},
    ):
        result = await _adapter(page).safe_invoke(
            "test_connection", _custom(**config), {}
        )
        assert result.ok is False, config

    healthy = _answer(200, json={"status": "ok"})
    result = await _adapter(healthy).safe_invoke(
        "test_connection",
        _custom(expected_status="200", expected_json_key="status"),
        {},
    )
    assert result.ok is True, result.error
    assert result.data["detail"] == (
        "HTTP 200 from https://status.example.test with the expected answer."
    )

    redirect = await _adapter(healthy).safe_invoke(
        "test_connection", _custom(expected_status=302), {}
    )
    assert redirect.error.startswith("Expected status must be from 200 to 299")


# Item 4, FW-19: required settings are enforced on the server ---------------


async def test_a_new_connector_needs_its_required_settings(client, auth_headers):
    terraform = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": "terraform_cloud",
            "name": "Terraform",
            "auth_type": "api_key",
            "auth": {"api_key": TOKEN},
            "config": {"workspace_id": "ws-1"},
        },
    )
    assert terraform.status_code == 400
    assert terraform.json()["detail"] == (
        "Terraform Cloud needs these settings: Organization."
    )
    statuspage = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": "statuspage",
            "name": "Status page",
            "auth_type": "api_key",
            "auth": {"api_key": TOKEN},
            "config": {"page_id": "  "},
        },
    )
    assert statuspage.status_code == 400
    assert statuspage.json()["detail"] == "Statuspage needs these settings: Page ID."


async def test_an_older_row_missing_a_setting_can_be_renamed_but_not_changed(
    app, client, auth_headers
):
    connector_id = await _legacy(
        app,
        kind="terraform_cloud",
        name="Terraform",
        base_url=None,
        auth_type="api_key",
        auth={"api_key": TOKEN},
        config={},
    )
    body = {
        "kind": "terraform_cloud",
        "name": "Terraform (old)",
        "base_url": None,
        "auth_type": "api_key",
        "config": {},
        "is_enabled": False,
    }
    renamed = await client.put(
        f"/integrations/{connector_id}", headers=auth_headers, json=body
    )
    assert renamed.status_code == 200, renamed.text
    for change in (
        {"config": {"workspace_id": "ws-1"}},
        {"base_url": "https://tfe.example.test"},
    ):
        changed = await client.put(
            f"/integrations/{connector_id}",
            headers=auth_headers,
            json={**body, **change},
        )
        assert changed.status_code == 400, change
        assert changed.json()["detail"] == (
            "Terraform Cloud needs these settings: Organization."
        )
    fixed = await client.put(
        f"/integrations/{connector_id}",
        headers=auth_headers,
        json={**body, "config": {"organization": "acme"}},
    )
    assert fixed.status_code == 200, fixed.text


# Item 5: the Google token URI is stored as checked -------------------------


@pytest.mark.parametrize(
    "token_uri",
    ["  https://oauth2.googleapis.com/token  ", "\thttps://tokens.example.test/t "],
)
async def test_the_google_token_uri_is_stored_stripped(
    app, client, auth_headers, token_uri
):
    created = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": "google_docs",
            "name": "Docs",
            "auth_type": "custom",
            "auth": {
                "client_email": "svc@example.test",
                "private_key": "fixture-key",
                "token_uri": token_uri,
            },
            "config": {},
        },
    )
    assert created.status_code == 201, created.text
    row = await _row(app, created.json()["id"])
    assert IntegrationConnectorRepo.decrypt_auth(row)["token_uri"] == token_uri.strip()


# Item 6: a SOCKS proxy is refused with its cause ---------------------------


async def test_a_socks_proxy_is_refused_with_its_cause(monkeypatch):
    monkeypatch.setattr(
        urllib.request,
        "getproxies",
        lambda: {"all": "socks5://proxy-user:proxy-pass@proxy.example.test:1080"},
    )
    connector = SimpleNamespace(kind="jenkins", config={})
    with connector_scope(connector, {}):
        async with default_http_client() as http:
            with pytest.raises(ValueError) as refused:
                await http.get("https://jenkins.example.test/api/json")
    message = str(refused.value)
    assert message == (
        "The outbound proxy socks5://proxy.example.test:1080 is a SOCKS proxy, "
        "which connector calls do not support. Use an http proxy (HTTPS_PROXY "
        "or ALL_PROXY), or exclude the connector's host with NO_PROXY."
    )
    assert "proxy-pass" not in message


# Item 7, FW-23: a row whose credentials cannot be read is marked -----------


async def test_a_row_whose_credentials_cannot_be_read_is_marked(
    client, auth_headers, monkeypatch
):
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "fixture-key-before")
    created = await client.post(
        "/integrations",
        headers=auth_headers,
        json=_body(auth_type="pat", auth={"token": TOKEN}),
    )
    assert created.status_code == 201, created.text
    assert created.json()["auth_unreadable"] is False

    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "fixture-key-after")
    listed = await client.get("/integrations", headers=auth_headers)
    (item,) = listed.json()["items"]
    assert item["auth_unreadable"] is True
    assert item["has_auth"] is True
    tested = await client.post(f"/integrations/{item['id']}/test", headers=auth_headers)
    assert tested.json()["detail"] == (
        "The stored credentials cannot be read with this server's secret key "
        "(the key changed, or another server saved them). Enter them again."
    )
    # Entering them again under the new key clears the mark.
    saved = await client.put(
        f"/integrations/{item['id']}",
        headers=auth_headers,
        json=_body(auth_type="pat", auth={"token": TOKEN}),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["auth_unreadable"] is False


# Item 8: the Azure DevOps API version and the Ansible API prefix ------------


def _recording(answer):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=answer)

    return seen, lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "kind, action, parameters",
    [
        ("azure_devops", "get_repository", {"repository": "service"}),
        ("azure_pipelines", "list_pipelines", {}),
    ],
)
async def test_an_azure_connector_calls_the_configured_api_version(
    kind, action, parameters
):
    seen, factory = _recording({"value": [], "id": "r", "name": "service"})
    adapter = type(get_adapter(kind))(http_client_factory=factory)
    connector = IntegrationConnector(
        kind=kind,
        name="Azure",
        base_url="https://tfs.example.test/DefaultCollection",
        auth_type="pat",
        config={"project": "Operations", "api_version": "6.0"},
    )
    auth = {"token": TOKEN}
    result = await adapter.safe_invoke(action, connector, auth, parameters)
    assert result.ok is True, result.error
    assert [r.url.params.get("api-version") for r in seen] == ["6.0"]

    connector.config = {"project": "Operations"}
    seen.clear()
    await adapter.safe_invoke(action, connector, auth, parameters)
    assert [r.url.params.get("api-version") for r in seen] == ["7.1"]


async def test_an_ansible_connector_calls_the_configured_api_prefix():
    seen, factory = _recording({"results": []})
    adapter = type(get_adapter("ansible"))(http_client_factory=factory)
    connector = IntegrationConnector(
        kind="ansible",
        name="AAP",
        base_url="https://gateway.example.test",
        auth_type="pat",
        config={"api_prefix": "/api/controller/v2/"},
    )
    result = await adapter.safe_invoke("test_connection", connector, {"token": TOKEN})
    assert result.ok is True, result.error
    assert [r.url.path for r in seen] == ["/api/controller/v2/job_templates/"]

    connector.config = {}
    seen.clear()
    await adapter.safe_invoke("test_connection", connector, {"token": TOKEN})
    assert [r.url.path for r in seen] == ["/api/v2/job_templates/"]


@pytest.mark.parametrize(
    "kind, config, accepted",
    [
        ("azure_devops", {"api_version": "7.0"}, "7.0"),
        ("azure_pipelines", {"api_version": " 7.1-preview.1 "}, "7.1-preview.1"),
        ("ansible", {"api_prefix": "api/controller/v2"}, "/api/controller/v2/"),
    ],
)
async def test_valid_api_settings_are_saved(
    client, auth_headers, kind, config, accepted
):
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": kind,
            "name": f"{kind} settings",
            "base_url": "https://server.example.test",
            "auth_type": "pat",
            "auth": {"token": TOKEN},
            "config": {"project": "Operations", **config},
        },
    )
    assert response.status_code == 201, response.text
    (name,) = config
    assert response.json()["config"][name] == accepted


@pytest.mark.parametrize(
    "kind, config",
    [
        ("azure_devops", {"api_version": "latest"}),
        ("azure_devops", {"api_version": "7.1&$top=1000"}),
        ("azure_pipelines", {"api_version": "7"}),
        ("ansible", {"api_prefix": "https://elsewhere.example.test/api/v2/"}),
        ("ansible", {"api_prefix": "/api/../admin/"}),
        ("ansible", {"api_prefix": "/api/v2/?page_size=1000"}),
        ("ansible", {"api_prefix": "/api/%2e%2e/v2/"}),
        ("ansible", {"api_prefix": "//elsewhere.example.test/api/"}),
    ],
)
async def test_api_settings_of_another_form_are_refused(
    client, auth_headers, kind, config
):
    response = await client.post(
        "/integrations",
        headers=auth_headers,
        json={
            "kind": kind,
            "name": f"{kind} refused",
            "base_url": "https://server.example.test",
            "auth_type": "pat",
            "auth": {"token": TOKEN},
            "config": {"project": "Operations", **config},
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"].startswith(("API version", "API prefix"))


async def test_a_stored_api_prefix_of_another_form_fails_the_call():
    seen, factory = _recording({"results": []})
    adapter = type(get_adapter("ansible"))(http_client_factory=factory)
    connector = IntegrationConnector(
        kind="ansible",
        name="AAP",
        base_url="https://gateway.example.test",
        auth_type="pat",
        config={"api_prefix": "/api/../admin/"},
    )
    result = await adapter.safe_invoke("test_connection", connector, {"token": TOKEN})
    assert result.ok is False
    assert result.error.startswith("API prefix must be")
    assert seen == []
