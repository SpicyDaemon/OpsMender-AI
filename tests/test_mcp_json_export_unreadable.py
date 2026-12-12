"""M1-223: the mcp.json mirror export after a save leaves out an MCP server
whose stored environment values this server's secret key cannot open, and
names it, instead of failing as a whole.

Before, one such server made every export fail, so the file kept what it
held before, and the next start's reconcile, in which the file wins, put
back what had been changed on the page since, brought back a server deleted
there and wrote the file's old environment values over the stored ones. The
file now lists every other server as it is stored. The reconcile keeps a
server the file does not list as it is stored, so a start changes nothing
about the one left out, also once its values can be read again, when an
entry without its environment values would have them removed.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from backend.auth.secrets import key_for_seed
from backend.db.models import UnreadableMCPSecret
from tests import test_mcp_server_secrets_at_rest as at_rest
from tests.test_mcp_server_secrets_at_rest import (
    ENV,
    OTHER_SEED,
    TOKEN,
    _assert_nowhere_in_clear,
)
from tests.test_mcp_server_unreadable_shown import _under_another_key
from tests.test_ownership_lifecycle import TEST_ORG_ID

# M1-205's fixtures: its key (autouse) and its app.
key = at_rest.key
app = at_rest.app
client = at_rest.client
world = at_rest.world

URL = "https://mcp.example.test/mcp"
FINE_ENV = {"A": "fake-fine-value"}
TOKEN_ONLY_ENV = {"C": "fake-token-only-value"}


async def _rows(factory) -> dict[str, dict]:
    """Every MCP server row as it is in the database, by name."""
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT name, transport, command, args, url, is_active, "
                "inherit_env, token, env_vars, token_encrypted, env_vars_encrypted "
                "FROM mcp_servers"
            )
        )
        return {row.name: dict(row._mapping) for row in rows}


async def _edits_with_one_unreadable(w, tmp_path):
    """With the mirror on, four servers are saved from the page. Then the
    environment values of kube (a stdio server with no token) and the token
    of token-only are put under a key this server does not have, as after a
    key change. Then, from the page, fine's URL is changed and gone is
    deleted. Returns the mirror's path."""
    from backend.mcp.mcp_json import MCPJSONSyncer

    factory = w.app.state.session_factory
    path = tmp_path / "mcp.json"
    w.app.state.mcp_json_syncer = MCPJSONSyncer(factory, path=path, enabled=True)
    ids = {}
    for name, body in (
        ("kube", {"transport": "stdio", "command": "fake-kube-mcp", "env_vars": ENV}),
        (
            "token-only",
            {
                "transport": "http",
                "url": URL,
                "token": TOKEN,
                "env_vars": TOKEN_ONLY_ENV,
            },
        ),
        ("fine", {"transport": "http", "url": URL, "env_vars": FINE_ENV}),
        ("gone", {"transport": "http", "url": URL}),
    ):
        made = await w.client.post(
            "/mcp-servers", json={"name": name, **body}, headers=w.admin
        )
        assert made.status_code == 201, made.text
        ids[name] = made.json()["id"]
    await _under_another_key(factory, "kube", token=False, env=True)
    await _under_another_key(factory, "token-only", token=True, env=False)

    # As the MCP Servers page saves: the environment it shows, the token
    # cleared (fine has none).
    edited = await w.client.put(
        f"/mcp-servers/{ids['fine']}",
        json={
            "name": "fine",
            "transport": "http",
            "url": URL + "/edited",
            "env_vars": FINE_ENV,
            "clear_token": True,
        },
        headers=w.admin,
    )
    assert edited.status_code == 200, edited.text
    deleted = await w.client.delete(f"/mcp-servers/{ids['gone']}", headers=w.admin)
    assert deleted.status_code == 204, deleted.text
    return path


async def test_a_save_writes_the_others_and_names_the_server_left_out(
    world, tmp_path, caplog
):
    with caplog.at_level("INFO"):
        path = await _edits_with_one_unreadable(world, tmp_path)

    # The others as they are stored, as main writes them: never a token, the
    # environment values of a server whose values can be read. A server whose
    # token alone cannot be read is written as before.
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "mcpServers": {
            "fine": {"type": "http", "url": URL + "/edited", "env": FINE_ENV},
            "token-only": {"type": "http", "url": URL, "env": TOKEN_ONLY_ENV},
        }
    }

    # Each export (the save, then the delete) names the server left out once,
    # in M1-211's words, and says the file is partial; it does not fail.
    records = [r.getMessage() for r in caplog.records]
    assert not any("export after CRUD failed" in message for message in records)
    named = [message for message in records if "MCP server kube" in message]
    expected = (
        "mcp_json: The stored environment values of MCP server kube cannot be "
        "read with this server's secret key; enter them again. It was left out "
        f"of {path}, so the file is partial; the reconcile keeps the server as "
        f"it is stored. {UnreadableMCPSecret.REMEDY}"
    )
    assert named == [expected, expected]
    assert not any("token-only" in message for message in records)

    # Never a value or a ciphertext, in the file or in the log.
    stored = await _rows(world.app.state.session_factory)
    for written in (path.read_text(encoding="utf-8"), *records):
        _assert_nowhere_in_clear({"written": written})
        for row in stored.values():
            for column in ("token_encrypted", "env_vars_encrypted"):
                if row[column]:
                    assert row[column] not in written


@pytest.mark.parametrize("rotated", [False, True], ids=["unreadable", "rotated"])
async def test_the_next_start_changes_nothing(world, tmp_path, rotated):
    """The server restarts with the mirror on, before or after its values are
    moved to the key in force (`opsmender rotate-secrets`): its reconcile, in
    which the file wins, keeps the page's edits and the server left out."""
    from backend.auth.stored_secrets import rotate
    from backend.mcp.mcp_json import MCPJSONSyncer
    from backend.mcp.pool import MCPServerPool

    factory = world.app.state.session_factory
    path = await _edits_with_one_unreadable(world, tmp_path)
    if rotated:
        await rotate(factory, key_for_seed(OTHER_SEED))
    before = await _rows(factory)

    syncer = MCPJSONSyncer(factory, path=path, enabled=True)
    result = await syncer.reconcile_on_startup(TEST_ORG_ID)
    after = await _rows(factory)

    # The page's edits stay: on main the URL went back and gone came back.
    assert after["fine"]["url"] == URL + "/edited"
    assert "gone" not in after
    # Nothing else changes, kube's stored values included, byte for byte.
    assert after == before
    assert (result.created, result.db_only, result.replaced_unreadable) == (
        [],
        ["kube"],
        [],
    )
    if rotated:
        assert result.errors == []
        kube = await MCPServerPool(factory).get_server(TEST_ORG_ID, "kube")
        assert (kube.command, kube.env) == ("fake-kube-mcp", ENV)
    else:
        # M1-211: a token the file does not set is kept, and said.
        assert [error.split(":")[0] for error in result.errors] == ["token-only"]
