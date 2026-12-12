"""M1-205: an MCP server's token and environment values are encrypted at rest.

Saved values are written encrypted with the server's secret key, never as
entered. Values saved before the upgrade stay where they were and read as
they were (told apart by their column, never by their text) until the
server's start encrypts them with the key that server reads with. A value
the key cannot open is named, never sent. The migration only adds columns;
its downgrade puts the values back as entered, or stops with nothing
changed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.auth.secrets import key_for_seed
from backend.db.models import Base, Organization
from tests.test_ownership_lifecycle import (
    TEST_ORG_ID,
    app as _app_fixture,
    client as _client_fixture,
    world as _world_fixture,
)

SEED = "mcp-at-rest-test-seed"
OTHER_SEED = "mcp-at-rest-unrelated-seed"
TOKEN = "fake-mcp-bearer-token"
ENV = {"API_KEY": "fake-mcp-environment-value", "REGION": "fake-region-1"}
ORG_ID = uuid.UUID("10000000-0000-0000-0000-000000000205")

# Values saved before the upgrade that look like ``enc:<token>`` and are a
# real ciphertext under the key in force: still read exactly as entered.
LOOKALIKE = "enc:" + Fernet(key_for_seed(SEED)).encrypt(b"not-this").decode()
LOOKALIKE_ENV = {"API_KEY": LOOKALIKE, "PLAIN": "fake-plain-value"}


@pytest.fixture(autouse=True)
def key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .env from the working directory
    monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
    for name in ("OPSMENDER_JWT_SECRET", "OPSMENDER_MCP_SERVERS_JSON"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", SEED)


@pytest.fixture
def db_url(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'mcp.db').as_posix()}"

    async def create():
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as db:
            db.add(Organization(id=ORG_ID, name="MCP", slug="mcp"))
            await db.commit()
        await engine.dispose()

    asyncio.run(create())
    return url


async def _with_db(url, work):
    engine = create_async_engine(url)
    try:
        return await work(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def _run(url, work):
    return asyncio.run(_with_db(url, work))


async def _columns(factory) -> dict[str, dict]:
    """Every MCP server row as it is in the database, by name."""
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT name, token, env_vars, token_encrypted, env_vars_encrypted "
                "FROM mcp_servers"
            )
        )
        return {row.name: dict(row._mapping) for row in rows}


async def _save(factory, name="kube", token=TOKEN, env=ENV):
    from backend.db.repos import MCPServerRepo

    async with factory() as db:
        await MCPServerRepo.create(
            db,
            ORG_ID,
            name=name,
            transport="http",
            url="https://mcp.example.test/mcp",
            token=token,
            env_vars=env,
        )
        await db.commit()


async def _save_as_entered(factory, name="kube", token=TOKEN, env=ENV):
    """A row as a server before the upgrade saved it."""
    async with factory() as db:
        await db.execute(
            text(
                "INSERT INTO mcp_servers (id, org_id, name, transport, url, token, "
                "env_vars, inherit_env, is_active, created_at) VALUES (:id, :org, "
                ":name, 'http', 'https://mcp.example.test/mcp', :token, :env, 0, 1, "
                "CURRENT_TIMESTAMP)"
            ),
            {
                "id": uuid.uuid4().hex,
                "org": ORG_ID.hex,
                "name": name,
                "token": token,
                "env": None if env is None else json.dumps(env),
            },
        )
        await db.commit()


async def _runtime(factory, name="kube"):
    """As an AI session or ``opsmender check`` connects: the pool's runtime
    configuration."""
    from backend.mcp.pool import MCPServerPool

    return await MCPServerPool(factory).get_server(ORG_ID, name)


def _opened(stored: str, seed: str = SEED) -> str:
    return Fernet(key_for_seed(seed)).decrypt(stored.encode()).decode()


def _assert_nowhere_in_clear(row: dict) -> None:
    clear = json.dumps(row, default=str)
    for value in (TOKEN, *ENV.values()):
        assert value not in clear


class TestSaved:
    def test_a_saved_token_and_environment_are_not_readable_in_the_database(
        self, db_url
    ):
        from backend.db.repos import MCPServerRepo

        _run(db_url, _save)
        row = _run(db_url, _columns)["kube"]
        _assert_nowhere_in_clear(row)
        assert row["token"] is None and row["env_vars"] is None
        assert _opened(row["token_encrypted"]) == TOKEN
        assert json.loads(_opened(row["env_vars_encrypted"])) == ENV

        async def edit(factory):
            async with factory() as db:
                server = await MCPServerRepo.get_by_name(db, ORG_ID, "kube")
                await MCPServerRepo.update(
                    db,
                    ORG_ID,
                    server.id,
                    name="kube",
                    transport="http",
                    url="https://mcp.example.test/mcp",
                    token="fake-second-token",
                    env_vars={"API_KEY": "fake-second-value"},
                )
                await db.commit()

        _run(db_url, edit)
        row = _run(db_url, _columns)["kube"]
        assert "fake-second" not in json.dumps(row)
        assert row["token"] is None and row["env_vars"] is None
        runtime = _run(db_url, _runtime)
        assert runtime.token == "fake-second-token"
        assert runtime.env == {"API_KEY": "fake-second-value"}

    def test_they_read_back_through_the_mcp_code(self, db_url):
        _run(db_url, _save)
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (TOKEN, ENV)

    def test_no_token_and_no_environment_stay_empty(self, db_url):
        _run(db_url, lambda f: _save(f, token=None, env=None))
        row = _run(db_url, _columns)["kube"]
        assert set(row.values()) == {"kube", None}
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (None, None)


class TestStoredAsEntered:
    def test_values_saved_before_the_upgrade_read_as_they_were(self, db_url):
        """Told apart by the column: a token and a value that look like
        ``enc:<ciphertext>``, even one the key opens, are read as entered."""
        _run(db_url, lambda f: _save_as_entered(f, token=LOOKALIKE, env=LOOKALIKE_ENV))
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (LOOKALIKE, LOOKALIKE_ENV)

    def test_the_server_start_encrypts_them_with_the_key_it_reads_with(
        self, db_url, tmp_path, monkeypatch
    ):
        """The key only in the server's env file, nothing in the process
        environment: the start encrypts with that key, the one the server
        reads with, and a second start changes nothing."""
        from backend.api import deps
        from backend.api.app import create_app
        from backend.config_loader import AppConfig, set_env_path

        _run(db_url, lambda f: _save_as_entered(f, token=LOOKALIKE, env=LOOKALIKE_ENV))
        monkeypatch.delenv("OPSMENDER_SECRET_KEY")
        env_file = tmp_path / "server.env"
        env_file.write_text(
            "OPSMENDER_SECRET_KEY=fake-file-secret-key\n"
            "OPSMENDER_JWT_SECRET=fake-file-jwt-secret\n"
            f"OPSMENDER_DATABASE_URL={db_url}\n"
            "OPSMENDER_ENVIRONMENT=development\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", db_url)
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
        monkeypatch.delenv("OPSMENDER_DEPLOYMENT_MODE", raising=False)
        monkeypatch.setattr(
            "backend.services.incident_events.IncidentEventPublisher",
            lambda database_url: SimpleNamespace(database_url=database_url),
        )
        monkeypatch.setattr(deps, "_session_factory", deps._session_factory)
        set_env_path(env_file)

        def start():
            async def go():
                app = create_app(AppConfig.load())
                async with app.router.lifespan_context(app):
                    pass

            asyncio.run(go())

        start()
        row = _run(db_url, _columns)["kube"]
        assert row["token"] is None and row["env_vars"] is None
        assert LOOKALIKE not in json.dumps(row)
        assert _opened(row["token_encrypted"], "fake-file-secret-key") == LOOKALIKE
        env = _opened(row["env_vars_encrypted"], "fake-file-secret-key")
        assert json.loads(env) == LOOKALIKE_ENV
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (LOOKALIKE, LOOKALIKE_ENV)

        start()
        assert _run(db_url, _columns)["kube"] == row

    def test_a_value_as_entered_is_newer_than_an_encrypted_one(self, db_url):
        """An older server saved it after the upgrade: it wins, and the start
        replaces the encrypted value with it."""
        from backend.auth.stored_secrets import encrypt_as_entered

        _run(db_url, _save)

        async def older_server_edits(factory):
            async with factory() as db:
                await db.execute(
                    text("UPDATE mcp_servers SET token = :t, env_vars = :e"),
                    {"t": "fake-newer-token", "e": json.dumps({"API_KEY": "newer"})},
                )
                await db.commit()

        _run(db_url, older_server_edits)
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (
            "fake-newer-token",
            {"API_KEY": "newer"},
        )
        assert _run(db_url, encrypt_as_entered) == 2
        row = _run(db_url, _columns)["kube"]
        assert row["token"] is None and row["env_vars"] is None
        assert _opened(row["token_encrypted"]) == "fake-newer-token"
        assert _run(db_url, encrypt_as_entered) == 0

    def test_without_a_key_they_are_kept_and_keep_working(self, db_url, monkeypatch):
        from backend.auth import stored_secrets

        _run(db_url, _save_as_entered)
        before = _run(db_url, _columns)

        def no_key():
            raise RuntimeError("no key configured")

        monkeypatch.setattr(stored_secrets, "secret_keys", no_key)
        assert _run(db_url, stored_secrets.encrypt_as_entered) == 0
        assert _run(db_url, _columns) == before
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (TOKEN, ENV)

    def test_the_doctor_counts_them_until_they_are_encrypted(self, db_url):
        from backend import doctor
        from backend.auth.stored_secrets import encrypt_as_entered

        _run(db_url, _save_as_entered)
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "Stored as entered, not encrypted: 2 MCP server values (a token or "
            "the environment values)."
        )
        _assert_nowhere_in_clear({"detail": result.detail})

        _run(db_url, encrypt_as_entered)
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert (result.status, result.detail) == (
            "ok",
            "2 stored secrets checked; all can be read.",
        )


async def _save_under_another_key(factory):
    """kube's token and environment under a key this server does not have;
    a second server, plain, is fine."""
    other = Fernet(key_for_seed(OTHER_SEED))
    await _save(factory)
    await _save(factory, name="fine", token="fake-fine-token", env={"A": "1"})
    async with factory() as db:
        await db.execute(
            text(
                "UPDATE mcp_servers SET token_encrypted = :t, "
                "env_vars_encrypted = :e WHERE name = 'kube'"
            ),
            {
                "t": other.encrypt(TOKEN.encode()).decode(),
                "e": other.encrypt(json.dumps(ENV).encode()).decode(),
            },
        )
        await db.commit()


class TestUnreadable:
    def test_the_doctor_names_the_server(self, db_url):
        from backend import doctor

        _run(db_url, _save_under_another_key)
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.status == "warn"
        assert result.detail.startswith(
            "1 row cannot be read with this server's secret key: MCP server kube."
        )
        _assert_nowhere_in_clear({"detail": result.detail})

    def test_the_pool_leaves_it_out_and_says_why_when_asked_for_it(self, db_url):
        from backend.db.models import UnreadableMCPSecret
        from backend.mcp.pool import MCPServerPool

        _run(db_url, _save_under_another_key)

        async def look(factory):
            pool = MCPServerPool(factory)
            names = [server.name for server in await pool.list_servers(ORG_ID)]
            with pytest.raises(UnreadableMCPSecret) as exc:
                async with pool.connect(ORG_ID, "kube"):
                    pass
            return names, str(exc.value)

        names, message = _run(db_url, look)
        assert names == ["fine"]
        assert message == (
            "The stored environment values of MCP server kube cannot be read "
            "with this server's secret key; enter them again."
        )

        async def last_error(factory):
            async with factory() as db:
                return (
                    await db.execute(
                        text("SELECT last_error FROM mcp_servers WHERE name = 'kube'")
                    )
                ).scalar_one()

        assert _run(db_url, last_error) == message

    def test_environment_values_that_are_not_an_object_are_unreadable(self, db_url):
        """The model, the pool and the doctor agree on what opens but is not
        a JSON object."""
        from backend import doctor
        from backend.auth.secrets import encrypt_secret
        from backend.db.models import UnreadableMCPSecret
        from backend.db.repos import MCPServerRepo
        from backend.mcp.pool import MCPServerPool

        async def plant(factory):
            await _save(factory, name="fine", token=None, env={"A": "1"})
            for name, stored in (("a-list", "[1, 2]"), ("not-json", "fake")):
                await _save(factory, name=name, token=None, env={"A": "1"})
                async with factory() as db:
                    await db.execute(
                        text(
                            "UPDATE mcp_servers SET env_vars_encrypted = :e "
                            "WHERE name = :n"
                        ),
                        {"e": encrypt_secret(stored), "n": name},
                    )
                    await db.commit()

        async def look(factory):
            async with factory() as db:
                for name in ("a-list", "not-json"):
                    server = await MCPServerRepo.get_by_name(db, ORG_ID, name)
                    with pytest.raises(UnreadableMCPSecret):
                        server.env_vars
            listed = await MCPServerPool(factory).list_servers(ORG_ID)
            return [server.name for server in listed]

        _run(db_url, plant)
        assert _run(db_url, look) == ["fine"]
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.detail.startswith("2 rows cannot be read")
        named = result.detail.split(": ", 1)[1].split(". ", 1)[0]
        assert set(named.split(", ")) == {"MCP server a-list", "MCP server not-json"}


class TestRowsStoredAsEnteredOnSave:
    """A save by this release over a row saved before the upgrade."""

    @staticmethod
    async def _edit(factory, token, env):
        from backend.db.repos import MCPServerRepo

        async with factory() as db:
            server = await MCPServerRepo.get_by_name(db, ORG_ID, "kube")
            await MCPServerRepo.update(
                db,
                ORG_ID,
                server.id,
                name="kube",
                transport="http",
                url="https://mcp.example.test/mcp",
                token=token,
                env_vars=env,
            )
            await db.commit()

    @pytest.mark.parametrize(
        ("token", "env"),
        [("fake-new-token", {"API_KEY": "fake-new-value"}), (TOKEN, ENV)],
        ids=["changed", "unchanged"],
    )
    def test_it_encrypts_the_values_and_empties_the_old_columns(
        self, db_url, token, env
    ):
        _run(db_url, _save_as_entered)
        _run(db_url, lambda f: self._edit(f, token, env))
        row = _run(db_url, _columns)["kube"]
        assert row["token"] is None and row["env_vars"] is None
        assert _opened(row["token_encrypted"]) == token
        assert json.loads(_opened(row["env_vars_encrypted"])) == env
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (token, env)

    def test_a_token_stored_as_entered_counts_as_a_token(self):
        from backend.db.models import MCPServer

        assert MCPServer(name="kube", token_as_entered=TOKEN).has_token is True
        assert MCPServer(name="kube").has_token is False

    def test_setting_a_value_empties_its_old_column(self):
        from backend.db.models import MCPServer

        server = MCPServer(
            name="kube", token_as_entered="fake-old", env_vars_as_entered={"A": "old"}
        )
        server.token = "fake-new"
        server.env_vars = {"A": "new"}
        assert (server.token_as_entered, server.env_vars_as_entered) == (None, None)
        assert (server.token, server.env_vars) == ("fake-new", {"A": "new"})


class TestTheStartAndASaveAtTheSameTime:
    def test_a_save_between_the_read_and_the_write_is_kept(self, db_url, monkeypatch):
        """SQLite has no row locks: an admin saves the server after the start
        step read it and before it wrote. The admin's values stay."""
        from backend.auth import stored_secrets
        from backend.db.repos import MCPServerRepo

        _run(db_url, _save_as_entered)
        scan = stored_secrets._scan

        async def go(factory):
            saved = []

            async def scan_then_save(db, entry, *args, **kwargs):
                async for item in scan(db, entry, *args, **kwargs):
                    if not saved:
                        saved.append(True)
                        async with factory() as other:
                            row = await MCPServerRepo.get_by_name(other, ORG_ID, "kube")
                            await MCPServerRepo.update(
                                other,
                                ORG_ID,
                                row.id,
                                name="kube",
                                transport="http",
                                url="https://mcp.example.test/mcp",
                                token="fake-admin-token",
                                env_vars={"A": "admin"},
                            )
                            await other.commit()
                    yield item

            monkeypatch.setattr(stored_secrets, "_scan", scan_then_save)
            return await stored_secrets.encrypt_as_entered(factory)

        assert _run(db_url, go) == 0
        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == ("fake-admin-token", {"A": "admin"})
        row = _run(db_url, _columns)["kube"]
        assert row["token"] is None and row["env_vars"] is None


def test_mcp_export_names_a_server_it_cannot_read(db_url, tmp_path, capsys):
    """It leaves the server out and writes the others (M1-223)."""
    from cli.opsmender import main

    _run(db_url, _save_under_another_key)
    env_file = tmp_path / "server.env"
    env_file.write_text(
        f"OPSMENDER_DATABASE_URL={db_url}\n"
        f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n",
        encoding="utf-8",
    )
    target = tmp_path / "mcp.json"
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(env_file), "mcp", "export", "--path", str(target)])
    assert exc.value.code == 1
    _, err = capsys.readouterr()
    assert (
        "opsmender mcp: The stored token and environment values of MCP server "
        "kube cannot be read with this server's secret key; enter them again. "
        f"It was left out of {target}, so the file is partial" in err
    )
    assert "Traceback" not in err
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "mcpServers": {
            "fine": {
                "type": "http",
                "url": "https://mcp.example.test/mcp",
                "env": {"A": "1"},
            }
        }
    }


class TestEarlierKey:
    """M1-203's read fallback holds for these values as for the others."""

    def test_values_under_the_jwt_key_read_and_rotate(
        self, db_url, tmp_path, monkeypatch, capsys
    ):
        from backend import doctor
        from backend.config_loader import set_env_path
        from cli.opsmender import main

        monkeypatch.delenv("OPSMENDER_SECRET_KEY")
        monkeypatch.setenv("OPSMENDER_JWT_SECRET", "fake-jwt-secret")
        _run(db_url, _save)  # before the upgrade: under the JWT secret's key
        env_file = tmp_path / "server.env"
        env_file.write_text(
            f"OPSMENDER_SECRET_KEY=fake-file-secret-key\n"
            f"OPSMENDER_DATABASE_URL={db_url}\n"
            f"OPSMENDER_AUDIT_LOG={tmp_path / 'audit.jsonl'}\n",
            encoding="utf-8",
        )
        set_env_path(env_file)

        runtime = _run(db_url, _runtime)
        assert (runtime.token, runtime.env) == (TOKEN, ENV)
        (result,) = _run(db_url, doctor.check_stored_credentials)
        assert result.detail.startswith(
            "2 stored secrets open only with the key in force before"
        )

        monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
        with pytest.raises(SystemExit) as exc:
            main(
                [
                    "--config",
                    str(env_file),
                    "rotate-secrets",
                    "--old-key-env",
                    "OPSMENDER_JWT_SECRET",
                ]
            )
        assert exc.value.code == 0
        assert "  mcp_servers: 2 rewritten" in capsys.readouterr().out
        row = _run(db_url, _columns)["kube"]
        assert _opened(row["token_encrypted"], "fake-file-secret-key") == TOKEN


# ---------------------------------------------------------------------------
# The API: values stored encrypted, the token never returned, an unreadable
# value named instead of failing the page.
# ---------------------------------------------------------------------------

app = pytest.fixture(_app_fixture.__wrapped__)
client = pytest.fixture(_client_fixture.__wrapped__)
world = pytest.fixture(_world_fixture.__wrapped__)


async def _api_server(w) -> str:
    made = await w.client.post(
        "/mcp-servers",
        json={
            "name": "kube",
            "transport": "http",
            "url": "https://mcp.example.test/mcp",
            "token": TOKEN,
            "env_vars": ENV,
        },
        headers=w.admin,
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def test_the_api_stores_them_encrypted_and_never_returns_the_token(world):
    server_id = await _api_server(world)
    rows = await _columns(world.app.state.session_factory)
    _assert_nowhere_in_clear(rows["kube"])
    assert rows["kube"]["token"] is None and rows["kube"]["env_vars"] is None

    listed = await world.client.get("/mcp-servers", headers=world.admin)
    assert listed.status_code == 200, listed.text
    assert TOKEN not in listed.text
    assert rows["kube"]["token_encrypted"] not in listed.text
    assert rows["kube"]["env_vars_encrypted"] not in listed.text
    (item,) = listed.json()["items"]
    assert (item["has_token"], item["env_vars"], item["env_keys"]) == (
        True,
        ENV,
        sorted(ENV),
    )

    # Saving the form back without the token keeps it.
    saved = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={
            "name": "kube",
            "transport": "http",
            "url": "https://mcp.example.test/mcp",
            "env_vars": item["env_vars"],
        },
        headers=world.admin,
    )
    assert saved.status_code == 200, saved.text
    assert TOKEN not in saved.text
    async with world.app.state.session_factory() as db:
        from backend.db.repos import MCPServerRepo

        server = await MCPServerRepo.get_by_id(db, TEST_ORG_ID, uuid.UUID(server_id))
        assert (server.token, server.env_vars) == (TOKEN, ENV)


async def test_the_audit_records_a_changed_token_without_its_value(world):
    """Encrypting again differs every time: an unchanged save is not
    recorded as a change at all, the changed token is, without a value."""
    from backend.db.repos import AuditEntryRepo

    server_id = await _api_server(world)
    body = {
        "name": "kube",
        "transport": "http",
        "url": "https://mcp.example.test/mcp",
        "env_vars": ENV,
    }
    for extra in ({}, {"token": "fake-changed-token"}):
        saved = await world.client.put(
            f"/mcp-servers/{server_id}", json={**body, **extra}, headers=world.admin
        )
        assert saved.status_code == 200, saved.text

    async with world.app.state.session_factory() as db:
        rows = await AuditEntryRepo.query(db, TEST_ORG_ID, entry_type="admin_change")
    updates = [
        row.result["fields"]
        for row in reversed(rows)
        if row.tool_parameters["entity"] == "mcp_servers"
        and row.tool_parameters["operation"] == "updated"
    ]
    assert updates == [["token_encrypted"]]
    (created,) = [
        row.result["fields"]
        for row in rows
        if row.tool_parameters["entity"] == "mcp_servers"
        and row.tool_parameters["operation"] == "created"
    ]
    # Main's fields, url among them, with the encrypted columns in place of
    # token and env_vars; the emptied old columns are left out.
    assert created == sorted(
        [
            "args",
            "command",
            "env_vars_encrypted",
            "inherit_env",
            "is_active",
            "last_error",
            "last_successful_call_at",
            "name",
            "token_encrypted",
            "transport",
            "url",
        ]
    )
    recorded = str([(row.tool_parameters, row.result) for row in rows])
    for value in (TOKEN, "fake-changed-token", *ENV.values()):
        assert value not in recorded


async def test_the_audit_of_a_save_over_a_row_saved_before_the_upgrade(world):
    """The columns that held the values as entered stay out of the entry:
    the move shows on the encrypted columns, once, without a value."""
    from backend.db.repos import AuditEntryRepo

    server_id = await _api_server(world)
    async with world.app.state.session_factory() as db:
        await db.execute(
            text(
                "UPDATE mcp_servers SET token_encrypted = NULL, "
                "env_vars_encrypted = NULL, token = :t, env_vars = :e"
            ),
            {"t": "fake-legacy-token", "e": json.dumps({"A": "fake-legacy-env"})},
        )
        await db.commit()
    body = {"name": "kube", "transport": "http", "url": "https://mcp.example.test/mcp"}
    for extra in (
        {"env_vars": {"A": "fake-legacy-env"}},
        {"token": "fake-changed-token", "env_vars": {"A": "fake-changed-env"}},
    ):
        saved = await world.client.put(
            f"/mcp-servers/{server_id}", json={**body, **extra}, headers=world.admin
        )
        assert saved.status_code == 200, saved.text

    async with world.app.state.session_factory() as db:
        rows = await AuditEntryRepo.query(db, TEST_ORG_ID, entry_type="admin_change")
    updates = [
        row.result
        for row in reversed(rows)
        if row.tool_parameters["entity"] == "mcp_servers"
        and row.tool_parameters["operation"] == "updated"
    ]
    fields = ["env_vars_encrypted", "token_encrypted"]
    assert updates == [
        {
            "fields": fields,
            "before": {"env_vars_encrypted": None, "token_encrypted": None},
            "after": {"env_vars_encrypted": "<set>", "token_encrypted": "<set>"},
        },
        {
            "fields": fields,
            "before": {"env_vars_encrypted": "<set>", "token_encrypted": "<set>"},
            "after": {"env_vars_encrypted": "<set>", "token_encrypted": "<set>"},
        },
    ]
    recorded = json.dumps([(row.tool_parameters, row.result) for row in rows])
    for value in ("fake-legacy", "fake-changed", TOKEN, "gAAAA"):
        assert value not in recorded


async def test_clear_env_vars_wins_over_values_sent_with_it(world):
    """As clear_token wins over a token: on create and on update."""
    body = {
        "name": "kube",
        "transport": "http",
        "url": "https://mcp.example.test/mcp",
        "env_vars": ENV,
        "clear_env_vars": True,
    }
    made = await world.client.post("/mcp-servers", json=body, headers=world.admin)
    assert made.status_code == 201, made.text
    assert (made.json()["env_vars"], made.json()["env_keys"]) == (None, [])

    filled = await world.client.put(
        f"/mcp-servers/{made.json()['id']}",
        json={**body, "clear_env_vars": False},
        headers=world.admin,
    )
    assert filled.status_code == 200, filled.text
    assert filled.json()["env_vars"] == ENV
    cleared = await world.client.put(
        f"/mcp-servers/{made.json()['id']}", json=body, headers=world.admin
    )
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["env_vars"], cleared.json()["env_keys"]) == (None, [])
    rows = await _columns(world.app.state.session_factory)
    assert rows["kube"]["env_vars_encrypted"] is None


async def test_an_unreadable_value_is_named_not_sent(world, monkeypatch):
    import backend.api.routes.mcp_servers as routes

    server_id = await _api_server(world)
    other = Fernet(key_for_seed(OTHER_SEED))
    async with world.app.state.session_factory() as db:
        await db.execute(
            text(
                "UPDATE mcp_servers SET token_encrypted = :t, env_vars_encrypted = :e"
            ),
            {
                "t": other.encrypt(TOKEN.encode()).decode(),
                "e": other.encrypt(json.dumps(ENV).encode()).decode(),
            },
        )
        await db.commit()

    listed = await world.client.get("/mcp-servers", headers=world.admin)
    assert listed.status_code == 200, listed.text
    (item,) = listed.json()["items"]
    assert (item["has_token"], item["env_vars"], item["env_keys"]) == (True, None, [])

    sent: list = []

    @contextlib.asynccontextmanager
    async def connect(config):
        sent.append(config)
        yield object()

    monkeypatch.setattr(routes, "connect", connect)
    tested = await world.client.post(
        f"/mcp-servers/{server_id}/test", headers=world.admin
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["success"] is False
    assert "cannot be read with this server's secret key" in tested.json()["detail"]
    assert sent == []

    # Saved without a token, the stored one would have to be read: refused,
    # naming the remedy. Entering it again works.
    body = {"name": "kube", "transport": "http", "url": "https://mcp.example.test/mcp"}
    kept = await world.client.put(
        f"/mcp-servers/{server_id}", json=body, headers=world.admin
    )
    assert kept.status_code == 400, kept.text
    assert "enter it again" in kept.json()["detail"]
    entered = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**body, "token": "fake-entered-again", "env_vars": {"A": "1"}},
        headers=world.admin,
    )
    assert entered.status_code == 200, entered.text
    assert entered.json()["env_vars"] == {"A": "1"}


async def _env_under_another_key(w) -> str:
    server_id = await _api_server(w)
    other = Fernet(key_for_seed(OTHER_SEED))
    async with w.app.state.session_factory() as db:
        await db.execute(
            text("UPDATE mcp_servers SET env_vars_encrypted = :e"),
            {"e": other.encrypt(json.dumps(ENV).encode()).decode()},
        )
        await db.commit()
    return server_id


# As the MCP Servers page saves: the environment it shows (none for these)
# and the token cleared.
PAGE_SAVE = {
    "name": "kube",
    "transport": "http",
    "url": "https://mcp.example.test/mcp",
    "env_vars": {},
    "clear_token": True,
}


async def test_a_save_for_something_else_keeps_an_unreadable_environment(
    world, monkeypatch
):
    from backend.db.repos import MCPServerRepo

    server_id = await _env_under_another_key(world)
    toggled = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**PAGE_SAVE, "is_active": False},
        headers=world.admin,
    )
    assert toggled.status_code == 400, toggled.text
    detail = toggled.json()["detail"]
    assert detail.startswith(
        "The stored environment values of MCP server kube cannot be read"
    )
    assert "clear_env_vars" in detail and "secret key that saved them" in detail

    # The key that saved them put back: they are still there.
    monkeypatch.setenv("OPSMENDER_SECRET_KEY", OTHER_SEED)
    async with world.app.state.session_factory() as db:
        server = await MCPServerRepo.get_by_id(db, TEST_ORG_ID, uuid.UUID(server_id))
        assert (server.env_vars, server.is_active) == (ENV, True)


async def test_an_unreadable_environment_is_replaced_by_values_entered_again(world):
    server_id = await _env_under_another_key(world)
    replaced = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**PAGE_SAVE, "env_vars": {"B": "fake-entered-again"}},
        headers=world.admin,
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["env_vars"] == {"B": "fake-entered-again"}


async def test_an_unreadable_environment_is_cleared_on_request(world):
    server_id = await _env_under_another_key(world)
    cleared = await world.client.put(
        f"/mcp-servers/{server_id}",
        json={**PAGE_SAVE, "clear_env_vars": True},
        headers=world.admin,
    )
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["env_vars"], cleared.json()["env_keys"]) == (None, [])
    rows = await _columns(world.app.state.session_factory)
    assert rows["kube"]["env_vars_encrypted"] is None


async def test_an_environment_that_is_not_an_object_does_not_fail_the_page(world):
    from backend.auth.secrets import encrypt_secret

    await _api_server(world)
    async with world.app.state.session_factory() as db:
        await db.execute(
            text("UPDATE mcp_servers SET env_vars_encrypted = :e"),
            {"e": encrypt_secret("[1, 2]")},
        )
        await db.commit()
    listed = await world.client.get("/mcp-servers", headers=world.admin)
    assert listed.status_code == 200, listed.text
    (item,) = listed.json()["items"]
    assert (item["env_vars"], item["env_keys"]) == (None, [])


# ---------------------------------------------------------------------------
# The migration: columns only on upgrade; the downgrade restores the values
# as entered, or stops with nothing changed.
# ---------------------------------------------------------------------------

MIGRATION = "backend.db.migrations.versions.5a2e9c1d7b40_encrypt_mcp_server_secrets"
SAVED = uuid.UUID("20000000-0000-0000-0000-000000000205")


def _old_table(metadata):
    return sa.Table(
        "mcp_servers",
        metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(100)),
        sa.Column("token", sa.Text, nullable=True),
        sa.Column("env_vars", sa.JSON, nullable=True),
    )


def _rows(connection) -> list[tuple]:
    return [
        tuple(row)
        for row in connection.execute(
            sa.text("SELECT * FROM mcp_servers ORDER BY name")
        ).all()
    ]


@pytest.fixture
def migration(monkeypatch):
    module = importlib.import_module(MIGRATION)
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    table = _old_table(metadata)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            table.insert(),
            [
                {"id": SAVED, "name": "saved-before", "token": TOKEN, "env_vars": ENV},
                {"id": uuid.uuid4(), "name": "empty", "token": None, "env_vars": None},
            ],
        )
        monkeypatch.setattr(
            module, "op", Operations(MigrationContext.configure(connection))
        )
        yield SimpleNamespace(module=module, connection=connection)
    engine.dispose()


def _encrypt_into(connection, token, env, seed=SEED):
    fernet = Fernet(key_for_seed(seed))
    connection.execute(
        sa.text(
            "UPDATE mcp_servers SET token = NULL, env_vars = NULL, "
            "token_encrypted = :t, env_vars_encrypted = :e "
            "WHERE name = 'saved-before'"
        ),
        {
            "t": fernet.encrypt(token.encode()).decode(),
            "e": fernet.encrypt(json.dumps(env).encode()).decode(),
        },
    )


def test_the_upgrade_only_adds_columns(migration):
    before = _rows(migration.connection)
    migration.module.upgrade()
    assert _rows(migration.connection) == [(*row, None, None) for row in before]
    migration.module.downgrade()
    assert _rows(migration.connection) == before


def test_the_downgrade_puts_encrypted_values_back_as_entered(migration):
    before = _rows(migration.connection)
    migration.module.upgrade()
    _encrypt_into(migration.connection, TOKEN, ENV)
    migration.module.downgrade()
    assert _rows(migration.connection) == before
    migration.module.upgrade()
    assert _rows(migration.connection) == [(*row, None, None) for row in before]


def test_the_downgrade_keeps_a_newer_value_as_entered(migration):
    migration.module.upgrade()
    _encrypt_into(migration.connection, "fake-older-token", {"A": "older"})
    migration.connection.execute(
        sa.text(
            "UPDATE mcp_servers SET token = 'fake-newer-token' "
            "WHERE name = 'saved-before'"
        )
    )
    migration.module.downgrade()
    (_, row) = _rows(migration.connection)
    assert row[2:] == ("fake-newer-token", json.dumps({"A": "older"}))


def test_the_downgrade_stops_on_a_value_the_key_cannot_open(migration):
    migration.module.upgrade()
    _encrypt_into(migration.connection, TOKEN, ENV, seed=OTHER_SEED)
    before = _rows(migration.connection)
    with pytest.raises(RuntimeError) as exc:
        migration.module.downgrade()
    assert str(exc.value) == (
        "Downgrade stopped, nothing was changed: the token of MCP server "
        "saved-before cannot be opened with the secret key in force here. Run "
        "it with the server's configuration, or enter that value again first."
    )
    assert _rows(migration.connection) == before
