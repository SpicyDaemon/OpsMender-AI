"""M1-223: the mcp.json mirror export after a save keeps the file's entry of
an MCP server whose stored environment values this server's secret key
cannot open, writes the other servers as they are stored, and names it,
instead of failing as a whole.

Before, one such server made every export fail, so the file kept what it
held before, and the next start's reconcile, in which the file wins, put
back what had been changed on the page since and brought back a server
deleted there. The unreadable server's entry is now kept as the file holds
it: it may be the only readable copy of values a key change made
unreadable, and the reconcile writes them back (M1-211), as on main. A
server the file has no entry for is left out. `--prune` never deletes a
server whose stored values cannot be read. `opsmender mcp export` keeps
the file's entries the same way, and writes nothing when it has none to
keep, as on main.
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
    ORG_ID,
    OTHER_SEED,
    TOKEN,
    _assert_nowhere_in_clear,
    _run,
)
from tests.test_mcp_server_unreadable_shown import _under_another_key
from tests.test_ownership_lifecycle import TEST_ORG_ID

# M1-205's fixtures: its key (autouse), its SQLite database and its app.
key = at_rest.key
db_url = at_rest.db_url
app = at_rest.app
client = at_rest.client
world = at_rest.world

URL = "https://mcp.example.test/mcp"
FINE_ENV = {"A": "fake-fine-value"}
TOKEN_ONLY_ENV = {"C": "fake-token-only-value"}
# kube's entry as the export wrote it while its values could be read, with
# a key the operator added by hand, which the export never writes.
KUBE_ENTRY = {
    "type": "stdio",
    "command": "fake-kube-mcp",
    "env": ENV,
    "x-note": "fake-hand-written",
}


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


def _ciphertexts(rows: dict[str, dict]) -> list[str]:
    return [
        row[column]
        for row in rows.values()
        for column in ("token_encrypted", "env_vars_encrypted")
        if row[column]
    ]


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


def _mirror(w, path):
    from backend.mcp.mcp_json import MCPJSONSyncer

    w.app.state.mcp_json_syncer = MCPJSONSyncer(
        w.app.state.session_factory, path=path, enabled=True
    )


async def _create(w, name: str, **body) -> str:
    made = await w.client.post(
        "/mcp-servers", json={"name": name, **body}, headers=w.admin
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _edit_fine(w, server_id: str) -> None:
    """As the MCP Servers page saves: the environment it shows, the token
    cleared (fine has none)."""
    edited = await w.client.put(
        f"/mcp-servers/{server_id}",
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


async def _edits_with_one_unreadable(w, tmp_path):
    """With the mirror on, four servers are saved from the page. Then the
    environment values of kube (a stdio server with no token) and the token
    of token-only are put under a key this server does not have, as after a
    key change. Then, from the page, fine's URL is changed and gone is
    deleted. Returns the mirror's path."""
    factory = w.app.state.session_factory
    path = tmp_path / "mcp.json"
    _mirror(w, path)
    await _create(w, "kube", transport="stdio", command="fake-kube-mcp", env_vars=ENV)
    await _create(
        w, "token-only", transport="http", url=URL, token=TOKEN, env_vars=TOKEN_ONLY_ENV
    )
    fine = await _create(w, "fine", transport="http", url=URL, env_vars=FINE_ENV)
    gone = await _create(w, "gone", transport="http", url=URL)
    written = json.loads(path.read_text(encoding="utf-8"))
    written["mcpServers"]["kube"]["x-note"] = KUBE_ENTRY["x-note"]
    path.write_text(json.dumps(written), encoding="utf-8")

    await _under_another_key(factory, "kube", token=False, env=True)
    await _under_another_key(factory, "token-only", token=True, env=False)
    await _edit_fine(w, fine)
    deleted = await w.client.delete(f"/mcp-servers/{gone}", headers=w.admin)
    assert deleted.status_code == 204, deleted.text
    return path


async def test_a_save_writes_the_others_and_keeps_the_entry_it_cannot_write(
    world, tmp_path, caplog
):
    with caplog.at_level("INFO"):
        path = await _edits_with_one_unreadable(world, tmp_path)

    # The others as they are stored, as main writes them: never a token, the
    # environment values of a server whose values can be read; a server whose
    # token alone cannot be read is written as before. kube's entry is the
    # file's, as it was.
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "mcpServers": {
            "fine": {"type": "http", "url": URL + "/edited", "env": FINE_ENV},
            "kube": KUBE_ENTRY,
            "token-only": {"type": "http", "url": URL, "env": TOKEN_ONLY_ENV},
        }
    }

    # Each export (the save, then the delete) names kube once, in M1-211's
    # words, and says what it did; it does not fail.
    records = [r.getMessage() for r in caplog.records]
    assert not any("export after CRUD failed" in message for message in records)
    named = [message for message in records if "MCP server kube" in message]
    expected = (
        "mcp_json: The stored environment values of MCP server kube cannot be "
        "read with this server's secret key; enter them again. Its earlier "
        f"entry in {path} was kept. {UnreadableMCPSecret.REMEDY}"
    )
    assert named == [expected, expected]
    assert not any("token-only" in message for message in records)

    # Never a value or a ciphertext in the log; no ciphertext or token in
    # the file.
    stored = _ciphertexts(await _rows(world.app.state.session_factory))
    for message in records:
        _assert_nowhere_in_clear({"message": message})
        assert not any(ciphertext in message for ciphertext in stored)
    written = path.read_text(encoding="utf-8")
    assert TOKEN not in written
    assert not any(ciphertext in written for ciphertext in stored)


async def test_the_next_start_writes_back_the_kept_values_and_nothing_else(
    world, tmp_path
):
    """The key that saved kube's values is lost. The server restarts with
    the mirror on: its reconcile, in which the file wins, keeps the page's
    edits and puts kube's values back from the file's copy, as on main."""
    from backend.mcp.mcp_json import MCPJSONSyncer
    from backend.mcp.pool import MCPServerPool

    factory = world.app.state.session_factory
    path = await _edits_with_one_unreadable(world, tmp_path)
    before = await _rows(factory)

    syncer = MCPJSONSyncer(factory, path=path, enabled=True)
    result = await syncer.reconcile_on_startup(TEST_ORG_ID)
    after = await _rows(factory)

    # The page's edits stay: on main the URL went back and gone came back.
    assert after["fine"]["url"] == URL + "/edited"
    assert "gone" not in after
    assert (result.created, result.db_only, result.deleted) == ([], [], [])
    # kube reads back the file's values; nothing else changes.
    assert result.replaced_unreadable == ["kube"]
    kube = await MCPServerPool(factory).get_server(TEST_ORG_ID, "kube")
    assert (kube.command, kube.env) == ("fake-kube-mcp", ENV)
    changed = {"env_vars_encrypted"}
    assert {k: v for k, v in after["kube"].items() if k not in changed} == {
        k: v for k, v in before["kube"].items() if k not in changed
    }
    assert {n: r for n, r in after.items() if n != "kube"} == {
        n: r for n, r in before.items() if n != "kube"
    }
    # M1-211: a token the file does not set is kept, and said.
    assert [error.split(":")[0] for error in result.errors] == ["token-only"]


@pytest.mark.parametrize("rotated", [False, True], ids=["unreadable", "rotated"])
async def test_a_prune_keeps_the_server_whose_entry_was_kept(world, tmp_path, rotated):
    """`opsmender mcp reload --prune`, as a dry run and applied, before or
    after kube's values are moved to the key in force."""
    from backend.auth.stored_secrets import rotate
    from backend.mcp.mcp_json import MCPJSONSyncer
    from backend.mcp.pool import MCPServerPool

    factory = world.app.state.session_factory
    path = await _edits_with_one_unreadable(world, tmp_path)
    if rotated:
        await rotate(factory, key_for_seed(OTHER_SEED))
    syncer = MCPJSONSyncer(factory, path=path, enabled=True)
    planned = await syncer.reconcile_on_startup(TEST_ORG_ID, prune=True, dry_run=True)
    applied = await syncer.reconcile_on_startup(TEST_ORG_ID, prune=True)

    assert (planned.deleted, applied.deleted) == ([], [])
    assert sorted(await _rows(factory)) == ["fine", "kube", "token-only"]
    kube = await MCPServerPool(factory).get_server(TEST_ORG_ID, "kube")
    assert kube.env == ENV


async def test_a_server_the_file_has_no_entry_for_is_left_out_and_named(
    world, tmp_path, caplog
):
    """kube was saved before the mirror was turned on, and its values cannot
    be read: a save writes the others, names kube, and a start keeps it."""
    from backend.mcp.mcp_json import MCPJSONSyncer

    factory = world.app.state.session_factory
    await _create(
        world, "kube", transport="stdio", command="fake-kube-mcp", env_vars=ENV
    )
    await _under_another_key(factory, "kube", token=False, env=True)
    path = tmp_path / "mcp.json"
    _mirror(world, path)
    with caplog.at_level("WARNING"):
        await _create(world, "fine", transport="http", url=URL, env_vars=FINE_ENV)

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "mcpServers": {"fine": {"type": "http", "url": URL, "env": FINE_ENV}}
    }
    assert _warnings(caplog) == [
        "mcp_json: The stored environment values of MCP server kube cannot be "
        f"read with this server's secret key; enter them again. It is not in "
        f"{path}. {UnreadableMCPSecret.REMEDY}"
    ]
    before = await _rows(factory)
    syncer = MCPJSONSyncer(factory, path=path, enabled=True)
    result = await syncer.reconcile_on_startup(TEST_ORG_ID)
    assert result.db_only == ["kube"]
    assert await _rows(factory) == before


async def test_a_file_that_cannot_be_read_is_left_as_it_is(world, tmp_path, caplog):
    """As the reconcile does with it, the export does not guess at a file it
    cannot parse: it writes nothing while it would need kube's entry from
    it, and says so."""
    factory = world.app.state.session_factory
    path = tmp_path / "mcp.json"
    _mirror(world, path)
    await _create(
        world, "kube", transport="stdio", command="fake-kube-mcp", env_vars=ENV
    )
    fine = await _create(world, "fine", transport="http", url=URL, env_vars=FINE_ENV)
    path.write_text('{"mcpServers": {"kube": ', encoding="utf-8")
    await _under_another_key(factory, "kube", token=False, env=True)
    with caplog.at_level("WARNING"):
        await _edit_fine(world, fine)

    assert path.read_text(encoding="utf-8") == '{"mcpServers": {"kube": '
    (message,) = _warnings(caplog)
    assert message.startswith(
        "mcp_json: The stored environment values of MCP server kube cannot be "
        "read with this server's secret key; enter them again. Nothing was "
        f"written: mcp.json at {path} is not valid JSON: "
    )
    assert message.endswith(UnreadableMCPSecret.REMEDY)


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


def _cli(db_url, tmp_path, capsys, *argv) -> tuple[int, str]:
    from cli.opsmender import main

    env_file = tmp_path / "server.env"
    env_file.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(env_file), *argv, "--org-id", str(ORG_ID)])
    out, err = capsys.readouterr()
    return exc.value.code, out + err


async def _plant(factory, servers) -> None:
    from backend.db.repos import MCPServerRepo

    async with factory() as db:
        for name, fields in servers:
            await MCPServerRepo.create(db, ORG_ID, name=name, **fields)
        await db.commit()


KUBE = ("kube", {"transport": "stdio", "command": "fake-kube-mcp", "env_vars": ENV})


def test_a_prune_never_deletes_a_server_it_cannot_read(db_url, tmp_path, capsys):
    """kube's environment values and tok's token cannot be read, and the
    file lists neither; old can be read and is not in the file either."""

    async def plant(factory):
        await _plant(
            factory,
            [
                KUBE,
                ("tok", {"transport": "http", "url": URL, "token": TOKEN}),
                ("old", {"transport": "http", "url": URL}),
            ],
        )
        await _under_another_key(factory, "kube", token=False, env=True)
        await _under_another_key(factory, "tok", token=True, env=False)

    _run(db_url, plant)
    before = _run(db_url, _rows)
    path = tmp_path / "mcp.json"
    path.write_text('{"mcpServers": {}}', encoding="utf-8")

    reload = ("mcp", "reload", "--prune", "--path", str(path))
    for apply in ((), ("--apply",)):
        code, out = _cli(db_url, tmp_path, capsys, *reload, *apply)
        assert code == 1, out
        assert "    - old\n" in out and "    · kube\n" in out and "    · tok\n" in out
        assert "  deleted: 1\n" in out
        assert (
            "    ! kube: The stored environment values of MCP server kube cannot "
            "be read with this server's secret key; enter them again. The file "
            "does not list it, and --prune keeps a server whose stored values "
            f"cannot be read. {UnreadableMCPSecret.REMEDY}\n"
        ) in out
        assert "    ! tok: The stored token of MCP server tok cannot be read" in out
        _assert_nowhere_in_clear({"out": out})

    after = _run(db_url, _rows)
    assert sorted(after) == ["kube", "tok"]
    assert after == {name: before[name] for name in ("kube", "tok")}


def test_an_export_with_another_key_keeps_the_files_entries(
    db_url, tmp_path, monkeypatch, capsys
):
    """`opsmender mcp export` run from a shell without the server's key: the
    file's entries of the servers it cannot read are kept, and a prune with
    the server's key afterwards deletes nothing."""

    async def plant(factory):
        await _plant(
            factory,
            [
                KUBE,
                (
                    "fine",
                    {
                        "transport": "http",
                        "url": URL,
                        "token": TOKEN,
                        "env_vars": FINE_ENV,
                    },
                ),
                ("noenv", {"transport": "http", "url": URL}),
            ],
        )

    _run(db_url, plant)
    path = tmp_path / "mcp.json"
    export = ("mcp", "export", "--path", str(path))
    code, out = _cli(db_url, tmp_path, capsys, *export)
    assert code == 0, out
    written = json.loads(path.read_text(encoding="utf-8"))
    assert sorted(written["mcpServers"]) == ["fine", "kube", "noenv"]

    monkeypatch.setenv("OPSMENDER_SECRET_KEY", "fake-another-key")
    code, out = _cli(db_url, tmp_path, capsys, *export)
    assert code == 1, out
    assert (
        "opsmender mcp: The stored token and environment values of MCP server "
        "fine cannot be read" in out
    )
    assert (
        "opsmender mcp: The stored environment values of MCP server kube cannot "
        "be read" in out
    )
    assert out.count(f"Its earlier entry in {path} was kept.") == 2
    assert f"Exported MCP servers for org {ORG_ID} to {path}" in out
    _assert_nowhere_in_clear({"out": out})
    assert json.loads(path.read_text(encoding="utf-8")) == written

    monkeypatch.setenv("OPSMENDER_SECRET_KEY", at_rest.SEED)
    code, out = _cli(
        db_url,
        tmp_path,
        capsys,
        "mcp",
        "reload",
        "--prune",
        "--path",
        str(path),
        "--apply",
    )
    assert code == 0, out
    assert "  deleted: 0\n" in out
    assert sorted(_run(db_url, _rows)) == ["fine", "kube", "noenv"]
