"""M1-211: an MCP server whose stored token or environment values this
server's secret key cannot open is shown as such.

The list API marks it, to everyone who sees the server, without a value or a
ciphertext. ``opsmender check`` names it as a failed server with the way
out, instead of leaving it out. The mcp.json reconcile keeps a value it
cannot read that the file does not set, and says so; a value the file does
set replaces it, and that is said too; the other servers in the file are
applied either way.
"""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from backend.auth.secrets import key_for_seed
from tests import test_mcp_server_secrets_at_rest as at_rest
from tests.test_mcp_server_secrets_at_rest import (
    ENV,
    ORG_ID,
    OTHER_SEED,
    TOKEN,
    _api_server,
    _assert_nowhere_in_clear,
    _columns,
    _env_under_another_key,
    _run,
    _save,
)
from tests.test_ownership_lifecycle import TEST_ORG_ID, _headers, _user

# M1-205's fixtures: its key (autouse), its SQLite database and its app.
key = at_rest.key
db_url = at_rest.db_url
app = at_rest.app
client = at_rest.client
world = at_rest.world

REMEDY = "opsmender rotate-secrets --old-key-env NAME"


def _other(value: str) -> str:
    return Fernet(key_for_seed(OTHER_SEED)).encrypt(value.encode()).decode()


async def _under_another_key(factory, name: str, *, token: bool, env: bool) -> None:
    """*name*'s token and/or environment values put under a key this server
    does not have."""
    sets = []
    params: dict = {"n": name}
    if token:
        sets.append("token_encrypted = :t")
        params["t"] = _other(TOKEN)
    if env:
        sets.append("env_vars_encrypted = :e")
        params["e"] = _other(json.dumps(ENV))
    async with factory() as db:
        await db.execute(
            text(f"UPDATE mcp_servers SET {', '.join(sets)} WHERE name = :n"),
            params,
        )
        await db.commit()


# ---------------------------------------------------------------------------
# The list API
# ---------------------------------------------------------------------------


async def test_the_list_marks_what_cannot_be_read_for_everyone(world):
    await _api_server(world)  # kube: a token and environment values
    for name, body in (
        ("env-only", {"env_vars": {"B": "fake-env-only-value"}}),
        ("fine", {"token": "fake-fine-token", "env_vars": {"A": "1"}}),
    ):
        made = await world.client.post(
            "/mcp-servers",
            json={
                "name": name,
                "transport": "http",
                "url": "https://mcp.example.test/mcp",
                **body,
            },
            headers=world.admin,
        )
        assert made.status_code == 201, made.text
    factory = world.app.state.session_factory
    await _under_another_key(factory, "kube", token=True, env=True)
    await _under_another_key(factory, "env-only", token=False, env=True)
    stored = await _columns(factory)

    await _user(world.app, "m211-viewer", role="viewer")
    viewer = await _headers(world.client, "m211-viewer")
    for headers in (world.admin, viewer):
        listed = await world.client.get("/mcp-servers", headers=headers)
        assert listed.status_code == 200, listed.text
        items = {item["name"]: item for item in listed.json()["items"]}
        flags = {
            name: (item["token_unreadable"], item["env_vars_unreadable"])
            for name, item in items.items()
        }
        assert flags == {
            "kube": (True, True),
            "env-only": (False, True),
            "fine": (False, False),
        }
        # Never a value, never a ciphertext.
        _assert_nowhere_in_clear(listed.json())
        for row in stored.values():
            for column in ("token_encrypted", "env_vars_encrypted"):
                if row[column]:
                    assert row[column] not in listed.text
        assert (items["kube"]["env_vars"], items["kube"]["env_keys"]) == (None, [])


async def test_the_mark_goes_once_the_values_are_entered_again_or_cleared(world):
    server_id = await _env_under_another_key(world)
    body = {
        "name": "kube",
        "transport": "http",
        "url": "https://mcp.example.test/mcp",
        "clear_token": True,
    }
    entered = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**body, "env_vars": {"B": "fake-entered-again"}},
        headers=world.admin,
    )
    assert entered.status_code == 200, entered.text
    assert entered.json()["env_vars_unreadable"] is False

    await _under_another_key(
        world.app.state.session_factory, "kube", token=False, env=True
    )
    listed = await world.client.get("/mcp-servers", headers=world.admin)
    assert listed.json()["items"][0]["env_vars_unreadable"] is True
    cleared = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**body, "clear_env_vars": True},
        headers=world.admin,
    )
    assert cleared.status_code == 200, cleared.text
    assert (
        cleared.json()["token_unreadable"],
        cleared.json()["env_vars_unreadable"],
    ) == (False, False)


async def test_clearing_the_environment_keeps_a_readable_token(world):
    """As the page's Remove control saves when only the environment cannot
    be read: clear_env_vars and no token field. The token stays stored."""
    from backend.mcp.pool import MCPServerPool

    server_id = await _env_under_another_key(world)  # kube: token readable
    cleared = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={
            "name": "kube",
            "transport": "http",
            "url": "https://mcp.example.test/mcp",
            "env_vars": None,
            "clear_env_vars": True,
        },
        headers=world.admin,
    )
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["has_token"], cleared.json()["token_unreadable"]) == (
        True,
        False,
    )
    runtime = await MCPServerPool(world.app.state.session_factory).get_server(
        TEST_ORG_ID, "kube"
    )
    assert (runtime.token, runtime.env) == (TOKEN, None)


# ---------------------------------------------------------------------------
# opsmender check
# ---------------------------------------------------------------------------


def _fake_mcp(monkeypatch) -> list:
    """Every MCP connection the command opens, by server name."""
    import backend.mcp.pool as pool_module
    import cli.opsmender as cli_module

    opened: list = []

    @contextlib.asynccontextmanager
    async def fake_connect(config):
        opened.append(config.name)
        yield object()

    async def fake_list_tools(session):
        return [SimpleNamespace(name="get_pods", description="", inputSchema={})]

    monkeypatch.setattr(pool_module, "mcp_connect", fake_connect)
    monkeypatch.setattr(cli_module, "connect", fake_connect)
    monkeypatch.setattr(cli_module, "list_tools", fake_list_tools)
    return opened


def _check(db_url, tmp_path, capsys) -> tuple[int, str]:
    from cli.opsmender import main

    env_file = tmp_path / "server.env"
    env_file.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(env_file), "check"])
    out, err = capsys.readouterr()
    return exc.value.code, out + err


def test_check_names_a_server_it_cannot_read(db_url, tmp_path, monkeypatch, capsys):
    async def plant(factory):
        await _save(factory)
        await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})
        await _under_another_key(factory, "kube", token=True, env=True)

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    code, out = _check(db_url, tmp_path, capsys)
    assert code == 1, out
    assert "[OK] fine (http)" in out
    assert (
        "[FAIL] kube (http): The stored token and environment values of MCP "
        "server kube cannot be read with this server's secret key; enter them "
        "again." in out
    )
    assert REMEDY in out and "opsmender doctor" in out
    assert "Some servers failed" in out
    assert opened == ["fine"]
    _assert_nowhere_in_clear({"out": out})


def test_check_names_it_when_it_is_the_only_server(
    db_url, tmp_path, monkeypatch, capsys
):
    async def plant(factory):
        await _save(factory, token=None)
        await _under_another_key(factory, "kube", token=False, env=True)

    _run(db_url, plant)
    _fake_mcp(monkeypatch)
    code, out = _check(db_url, tmp_path, capsys)
    assert code == 1, out
    assert "No MCP servers configured" not in out
    assert "Config OK: 0 MCP server(s) available, 1 that cannot be read" in out
    assert (
        "[FAIL] kube (http): The stored environment values of MCP server kube "
        "cannot be read" in out
    )


def test_check_leaves_out_an_inactive_server_it_cannot_read(
    db_url, tmp_path, monkeypatch, capsys
):
    """As `run` uses only active servers, an inactive one is not checked,
    readable or not."""

    async def plant(factory):
        await _save(factory)
        await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})
        await _under_another_key(factory, "kube", token=True, env=True)
        async with factory() as db:
            await db.execute(
                text("UPDATE mcp_servers SET is_active = 0 WHERE name = 'kube'")
            )
            await db.commit()

    _run(db_url, plant)
    _fake_mcp(monkeypatch)
    code, out = _check(db_url, tmp_path, capsys)
    assert code == 0, out
    assert "[OK] fine (http)" in out
    assert "kube" not in out
    assert "cannot be read" not in out


# ---------------------------------------------------------------------------
# The mcp.json reconcile
# ---------------------------------------------------------------------------


def _file(tmp_path, servers: dict) -> object:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


URL = "https://mcp.example.test/mcp"
FILE_ENV = {"B": "fake-env-from-the-file"}


async def _plant_for_reconcile(factory):
    # kube: token and environment unreadable, the file sets neither.
    await _save(factory)
    await _under_another_key(factory, "kube", token=True, env=True)
    # env-kept: environment unreadable, the file does not set it.
    await _save(factory, name="env-kept", token=None)
    await _under_another_key(factory, "env-kept", token=False, env=True)
    # env-replaced: environment unreadable, the file sets it.
    await _save(factory, name="env-replaced", token=None)
    await _under_another_key(factory, "env-replaced", token=False, env=True)
    # fine: readable, the file changes its URL.
    await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})


def _reconcile_file(tmp_path):
    return _file(
        tmp_path,
        {
            "kube": {"type": "http", "url": URL + "/from-file"},
            "env-kept": {"type": "http", "url": URL + "/from-file"},
            "env-replaced": {"type": "http", "url": URL, "env": FILE_ENV},
            "fine": {"type": "http", "url": URL + "/fine", "env": {"A": "1"}},
            "new": {"type": "http", "url": URL + "/new"},
        },
    )


def test_the_reconcile_keeps_what_it_cannot_read_and_says_so(db_url, tmp_path, caplog):
    from backend.mcp.mcp_json import MCPJSONSyncer

    _run(db_url, _plant_for_reconcile)
    before = _run(db_url, _columns)
    path = _reconcile_file(tmp_path)

    async def reconcile(factory):
        syncer = MCPJSONSyncer(factory, path=path, enabled=True)
        return await syncer.reconcile_on_startup(ORG_ID)

    with caplog.at_level("WARNING", logger="backend.mcp.mcp_json"):
        result = _run(db_url, reconcile)
    after = _run(db_url, _columns)

    # The others are applied.
    assert result.created == ["new"]
    assert sorted(result.updated) == ["env-replaced", "fine"]
    assert result.replaced_unreadable == ["env-replaced"]

    # What cannot be read and is not in the file is kept, byte for byte,
    # and named with the way out.
    assert after["kube"] == before["kube"]
    assert after["env-kept"] == before["env-kept"]
    errors = sorted(result.errors)
    assert len(errors) == 2
    assert errors[0].startswith(
        "env-kept: The stored environment values of MCP server env-kept cannot "
        "be read with this server's secret key; enter them again. The file "
        "does not set them, so the server was left unchanged"
    )
    assert errors[1].startswith(
        "kube: The stored token and environment values of MCP server kube "
        "cannot be read"
    )
    assert all(REMEDY in error for error in errors)

    # What the file sets replaces it, and that is said.
    assert (
        after["env-replaced"]["env_vars_encrypted"]
        != (before["env-replaced"]["env_vars_encrypted"])
    )
    assert any(
        "env-replaced" in record.getMessage()
        and "replaced by the file's" in record.getMessage()
        for record in caplog.records
    )
    assert any("kube: The stored token" in r.getMessage() for r in caplog.records)
    for row in after.values():
        _assert_nowhere_in_clear(row)

    async def readable(factory):
        from backend.mcp.pool import MCPServerPool

        pool = MCPServerPool(factory)
        return {s.name: (s.url, s.env) for s in await pool.list_servers(ORG_ID)}

    assert _run(db_url, readable) == {
        "env-replaced": (URL, FILE_ENV),
        "fine": (URL + "/fine", {"A": "1"}),
        "new": (URL + "/new", None),
    }


def test_a_dry_run_says_what_would_be_replaced(db_url, tmp_path, caplog):
    from backend.mcp.mcp_json import MCPJSONSyncer

    _run(db_url, _plant_for_reconcile)
    before = _run(db_url, _columns)
    path = _reconcile_file(tmp_path)

    async def reconcile(factory):
        syncer = MCPJSONSyncer(factory, path=path, enabled=True)
        return await syncer.reconcile_on_startup(ORG_ID, dry_run=True)

    with caplog.at_level("WARNING", logger="backend.mcp.mcp_json"):
        result = _run(db_url, reconcile)
    assert result.replaced_unreadable == ["env-replaced"]
    assert _run(db_url, _columns) == before
    replaced = [
        record.getMessage()
        for record in caplog.records
        if "env-replaced" in record.getMessage()
    ]
    assert replaced == [
        "mcp_json: the stored environment values of server 'env-replaced' "
        "could not be read with this server's secret key and would be "
        "replaced by the file's"
    ]


def test_mcp_reload_prints_both(db_url, tmp_path, capsys):
    from cli.opsmender import main

    _run(db_url, _plant_for_reconcile)
    path = _reconcile_file(tmp_path)
    env_file = tmp_path / "server.env"
    env_file.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "--config",
                str(env_file),
                "mcp",
                "reload",
                "--path",
                str(path),
                "--org-id",
                str(ORG_ID),
                "--apply",
            ]
        )
    out, _ = capsys.readouterr()
    assert exc.value.code == 1, out
    assert "  unreadable values replaced by the file's: 1\n    ~ env-replaced" in out
    assert "    ! kube: The stored token and environment values" in out
    assert "    ! env-kept: The stored environment values" in out
    assert "Traceback" not in out


def test_a_readable_server_reconciles_as_before(db_url, tmp_path):
    """A server whose stored values all read is updated as before: its
    token is kept when the file omits one, and nothing is reported."""
    from backend.mcp.mcp_json import MCPJSONSyncer

    _run(db_url, lambda f: _save(f, name="fine", token="fake-fine-token"))
    path = _file(tmp_path, {"fine": {"type": "http", "url": URL}})

    async def reconcile(factory):
        syncer = MCPJSONSyncer(factory, path=path, enabled=True)
        return await syncer.reconcile_on_startup(ORG_ID)

    result = _run(db_url, reconcile)
    assert (result.updated, result.errors, result.replaced_unreadable) == (
        ["fine"],
        [],
        [],
    )

    async def token(factory):
        from backend.mcp.pool import MCPServerPool

        return (await MCPServerPool(factory).get_server(ORG_ID, "fine")).token

    assert _run(db_url, token) == "fake-fine-token"
