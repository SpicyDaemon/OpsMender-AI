"""M1-227: the kinds API lists the other names each credential is taken
under.

Since M1-213 the required-credential check accepts the other names a
kind's adapter reads in place of a listed credential, judged in the
adapter's order, but the kinds API listed only the listed names, so an API
client could not discover what is accepted. Each credential field now
carries ``read_order``, read from the table the check uses. The walk below
proves through the API that the answer and the check agree, for every
kind, sign-in method and credential field: each name listed saves alone in
the credential's place, the first of two set is the one judged, a name set
without a credential is refused, and every name not listed is refused.
"""

# The app, client and auth_headers fixtures come from the API tests.
# ruff: noqa: F811

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest

import backend.integrations  # noqa: F401  (registers every adapter)
from backend.api.auth import create_access_token
from backend.db.repos import UserRepo
from backend.integrations.registry import (
    _CREDENTIAL_READS,
    config_fields,
    field_schema,
    get_kind,
    list_kinds,
)
from tests.test_api import (  # noqa: F401
    TEST_ORG_ID,
    app,
    auth_headers,
    client,
    viewer_headers,
)
from tests.test_connector_addresses import _ca

_FIELD_KEYS = {
    "name",
    "label",
    "kind",
    "group",
    "required",
    "helper",
    "placeholder",
    "doc_url",
    "options",
    "default",
    "read_order",
}
_KIND_KEYS = {
    "kind",
    "label",
    "supports_base_url",
    "base_url_helper",
    "base_url_placeholder",
    "default_origin",
    "auth_types",
    "adapter_available",
    "capabilities",
    "credential_fields",
    "config_fields",
}
_CA_CERT = _ca("fixture-authority")

# Every name a credential could be sent under: each credential field, each
# name an adapter reads with ``auth.get``, each name the check's table
# holds, and one nothing reads.
_UNIVERSE = sorted(
    {
        name
        for path in Path(backend.integrations.__file__).parent.glob("*.py")
        for name in re.findall(r"auth\.get\(\s*[\"'](\w+)[\"']", path.read_text())
    }
    | {
        name
        for methods in _CREDENTIAL_READS.values()
        for fields in methods.values()
        for reads in fields.values()
        for option in reads
        for name in ((option,) if isinstance(option, str) else option)
    }
    | {
        field.name
        for item in list_kinds()
        for auth_type in item.auth_types
        for field in field_schema(item.kind, auth_type)[0]
    }
    | {"not_read_by_any_adapter"}
)


def _value(name: str):
    """A value that holds a credential, valid wherever the route checks it."""
    if name == "headers":
        return {"Authorization": "Bearer fixture-headers"}
    if name == "ca_cert":
        return _CA_CERT
    if name == "token_uri":
        return "https://oauth2.example.test/token"
    return f"fixture-{name}"


def _blank(name: str):
    """A value that is set but holds no credential."""
    return {"Accept": "application/json"} if name == "headers" else "   "


def _body(kind: str, auth_type: str, auth: dict) -> dict:
    definition = get_kind(kind)
    return {
        "kind": kind,
        "name": f"Connector {uuid.uuid4().hex[:8]}",
        "base_url": (
            f"https://{kind.replace('_', '-')}.example.test"
            if definition and definition.supports_base_url
            else None
        ),
        "auth_type": auth_type,
        "auth": auth,
        "config": {
            field.name: f"fixture-{field.name}"
            for field in config_fields(kind)
            if field.required
        },
    }


async def _accepted(client, headers, kind, auth_type, auth, label) -> bool:
    """Whether a create with ``auth`` is saved (True) or refused naming
    ``label`` among the credentials it needs (False); any other answer
    fails the test."""
    response = await client.post(
        "/integrations", headers=headers, json=_body(kind, auth_type, auth)
    )
    if response.status_code == 201:
        return True
    assert response.status_code == 400, (kind, auth_type, auth, response.text)
    detail = response.json()["detail"]
    match = re.fullmatch(r".+ needs these credentials: (.+)\.", detail)
    assert match, (kind, auth_type, auth, detail)
    assert label in match.group(1).split(", "), (kind, auth_type, auth, detail)
    return False


async def _kinds(client, headers) -> dict[str, dict]:
    response = await client.get("/integrations/kinds", headers=headers)
    assert response.status_code == 200, response.text
    return {item["kind"]: item for item in response.json()["items"]}


def _read_order(kinds: dict, kind: str, auth_type: str, name: str) -> list[str]:
    fields = kinds[kind]["credential_fields"][auth_type]
    return next(field for field in fields if field["name"] == name)["read_order"]


async def test_each_credential_field_lists_its_read_order(client, auth_headers):
    kinds = await _kinds(client, auth_headers)
    assert len(kinds) == len(list_kinds())
    for item in kinds.values():
        # Nothing renamed or removed; one field added to each field.
        assert set(item) == _KIND_KEYS, item["kind"]
        for fields in [*item["credential_fields"].values(), item["config_fields"]]:
            for field in fields:
                assert set(field) == _FIELD_KEYS, (item["kind"], field["name"])
        for field in item["config_fields"]:
            assert field["read_order"] == [], (item["kind"], field["name"])
    expected = {
        # The listed name first, or after names the adapter reads before it.
        ("gitlab", "pat", "token"): ["token", "access_token"],
        ("gitlab", "oauth", "access_token"): ["token", "access_token"],
        ("azure_devops", "pat", "token"): ["access_token", "token"],
        ("jenkins", "basic", "password"): ["api_token", "token", "password"],
        ("jenkins", "pat", "api_token"): ["api_token", "token", "password"],
        ("argocd", "pat", "token"): ["access_token", "token", "api_key"],
        ("asana", "oauth", "access_token"): ["access_token", "token", "pat"],
        ("jira", "basic", "username"): ["username", "email"],
        ("google_docs", "custom", "client_email"): [
            "client_email",
            "service_account_email",
        ],
        # A cached installation token alone stands for each of the app's
        # keys in the check, though it expires within the hour.
        ("github", "app", "app_id"): ["installation_token", "app_id"],
        ("github", "app", "installation_id"): ["installation_token", "installation_id"],
        ("github", "app", "private_key"): ["installation_token", "private_key"],
        # Kubernetes takes either sign-in method's credential.
        ("kubernetes", "pat", "token"): ["token", "access_token", "headers"],
        ("kubernetes", "custom", "headers"): ["token", "access_token", "headers"],
        # The username and password pair, taken only together, is not listed.
        ("ansible", "pat", "token"): ["access_token", "token"],
        ("ansible", "basic", "username"): ["access_token", "token", "username"],
        ("ansible", "basic", "password"): ["access_token", "token", "password"],
        # Custom HTTP's request headers do not stand for a token (M1-213).
        ("custom", "pat", "token"): ["token", "access_token"],
        ("custom", "pat", "headers"): [],
        # Only the listed name counts.
        ("github", "pat", "token"): [],
        ("servicenow", "basic", "password"): [],
        ("sentry", "pat", "token"): [],
        # Not required.
        ("github", "app", "installation_token"): [],
        ("gitlab", "pat", "ca_cert"): [],
        ("jira", "pat", "email"): [],
    }
    for (kind, auth_type, name), order in expected.items():
        assert _read_order(kinds, kind, auth_type, name) == order, (
            kind,
            auth_type,
            name,
        )


@pytest.mark.parametrize("kind", [item.kind for item in list_kinds()])
async def test_the_answer_says_what_the_check_accepts(client, auth_headers, kind):
    """For every sign-in method and required credential of the kind, the
    real check behind ``POST /integrations`` accepts exactly what the kinds
    API lists: each listed name alone in the credential's place; of any two
    listed names both set, the one listed first, so a blank one first is
    refused; no other listed name set without a credential; no name the
    list leaves out. The table itself is checked against the adapters by
    tests/test_connector_credential_alternatives.py."""
    item = (await _kinds(client, auth_headers))[kind]
    for auth_type, fields in item["credential_fields"].items():
        required = [field["name"] for field in fields if field["required"]]
        for field in fields:
            if not field["required"]:
                assert field["read_order"] == [], (kind, auth_type, field["name"])
                continue
            name, label = field["name"], field["label"]
            order = field["read_order"] or [name]
            assert order.count(name) == 1, (kind, auth_type, name)
            others = {other: _value(other) for other in required if other != name}

            async def accepted(auth: dict) -> bool:
                return await _accepted(
                    client, auth_headers, kind, auth_type, {**others, **auth}, label
                )

            for option in order:
                assert await accepted({option: _value(option)}), option
                if option != name:
                    # Set without a credential, the name is refused.
                    assert not await accepted({option: _blank(option)}), option
            # Of two listed names both set, the one listed first is judged,
            # two other names included.
            for index, first in enumerate(order):
                for later in order[index + 1 :]:
                    both = {first: _blank(first), later: _value(later)}
                    assert not await accepted(both), both
                    both = {first: _value(first), later: _blank(later)}
                    assert await accepted(both), both
            for unlisted in _UNIVERSE:
                if unlisted not in order:
                    assert not await accepted({unlisted: _value(unlisted)}), unlisted


async def test_ansibles_username_and_password_are_not_listed_for_the_token(
    client, auth_headers
):
    """A known limit: under Ansible's token method the check also takes a
    username and password together when no token is set, which one name in
    the list cannot say, so the answer leaves the pair out."""
    kinds = await _kinds(client, auth_headers)
    order = _read_order(kinds, "ansible", "pat", "token")
    assert "username" not in order and "password" not in order
    pair = {"username": "operator", "password": "fixture-password"}
    assert await _accepted(client, auth_headers, "ansible", "pat", pair, "Token")
    for name, value in pair.items():
        alone = {name: value}
        assert not await _accepted(
            client, auth_headers, "ansible", "pat", alone, "Token"
        )


async def test_only_an_admin_reads_the_kinds(client, app, auth_headers, viewer_headers):
    """The same roles as before: the answer holds field names only, and
    the kinds API stays an admin's."""
    async with app.state.session_factory() as db:
        operator = await UserRepo.create(
            db,
            username="kinds-operator",
            email="kinds-operator@test.com",
            password_hash="x",
            role="operator",
        )
        operator.primary_org_id = TEST_ORG_ID
        await db.commit()
    operator_headers = {
        "Authorization": f"Bearer {create_access_token(operator.id, operator.role)}"
    }
    for headers in (viewer_headers, operator_headers):
        response = await client.get("/integrations/kinds", headers=headers)
        assert response.status_code == 403, response.text
        assert "read_order" not in response.text
    assert (await client.get("/integrations/kinds")).status_code == 401
