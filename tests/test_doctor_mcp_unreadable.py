"""M1-222: the doctor's MCP probe names an active MCP server whose stored
token or environment values this server's secret key cannot open.

It is named as a failed server, by name only, in the words and with the way
out that ``opsmender check`` prints (M1-211), and never connected to. It is
no longer left out, so "No active MCP servers configured" is not said while
such a server is active. An inactive one is left out, as ``check`` leaves it
out. Readable servers are probed as before.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from backend import doctor
from backend.api.health import migration_head
from backend.db.models import UnreadableMCPSecret
from tests import test_mcp_server_secrets_at_rest as at_rest
from tests.test_mcp_server_secrets_at_rest import (
    ORG_ID,
    _assert_nowhere_in_clear,
    _columns,
    _run,
    _save,
)
from tests.test_mcp_server_unreadable_shown import _under_another_key

# M1-205's fixtures: its key (autouse) and its SQLite database.
key = at_rest.key
db_url = at_rest.db_url

REMEDY = UnreadableMCPSecret.REMEDY

TOKEN_ONLY = (
    "The stored token of MCP server {name} cannot be read with this server's "
    "secret key; enter it again."
)
ENV_ONLY = (
    "The stored environment values of MCP server {name} cannot be read with "
    "this server's secret key; enter them again."
)
BOTH = (
    "The stored token and environment values of MCP server {name} cannot be "
    "read with this server's secret key; enter them again."
)

# What is put under another key, and the message that names it.
KINDS = {
    "token only": ({"token": True, "env": False}, TOKEN_ONLY),
    "environment only": ({"token": False, "env": True}, ENV_ONLY),
    "both": ({"token": True, "env": True}, BOTH),
}


def _fake_mcp(monkeypatch) -> list:
    """Every MCP connection opened, by server name, for the doctor's probe
    and for ``opsmender check``."""
    import backend.mcp.client as client_module
    import backend.mcp.pool as pool_module
    import cli.opsmender as cli_module

    opened: list = []

    @contextlib.asynccontextmanager
    async def fake_connect(config):
        opened.append(config.name)
        yield object()

    async def fake_list_tools(session):
        return [SimpleNamespace(name="get_pods", description="", inputSchema={})]

    for module in (client_module, cli_module):
        monkeypatch.setattr(module, "connect", fake_connect)
        monkeypatch.setattr(module, "list_tools", fake_list_tools)
    monkeypatch.setattr(pool_module, "mcp_connect", fake_connect)
    return opened


async def _inactive(factory, name: str) -> None:
    async with factory() as db:
        await db.execute(
            text("UPDATE mcp_servers SET is_active = 0 WHERE name = :n"), {"n": name}
        )
        await db.commit()


def _probe(db_url) -> list:
    return _run(db_url, doctor.check_mcp_servers)


def _assert_no_value_or_ciphertext(db_url, text_out: str) -> None:
    _assert_nowhere_in_clear({"out": text_out})
    for row in _run(db_url, _columns).values():
        for column in ("token_encrypted", "env_vars_encrypted"):
            if row[column]:
                assert row[column] not in text_out
    assert "gAAAAA" not in text_out


# ---------------------------------------------------------------------------
# The probe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(KINDS))
def test_the_only_active_server_unreadable_is_named_as_failed(
    db_url, monkeypatch, kind
):
    """Token only, environment only, or both: named with what cannot be
    read and the way out, never probed; no "No active MCP servers"."""
    planted, message = KINDS[kind]
    env = None if not planted["env"] else at_rest.ENV
    token = None if not planted["token"] else at_rest.TOKEN

    async def plant(factory):
        await _save(factory, token=token, env=env)
        await _under_another_key(factory, "kube", **planted)

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status, r.detail) for r in results] == [
        ("MCP: kube", "fail", f"(http) {message.format(name='kube')} {REMEDY}")
    ]
    assert opened == []
    assert doctor.exit_code(results) == 1
    _assert_no_value_or_ciphertext(db_url, repr(results))


def test_several_unreadable_servers_are_each_named(db_url, monkeypatch):
    async def plant(factory):
        for name, (planted, _) in zip(("a-tok", "b-env", "c-both"), KINDS.values()):
            await _save(factory, name=name)
            await _under_another_key(factory, name, **planted)

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status) for r in results] == [
        ("MCP: a-tok", "fail"),
        ("MCP: b-env", "fail"),
        ("MCP: c-both", "fail"),
    ]
    assert results[0].detail.startswith(f"(http) {TOKEN_ONLY.format(name='a-tok')}")
    assert results[1].detail.startswith(f"(http) {ENV_ONLY.format(name='b-env')}")
    assert results[2].detail.startswith(f"(http) {BOTH.format(name='c-both')}")
    assert all(r.detail.endswith(REMEDY) for r in results)
    assert not any("No active MCP servers" in r.detail for r in results)
    assert opened == []


def test_an_enabled_connector_does_not_hide_an_unreadable_server(db_url, monkeypatch):
    """Main said "No active MCP servers configured; 1 active integration
    connector(s) provide tool reach." here, as ok."""
    from backend.db.repos import IntegrationConnectorRepo

    async def plant(factory):
        await _save(factory)
        await _under_another_key(factory, "kube", token=True, env=True)
        async with factory() as db:
            await IntegrationConnectorRepo.create(
                db,
                ORG_ID,
                kind="github",
                name="Native tools",
                base_url="https://example.test",
                auth_type="none",
                auth=None,
                config={},
                is_enabled=True,
            )
            await db.commit()

    _run(db_url, plant)
    _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status) for r in results] == [("MCP: kube", "fail")]
    assert "No active MCP servers" not in results[0].detail


def test_a_mix_probes_the_readable_and_names_the_unreadable(db_url, monkeypatch):
    async def plant(factory):
        await _save(factory)
        await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})
        await _under_another_key(factory, "kube", token=True, env=True)

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status, r.detail) for r in results] == [
        ("MCP: fine", "ok", "(http) 1 tool(s) reachable."),
        ("MCP: kube", "fail", f"(http) {BOTH.format(name='kube')} {REMEDY}"),
    ]
    assert opened == ["fine"]
    assert doctor.exit_code(results) == 1
    _assert_no_value_or_ciphertext(db_url, repr(results))


def test_an_inactive_unreadable_server_is_left_out(db_url, monkeypatch):
    """As ``check`` leaves it out: the readable active server is probed and
    nothing is said about the inactive one."""

    async def plant(factory):
        await _save(factory)
        await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})
        await _under_another_key(factory, "kube", token=True, env=True)
        await _inactive(factory, "kube")

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status) for r in results] == [("MCP: fine", "ok")]
    assert opened == ["fine"]
    assert doctor.exit_code(results) == 0
    assert "kube" not in repr(results)


def test_an_inactive_unreadable_server_alone_is_no_active_server(db_url, monkeypatch):
    async def plant(factory):
        await _save(factory)
        await _under_another_key(factory, "kube", token=True, env=True)
        await _inactive(factory, "kube")

    _run(db_url, plant)
    _fake_mcp(monkeypatch)
    results = _probe(db_url)

    assert [(r.name, r.status) for r in results] == [("MCP servers", "warn")]
    assert results[0].detail.startswith("No active MCP servers configured.")
    assert doctor.exit_code(results) == 0


# ---------------------------------------------------------------------------
# The commands: the doctor's line and exit status, and `check` unchanged
# ---------------------------------------------------------------------------


def _command(db_url, tmp_path, capsys, command: str) -> tuple[int, str]:
    from cli.opsmender import main

    (tmp_path / "static").mkdir(exist_ok=True)
    (tmp_path / "static" / "index.html").write_text("ok", encoding="utf-8")
    env_file = tmp_path / "server.env"
    env_file.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n"
        f"OPSMENDER_FRONTEND_STATIC_DIR={tmp_path / 'static'}\n"
        f"OPSMENDER_JWT_SECRET={'j' * 64}\n"
        "OPSMENDER_LOG_FILE=off\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(env_file), command])
    out, err = capsys.readouterr()
    return exc.value.code, out + err


async def _stamped(factory) -> None:
    async with factory() as db:
        await db.execute(
            text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        await db.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:r)"),
            {"r": migration_head()},
        )
        await db.commit()


def test_the_doctor_fails_on_it_where_check_does(db_url, tmp_path, monkeypatch, capsys):
    """The same servers, readable and then not: the doctor exits 0 and then
    1, naming the server in check's words and with its way out, and the
    Stored credentials check still counts it as one row. ``check`` prints
    what it printed before this card."""

    async def plant(factory):
        await _stamped(factory)
        await _save(factory)
        await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    code, out = _command(db_url, tmp_path, capsys, "doctor")
    assert code == 0, out
    assert "[ok] MCP: kube: (http) 1 tool(s) reachable." in out

    _run(db_url, lambda f: _under_another_key(f, "kube", token=True, env=True))
    opened.clear()
    code, out = _command(db_url, tmp_path, capsys, "doctor")
    assert code == 1, out
    assert "[ok] MCP: fine: (http) 1 tool(s) reachable." in out
    assert f"  [XX] MCP: kube: (http) {BOTH.format(name='kube')} {REMEDY}\n" in out
    assert "No active MCP servers" not in out
    assert (
        "[!!] Stored credentials: 1 row cannot be read with this server's "
        "secret key: MCP server kube." in out
    )
    assert "1 fail" in out.splitlines()[-1]
    assert opened == ["fine"]
    _assert_no_value_or_ciphertext(db_url, out)

    opened.clear()
    code, out = _command(db_url, tmp_path, capsys, "check")
    assert code == 1, out
    assert opened == ["fine"]
    lines = [line for line in out.splitlines() if line.startswith("  ")]
    assert lines == [
        "  [OK] fine (http): 1 tools: get_pods",
        f"  [FAIL] kube (http): {BOTH.format(name='kube')}",
        f"         {REMEDY}",
    ]
    assert "Config OK: 1 MCP server(s) available, 1 that cannot be read" in out
    _assert_no_value_or_ciphertext(db_url, out)


def test_the_doctor_names_the_only_server_when_it_cannot_be_read(
    db_url, tmp_path, monkeypatch, capsys
):
    async def plant(factory):
        await _stamped(factory)
        await _save(factory, token=None)
        await _under_another_key(factory, "kube", token=False, env=True)

    _run(db_url, plant)
    opened = _fake_mcp(monkeypatch)
    code, out = _command(db_url, tmp_path, capsys, "doctor")
    assert code == 1, out
    assert f"  [XX] MCP: kube: (http) {ENV_ONLY.format(name='kube')} {REMEDY}\n" in out
    assert "No active MCP servers" not in out
    assert opened == []
    _assert_no_value_or_ciphertext(db_url, out)
