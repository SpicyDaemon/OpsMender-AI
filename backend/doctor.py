"""`opsmender doctor` - production readiness checks (Sprint 43 P0 #3).

Each check produces a ``CheckResult`` with a status of ``ok``, ``warn``,
or ``fail``. The CLI runs the checks in order, prints a one-line glyph
+ name + detail for each, and exits non-zero when any check failed.

Checks are intentionally pure - no side effects beyond the connections
they explicitly make (DB ping, MCP transport probe, file touch). The
CLI is the only place that prints; the functions return data.

The last check reads the server's log file (M1-182): its warnings and
errors of the last day come back as the check's evidence.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.api.health import current_revision, migration_head
from backend.config_loader import (
    AppConfig,
    AuditConfig,
    DeploymentConfig,
    POSTGRESQL_REQUIRED,
    _DEFAULT_JWT_SECRETS,
    production_problems,
    resolve_deployment_config,
)
from backend import logging_config
from backend.logging_config import (
    LOG_DATE_FORMAT,
    LOG_FILE_BACKUPS,
    LogEntry,
    log_file_path,
    read_log_records,
)


Status = str  # "ok" | "warn" | "fail"

DB_TIMEOUT_SECONDS = 10.0
LOG_WINDOW = timedelta(hours=24)
LOG_CLOCK_SLACK = timedelta(minutes=5)
LOG_PROBLEM_LINES = 10
_PROBLEM_LEVELS = frozenset({"WARNING", "ERROR", "CRITICAL"})
_ERROR_LEVELS = frozenset({"ERROR", "CRITICAL"})


@dataclass
class CheckResult:
    name: str
    status: Status  # "ok" | "warn" | "fail"
    detail: str
    # Lines that back the result up, printed after the checks.
    evidence: list[str] = field(default_factory=list)

    @property
    def glyph(self) -> str:
        # ASCII-safe glyphs so Windows cp1252 consoles don't choke.
        return {"ok": "[ok]", "warn": "[!!]", "fail": "[XX]"}.get(self.status, "[??]")


def describe_error(exc: BaseException) -> str:
    """The exception's type and the first line of its message."""
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__


def describe_database(url: str | None) -> str:
    """The driver, host, port and database of *url*, never its user, password
    or query. A password with an "@" in it ends up in the host SQLAlchemy
    reads, so the host starts after its last "@"; a URL that cannot be read
    is not described at all (``get_engine`` names the error's type)."""
    if not url:
        return "the database"
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 - never echo a URL that did not parse
        return "the configured database"
    if parsed.get_backend_name() == "sqlite":
        return f"{parsed.drivername} {parsed.database or ':memory:'}"
    host = (parsed.host or "").rsplit("@", 1)[-1]
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return f"{parsed.drivername} {host}/{parsed.database or ''}"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _deployment(config: AppConfig) -> DeploymentConfig:
    return getattr(config, "deployment", None) or resolve_deployment_config()


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def check_configuration(config: AppConfig) -> CheckResult:
    """Which settings the doctor read. A server started from another
    directory, host or container may read others."""
    env_file = pathlib.Path(config.env_file)
    deployment = _deployment(config)
    if deployment.mode == "distributed":
        where = f"{deployment.environment}, distributed, role {deployment.service_role}"
    else:
        where = f"{deployment.environment}, {deployment.mode}"
    if env_file.is_file():
        source = f"read {env_file.absolute()} and the process environment"
    else:
        source = (
            f"no {env_file.name} file in {env_file.parent.absolute()}; "
            "read the process environment"
        )
    return CheckResult("Configuration", "ok", f"{source} ({where}).")


def check_production_settings(
    config: AppConfig, database_url: str | None
) -> list[CheckResult]:
    """The production startup guard's verdict, without starting a server:
    each refusal fails and each warning warns. On SQLite the refusal of a
    database that is not PostgreSQL is a warning instead."""
    name = "Production settings"
    if _deployment(config).environment == "development":
        return [
            CheckResult(
                name,
                "ok",
                "development environment; the startup guard applies in "
                "production only.",
            )
        ]
    sqlite = (database_url or config.db.url or "").startswith("sqlite")
    refusals, warnings = production_problems(config)
    results = [
        CheckResult(
            name,
            "warn",
            "SQLite is for evaluation only. `opsmender serve` runs it in "
            "development, and a production server started another way "
            "refuses it. Set OPSMENDER_DATABASE_URL to PostgreSQL.",
        )
        if sqlite and refusal == POSTGRESQL_REQUIRED
        else CheckResult(name, "fail", refusal)
        for refusal in refusals
    ]
    results.extend(CheckResult(name, "warn", warning) for warning in warnings)
    return results or [
        CheckResult(name, "ok", "the startup guard accepts this configuration.")
    ]


def check_jwt_secret(config: AppConfig) -> CheckResult:
    """Verify the JWT secret is not a placeholder and is reasonably long."""
    secret = (config.auth.jwt_secret or "").strip()
    is_dev = _deployment(config).environment == "development"

    if secret in _DEFAULT_JWT_SECRETS:
        if is_dev:
            return CheckResult(
                "JWT secret",
                "warn",
                "Still using placeholder secret (allowed in development mode).",
            )
        return CheckResult(
            "JWT secret",
            "warn",
            "Still the default placeholder, which the server refuses in "
            "production (see Production settings).",
        )
    if len(secret) < 32 and not is_dev:
        return CheckResult(
            "JWT secret",
            "warn",
            f"OPSMENDER_JWT_SECRET is only {len(secret)} chars. "
            "Recommended at least 32.",
        )
    return CheckResult("JWT secret", "ok", f"{len(secret)}-char secret set.")


def check_frontend_static(config: AppConfig) -> CheckResult:
    """The frontend static export must be discoverable for `serve` to mount it."""
    target = pathlib.Path(config.app.frontend_static_dir)
    if not target.exists():
        return CheckResult(
            "Frontend static mount",
            "warn",
            f"{target} does not exist. Run `npm run build` in frontend/ before serving.",
        )
    if not target.is_dir():
        return CheckResult(
            "Frontend static mount", "fail", f"{target} is not a directory."
        )
    index = target / "index.html"
    if not index.exists():
        return CheckResult(
            "Frontend static mount",
            "warn",
            f"{target} exists but is missing index.html.",
        )
    return CheckResult("Frontend static mount", "ok", f"{target} present.")


def check_audit_log(config: AppConfig) -> CheckResult:
    """The audit log path must be writeable so JSONL entries can append."""
    target = pathlib.Path(config.audit.output)
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        probe = parent / ".doctor-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return CheckResult("Audit log", "fail", f"{parent} not writeable: {exc}")
    return CheckResult("Audit log", "ok", f"{target} writeable.")


async def _select_one(factory: async_sessionmaker) -> None:
    async with factory() as session:
        await session.execute(text("SELECT 1"))


async def check_database(
    factory: async_sessionmaker | None,
    *,
    target: str | None = None,
    error: BaseException | None = None,
    timeout: float = DB_TIMEOUT_SECONDS,
) -> CheckResult:
    """Run SELECT 1 on *target* (``describe_database``), within *timeout*.

    *error* is why no connection could be set up, when *factory* is None.
    """
    where = target or "the database"
    if factory is None:
        if error is not None:
            return CheckResult(
                "Database",
                "fail",
                f"could not set up a connection to {where}: {describe_error(error)}",
            )
        return CheckResult("Database", "fail", "No database connection was set up.")
    try:
        await asyncio.wait_for(_select_one(factory), timeout)
    except TimeoutError:
        return CheckResult(
            "Database", "fail", f"{where} did not answer within {timeout:g} seconds."
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "Database", "fail", f"{where} did not answer: {describe_error(exc)}"
        )
    return CheckResult("Database", "ok", f"SELECT 1 succeeded on {where}.")


async def check_schema_revision(factory: async_sessionmaker) -> CheckResult:
    """The schema must be at this build's newest migration, as the readiness
    probe requires."""
    name = "Database schema"
    how = (
        "`opsmender serve` and the container apply migrations at start; a "
        "failed upgrade prints its error to the server's console output."
    )
    try:
        head = migration_head()
        async with factory() as session:
            connection = await session.connection()
            revision = await connection.run_sync(current_revision)
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name, "fail", f"could not read the revision: {describe_error(exc)}"
        )
    if revision is None:
        return CheckResult(
            name,
            "fail",
            f"no migration revision recorded; this build's newest is {head}. {how}",
        )
    if revision != head:
        return CheckResult(
            name,
            "fail",
            f"at {revision}, but this build's newest migration is {head}. {how}",
        )
    return CheckResult(name, "ok", f"at {head}, the newest migration in this build.")


async def _probe_mcp_server(server_cfg) -> tuple[bool, str]:
    """Open a transient MCP session and list tools to confirm connectivity."""
    from backend.mcp.client import connect, list_tools

    try:
        async with connect(server_cfg) as session:
            tools = await list_tools(session)
            return True, f"{len(tools)} tool(s) reachable."
    except Exception as exc:  # noqa: BLE001
        return False, describe_error(exc)


async def check_mcp_servers(factory: async_sessionmaker | None) -> list[CheckResult]:
    """Probe every active MCP server registered in the pool. One whose
    stored token or environment values this server's key cannot open is
    named as failed, as ``opsmender check`` names it, and not probed
    (M1-222)."""
    from backend.db.models import UnreadableMCPSecret
    from backend.mcp.pool import MCPServerPool

    pool = MCPServerPool(factory, env_fallback=[])
    org_id = None
    if factory is not None:
        # One workspace per instance: the pool lists its servers only for a
        # known workspace (M1-86).
        try:
            from sqlalchemy import select

            from backend.db.models import Organization

            async with factory() as db:
                org_id = (
                    await db.execute(
                        select(Organization.id).order_by(Organization.slug).limit(1)
                    )
                ).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            return [
                CheckResult(
                    "MCP servers",
                    "fail",
                    f"Workspace lookup failed: {describe_error(exc)}",
                )
            ]
    try:
        servers = await pool.list_servers(org_id, active_only=True)
    except Exception as exc:  # noqa: BLE001
        return [
            CheckResult(
                "MCP servers", "fail", f"Pool query failed: {describe_error(exc)}"
            )
        ]
    # Left out of the list, as a session leaves them out, but named.
    unreadable = await pool.unreadable_servers(org_id, active_only=True)

    if not servers and not unreadable:
        integrations = []
        if factory is not None:
            try:
                from backend.db.models import IntegrationConnector

                async with factory() as db:
                    integrations = list(
                        (
                            await db.execute(
                                select(IntegrationConnector).where(
                                    IntegrationConnector.is_enabled.is_(True)
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
            except Exception:  # noqa: BLE001
                integrations = []
        if integrations:
            return [
                CheckResult(
                    "Infrastructure tools",
                    "ok",
                    f"No active MCP servers configured; {len(integrations)} active "
                    "integration connector(s) provide tool reach.",
                )
            ]
        return [
            CheckResult(
                "MCP servers",
                "warn",
                "No active MCP servers configured. Add one from Config -> MCP Servers.",
            )
        ]

    results: list[CheckResult] = []
    for server in servers:
        ok, detail = await _probe_mcp_server(server)
        results.append(
            CheckResult(
                f"MCP: {server.name}",
                "ok" if ok else "fail",
                f"({server.transport}) {detail}",
            )
        )
    results.extend(
        CheckResult(
            f"MCP: {name}",
            "fail",
            f"({transport}) {detail} {UnreadableMCPSecret.REMEDY}",
        )
        for name, transport, detail in unreadable
    )
    return results


async def check_tool_source_overlaps(
    factory: async_sessionmaker | None,
) -> list[CheckResult]:
    """Warn about services whose MCP servers and native connectors appear to
    reach the same system.

    Advisory only: the status is ``warn`` or ``ok``, never ``fail``, because
    matching is heuristic and a false positive must never fail the run.
    """
    name = "Tool-source overlap"
    if factory is None:
        return [CheckResult(name, "warn", "No DB connection; overlap check skipped.")]
    try:
        from backend.db.models import Service
        from backend.integrations.overlap import (
            describe_overlap,
            load_tool_source_index,
            overlaps_for_service,
        )

        findings: list[tuple[str, list]] = []
        async with factory() as db:
            services = (
                (
                    await db.execute(
                        select(Service)
                        .where(Service.is_active.is_(True))
                        .order_by(Service.name)
                    )
                )
                .scalars()
                .all()
            )
            indexes: dict = {}
            for service in services:
                if service.org_id not in indexes:
                    indexes[service.org_id] = await load_tool_source_index(
                        db, service.org_id
                    )
                mcp_by_id, connectors_by_id = indexes[service.org_id]
                overlaps = overlaps_for_service(service, mcp_by_id, connectors_by_id)
                if overlaps:
                    findings.append((service.name, overlaps))
    except Exception as exc:  # noqa: BLE001 - advisory check never fails the run
        return [
            CheckResult(name, "warn", f"Overlap check skipped: {describe_error(exc)}")
        ]

    if not findings:
        return [
            CheckResult(
                name,
                "ok",
                "No service has an MCP server and a native connector covering "
                "the same system.",
            )
        ]
    return [
        CheckResult(
            f"{name}: {service_name}",
            "warn",
            "; ".join(describe_overlap(item) for item in overlaps)
            + ". The model picks between them by description, and only the "
            "native connector links tickets to the incident. Keep one source "
            "per capability (see docs/wiki/integrations-guide.md).",
        )
        for service_name, overlaps in findings
    ]


async def check_connector_addresses(
    factory: async_sessionmaker | None,
) -> list[CheckResult]:
    """List enabled connectors whose saved address the connector address
    rules refuse (M1-157): their calls fail until the address is changed
    or, for plain http, the deployment allows it. Names the connector and
    the reason only; a reason shows an address as scheme, host and port.
    """
    name = "Connector addresses"
    if factory is None:
        return [CheckResult(name, "warn", "No DB connection; address check skipped.")]
    try:
        import backend.integrations  # noqa: F401 - register the kinds
        from backend.db.models import IntegrationConnector
        from backend.integrations.addresses import check_connector_address

        async with factory() as db:
            rows = (
                (
                    await db.execute(
                        select(IntegrationConnector)
                        .where(IntegrationConnector.is_enabled.is_(True))
                        .order_by(IntegrationConnector.name)
                    )
                )
                .scalars()
                .all()
            )
        refused: list[tuple[str, str]] = []
        for row in rows:
            try:
                check_connector_address(row)
            except ValueError as exc:
                refused.append((row.name, str(exc)))
    except Exception as exc:  # noqa: BLE001 - advisory check never fails the run
        return [
            CheckResult(name, "warn", f"Address check skipped: {describe_error(exc)}")
        ]
    results = [
        CheckResult(f"{name}: {connector}", "warn", reason)
        for connector, reason in refused
    ] or [CheckResult(name, "ok", f"{_count(len(rows), 'enabled connector')} checked.")]
    results.extend(_socks_proxy_results(name))
    return results


def _socks_proxy_results(name: str) -> list[CheckResult]:
    """A warning when the outbound proxy is a SOCKS proxy, which connector
    calls refuse (M1-193)."""
    try:
        from backend.integrations.http import socks_proxies

        proxies = socks_proxies()
    except Exception as exc:  # noqa: BLE001 - advisory check never fails the run
        return [
            CheckResult(
                f"{name}: outbound proxy",
                "warn",
                f"Proxy check skipped: {describe_error(exc)}",
            )
        ]
    if not proxies:
        return []
    return [
        CheckResult(
            f"{name}: outbound proxy",
            "warn",
            f"The outbound proxy {', '.join(proxies)} is a SOCKS proxy, which "
            "connector calls do not support: every call through it fails. Use "
            "an http proxy, or exclude the connectors' hosts with NO_PROXY.",
        )
    ]


async def check_stored_credentials(
    factory: async_sessionmaker | None,
) -> list[CheckResult]:
    """Rows holding a stored secret this server's secret key cannot decrypt
    (M1-193): the key changed, or another server saved them. Every table in
    the rotation command's inventory is checked (M1-197): connectors, chat
    channels, SSO, MFA, MCP servers and their OAuth tokens, email and voice
    settings. Values that open only with the key in force before
    ``OPSMENDER_SECRET_KEY`` was read from the env file are readable; they
    are counted with the rotation that moves them (M1-203). MCP server
    values still stored as entered are counted too (M1-205). Names the row
    only; nothing stored is printed."""
    name = "Stored credentials"
    if factory is None:
        return [
            CheckResult(name, "warn", "No DB connection; credentials check skipped.")
        ]
    try:
        from backend.auth.secrets import secret_keys
        from backend.auth.stored_secrets import unreadable_rows

        found = await unreadable_rows(factory)
        keys = secret_keys()
    except Exception as exc:  # noqa: BLE001 - advisory check never fails the run
        return [
            CheckResult(
                name, "warn", f"Credentials check skipped: {describe_error(exc)}"
            )
        ]
    results: list[CheckResult] = []
    if found.unreadable:
        results.append(
            CheckResult(
                name,
                "warn",
                f"{_count(len(found.unreadable), 'row')} cannot be read with "
                f"this server's secret key: {', '.join(found.unreadable)}. The "
                "key (OPSMENDER_SECRET_KEY, or OPSMENDER_JWT_SECRET when it is "
                "not set) changed, or another server saved them (or, for a "
                "chat channel, they are not stored as an object): restore the "
                "key, run `opsmender rotate-secrets` with the old key, or "
                "enter their credentials again.",
            )
        )
    if found.earlier:
        results.append(CheckResult(name, "warn", _under_earlier_key(found, keys)))
    if found.as_entered:
        results.append(
            CheckResult(
                name,
                "warn",
                "Stored as entered, not encrypted: "
                f"{_count(found.as_entered, 'MCP server value')} (a token or "
                "the environment values). They work as they are, and the "
                "server encrypts them with its key when it starts; if they "
                "are still here after a start, its log says why.",
            )
        )
    return results or [
        CheckResult(
            name,
            "ok",
            f"{_count(found.checked, 'stored secret')} checked; all can be read.",
        )
    ]


def _under_earlier_key(found, keys) -> str:
    """Values the server reads only with the key derived from the JWT
    secret, used before ``OPSMENDER_SECRET_KEY`` was read from the env
    file, and the one rotation that moves them to the key in force."""
    # No file paths: the line stays short enough to keep the remedy, and the
    # Configuration check names the env file.
    if (keys.earlier_source or "").startswith("OPSMENDER_JWT_SECRET"):
        seed = "OPSMENDER_JWT_SECRET"
        remedy = (
            "run `opsmender rotate-secrets --old-key-env OPSMENDER_JWT_SECRET` "
            "with the same configuration"
        )
    else:
        seed = "the built-in development JWT secret"
        remedy = (
            "put that secret in a variable and run `opsmender rotate-secrets "
            "--old-key-env` with its name (the advanced auth guide, Upgrading "
            "with OPSMENDER_SECRET_KEY only in the env file)"
        )
    verb = "opens" if found.earlier == 1 else "open"
    return (
        f"{_count(found.earlier, 'stored secret')} {verb} only with the key in "
        "force before OPSMENDER_SECRET_KEY was read from the env file: the "
        f"one derived from {seed}. The server still reads them. To "
        f"re-encrypt them with OPSMENDER_SECRET_KEY, {remedy}."
    )


async def check_default_model(factory: async_sessionmaker | None) -> list[CheckResult]:
    """Name each workspace with more than one model config marked default.

    The server uses the first enabled one, earliest created; nothing here
    changes a row.
    """
    name = "Default model"
    if factory is None:
        return [CheckResult(name, "warn", "No DB connection; check skipped.")]
    try:
        from backend.db.repos import ModelConfigRepo, OrganizationRepo

        findings: list[tuple[str, list[str]]] = []
        async with factory() as db:
            for org in await OrganizationRepo.list_all(db):
                defaults = await ModelConfigRepo.list_defaults(db, org.id)
                if len(defaults) > 1:
                    findings.append((org.name, [cfg.name for cfg in defaults]))
    except Exception as exc:  # noqa: BLE001 - advisory check never fails the run
        return [CheckResult(name, "warn", f"Check skipped: {describe_error(exc)}")]

    if not findings:
        return [
            CheckResult(
                name, "ok", "No workspace has more than one default model config."
            )
        ]
    return [
        CheckResult(
            f"{name}: {org_name}",
            "warn",
            f"{len(names)} model configs are marked default: "
            + ", ".join(f"'{item}'" for item in names)
            + f". The server uses '{names[0]}', the earliest created of the "
            "enabled ones (of all of them when none is enabled). Choosing "
            "a default clears the others: the Default button of a config not "
            "marked default on the Models page, or "
            "POST /models/configs/{id}/set-default for any config.",
        )
        for org_name, names in findings
    ]


async def check_paging_chain_age(
    factory: async_sessionmaker | None, *, max_age: timedelta = timedelta(hours=24)
) -> CheckResult:
    """Flag escalation chains stuck running longer than ``max_age``."""
    if factory is None:
        return CheckResult("Paging chains", "fail", "No DB connection.")
    try:
        from backend.db.models import IncidentChainState

        cutoff = datetime.now(timezone.utc) - max_age
        async with factory() as session:
            stmt = select(IncidentChainState).where(
                IncidentChainState.status == "running",
                IncidentChainState.started_at < cutoff,
            )
            stale = (await session.execute(stmt)).scalars().all()
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "Paging chains", "fail", f"Query failed: {describe_error(exc)}"
        )

    if not stale:
        return CheckResult("Paging chains", "ok", "No long-running chains.")
    return CheckResult(
        "Paging chains",
        "warn",
        f"{len(stale)} chain(s) running for more than {int(max_age.total_seconds() // 3600)}h.",
    )


async def check_slack_socket_mode(
    factory: async_sessionmaker | None, *, probe=None
) -> list[CheckResult]:
    """For each enabled Slack connector in Socket Mode (M1-97): the app-level
    token is in its variable and no other Socket Mode channel uses it, Slack
    accepts it, and which process holds the socket, as of the holder's last
    renewal (up to about 20 s old). A holder that cannot keep its socket
    connected gives it up within about a minute, and one that has not renewed
    for ``FENCE_SECONDS`` has closed its socket, so it is reported as stopped.
    Nothing is reported when no connector uses Socket Mode."""
    if factory is None:
        return []
    from backend.bots.slack_socket import (
        FENCE_SECONDS,
        SocketModeError,
        app_token,
        app_token_env,
        lease_key,
        open_socket_url,
        socket_connectors,
        state_key,
        token_conflicts,
    )
    from backend.db.repos import RuntimeConfigRepo

    probe = probe or open_socket_url
    try:
        async with factory() as session:
            connectors = await socket_connectors(session)
            holders = {
                c.id: await RuntimeConfigRepo.lease_holder(session, lease_key(c.id))
                for c in connectors
            }
            states = {}
            for c in connectors:
                raw = await RuntimeConfigRepo.get_value(
                    session, c.org_id, state_key(c.id)
                )
                try:
                    states[c.id] = json.loads(raw) if raw else {}
                except ValueError:
                    states[c.id] = {}
    except Exception as exc:  # noqa: BLE001
        return [
            CheckResult(
                "Slack Socket Mode", "fail", f"Query failed: {describe_error(exc)}"
            )
        ]

    results: list[CheckResult] = []
    now = datetime.now(timezone.utc)
    conflicts = token_conflicts(connectors)
    for connector in connectors:
        name = f"Slack Socket Mode: {connector.name}"
        token = app_token(connector)
        if token is None:
            results.append(
                CheckResult(
                    name,
                    "fail",
                    f"{app_token_env(connector)} does not hold an app-level token (xapp-).",
                )
            )
            continue
        if connector.id in conflicts:
            results.append(
                CheckResult(
                    name,
                    "fail",
                    f"Shares its Slack app (the app-level token or the bot token) with "
                    f"{', '.join(conflicts[connector.id])}; each Socket Mode channel "
                    "needs its own Slack app, so none of them gets a socket.",
                )
            )
            continue
        try:
            await probe(token)
        except SocketModeError as exc:
            results.append(
                CheckResult(
                    name,
                    "fail",
                    f"Slack refused the app-level token: {exc}"
                    if exc.refused
                    else f"Slack did not open a socket ({exc}); try again later.",
                )
            )
            continue
        except Exception as exc:  # noqa: BLE001 - the network, not Slack's answer
            results.append(
                CheckResult(
                    name, "fail", f"Could not reach Slack: {type(exc).__name__}"
                )
            )
            continue
        state = states.get(connector.id) or {}
        if state.get("problem") == "wrong_app":
            results.append(
                CheckResult(
                    name,
                    "fail",
                    f"The app-level token in {app_token_env(connector)} belongs to "
                    f"Slack app {state.get('socket_app')}, not to the app of the bot "
                    "token; no socket opens until one of them changes.",
                )
            )
            continue
        held = holders.get(connector.id)
        if held is None:
            detail = "Token accepted; no process holds the socket."
            if state.get("problem") == "not_connecting":
                detail = (
                    f"Token accepted, but {state.get('holder')} could not connect for a "
                    "minute and gave the socket up; check outbound access to "
                    "wss-primary.slack.com."
                )
            results.append(CheckResult(name, "warn", detail))
            continue
        holder, renewed = held
        if renewed.tzinfo is None:
            renewed = renewed.replace(tzinfo=timezone.utc)
        if now - renewed >= timedelta(seconds=FENCE_SECONDS):
            results.append(
                CheckResult(
                    name,
                    "warn",
                    f"Token accepted; the socket's last holder ({holder}) stopped "
                    "renewing, so its socket is closed.",
                )
            )
        elif state.get("holder") == holder and not state.get("connected"):
            results.append(
                CheckResult(
                    name,
                    "warn",
                    f"Token accepted; {holder} holds the socket but is not connected "
                    "yet (it gives the socket up after a minute without one).",
                )
            )
        else:
            results.append(
                CheckResult(name, "ok", f"Token accepted; socket held by {holder}.")
            )
    return results


# ---------------------------------------------------------------------------
# The server's log file (M1-182)
# ---------------------------------------------------------------------------


def log_files(
    config: AppConfig | None, env: Mapping[str, str] | None = None
) -> tuple[pathlib.Path | None, list[pathlib.Path]]:
    """The server's log file for *config* (``None`` when it is off) and the
    files to read: that one, or with the default name every
    ``opsmender*.log`` beside it, so one role's doctor sees the others'.

    Without a configuration (it could not be loaded) the settings come from
    *env*: the env file the loader read under the process environment, or
    the process environment alone."""
    if config is not None:
        deployment = _deployment(config)
        setting, audit_output = config.app.log_file, config.audit.output
    else:
        env = os.environ if env is None else env
        try:
            deployment = resolve_deployment_config(env)
        except ValueError:
            deployment = DeploymentConfig()
        setting = env.get("OPSMENDER_LOG_FILE")
        audit_output = env.get("OPSMENDER_AUDIT_LOG") or AuditConfig().output
    path = log_file_path(
        setting, audit_output, deployment.mode, deployment.service_role
    )
    if path is None:
        return None, []
    if (setting or "").strip():
        return path, [path] if path.is_file() else []
    return path, sorted(p for p in path.parent.glob("opsmender*.log") if p.is_file())


def _with_copies(file: pathlib.Path) -> list[pathlib.Path]:
    """The rotated copies of *file* that exist, oldest first, then *file*."""
    copies = [
        file.with_name(f"{file.name}.{n}") for n in range(LOG_FILE_BACKUPS, 0, -1)
    ]
    return [copy for copy in copies if copy.is_file()] + [file]


def _recent(entries: list[LogEntry], now: datetime) -> list[LogEntry]:
    # A clock a little ahead (another container's) still counts; a stamp
    # further in the future (forged, or a wrong clock) never does.
    return [
        e
        for e in entries
        if e.level in _PROBLEM_LEVELS and -LOG_CLOCK_SLACK <= now - e.time <= LOG_WINDOW
    ]


def recent_problems(
    entries: list[LogEntry],
    *,
    now: datetime | None = None,
    limit: int = LOG_PROBLEM_LINES,
) -> list[str]:
    """The warnings and errors of the last day, newest last. A repeated
    message (same level, logger and first line) is one line with its count
    and first time; a record with more lines also shows its last, the
    exception of a traceback. At most *limit* messages."""
    now = now or datetime.now(timezone.utc)
    groups: dict[tuple[str, str, str], list[LogEntry]] = {}
    for entry in sorted(_recent(entries, now), key=lambda e: e.time):
        groups.setdefault((entry.level, entry.name, entry.message), []).append(entry)
    lines: list[str] = []
    for group in sorted(groups.values(), key=lambda g: g[-1].time)[-limit:]:
        first, last = group[0], group[-1]
        line = last.lines[0]
        if len(group) > 1:
            line += (
                f" ({len(group)} times since {first.time.strftime(LOG_DATE_FORMAT)})"
            )
        lines.append(line)
        if len(last.lines) > 1:
            lines.append("    " + last.lines[-1].strip())
    return lines


def check_application_log(
    config: AppConfig | None,
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> CheckResult:
    """Warn when the server logged an error in the last day; never fail.
    The warnings and errors themselves are the result's evidence. Each file
    is read with its rotated copies; a file too large to read whole is read
    from its end, and the window is then said to start where its records
    begin."""
    name = "Application log"
    path, files = log_files(config, env)
    if path is None:
        return CheckResult(
            name,
            "ok",
            "OPSMENDER_LOG_FILE is off, so the server logs to its console only.",
        )
    if not files:
        return CheckResult(
            name,
            "warn",
            f"{path.absolute()} does not exist. The server writes it when it "
            "starts, unless it cannot create it there (it then says so on its "
            "console); OPSMENDER_LOG_FILE moves it.",
        )
    entries: list[LogEntry] = []
    since: datetime | None = None
    for part in (part for file in files for part in _with_copies(file)):
        try:
            records = read_log_records(part)
            cut = part.stat().st_size > logging_config.LOG_READ_BYTES
        except OSError as exc:
            return CheckResult(
                name,
                "warn",
                f"{part.absolute()} could not be read: {describe_error(exc)}",
            )
        if cut and records:
            since = max(since or records[0].time, records[0].time)
        entries.extend(records)
    where = ", ".join(str(file.absolute()) for file in files)
    if not entries:
        return CheckResult(name, "ok", f"{where} has no records yet.")
    entries.sort(key=lambda e: e.time)
    now = now or datetime.now(timezone.utc)
    window = "in the last 24 hours"
    if since is not None and since > now - LOG_WINDOW:
        window = (
            f"since {since.strftime(LOG_DATE_FORMAT)}, where the records read begin"
        )
    recent = _recent(entries, now)
    errors = sum(e.level in _ERROR_LEVELS for e in recent)
    warnings = _count(len(recent) - errors, "warning")
    evidence = recent_problems(entries, now=now)
    if errors:
        distinct = len({(e.level, e.name, e.message) for e in recent})
        return CheckResult(
            name,
            "warn",
            f"{_count(errors, 'error')} and {warnings} {window} "
            f"({_count(distinct, 'distinct message')}) in {where}.",
            evidence,
        )
    last = f"last line at {entries[-1].time.strftime(LOG_DATE_FORMAT)}"
    if recent:
        return CheckResult(
            name,
            "ok",
            f"{where}, {last}; {warnings} and no errors {window}.",
            evidence,
        )
    return CheckResult(name, "ok", f"{where}, {last}; no warnings or errors {window}.")


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


async def run_all_checks(
    config: AppConfig,
    factory: async_sessionmaker | None,
    *,
    database_url: str | None = None,
    engine_error: BaseException | None = None,
    db_timeout: float = DB_TIMEOUT_SECONDS,
) -> list[CheckResult]:
    """Run every check in display order. When the database check fails, the
    checks that read the database are skipped in one line."""
    results: list[CheckResult] = [check_configuration(config)]
    results.extend(check_production_settings(config, database_url))
    results.extend(
        [
            check_jwt_secret(config),
            check_frontend_static(config),
            check_audit_log(config),
        ]
    )
    database = await check_database(
        factory,
        target=describe_database(database_url),
        error=engine_error,
        timeout=db_timeout,
    )
    results.append(database)
    if database.status == "ok":
        results.append(await check_schema_revision(factory))
        results.extend(await check_mcp_servers(factory))
        results.extend(await check_tool_source_overlaps(factory))
        results.extend(await check_connector_addresses(factory))
        results.extend(await check_stored_credentials(factory))
        results.extend(await check_default_model(factory))
        results.append(await check_paging_chain_age(factory))
        results.extend(await check_slack_socket_mode(factory))
    else:
        results.append(
            CheckResult(
                "Database checks",
                "warn",
                "skipped (schema, MCP servers, tool sources, connector "
                "addresses, stored credentials, default model, paging chains, "
                "Slack Socket Mode) because the database check failed.",
            )
        )
    results.append(check_application_log(config))
    return results


def exit_code(results: list[CheckResult]) -> int:
    """0 when every check is ok-or-warn; 1 when any check failed."""
    return 1 if any(r.status == "fail" for r in results) else 0
