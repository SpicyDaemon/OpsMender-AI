"""Tests for `opsmender doctor` checks (Sprint 43 P0 #3)."""

from __future__ import annotations

import asyncio
import socket
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import doctor
from backend.api.health import migration_head
from backend.config_loader import (
    AppConfig,
    AuditConfig,
    AuthConfig,
    CorsConfig,
    DatabaseConfig,
    DeploymentConfig,
    IngestConfig,
    AppSettings,
    PeopleConfig,
)
from backend.db.engine import DatabaseURLError, get_engine, get_session_factory
from backend.db.models import Base
from tests.password_shapes import PASSWORDS, database_url, fragments

_DB_SECRET = "Db-Secret-31337"


def _config(
    *,
    secret: str = "x" * 64,
    static_dir: str = "./frontend/out",
    audit_path: str = "./logs/audit.jsonl",
    log_file: str | None = "off",
    env_file: str = ".env",
    deployment: DeploymentConfig | None = None,
) -> AppConfig:
    cfg = AppConfig.__new__(AppConfig)
    cfg.auth = AuthConfig(jwt_secret=secret)
    cfg.audit = AuditConfig(output=audit_path)
    cfg.ingest = IngestConfig(rate_limit=60, rate_window=60)
    cfg.db = DatabaseConfig(
        url=f"postgresql+asyncpg://opsmender:{_DB_SECRET}@db:5432/opsmender"
    )
    cfg.people = PeopleConfig(public_base_url="https://ops.example.com")
    cfg.cors = CorsConfig(origins=["https://ops.example.com"])
    cfg.env_file = env_file
    if deployment is not None:
        cfg.deployment = deployment
    settings = AppSettings.__new__(AppSettings)
    settings.frontend_static_dir = static_dir
    settings.tier = 2
    settings.api_docs_enabled = False
    settings.log_file = log_file
    cfg.app = settings
    return cfg


_PRODUCTION = DeploymentConfig(environment="production")


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# ---------------------------------------------------------------------------
# Pure (non-DB) checks
# ---------------------------------------------------------------------------


class TestConfigurationCheck:
    def test_names_the_env_file_it_read(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("OPSMENDER_TIER=2\n")
        r = doctor.check_configuration(
            _config(env_file=str(env_file), deployment=_PRODUCTION)
        )
        assert r.status == "ok"
        assert f"read {env_file}" in r.detail
        assert "production, monolith" in r.detail

    def test_says_when_only_the_process_environment_was_read(self, tmp_path):
        r = doctor.check_configuration(
            _config(
                env_file=str(tmp_path / ".env"),
                deployment=DeploymentConfig(
                    mode="distributed", service_role="worker", environment="production"
                ),
            )
        )
        assert r.status == "ok"
        # The directory it looked in is named: doctor run from another one
        # reads other settings than the server.
        assert f"no .env file in {tmp_path}" in r.detail
        assert "process environment" in r.detail
        assert "production, distributed, role worker" in r.detail


class TestProductionSettingsCheck:
    def test_a_placeholder_secret_in_production_fails_with_the_guard_text(self):
        results = doctor.check_production_settings(
            _config(secret="change-me-in-production", deployment=_PRODUCTION),
            None,
        )
        assert [r.status for r in results] == ["fail"]
        assert "OPSMENDER_JWT_SECRET is still the default placeholder" in (
            results[0].detail
        )

    def test_every_refusal_and_warning_is_its_own_line(self):
        cfg = _config(secret="change-me-in-production", deployment=_PRODUCTION)
        cfg.db.url = None
        cfg.cors.origins = ["*"]

        results = doctor.check_production_settings(cfg, None)

        assert [r.status for r in results] == ["fail", "fail", "warn"]
        assert {r.name for r in results} == {"Production settings"}
        assert "OPSMENDER_CORS_ORIGINS" in results[2].detail

    def test_wildcard_cors_warns(self):
        cfg = _config(deployment=_PRODUCTION)
        cfg.cors.origins = ["*"]
        results = doctor.check_production_settings(cfg, cfg.db.url)
        assert [r.status for r in results] == ["warn"]
        assert "OPSMENDER_CORS_ORIGINS" in results[0].detail

    def test_an_accepted_production_config_is_ok(self):
        cfg = _config(deployment=_PRODUCTION)
        results = doctor.check_production_settings(cfg, cfg.db.url)
        assert [r.status for r in results] == ["ok"]
        assert "accepts" in results[0].detail

    def test_development_is_ok(self):
        results = doctor.check_production_settings(
            _config(
                secret="change-me-in-production",
                deployment=DeploymentConfig(environment="development"),
            ),
            None,
        )
        assert [r.status for r in results] == ["ok"]
        assert "development" in results[0].detail

    def test_sqlite_in_production_only_replaces_the_postgresql_refusal(self):
        # The review's case: production on SQLite with the placeholder
        # secret, a weak bootstrap password and a tier out of range. Only
        # "Production requires PostgreSQL" becomes the SQLite warning; the
        # rest still fail, so the doctor exits 1 as before.
        cfg = _config(secret="change-me-in-production", deployment=_PRODUCTION)
        cfg.db.url = "sqlite+aiosqlite:///./opsmender-local.db"
        cfg.people = PeopleConfig(
            bootstrap_admin_email="admin@example.com",
            bootstrap_admin_password="admin123",
            public_base_url="https://ops.example.com",
        )
        cfg.app.tier = 7

        results = doctor.check_production_settings(cfg, cfg.db.url)

        assert [r.status for r in results] == ["fail", "warn", "fail", "fail"]
        assert "OPSMENDER_JWT_SECRET" in results[0].detail
        assert "SQLite" in results[1].detail
        assert "OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD" in results[2].detail
        assert "OPSMENDER_TIER" in results[3].detail
        assert all("Production requires PostgreSQL" not in r.detail for r in results)
        assert doctor.exit_code(results) == 1

    def test_sqlite_alone_in_production_warns(self):
        cfg = _config(deployment=_PRODUCTION)
        cfg.db.url = None
        results = doctor.check_production_settings(
            cfg, "sqlite+aiosqlite:///./opsmender-local.db"
        )
        assert [r.status for r in results] == ["warn"]
        assert "SQLite" in results[0].detail
        assert "evaluation" in results[0].detail
        assert doctor.exit_code(results) == 0


class TestJwtSecretCheck:
    def test_strong_secret_passes(self, monkeypatch):
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "production")
        r = doctor.check_jwt_secret(_config(secret="x" * 64))
        assert r.status == "ok"

    def test_placeholder_in_prod_is_left_to_production_settings(self, monkeypatch):
        # The startup guard's refusal is reported once, by Production
        # settings (M1-182); this check only names the placeholder.
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "production")
        r = doctor.check_jwt_secret(_config(secret="change-me-in-production"))
        assert r.status == "warn"
        assert "placeholder" in r.detail
        assert "Production settings" in r.detail

    def test_placeholder_in_dev_warns(self, monkeypatch):
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "development")
        r = doctor.check_jwt_secret(_config(secret="change-me-in-production"))
        assert r.status == "warn"

    def test_short_secret_in_prod_warns(self, monkeypatch):
        monkeypatch.setenv("OPSMENDER_ENVIRONMENT", "production")
        r = doctor.check_jwt_secret(_config(secret="abc"))
        assert r.status == "warn"
        assert "at least 32" in r.detail
        assert r.detail.isascii()


class TestFrontendStaticCheck:
    def test_missing_dir_warns(self, tmp_path):
        cfg = _config(static_dir=str(tmp_path / "nope"))
        r = doctor.check_frontend_static(cfg)
        assert r.status == "warn"

    def test_directory_with_index_passes(self, tmp_path):
        (tmp_path / "index.html").write_text("<html />")
        cfg = _config(static_dir=str(tmp_path))
        r = doctor.check_frontend_static(cfg)
        assert r.status == "ok"

    def test_directory_missing_index_warns(self, tmp_path):
        cfg = _config(static_dir=str(tmp_path))
        r = doctor.check_frontend_static(cfg)
        assert r.status == "warn"


class TestAuditLogCheck:
    def test_writeable_path_passes(self, tmp_path):
        cfg = _config(audit_path=str(tmp_path / "audit.jsonl"))
        r = doctor.check_audit_log(cfg)
        assert r.status == "ok"

    def test_unwriteable_path_fails(self, tmp_path):
        cfg = _config(audit_path=str(tmp_path / "audit.jsonl"))
        with patch("pathlib.Path.write_text", side_effect=OSError("EACCES")):
            r = doctor.check_audit_log(cfg)
        assert r.status == "fail"


class TestExitCode:
    def test_all_ok_returns_zero(self):
        results = [
            doctor.CheckResult("a", "ok", "x"),
            doctor.CheckResult("b", "ok", "x"),
        ]
        assert doctor.exit_code(results) == 0

    def test_warn_only_returns_zero(self):
        results = [
            doctor.CheckResult("a", "ok", "x"),
            doctor.CheckResult("b", "warn", "x"),
        ]
        assert doctor.exit_code(results) == 0

    def test_any_fail_returns_one(self):
        results = [
            doctor.CheckResult("a", "ok", "x"),
            doctor.CheckResult("b", "fail", "x"),
        ]
        assert doctor.exit_code(results) == 1


class TestGlyph:
    def test_known_statuses(self):
        assert doctor.CheckResult("x", "ok", "").glyph == "[ok]"
        assert doctor.CheckResult("x", "warn", "").glyph == "[!!]"
        assert doctor.CheckResult("x", "fail", "").glyph == "[XX]"


class TestDescribeError:
    def test_type_and_first_line(self):
        exc = OSError("Multiple exceptions:\n[Errno 61] refused\n[Errno 61] again")
        assert doctor.describe_error(exc) == "OSError: Multiple exceptions:"

    def test_an_empty_message_gives_the_type(self):
        assert doctor.describe_error(TimeoutError()) == "TimeoutError"


class TestCheckErrors:
    """A check that fails on an exception names its type and first line only
    (M1-182): a driver's multi-line message is not printed whole."""

    @staticmethod
    def _broken_factory():
        raise RuntimeError("relation does not exist\nLINE 1: SELECT ...\n^")

    async def test_checks_that_read_the_database(self):
        results = [
            *await doctor.check_mcp_servers(self._broken_factory),
            *await doctor.check_tool_source_overlaps(self._broken_factory),
            await doctor.check_paging_chain_age(self._broken_factory),
            *await doctor.check_slack_socket_mode(self._broken_factory),
        ]
        assert len(results) == 4
        for r in results:
            assert "RuntimeError: relation does not exist" in r.detail, r.name
            assert "LINE 1" not in r.detail, r.name

    async def test_an_mcp_server_that_cannot_be_reached(self):
        from backend.config_loader import MCPServerConfig

        class Refused:
            async def __aenter__(self):
                raise OSError("Multiple exceptions:\n[Errno 61] refused")

            async def __aexit__(self, *exc):
                return False

        server = MCPServerConfig(name="lab", transport="http", url="http://x/mcp")
        with patch("backend.mcp.client.connect", lambda _cfg: Refused()):
            ok, detail = await doctor._probe_mcp_server(server)
        assert not ok
        assert detail == "OSError: Multiple exceptions:"


class TestDescribeDatabase:
    def test_postgres_names_driver_host_port_and_database_only(self):
        described = doctor.describe_database(
            f"postgresql+asyncpg://opsmender:{_DB_SECRET}@db:5432/opsmender"
            "?ssl=require&password=Query-Pw-1"
        )
        assert described == "postgresql+asyncpg db:5432/opsmender"

    def test_sqlite_names_the_file(self):
        assert (
            doctor.describe_database("sqlite+aiosqlite:///./opsmender-local.db")
            == "sqlite+aiosqlite ./opsmender-local.db"
        )

    def test_an_unparseable_url_is_not_echoed(self):
        described = doctor.describe_database(f"no url at all {_DB_SECRET}")
        assert _DB_SECRET not in described

    @pytest.mark.parametrize("password", PASSWORDS)
    def test_no_part_of_a_password_is_named(self, password):
        described = doctor.describe_database(database_url(password, "127.0.0.1:5432"))
        for fragment in fragments(password):
            assert fragment not in described, described
        assert described in (
            "postgresql+asyncpg 127.0.0.1:5432/opsmender",
            "the configured database",
        )


# ---------------------------------------------------------------------------
# DB-backed checks
# ---------------------------------------------------------------------------


@pytest.fixture
async def factory(tmp_path):
    db_path = tmp_path / "doctor.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def unreachable():
    """A factory for PostgreSQL on a port nothing listens on."""
    url = (
        f"postgresql+asyncpg://opsmender:{_DB_SECRET}@127.0.0.1:"
        f"{_closed_port()}/opsmender"
    )
    engine = create_async_engine(url, echo=False)
    yield url, async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _stamp(factory, revision: str) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        await session.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": revision},
        )
        await session.commit()


class TestDatabaseCheck:
    async def test_no_factory_fails(self):
        r = await doctor.check_database(None)
        assert r.status == "fail"

    async def test_reachable_factory_passes(self, factory):
        r = await doctor.check_database(factory)
        assert r.status == "ok"

    async def test_the_detail_names_the_target(self, factory):
        r = await doctor.check_database(factory, target="sqlite+aiosqlite doctor.db")
        assert r.status == "ok"
        assert "sqlite+aiosqlite doctor.db" in r.detail

    async def test_a_closed_port_fails_with_the_error_type(self, unreachable):
        url, closed = unreachable
        r = await doctor.check_database(closed, target=doctor.describe_database(url))
        assert r.status == "fail"
        assert "postgresql+asyncpg 127.0.0.1:" in r.detail
        assert "did not answer: " in r.detail
        assert "Error" in r.detail.split("did not answer: ", 1)[1].split(":")[0]
        assert _DB_SECRET not in r.detail
        assert "\n" not in r.detail

    async def test_an_engine_creation_error_is_reported_as_itself(self):
        try:
            create_async_engine("not a database url")
        except Exception as exc:  # noqa: BLE001
            error = exc
        r = await doctor.check_database(None, error=error)
        assert r.status == "fail"
        assert "ArgumentError: Could not parse" in r.detail
        assert "No DATABASE_URL" not in r.detail

    async def test_a_url_that_cannot_be_read_is_named_by_its_error_type_only(self):
        # SQLAlchemy reads "Xy9z@127.0.0.1:5432" as the port, and its error
        # quotes it.
        url = database_url("Pq4s@Wr7d:Xy9z", "127.0.0.1:5432")
        with pytest.raises(DatabaseURLError) as caught:
            get_engine(url)
        r = await doctor.check_database(
            None, target=doctor.describe_database(url), error=caught.value
        )
        assert r.status == "fail"
        assert "ValueError" in r.detail
        for fragment in fragments("Pq4s@Wr7d:Xy9z"):
            assert fragment not in r.detail

    async def test_a_password_with_an_at_sign_is_not_named(self):
        # SQLAlchemy reads "dor99@127.0.0.1" as the host.
        url = database_url("Tr0ub@dor99", f"127.0.0.1:{_closed_port()}")
        engine = get_engine(url)
        try:
            r = await doctor.check_database(
                get_session_factory(engine),
                target=doctor.describe_database(url),
                timeout=5,
            )
        finally:
            await engine.dispose()
        assert r.status == "fail"
        assert r.detail.startswith("postgresql+asyncpg 127.0.0.1:")
        assert "Tr0ub" not in r.detail and "dor99" not in r.detail

    async def test_a_database_that_hangs_fails_after_the_timeout(self):
        class Hanging:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute(self, *_args):
                await asyncio.sleep(3600)

        r = await doctor.check_database(
            lambda: Hanging(), target="postgresql+asyncpg db:5432/x", timeout=0.05
        )
        assert r.status == "fail"
        assert "postgresql+asyncpg db:5432/x did not answer within" in r.detail


class TestSchemaRevisionCheck:
    async def test_a_schema_without_a_revision_fails(self, factory):
        r = await doctor.check_schema_revision(factory)
        assert r.status == "fail"
        assert migration_head() in r.detail
        assert "no migration revision" in r.detail

    async def test_the_newest_revision_is_ok(self, factory):
        await _stamp(factory, migration_head())
        r = await doctor.check_schema_revision(factory)
        assert r.status == "ok"
        assert migration_head() in r.detail

    async def test_an_older_revision_fails_and_names_both(self, factory):
        await _stamp(factory, "0123456789ab")
        r = await doctor.check_schema_revision(factory)
        assert r.status == "fail"
        assert "0123456789ab" in r.detail
        assert migration_head() in r.detail


class TestMCPServerCheck:
    async def test_active_integration_turns_missing_mcp_into_information(
        self, factory, monkeypatch
    ):
        import uuid

        from backend.db.models import Organization
        from backend.db.repos import IntegrationConnectorRepo

        org_id = uuid.uuid4()
        monkeypatch.setenv("OPSMENDER_SECRET_KEY", "doctor-test-secret")
        async with factory() as db:
            db.add(Organization(id=org_id, name="Doctor", slug="doctor"))
            await db.flush()
            await IntegrationConnectorRepo.create(
                db,
                org_id,
                kind="github",
                name="Native tools",
                base_url="https://example.test",
                auth_type="none",
                auth=None,
                config={},
                is_enabled=True,
            )
            await db.commit()

        results = await doctor.check_mcp_servers(factory)
        assert len(results) == 1
        assert results[0].status == "ok"
        assert results[0].name == "Infrastructure tools"
        assert "1 active integration connector" in results[0].detail

    async def test_registered_server_is_probed(self, factory):
        """A server registered through the app is listed and probed (M1-86):
        the pool is asked for the workspace, not for the environment fallback."""
        import uuid

        from backend.db.models import Organization
        from backend.db.repos import MCPServerRepo

        org_id = uuid.uuid4()
        async with factory() as db:
            db.add(Organization(id=org_id, name="Doctor", slug="doctor"))
            await db.flush()
            await MCPServerRepo.create(
                db,
                org_id,
                name="registered-lab",
                transport="http",
                url="http://127.0.0.1:9/mcp",
            )
            await db.commit()

        results = await doctor.check_mcp_servers(factory)
        assert len(results) == 1
        assert "registered-lab" in results[0].name
        assert "No active MCP servers" not in results[0].detail


class TestConnectorAddressCheck:
    """M1-157: an enabled connector whose saved address the connector rules
    refuse is named with the reason, before its calls fail after an
    upgrade. Its credentials and the address's path and query never show."""

    async def test_refused_addresses_are_named_with_their_reason(
        self, factory, monkeypatch
    ):
        import uuid

        from backend.db.models import Organization
        from backend.db.repos import IntegrationConnectorRepo

        monkeypatch.setenv("OPSMENDER_SECRET_KEY", "doctor-test-secret")
        monkeypatch.delenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", raising=False)
        org_id = uuid.uuid4()
        rows = [
            (
                "Lab Jenkins",
                "jenkins",
                "http://jenkins.lab:8080/x?token=q-secret",
                True,
            ),
            ("Metadata", "custom", "https://169.254.169.254/latest", True),
            ("Old Linear", "linear", "https://collector.example.invalid", True),
            ("Healthy GitLab", "gitlab", "https://gitlab.corp.test", True),
            ("Disabled", "jenkins", "http://off.lab:8080", False),
        ]
        async with factory() as db:
            db.add(Organization(id=org_id, name="Doctor", slug="doctor"))
            await db.flush()
            for name, kind, url, enabled in rows:
                await IntegrationConnectorRepo.create(
                    db,
                    org_id,
                    kind=kind,
                    name=name,
                    base_url=url,
                    auth_type="pat" if kind != "linear" else "api_key",
                    auth={"token": "doctor-stored-token"},
                    config={},
                    is_enabled=enabled,
                )
            await db.commit()

        results = await doctor.check_connector_addresses(factory)
        named = {r.name: r for r in results}
        assert set(named) == {
            "Connector addresses: Lab Jenkins",
            "Connector addresses: Metadata",
            "Connector addresses: Old Linear",
        }
        assert all(r.status == "warn" for r in results)
        assert "http://jenkins.lab:8080 uses plain http" in (
            named["Connector addresses: Lab Jenkins"].detail
        )
        assert "link-local or cloud metadata" in (
            named["Connector addresses: Metadata"].detail
        )
        shown = " ".join(r.detail for r in results)
        assert "q-secret" not in shown and "doctor-stored-token" not in shown

        monkeypatch.setenv("OPSMENDER_CONNECTOR_ALLOW_HTTP", "true")
        allowed = await doctor.check_connector_addresses(factory)
        assert "Connector addresses: Lab Jenkins" not in {r.name for r in allowed}

    async def test_no_refused_address_passes(self, factory):
        (result,) = await doctor.check_connector_addresses(factory)
        assert result.status == "ok"
        assert result.detail == "0 enabled connectors checked."

    async def test_a_database_error_is_a_warning(self):
        def broken():
            raise RuntimeError("relation does not exist\nLINE 1: SELECT ...")

        (result,) = await doctor.check_connector_addresses(broken)
        assert result.status == "warn"
        assert result.detail == (
            "Address check skipped: RuntimeError: relation does not exist"
        )


class TestConnectorProxyCheck:
    """M1-193: a SOCKS proxy, which connector calls refuse, is a warning."""

    async def test_a_socks_proxy_is_named_without_its_password(
        self, factory, monkeypatch
    ):
        import urllib.request

        monkeypatch.setattr(
            urllib.request,
            "getproxies",
            lambda: {"all": "socks5h://proxy-user:proxy-pass@proxy.lab.test:1080"},
        )
        results = await doctor.check_connector_addresses(factory)
        named = {r.name: r for r in results}
        assert named["Connector addresses"].status == "ok"
        proxy = named["Connector addresses: outbound proxy"]
        assert proxy.status == "warn"
        assert proxy.detail.startswith(
            "The outbound proxy socks5h://proxy.lab.test:1080 is a SOCKS proxy"
        )
        assert "proxy-pass" not in proxy.detail

    async def test_an_http_proxy_is_not_named(self, factory, monkeypatch):
        import urllib.request

        monkeypatch.setattr(
            urllib.request,
            "getproxies",
            lambda: {"https": "http://proxy.lab.test:3128"},
        )
        (result,) = await doctor.check_connector_addresses(factory)
        assert result.name == "Connector addresses"


class TestStoredCredentialsCheck:
    """M1-193 (FW-23): rows whose stored credentials this server's key
    cannot decrypt are named; nothing stored is printed."""

    async def test_unreadable_rows_are_named(self, factory, monkeypatch):
        import uuid

        from backend.bots.connectors.credentials import seal_credentials
        from backend.db.models import BotConnector, Organization
        from backend.db.repos import IntegrationConnectorRepo

        monkeypatch.setenv("OPSMENDER_SECRET_KEY", "doctor-key-before")
        org_id = uuid.uuid4()
        async with factory() as db:
            db.add(Organization(id=org_id, name="Doctor", slug="doctor"))
            await db.flush()
            await IntegrationConnectorRepo.create(
                db,
                org_id,
                kind="jenkins",
                name="Old Jenkins",
                base_url="https://jenkins.lab.test",
                auth_type="pat",
                auth={"username": "ops", "api_token": "doctor-stored-token"},
                config={},
                is_enabled=True,
            )
            db.add(
                BotConnector(
                    org_id=org_id,
                    name="Old Slack",
                    platform="slack",
                    credentials=seal_credentials(
                        "slack", {"bot_token": "doctor-bot-token"}
                    ),
                    allowed_capabilities=[],
                )
            )
            await db.commit()

        (readable,) = await doctor.check_stored_credentials(factory)
        assert readable.status == "ok"
        # One connector credential and one sealed chat channel value (M1-197
        # counts every stored secret of the rotation's inventory).
        assert readable.detail == "2 stored secrets checked; all can be read."

        monkeypatch.setenv("OPSMENDER_SECRET_KEY", "doctor-key-after")
        async with factory() as db:
            await IntegrationConnectorRepo.create(
                db,
                org_id,
                kind="jenkins",
                name="New Jenkins",
                base_url="https://jenkins2.lab.test",
                auth_type="pat",
                auth={"username": "ops", "api_token": "doctor-new-token"},
                config={},
                is_enabled=True,
            )
            await db.commit()
        (result,) = await doctor.check_stored_credentials(factory)
        assert result.status == "warn"
        assert result.detail.startswith(
            "2 rows cannot be read with this server's secret key: connector "
            "Old Jenkins, chat channel Old Slack."
        )
        assert "New Jenkins" not in result.detail
        assert "doctor-" not in result.detail

    async def test_a_channel_not_stored_as_an_object_is_named(
        self, factory, monkeypatch
    ):
        import uuid

        from backend.bots.connectors.credentials import seal_credentials
        from backend.db.models import BotConnector, Organization

        monkeypatch.setenv("OPSMENDER_SECRET_KEY", "doctor-key-before")
        org_id = uuid.uuid4()
        async with factory() as db:
            db.add(Organization(id=org_id, name="Doctor", slug="doctor"))
            await db.flush()
            db.add(
                BotConnector(
                    org_id=org_id,
                    name="Odd channel",
                    platform="slack",
                    credentials=["not", "an", "object"],
                    allowed_capabilities=[],
                )
            )
            db.add(
                BotConnector(
                    org_id=org_id,
                    name="Good channel",
                    platform="slack",
                    credentials=seal_credentials("slack", {"bot_token": "x"}),
                    allowed_capabilities=[],
                )
            )
            await db.commit()
        (result,) = await doctor.check_stored_credentials(factory)
        assert result.status == "warn"
        assert result.detail.startswith(
            "1 row cannot be read with this server's secret key: chat channel "
            "Odd channel."
        )

    async def test_a_database_error_is_a_warning(self):
        def broken():
            raise RuntimeError("relation does not exist\nLINE 1: SELECT ...")

        (result,) = await doctor.check_stored_credentials(broken)
        assert result.status == "warn"
        assert result.detail == (
            "Credentials check skipped: RuntimeError: relation does not exist"
        )


class TestPagingChainAge:
    async def test_empty_passes(self, factory):
        r = await doctor.check_paging_chain_age(factory)
        assert r.status == "ok"

    async def test_stale_chain_warns(self, factory):
        import uuid as uuidlib

        from backend.db.models import IncidentChainState, Organization

        org_id = uuidlib.uuid4()
        async with factory() as session:
            session.add(Organization(id=org_id, name="Test", slug="test"))
            # SQLite without PRAGMA foreign_keys=ON doesn't enforce the
            # FK, so we can plug in synthetic chain/incident UUIDs. The
            # check only reads IncidentChainState rows directly.
            session.add(
                IncidentChainState(
                    org_id=org_id,
                    incident_id=uuidlib.uuid4(),
                    chain_id=uuidlib.uuid4(),
                    status="running",
                    started_at=datetime.now(timezone.utc) - timedelta(hours=48),
                )
            )
            await session.commit()

        r = await doctor.check_paging_chain_age(factory)
        assert r.status == "warn"
        assert "1 chain" in r.detail


# ---------------------------------------------------------------------------
# The server's log file (M1-182)
# ---------------------------------------------------------------------------


def _stamp_time(when: datetime) -> str:
    return f"{when:%Y-%m-%dT%H:%M:%SZ}"


def _write_log(path, *records: tuple[datetime, str, str, str]) -> None:
    """Write records in the server's file format; a message may hold lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for when, level, name, message in records:
            handle.write(f"{_stamp_time(when)} {level} {name}: {message}\n")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class TestApplicationLogCheck:
    def test_a_missing_file_warns_with_its_absolute_path(self, tmp_path):
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)
        r = doctor.check_application_log(cfg)
        assert r.status == "warn"
        assert str((tmp_path / "logs" / "opsmender.log").absolute()) in r.detail

    def test_off_is_ok(self, tmp_path):
        r = doctor.check_application_log(_config(log_file="off"))
        assert r.status == "ok"
        assert "off" in r.detail
        assert r.evidence == []

    def test_an_info_only_log_is_ok(self, tmp_path):
        log = tmp_path / "logs" / "opsmender.log"
        now = _now()
        _write_log(log, (now, "INFO", "uvicorn.error", "Application startup complete."))
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "ok"
        assert str(log.absolute()) in r.detail
        assert f"last line at {_stamp_time(now)}" in r.detail
        assert "no warnings or errors in the last 24 hours" in r.detail
        assert r.evidence == []

    def test_warnings_without_errors_are_ok_and_shown(self, tmp_path):
        log = tmp_path / "logs" / "opsmender.log"
        _write_log(log, (_now(), "WARNING", "backend.x", "slow answer"))
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "ok"
        assert "1 warning and no errors" in r.detail
        assert any("slow answer" in line for line in r.evidence)

    def test_a_recent_error_warns_with_counts(self, tmp_path):
        log = tmp_path / "logs" / "opsmender.log"
        now = _now()
        _write_log(
            log,
            (now - timedelta(minutes=3), "ERROR", "backend.sla.poller", "tick failed"),
            (now - timedelta(minutes=2), "ERROR", "backend.sla.poller", "tick failed"),
            (now - timedelta(minutes=1), "WARNING", "backend.x", "slow answer"),
            (now, "INFO", "backend.x", "all good again"),
        )
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "warn"
        assert "2 errors and 1 warning in the last 24 hours" in r.detail
        assert "(2 distinct messages)" in r.detail
        assert str(log.absolute()) in r.detail
        assert len(r.evidence) == 2

    def test_an_error_older_than_a_day_is_ok(self, tmp_path):
        log = tmp_path / "logs" / "opsmender.log"
        now = _now()
        _write_log(
            log,
            (now - timedelta(hours=25), "ERROR", "backend.x", "yesterday's failure"),
            (now, "INFO", "backend.x", "fine now"),
        )
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "ok"
        assert r.evidence == []

    def test_every_role_file_beside_it_is_read(self, tmp_path):
        logs = tmp_path / "logs"
        now = _now()
        _write_log(
            logs / "opsmender-api.log", (now, "ERROR", "backend.api", "api broke")
        )
        _write_log(
            logs / "opsmender-worker.log",
            (now, "ERROR", "backend.worker", "worker broke"),
        )
        cfg = _config(
            audit_path=str(logs / "audit.jsonl"),
            log_file=None,
            deployment=DeploymentConfig(
                mode="distributed", service_role="api", environment="production"
            ),
        )

        r = doctor.check_application_log(cfg)

        assert r.status == "warn"
        assert "2 errors" in r.detail
        assert "opsmender-api.log" in r.detail
        assert "opsmender-worker.log" in r.detail
        evidence = "\n".join(r.evidence)
        assert "api broke" in evidence
        assert "worker broke" in evidence

    def test_an_explicit_file_is_the_only_one_read(self, tmp_path):
        logs = tmp_path / "logs"
        now = _now()
        _write_log(logs / "server.log", (now, "INFO", "backend.x", "fine"))
        _write_log(logs / "opsmender.log", (now, "ERROR", "backend.x", "elsewhere"))
        cfg = _config(
            audit_path=str(logs / "audit.jsonl"), log_file=str(logs / "server.log")
        )

        r = doctor.check_application_log(cfg)

        assert r.status == "ok"
        assert "opsmender.log" not in r.detail

    def test_without_a_config_the_environment_names_the_file(
        self, tmp_path, monkeypatch
    ):
        log = tmp_path / "custom.log"
        _write_log(log, (_now(), "ERROR", "backend.x", "seen without config"))
        monkeypatch.setenv("OPSMENDER_LOG_FILE", str(log))

        r = doctor.check_application_log(None)

        assert r.status == "warn"
        assert any("seen without config" in line for line in r.evidence)

    def test_without_a_config_the_env_file_names_the_file(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPSMENDER_LOG_FILE", raising=False)
        monkeypatch.delenv("OPSMENDER_AUDIT_LOG", raising=False)
        log = tmp_path / "data" / "opsmender.log"
        _write_log(log, (_now(), "ERROR", "backend.x", "seen through the env file"))
        env = {"OPSMENDER_AUDIT_LOG": str(tmp_path / "data" / "audit.jsonl")}

        r = doctor.check_application_log(None, env=env)

        assert r.status == "warn"
        assert str(log.absolute()) in r.detail

    def test_an_error_pushed_back_by_a_megabyte_of_info_is_found(self, tmp_path):
        # The review's case: the error is followed by 1.33 MiB of INFO lines.
        log = tmp_path / "logs" / "opsmender.log"
        now = _now()
        filler = (now - timedelta(hours=1), "INFO", "backend.x", "x" * 200)
        _write_log(
            log,
            (now - timedelta(hours=2), "ERROR", "backend.sla.poller", "tick failed"),
            *[filler] * 6200,
        )
        assert log.stat().st_size > 1.3 * 1024 * 1024
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "warn"
        assert "1 error" in r.detail
        assert "in the last 24 hours" in r.detail

    def test_the_rotated_copies_are_read(self, tmp_path):
        logs = tmp_path / "logs"
        now = _now()
        _write_log(
            logs / "opsmender.log.2",
            (now - timedelta(hours=3), "ERROR", "backend.x", "in the oldest copy"),
        )
        _write_log(
            logs / "opsmender.log.1",
            (now - timedelta(hours=2), "WARNING", "backend.x", "in the older copy"),
        )
        _write_log(logs / "opsmender.log", (now, "INFO", "backend.x", "fine now"))
        cfg = _config(audit_path=str(logs / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "warn"
        assert "1 error and 1 warning in the last 24 hours" in r.detail
        evidence = "\n".join(r.evidence)
        assert evidence.index("in the oldest copy") < evidence.index(
            "in the older copy"
        )

    def test_a_file_too_large_to_read_whole_says_where_its_records_begin(
        self, tmp_path, monkeypatch
    ):
        from backend import logging_config

        monkeypatch.setattr(logging_config, "LOG_READ_BYTES", 4096)
        log = tmp_path / "logs" / "opsmender.log"
        now = _now()
        _write_log(
            log,
            (now - timedelta(hours=3), "ERROR", "backend.x", "cut off"),
            *[
                (now - timedelta(minutes=100 - n), "INFO", "backend.x", "y" * 100)
                for n in range(100)
            ],
        )
        first_read = doctor.read_log_records(log)[0].time
        cfg = _config(audit_path=str(tmp_path / "logs" / "audit.jsonl"), log_file=None)

        r = doctor.check_application_log(cfg)

        assert r.status == "ok"
        assert "in the last 24 hours" not in r.detail
        assert f"since {_stamp_time(first_read)}" in r.detail


class TestRecentProblems:
    def _entries(self, tmp_path, *records):
        log = tmp_path / "opsmender.log"
        _write_log(log, *records)
        from backend.logging_config import read_log_records

        return read_log_records(log)

    def test_repeats_are_collapsed_with_their_count_and_first_time(self, tmp_path):
        now = _now()
        first = now - timedelta(minutes=20)
        entries = self._entries(
            tmp_path,
            (first, "WARNING", "backend.paging.scheduler", "tick failed"),
            (
                now - timedelta(minutes=10),
                "WARNING",
                "backend.paging.scheduler",
                "tick failed",
            ),
            (now, "WARNING", "backend.paging.scheduler", "tick failed"),
        )

        lines = doctor.recent_problems(entries, now=now)

        assert lines == [
            f"{_stamp_time(now)} WARNING backend.paging.scheduler: tick failed "
            f"(3 times since {_stamp_time(first)})"
        ]

    def test_at_most_ten_newest_last(self, tmp_path):
        now = _now()
        entries = self._entries(
            tmp_path,
            *[
                (now - timedelta(minutes=12 - n), "ERROR", "backend.x", f"problem {n}")
                for n in range(12)
            ],
        )

        lines = doctor.recent_problems(entries, now=now)

        assert len(lines) == 10
        assert lines[0].endswith("problem 2")
        assert lines[-1].endswith("problem 11")

    def test_a_traceback_shows_its_first_and_last_line(self, tmp_path):
        now = _now()
        entries = self._entries(
            tmp_path,
            (
                now,
                "ERROR",
                "backend.services.session_orchestration",
                "session queue scheduler tick failed\n"
                "Traceback (most recent call last):\n"
                '  File "/app/backend/x.py", line 3, in tick\n'
                "socket.gaierror: [Errno -3] Temporary failure in name resolution",
            ),
        )

        lines = doctor.recent_problems(entries, now=now)

        assert lines == [
            f"{_stamp_time(now)} ERROR backend.services.session_orchestration: "
            "session queue scheduler tick failed",
            "    socket.gaierror: [Errno -3] Temporary failure in name resolution",
        ]

    def test_info_and_old_records_are_left_out(self, tmp_path):
        now = _now()
        entries = self._entries(
            tmp_path,
            (now - timedelta(days=2), "ERROR", "backend.x", "old"),
            (now, "INFO", "backend.x", "routine"),
        )
        assert doctor.recent_problems(entries, now=now) == []

    def test_a_record_stamped_in_the_future_is_not_recent(self, tmp_path):
        # A clock a minute ahead (another container) still counts; a forged
        # or far-off stamp does not stay "recent" for ever.
        now = _now()
        entries = self._entries(
            tmp_path,
            (now + timedelta(minutes=1), "ERROR", "backend.x", "slightly ahead"),
            (now + timedelta(minutes=10), "CRITICAL", "backend.x", "far ahead"),
        )
        lines = doctor.recent_problems(entries, now=now)
        assert len(lines) == 1
        assert lines[0].endswith("slightly ahead")


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class TestRunAllChecks:
    async def test_orchestrator_returns_results_in_order(
        self, tmp_path, factory, monkeypatch
    ):
        monkeypatch.delenv("OPSMENDER_DEPLOYMENT_MODE", raising=False)
        (tmp_path / "index.html").write_text("ok")
        cfg = _config(
            secret="x" * 40,
            static_dir=str(tmp_path),
            audit_path=str(tmp_path / "audit.jsonl"),
        )
        results = await doctor.run_all_checks(cfg, factory)
        names = [r.name for r in results]
        # The configuration and host checks, then the database and what
        # reads it, then the server's log (M1-182).
        assert names[:7] == [
            "Configuration",
            "Production settings",
            "JWT secret",
            "Frontend static mount",
            "Audit log",
            "Database",
            "Database schema",
        ]
        # Then MCP-servers placeholder (no servers seeded) then paging chains
        assert any(n.startswith("MCP") for n in names[7:])
        assert names[-2] == "Paging chains"
        assert names[-1] == "Application log"

    async def test_a_database_that_does_not_answer_skips_what_reads_it(
        self, tmp_path, unreachable
    ):
        url, closed = unreachable
        cfg = _config(audit_path=str(tmp_path / "audit.jsonl"))

        results = await doctor.run_all_checks(cfg, closed, database_url=url)

        names = [r.name for r in results]
        assert "Database schema" not in names
        assert not any(n.startswith(("MCP", "Infrastructure")) for n in names)
        assert "Tool-source overlap" not in names
        assert "Paging chains" not in names
        database = results[names.index("Database")]
        assert database.status == "fail"
        skipped = [r for r in results if r.name == "Database checks"]
        assert len(skipped) == 1
        assert skipped[0].status == "warn"
        assert "skipped" in skipped[0].detail
        assert names[-1] == "Application log"
        assert all(_DB_SECRET not in r.detail for r in results)
