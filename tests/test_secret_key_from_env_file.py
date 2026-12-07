"""The secret key that encrypts stored secrets is the same for the server
and every command, with and without Docker (M1-203).

``OPSMENDER_SECRET_KEY`` written only in the env file the configuration
loads (``--config FILE``, or ``.env`` in the working directory) is in
force for ``serve``, ``check``, ``run``, ``doctor`` and ``rotate-secrets``.
Before, outside Docker, it was ignored and the key was derived from the JWT
secret. An install upgrading from that keeps reading what it stored then,
is told by the doctor, and finishes with one rotation.

Each command runs as its own process would: the ``--config`` override is
cleared before each one. Values are written by the product's own writers
inside ``serve`` and read back through its own readers.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import uuid
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.auth.secrets import key_for_seed
from backend.db.bootstrap import initialize_sqlite_schema
from backend.db.models import Organization
from cli.opsmender import main

SECRET = "OPSMENDER_SECRET_KEY"
JWT = "OPSMENDER_JWT_SECRET"
OLD_VAR = "OLD_OPSMENDER_SECRET_KEY"

FILE_KEY = "fake-file-secret-key"
NEW_FILE_KEY = "fake-new-file-secret-key"
FILE_JWT = "fake-file-jwt-secret"
ENV_KEY = "fake-environment-secret-key"
OTHER_SEED = "fake-unrelated-seed"

CONNECTOR_TOKEN = "fake-connector-token"
ACCESS_TOKEN = "fake-mcp-access-token"
SKILL = str(pathlib.Path(__file__).resolve().parents[1] / "examples" / "SKILL.md")
SEEDS = (FILE_KEY, NEW_FILE_KEY, FILE_JWT, ENV_KEY, OTHER_SEED)


def _opens(seed: str, token: str) -> bool:
    try:
        Fernet(key_for_seed(seed)).decrypt(token.encode("ascii"))
    except InvalidToken:
        return False
    return True


class Install:
    """An install outside Docker: a SQLite database with one workspace and
    an env file, given by ``--config`` or found as ``.env`` in the working
    directory."""

    def __init__(self, tmp_path, monkeypatch, where: str):
        self.monkeypatch = monkeypatch
        self.url = f"sqlite+aiosqlite:///{tmp_path / 'install.db'}"
        if where == "--config":
            (tmp_path / "etc").mkdir()
            self.path = tmp_path / "etc" / "server.env"
            self.prefix = ["--config", str(self.path)]
        else:
            self.path = tmp_path / ".env"
            self.prefix = []
        # How the product names the file: as given, or the default ".env".
        self.named = str(self.path) if self.prefix else ".env"
        self.audit = tmp_path / "audit.jsonl"

        async def prepare():
            engine = create_async_engine(self.url)
            await initialize_sqlite_schema(engine)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            org_id = uuid.uuid4()
            async with factory() as db:
                db.add(Organization(id=org_id, name="Install", slug="install"))
                await db.commit()
            await engine.dispose()
            return org_id

        self.org_id = asyncio.run(prepare())

    def write(self, secret_key: str | None = FILE_KEY, jwt: str | None = FILE_JWT):
        lines = [
            f"OPSMENDER_DATABASE_URL={self.url}",
            f"OPSMENDER_AUDIT_LOG={self.audit}",
            "OPSMENDER_ENVIRONMENT=development",
        ]
        if jwt is not None:
            lines.append(f"{JWT}={jwt}")
        if secret_key is not None:
            lines.append(f"{SECRET}={secret_key}")
        self.path.write_text("\n".join(lines) + "\n")

    def main(self, *argv: str) -> int:
        """One command, as a fresh process: no override left from another."""
        self.monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
        with pytest.raises(SystemExit) as exc:
            main([*self.prefix, *argv])
        return exc.value.code

    def serve(self, work):
        """Run *work* against the database inside ``opsmender serve``, as
        the server's request handlers would, and return what it returns."""
        done = []

        def fake_uvicorn_run(*args, **kwargs):
            done.append(self.db(work))

        self.monkeypatch.setattr("uvicorn.run", fake_uvicorn_run)
        assert self.main("serve", "--skip-migrations") == 0
        (result,) = done
        return result

    def as_server(self) -> None:
        """This test process reads the configuration as the server does."""
        from backend import config_loader

        config_loader.set_env_path(self.path if self.prefix else None)

    def db(self, work):
        async def go():
            engine = create_async_engine(self.url)
            try:
                return await work(async_sessionmaker(engine, expire_on_commit=False))
            finally:
                await engine.dispose()

        return asyncio.run(go())


@pytest.fixture(params=["--config", ".env"])
def install(request, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in (SECRET, JWT, OLD_VAR, "OPSMENDER_MCP_SERVERS_JSON"):
        monkeypatch.delenv(name, raising=False)
    # serve exports both for its app; recorded here so they are undone.
    monkeypatch.setenv("OPSMENDER_DATABASE_URL", "sqlite+aiosqlite:///unused.db")
    monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
    monkeypatch.delenv("OPSMENDER_DATABASE_URL")
    monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
    inst = Install(tmp_path, monkeypatch, request.param)
    inst.write()
    return inst


async def _store(factory, org_id) -> None:
    """A connector and an MCP server's OAuth token, by their real writers."""
    from backend.db.repos import (
        IntegrationConnectorRepo,
        MCPServerOAuthTokenRepo,
        MCPServerRepo,
    )

    async with factory() as db:
        await IntegrationConnectorRepo.create(
            db,
            org_id,
            kind="jenkins",
            name="Jenkins",
            base_url="https://jenkins.example.test",
            auth_type="pat",
            auth={"api_token": CONNECTOR_TOKEN},
            config={},
            is_enabled=True,
        )
        server = await MCPServerRepo.create(
            db,
            org_id,
            name="remote",
            transport="http",
            url="https://mcp.example.test/mcp",
            token=None,
            is_active=True,
        )
        await MCPServerOAuthTokenRepo.upsert(
            db,
            org_id,
            mcp_server_id=server.id,
            access_token=ACCESS_TOKEN,
            refresh_token=None,
            expires_at=None,
        )
        await db.commit()


async def _stored(factory) -> list[str]:
    """The two stored tokens as they are in the database."""
    from backend.db.models import IntegrationConnector, MCPServerOAuthToken

    async with factory() as db:
        connector = (
            await db.execute(
                select(IntegrationConnector).where(
                    IntegrationConnector.name == "Jenkins"
                )
            )
        ).scalar_one()
        token = (await db.execute(select(MCPServerOAuthToken))).scalar_one()
        return [connector.auth_encrypted, token.access_token_encrypted]


async def _read(factory) -> list[str]:
    """Both values back through the readers the product uses for them."""
    from backend.db.models import IntegrationConnector, MCPServerOAuthToken
    from backend.db.repos import IntegrationConnectorRepo, MCPServerOAuthTokenRepo

    async with factory() as db:
        connector = (
            await db.execute(
                select(IntegrationConnector).where(
                    IntegrationConnector.name == "Jenkins"
                )
            )
        ).scalar_one()
        token = (await db.execute(select(MCPServerOAuthToken))).scalar_one()
        access, _ = await MCPServerOAuthTokenRepo.read_plaintext(token)
        return [IntegrationConnectorRepo.decrypt_auth(connector)["api_token"], access]


def _fake_mcp(monkeypatch) -> list:
    """Every MCP connection the command opens, by server name and token."""
    import backend.mcp.pool as pool_module
    import cli.opsmender as cli_module

    opened: list = []

    @contextlib.asynccontextmanager
    async def fake_connect(config):
        opened.append((config.name, config.token))
        yield object()

    async def fake_list_tools(session):
        return [SimpleNamespace(name="get_pods", description="", inputSchema={})]

    monkeypatch.setattr(pool_module, "mcp_connect", fake_connect)
    monkeypatch.setattr(cli_module, "connect", fake_connect)
    monkeypatch.setattr(cli_module, "list_tools", fake_list_tools)
    return opened


def _no_seed_in(text: str) -> None:
    for seed in (*SEEDS, CONNECTOR_TOKEN, ACCESS_TOKEN):
        assert seed not in text


class TestEveryCommandUsesTheFilesKey:
    def test_the_server_encrypts_with_the_files_key(self, install):
        install.serve(lambda f: _store(f, install.org_id))
        stored = install.db(_stored)
        assert all(_opens(FILE_KEY, token) for token in stored)
        assert not any(_opens(FILE_JWT, token) for token in stored)
        assert install.serve(_read) == [CONNECTOR_TOKEN, ACCESS_TOKEN]

    def test_check_opens_what_the_server_stored(self, install, monkeypatch, capsys):
        install.serve(lambda f: _store(f, install.org_id))
        opened = _fake_mcp(monkeypatch)
        code = install.main("check")
        out, err = capsys.readouterr()
        assert opened == [("remote", ACCESS_TOKEN)], out + err
        assert code == 0
        assert "[OK] remote" in out

    def test_run_opens_what_the_server_stored(self, install, monkeypatch, capsys):
        import backend.agent.graph as graph_module
        import backend.agent.llm as llm_module
        from backend.agent.llm import StubLLM

        class FakeGraph:
            async def ainvoke(self, state, *args, **kwargs):
                return {"status": "completed", "summary": "ok"}

        install.serve(lambda f: _store(f, install.org_id))
        opened = _fake_mcp(monkeypatch)
        monkeypatch.setattr(graph_module, "build_graph", lambda **kw: FakeGraph())
        monkeypatch.setattr(llm_module, "AnthropicLLM", lambda **kw: StubLLM())
        code = install.main(
            "run", "--incident", "x", "--tier", "2", "--skill-file", SKILL
        )
        _, err = capsys.readouterr()
        assert code == 0, err
        assert opened == [("remote", ACCESS_TOKEN)]
        assert "MCP connection failed" not in err

    def test_the_doctor_reads_them_all_with_no_warning(self, install, capsys):
        install.serve(lambda f: _store(f, install.org_id))
        install.main("doctor")
        out, _ = capsys.readouterr()
        assert "Stored credentials: 2 stored secrets checked; all can be read." in out

    def test_a_rotation_moves_them_to_the_files_new_key(
        self, install, monkeypatch, capsys
    ):
        """The operator writes a new key in the file and puts the old one in
        a variable. Before, the run was refused: the file's key was not in
        force."""
        install.serve(lambda f: _store(f, install.org_id))
        install.write(secret_key=NEW_FILE_KEY)
        monkeypatch.setenv(OLD_VAR, FILE_KEY)
        assert install.main("rotate-secrets", "--old-key-env", OLD_VAR) == 0
        out, err = capsys.readouterr()
        assert f"the current key from {SECRET} in {install.named}" in out
        assert "Rewrote 2 values in one transaction" in out
        _no_seed_in(out + err)

        stored = install.db(_stored)
        assert all(_opens(NEW_FILE_KEY, token) for token in stored)
        assert install.serve(_read) == [CONNECTOR_TOKEN, ACCESS_TOKEN]

    def test_the_key_is_named_with_its_file(self, install):
        from backend.auth.secrets import current_key

        install.as_server()
        key, source = current_key()
        assert key == key_for_seed(FILE_KEY)
        assert source == f"{SECRET} in {install.named}"


class TestAnUpgradedInstall:
    """Values written before the upgrade are under the key derived from the
    JWT secret: the server ignored the file's OPSMENDER_SECRET_KEY then."""

    @pytest.fixture
    def upgraded(self, install):
        # Written the way the server wrote them before: the file's
        # OPSMENDER_SECRET_KEY had no effect, so as without it.
        install.write(secret_key=None)
        install.serve(lambda f: _store(f, install.org_id))
        install.write()  # the file, unchanged, as the upgraded server reads it
        assert all(_opens(FILE_JWT, token) for token in install.db(_stored))
        return install

    def test_the_server_and_the_commands_still_read_them(
        self, upgraded, monkeypatch, capsys
    ):
        assert upgraded.serve(_read) == [CONNECTOR_TOKEN, ACCESS_TOKEN]
        opened = _fake_mcp(monkeypatch)
        assert upgraded.main("check") == 0
        assert opened == [("remote", ACCESS_TOKEN)]

    def test_the_doctor_warns_and_names_the_remedy(self, upgraded, capsys):
        upgraded.main("doctor")
        out, _ = capsys.readouterr()
        (line,) = [line for line in out.splitlines() if "Stored credentials" in line]
        assert "cannot be read" not in line
        assert line == (
            "  [!!] Stored credentials: 2 stored secrets open only with the key "
            f"in force before {SECRET} was read from the env file: the one "
            f"derived from {JWT}. The server still reads them. To re-encrypt "
            f"them with {SECRET}, run `opsmender rotate-secrets --old-key-env "
            f"{JWT}` with the same configuration."
        )
        _no_seed_in(out)

    def test_with_no_jwt_secret_the_built_in_one_is_named(self, install, capsys):
        """A development install that never set a JWT secret: the earlier
        key is the built-in default's."""
        install.write(secret_key=None, jwt=None)
        install.serve(lambda f: _store(f, install.org_id))
        install.write(jwt=None)
        assert install.serve(_read) == [CONNECTOR_TOKEN, ACCESS_TOKEN]
        install.main("doctor")
        out, _ = capsys.readouterr()
        assert (
            "2 stored secrets open only with the key in force before "
            f"{SECRET} was read from the env file: the one derived from the "
            "built-in development JWT secret."
        ) in out
        assert "put that secret in a variable" in out

    def test_one_rotation_finishes_the_move(self, upgraded, capsys):
        """The JWT secret is only in the env file: ``--old-key-env`` finds
        it there, as the configuration does."""
        code = upgraded.main("rotate-secrets", "--old-key-env", JWT)
        out, err = capsys.readouterr()
        assert code == 0, err
        assert (
            f"Stored secrets: the current key from {SECRET} in {upgraded.named}, "
            f"the old key from {JWT} in {upgraded.named}."
        ) in out
        assert "Rewrote 2 values in one transaction" in out
        _no_seed_in(out + err)

        stored = upgraded.db(_stored)
        assert all(_opens(FILE_KEY, token) for token in stored)
        assert not any(_opens(FILE_JWT, token) for token in stored)
        assert upgraded.serve(_read) == [CONNECTOR_TOKEN, ACCESS_TOKEN]

        upgraded.main("doctor")
        out, _ = capsys.readouterr()
        assert "Stored credentials: 2 stored secrets checked; all can be read." in out

    def test_the_rotation_counts_them_as_rewritten(self, upgraded, capsys):
        """Judged by the key in force alone: not 'already current'."""
        assert upgraded.main("rotate-secrets", "--old-key-env", JWT, "--dry-run") == 0
        out, _ = capsys.readouterr()
        assert "  integration_connectors: 1 rewritten, 0 already current" in out
        assert "  mcp_server_oauth_tokens: 1 rewritten, 0 already current" in out

    def test_a_value_neither_key_opens_still_cannot_be_read(self, upgraded, capsys):
        from backend.db.models import IntegrationConnector

        lost = Fernet(key_for_seed(OTHER_SEED)).encrypt(b"fake-lost").decode()

        async def plant(factory):
            async with factory() as db:
                await db.execute(
                    update(IntegrationConnector).values(auth_encrypted=lost)
                )
                await db.commit()

        upgraded.db(plant)
        upgraded.main("doctor")
        out, _ = capsys.readouterr()
        assert (
            "Stored credentials: 1 row cannot be read with this server's secret "
            "key: connector Jenkins."
        ) in out
        assert "1 stored secret opens only with the key in force before" in out

        from backend.auth.secrets import decrypt_secret

        upgraded.as_server()
        with pytest.raises(ValueError):
            decrypt_secret(lost)

    def test_new_writes_use_the_files_key(self, upgraded):
        from backend.auth.secrets import encrypt_secret

        upgraded.as_server()
        token = encrypt_secret("fake-new-value")
        assert _opens(FILE_KEY, token)
        assert not _opens(FILE_JWT, token)

        stored_before = upgraded.db(_stored)

        async def re_enter(factory):
            from backend.db.repos import IntegrationConnectorRepo

            async with factory() as db:
                await IntegrationConnectorRepo.create(
                    db,
                    upgraded.org_id,
                    kind="jenkins",
                    name="Jenkins again",
                    base_url="https://jenkins2.example.test",
                    auth_type="pat",
                    auth={"api_token": "fake-re-entered"},
                    config={},
                    is_enabled=True,
                )
                await db.commit()

        upgraded.serve(re_enter)

        async def newest(factory):
            from backend.db.models import IntegrationConnector

            async with factory() as db:
                row = (
                    await db.execute(
                        select(IntegrationConnector).where(
                            IntegrationConnector.name == "Jenkins again"
                        )
                    )
                ).scalar_one()
                return row.auth_encrypted

        token = upgraded.db(newest)
        assert _opens(FILE_KEY, token)
        assert not _opens(FILE_JWT, token)
        assert upgraded.db(_stored) == stored_before


class TestTheProcessEnvironmentWins:
    def test_no_earlier_key_when_the_key_is_in_the_environment(
        self, install, monkeypatch, capsys
    ):
        """As before: the key from the environment was already in force, so
        a value under the JWT secret's key is unreadable, as it was."""
        install.write(secret_key=None)
        install.serve(lambda f: _store(f, install.org_id))
        monkeypatch.setenv(SECRET, ENV_KEY)

        async def read_one(factory):
            from backend.db.models import IntegrationConnector
            from backend.db.repos import IntegrationConnectorRepo

            async with factory() as db:
                row = (await db.execute(select(IntegrationConnector))).scalar_one()
                return IntegrationConnectorRepo.decrypt_auth(row)

        with pytest.raises(ValueError):
            install.serve(read_one)
        install.main("doctor")
        out, _ = capsys.readouterr()
        assert "2 rows cannot be read with this server's secret key" in out
        assert "only with the key in force before" not in out

    def test_the_environment_wins_over_the_file(self, install, monkeypatch):
        """Docker Compose loads the env file into the environment; with
        another value in the environment, that one is in force, as for every
        setting."""
        monkeypatch.setenv(SECRET, ENV_KEY)
        install.serve(lambda f: _store(f, install.org_id))
        stored = install.db(_stored)
        assert all(_opens(ENV_KEY, token) for token in stored)
        assert not any(_opens(FILE_KEY, token) for token in stored)

        from backend.auth.secrets import current_key

        install.as_server()
        assert current_key() == (key_for_seed(ENV_KEY), SECRET)

    def test_docker_compose_is_unchanged(self, install, monkeypatch, capsys):
        """The env file as the environment: the same key as before, named
        as before, and nothing under the JWT secret's key opens."""
        monkeypatch.setenv(SECRET, FILE_KEY)
        monkeypatch.setenv(JWT, FILE_JWT)
        install.serve(lambda f: _store(f, install.org_id))
        assert all(_opens(FILE_KEY, token) for token in install.db(_stored))
        monkeypatch.setenv(OLD_VAR, OTHER_SEED)
        assert (
            install.main("rotate-secrets", "--old-key-env", OLD_VAR, "--dry-run") == 0
        )
        out, _ = capsys.readouterr()
        assert f"the current key from {SECRET}, the old key from {OLD_VAR}." in out

        from backend.auth.secrets import current_key, decrypt_secret

        install.as_server()
        assert current_key() == (key_for_seed(FILE_KEY), SECRET)
        under_jwt = Fernet(key_for_seed(FILE_JWT)).encrypt(b"fake-old").decode()
        with pytest.raises(ValueError):
            decrypt_secret(under_jwt)


COMMANDS = {
    "check": ["check"],
    "run": ["run", "--incident", "x", "--dry-run", "--skill-file", SKILL],
    "config": ["config"],
    "audit": ["audit"],
    "approvals": ["approvals", "list"],
    "doctor": ["doctor"],
    "rotate-secrets": ["rotate-secrets", "--old-key-env", OLD_VAR, "--dry-run"],
    "serve": ["serve", "--skip-migrations"],
    "mcp": ["mcp", "export", "--path", "mcp-export.json"],
    "no command": [],
}


class TestTheOverride:
    @pytest.mark.parametrize("command", list(COMMANDS))
    def test_the_override_is_restored_after_every_command(
        self, tmp_path, monkeypatch, command
    ):
        """After the command, ``AppConfig.load()`` without a path reads what
        it read before; during ``serve``, the ``--config`` file."""
        from backend import config_loader
        from backend.config_loader import AppConfig

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("backend.config_loader._ENV_PATH_OVERRIDE", None)
        monkeypatch.setenv(OLD_VAR, OTHER_SEED)
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
        url = f"sqlite+aiosqlite:///{tmp_path / 'o.db'}"
        monkeypatch.setenv("OPSMENDER_DATABASE_URL", url)

        async def prepare():
            engine = create_async_engine(url)
            await initialize_sqlite_schema(engine)
            await engine.dispose()

        asyncio.run(prepare())
        path = tmp_path / "server.env"
        path.write_text(
            f"OPSMENDER_DATABASE_URL={url}\nOPSMENDER_AUDIT_LOG={tmp_path / 'a.jsonl'}\n"
        )
        earlier = tmp_path / "earlier.env"
        earlier.write_text("OPSMENDER_TIER=2\n")
        config_loader.set_env_path(earlier)

        seen = []
        monkeypatch.setattr(
            "uvicorn.run", lambda *a, **k: seen.append(AppConfig.load().env_file)
        )
        with contextlib.suppress(SystemExit):
            main(["--config", str(path), *COMMANDS[command]])
        assert config_loader._ENV_PATH_OVERRIDE == earlier
        if command == "serve":
            assert seen == [str(path)]
