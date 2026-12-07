"""Environment-based configuration loader for OpsMender AI."""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.metadata
import json
import logging
import os
import pathlib
import tomllib
from collections.abc import Mapping
from typing import Any

from dotenv import dotenv_values

# The secret-name rule tool output is masked by, reused for the settings.
from backend.agent.hygiene import _secret_key

DEFAULT_ENV_FILE = ".env"
DEFAULT_LOCAL_POSTGRES_URL = (
    "postgresql+asyncpg://opsmender:opsmender@localhost:5432/opsmender"
)
DEFAULT_LOCAL_SQLITE_URL = "sqlite+aiosqlite:///./opsmender-local.db"

# Sprint 43 P0 #4 - default JWT secrets that MUST be replaced before a
# production deployment. The startup guard refuses to start the API
# when any of these is in effect unless OPSMENDER_DEPLOYMENT_MODE is
# explicitly set to "development".
_DEFAULT_JWT_SECRETS: frozenset[str] = frozenset(
    {
        "change-me-in-production",  # .env.example default
        "dev-secret-change-in-production",  # AuthConfig dataclass default
    }
)
_WEAK_BOOTSTRAP_PASSWORDS: frozenset[str] = frozenset(
    {"admin", "admin123", "password", "changeme", "opsmender", "opsmender123"}
)
_LOGGER = logging.getLogger(__name__)


class InsecureProductionConfigError(RuntimeError):
    """Raised when the API would start in production with an unsafe default."""


POSTGRESQL_REQUIRED = (
    "Production requires PostgreSQL. Set OPSMENDER_DATABASE_URL to a "
    "postgresql+asyncpg URL."
)


@dataclasses.dataclass(frozen=True)
class DeploymentConfig:
    """Process topology and security environment."""

    mode: str = "monolith"
    service_role: str = "all"
    environment: str = "production"


def resolve_deployment_config(
    values: Mapping[str, str] | None = None,
) -> DeploymentConfig:
    """Resolve new topology values without breaking legacy environment values."""

    env = os.environ if values is None else values
    raw_mode = (env.get("OPSMENDER_DEPLOYMENT_MODE") or "").strip().lower()
    raw_environment = (env.get("OPSMENDER_ENVIRONMENT") or "").strip().lower()

    if raw_mode in {"monolith", "distributed"}:
        mode = raw_mode
        environment = raw_environment or "production"
    else:
        mode = "monolith"
        legacy_environment = (
            raw_mode if raw_mode in {"development", "production"} else "production"
        )
        environment = raw_environment or legacy_environment

    if environment not in {"development", "production"}:
        raise ValueError(
            "OPSMENDER_ENVIRONMENT must be development or production, "
            f"got {environment!r}"
        )

    if mode == "monolith":
        return DeploymentConfig(
            mode=mode,
            service_role="all",
            environment=environment,
        )

    service_role = (env.get("OPSMENDER_SERVICE_ROLE") or "api").strip().lower()
    if service_role not in {"api", "worker", "scheduler", "dispatcher"}:
        raise ValueError(
            "OPSMENDER_SERVICE_ROLE must be api, worker, scheduler, or dispatcher, "
            f"got {service_role!r}"
        )
    return DeploymentConfig(
        mode=mode,
        service_role=service_role,
        environment=environment,
    )


def is_development_environment() -> bool:
    return resolve_deployment_config().environment == "development"


def production_problems(config: "AppConfig") -> tuple[list[str], list[str]]:
    """What the production startup guard refuses, and what it warns about.

    Both lists are empty when the resolved security environment is
    development. ``OPSMENDER_DEPLOYMENT_MODE=development`` remains a legacy
    alias; new topology values use ``OPSMENDER_ENVIRONMENT``.
    """
    deployment = getattr(config, "deployment", None) or resolve_deployment_config()
    if deployment.environment == "development":
        return [], []
    refusals: list[str] = []
    warnings: list[str] = []

    secret = (config.auth.jwt_secret or "").strip()
    if secret in _DEFAULT_JWT_SECRETS:
        refusals.append(
            "OPSMENDER_JWT_SECRET is still the default placeholder "
            f"({secret!r}). Set a strong value before starting the API in "
            "production (e.g. `openssl rand -hex 32`), or set "
            "OPSMENDER_ENVIRONMENT=development for local dev."
        )

    database_url = (config.db.url or "").strip()
    if not database_url.startswith("postgresql+asyncpg://"):
        refusals.append(POSTGRESQL_REQUIRED)

    if config.people.bootstrap_configured:
        password = (config.people.bootstrap_admin_password or "").strip().lower()
        if password in _WEAK_BOOTSTRAP_PASSWORDS:
            refusals.append(
                "OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD is a known weak default. "
                "Set a strong, unique bootstrap password before starting the API "
                "in production."
            )

    if config.app.tier not in {0, 1, 2}:
        refusals.append(
            "OPSMENDER_TIER must be 0, 1, or 2 in production. "
            f"Received {config.app.tier!r}."
        )

    if any(origin.strip() == "*" for origin in config.cors.origins):
        warnings.append(
            "Production CORS allows every origin. Set OPSMENDER_CORS_ORIGINS "
            "to the dashboard origin."
        )
    if not (config.people.public_base_url or "").strip():
        warnings.append(
            "OPSMENDER_PUBLIC_BASE_URL is unset; invite, SSO, and callback links "
            "may use an incorrect host."
        )
    if config.app.api_docs_enabled:
        warnings.append(
            "Interactive API docs are enabled in production. Unset "
            "OPSMENDER_ENABLE_API_DOCS unless the instance is network-restricted."
        )
    return refusals, warnings


def check_production_safety(config: "AppConfig") -> None:
    """Reject unsafe production settings and warn about risky omissions.

    Raises on the first refusal, before any warning is logged.
    """
    refusals, warnings = production_problems(config)
    if refusals:
        raise InsecureProductionConfigError(refusals[0])
    for warning in warnings:
        _LOGGER.warning("%s", warning)


_ENV_PATH_OVERRIDE: pathlib.Path | None = None
# Internal, not a setting: ``opsmender serve --config FILE`` puts FILE here
# while the server runs, so the processes it starts (uvicorn's reloader
# child) read the same file as the server. A path given to ``load()`` and
# the override set by ``--config`` win over it.
SERVE_ENV_FILE = "_OPSMENDER_SERVE_ENV_FILE"


def set_env_path(path: pathlib.Path | str | None) -> None:
    """Override the env file path for subsequent ``load()`` calls."""
    global _ENV_PATH_OVERRIDE
    _ENV_PATH_OVERRIDE = None if path is None else pathlib.Path(path)


@contextlib.contextmanager
def using_env_file(path: pathlib.Path | str | None):
    """While the block runs, ``load()`` without a path reads *path* (when
    given); the earlier override is restored afterwards, also on
    ``SystemExit``, for callers that run several commands in one process."""
    previous = _ENV_PATH_OVERRIDE
    if path:
        set_env_path(path)
    try:
        yield
    finally:
        set_env_path(previous)


def read_setting(name: str) -> tuple[str, str] | None:
    """The value of the variable *name* as ``load()`` reads it, and where it
    was found: *name* for the process environment, which wins as for every
    setting, or "*name* in <env file>". ``None`` when it is not set or is
    empty. Raises as ``load()`` does when the env file ``--config`` names
    does not exist and the environment does not set *name*."""
    if os.environ.get(name):
        return os.environ[name], name
    env_path, env = _read_env()
    value = env.get(name)
    if not value:
        return None
    return value, f"{name} in {env_path}"


def _resolve_env_path(path: pathlib.Path | str | None) -> tuple[pathlib.Path, bool]:
    if path is not None:
        return pathlib.Path(path), True
    if _ENV_PATH_OVERRIDE is not None:
        return _ENV_PATH_OVERRIDE, True
    if os.environ.get(SERVE_ENV_FILE):
        return pathlib.Path(os.environ[SERVE_ENV_FILE]), True
    return pathlib.Path(DEFAULT_ENV_FILE), False


def _normalize_env(file_values: dict[str, str | None]) -> dict[str, str]:
    merged = {k: v for k, v in file_values.items() if v is not None}
    for key, value in os.environ.items():
        merged[key] = value
    return merged


def _read_env(
    path: pathlib.Path | str | None = None,
) -> tuple[pathlib.Path, dict[str, str]]:
    env_path, explicit = _resolve_env_path(path)
    if env_path.is_file():
        return env_path, _normalize_env(dotenv_values(env_path))
    if explicit:
        raise FileNotFoundError(f"Environment file not found: {env_path}")
    return env_path, _normalize_env({})


def _env_str(env: dict[str, str], key: str, default: str | None = None) -> str | None:
    value = env.get(key)
    if value is None or value == "":
        return default
    return value


def _env_int(env: dict[str, str], key: str, default: int) -> int:
    raw = _env_str(env, key)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer, got {raw!r}") from exc


def _env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = _env_str(env, key)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{key} must be a boolean, got {raw!r}")


def _env_csv(env: dict[str, str], key: str, default: str) -> list[str]:
    raw = (_env_str(env, key, default) or default).strip()
    if raw == "*":
        return ["*"]
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_severity(
    env: dict[str, str],
    key: str,
    default: str,
) -> str:
    raw = (_env_str(env, key, default) or default).strip().lower()
    if raw not in {"critical", "high", "medium", "low"}:
        raise ValueError(f"{key} must be one of critical|high|medium|low, got {raw!r}")
    return raw


@dataclasses.dataclass
class MCPServerConfig:
    """Configuration for a single MCP server."""

    name: str
    transport: str
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    token: str | None = None
    # A stdio server receives PATH, the OS basics and ``env``; only a server
    # that says so inherits the whole process environment (O-22, M1-64).
    inherit_env: bool = False

    def __post_init__(self) -> None:
        if self.transport not in ("stdio", "sse", "http"):
            raise ValueError(
                f"MCP server '{self.name}': transport must be 'stdio', 'sse', or 'http', "
                f"got '{self.transport}'"
            )
        if self.transport == "stdio" and not self.command:
            raise ValueError(
                f"MCP server '{self.name}': stdio transport requires 'command'"
            )
        if self.transport in ("sse", "http") and not self.url:
            raise ValueError(
                f"MCP server '{self.name}': {self.transport} transport requires 'url'"
            )


@dataclasses.dataclass
class AuditConfig:
    """Audit logger configuration."""

    output: str = "./logs/audit.jsonl"
    retention_days: int = 90
    archive_enabled: bool = False
    archive_s3_bucket: str | None = None
    archive_s3_prefix: str = ""
    archive_s3_endpoint_url: str | None = None
    archive_aws_access_key_id: str | None = None
    archive_aws_access_key_secret: str | None = None

    def __post_init__(self) -> None:
        if self.retention_days < 1:
            raise ValueError("AUDIT_RETENTION_DAYS must be >= 1")


@dataclasses.dataclass
class ApprovalConfig:
    """Approval-flow configuration."""

    timeout_seconds: int = 900


@dataclasses.dataclass
class SessionOrchestrationConfig:
    """Capacity queue and approval-slot lifecycle settings."""

    queue_ttl_seconds: int = 900
    approval_hold_ttl_seconds: int = 900
    approval_warning_seconds: int = 60
    sweep_interval_seconds: int = 30
    # How many times a session plans again after its calls returned
    # (M1-111). The graph holds it within 0 and its own hard cap of 3.
    follow_up_rounds: int = 1


@dataclasses.dataclass
class IngestConfig:
    """External incident ingestion limits.

    rate_limit: max requests per window per token (0 = disabled)
    rate_window: window size in seconds
    max_body_bytes: largest alert body intake reads; larger ones get 413
    """

    rate_limit: int = 60
    rate_window: int = 60
    max_body_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if self.max_body_bytes < 1024:
            raise ValueError("OPSMENDER_INGEST_MAX_BODY_BYTES must be >= 1024")


@dataclasses.dataclass
class SLAConfig:
    """SLA polling settings.

    The HTTP/HTTPS uptime checker runs automatically on a 5-minute cadence by
    default so a fresh deployment starts recording uptime samples without any
    extra configuration. Operators can disable it with
    ``OPSMENDER_SLA_POLLER_ENABLED=false`` or retune the interval.
    """

    poller_enabled: bool = True
    poll_interval_default: int = 300


@dataclasses.dataclass
class Tier0Config:
    """Tier 0 sandbox hard time limits (Sprint 17)."""

    max_session_seconds: int = 600
    max_node_seconds: int = 120


def _package_version() -> str:
    """The release version: the installed package's, which the CLI's --version
    also reports, or the one in pyproject.toml when the code runs from source
    (the container image does). The API shows it in its OpenAPI document."""
    try:
        return importlib.metadata.version("opsmender")
    except importlib.metadata.PackageNotFoundError:
        pass
    pyproject = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            return str(tomllib.load(handle)["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "0.0.0+unknown"


@dataclasses.dataclass
class AppSettings:
    """General app runtime settings."""

    name: str = "OpsMender AI"
    version: str = dataclasses.field(default_factory=_package_version)
    tier: int = 2
    log_level: str = "INFO"
    # OPSMENDER_LOG_FILE: unset keeps the log file beside the audit log,
    # "off" turns it off (see backend.logging_config.log_file_path).
    log_file: str | None = None
    skill_definition_path: str = "./examples/SKILL.md"
    audit_output: str = "./logs/audit.jsonl"
    frontend_static_dir: str = "./frontend/out"
    api_docs_enabled: bool = False


@dataclasses.dataclass
class DatabaseConfig:
    """Database URLs and local fallbacks."""

    url: str | None = None
    local_postgres_url: str = DEFAULT_LOCAL_POSTGRES_URL
    sqlite_url: str = DEFAULT_LOCAL_SQLITE_URL


@dataclasses.dataclass
class AuthConfig:
    """JWT auth settings, and failed sign-in limits (0 turns a limit off)."""

    jwt_secret: str = "dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 10080  # 7 days (v1 browser session = 604800s)
    # Failed attempts per account from one client address, and per address
    # across accounts, within the window (KI-014).
    signin_max_failures: int = 5
    signin_max_address_failures: int = 100
    signin_window_seconds: int = 900
    # How long a signed action link on a chat card stays usable (M1-99).
    action_link_ttl_minutes: int = 1440


@dataclasses.dataclass
class SAMLConfig:
    """Global SAML SP settings (Sprint 30).

    Per-tenant IdP details live in the ``org_saml_configs`` table. This
    dataclass only carries the SP-side keypair + optional entityId override
    that's shared across all tenants.

    SAML is treated as **disabled** unless both ``sp_cert`` and ``sp_key`` are
    populated; the routes will return 400 and the login UI hides the button.
    """

    sp_cert: str | None = None
    sp_key: str | None = None
    sp_entity_id: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.sp_cert) and bool(self.sp_key)


@dataclasses.dataclass
class BotOAuthConfig:
    """Shared OAuth client credentials for bot-connector "Connect to …"
    flows (Sprint 31 Step 5-6).

    Like the SAML SP keypair, these are global secrets supplied at deploy
    time and never persisted in the DB. A platform is treated as
    **OAuth-enabled** only when both ``client_id`` and ``client_secret``
    are populated; otherwise the UI falls back to manual paste.
    """

    slack_client_id: str | None = None
    slack_client_secret: str | None = None
    discord_client_id: str | None = None
    discord_client_secret: str | None = None

    def is_enabled(self, platform: str) -> bool:
        if platform == "slack":
            return bool(self.slack_client_id) and bool(self.slack_client_secret)
        if platform == "discord":
            return bool(self.discord_client_id) and bool(self.discord_client_secret)
        return False


@dataclasses.dataclass
class CorsConfig:
    """CORS settings."""

    origins: list[str] = dataclasses.field(default_factory=lambda: ["*"])


@dataclasses.dataclass
class PeopleConfig:
    """Sprint 56 - user-management surface.

    `bootstrap_admin_email` + `bootstrap_admin_password` create the first
    admin when the users table is empty. Both must be set together; if
    either is missing or the table already has rows, bootstrap is a no-op.

    `advanced_auth_enabled` (Sprint 64) gates the SSO + SAML admin
    settings UI. It is **purely a visibility flag** - the SSO/SAML
    runtime routes (`/auth/sso/...`, `/auth/saml/...`) keep working
    regardless, and an org with an already-configured provider still
    surfaces its settings even when the flag is off. Frontend rule:
    show advanced auth settings when
    ``advanced_auth_enabled || sso_configured || saml_configured``.

    `public_base_url` is the absolute URL the dashboard is reachable at;
    invite + password-reset URLs use it. Falls back to the request's
    derived base when unset, but should be set for production.
    """

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None
    advanced_auth_enabled: bool = False
    public_base_url: str | None = None

    @property
    def bootstrap_configured(self) -> bool:
        return bool(self.bootstrap_admin_email) and bool(self.bootstrap_admin_password)


@dataclasses.dataclass
class SMTPConfig:
    """Best-effort outbound email for invites + password resets (Sprint 56).

    SMTP is treated as **configured** when `host` and `from_address` are
    both set. Failures during send are logged but never raise - the
    copy-paste URL returned by the route is always the source of truth.
    """

    host: str | None = None
    port: int = 587
    user: str | None = None
    password: str | None = None
    from_address: str | None = None
    use_tls: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.host) and bool(self.from_address)


@dataclasses.dataclass
class ProviderConfig:
    """Default provider and provider-specific settings."""

    active_provider: str = "ollama"
    active_model_id: str = "llama3.2"
    ollama_base_url: str = "http://localhost:11434"
    # LM Studio's address when it is not http://localhost:1234/v1; unset
    # leaves the provider's default to the factory.
    lmstudio_base_url: str | None = None
    anthropic_api_key_env_var: str = "ANTHROPIC_API_KEY"
    openai_api_key_env_var: str = "OPENAI_API_KEY"
    azure_openai_api_key_env_var: str = "AZURE_OPENAI_API_KEY"
    azure_openai_endpoint: str | None = None
    azure_openai_api_version: str | None = None
    azure_openai_deployment: str | None = None
    # openai_compatible (LM Studio, llama.cpp, vLLM, …). When the env-only
    # fallback path resolves an openai_compatible model with no DB row,
    # these values are used. The dashboard / CLI per-model-config DB row
    # still wins when present.
    openai_compatible_base_url: str | None = None
    openai_compatible_api_key_env_var: str | None = None


def _parse_mcp_servers(env: dict[str, str]) -> list[MCPServerConfig]:
    raw = _env_str(env, "OPSMENDER_MCP_SERVERS_JSON", "[]") or "[]"
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("OPSMENDER_MCP_SERVERS_JSON must contain valid JSON") from exc
    if not isinstance(items, list):
        raise ValueError("OPSMENDER_MCP_SERVERS_JSON must decode to a list")

    servers: list[MCPServerConfig] = []
    for entry in items:
        if not isinstance(entry, dict):
            raise ValueError("Each OPSMENDER_MCP_SERVERS_JSON entry must be an object")
        servers.append(
            MCPServerConfig(
                name=str(entry.get("name", "unnamed")),
                transport=str(entry.get("transport", "stdio")),
                command=entry.get("command"),
                args=entry.get("args"),
                env=entry.get("env") or entry.get("env_vars"),
                url=entry.get("url"),
                token=entry.get("token"),
                inherit_env=bool(entry.get("inherit_env", False)),
            )
        )
    return servers


@dataclasses.dataclass
class AppConfig:
    """Top-level typed configuration container."""

    mcp_servers: list[MCPServerConfig]
    tiers: dict[str, Any]
    logging: dict[str, Any]
    audit: AuditConfig
    approvals: ApprovalConfig
    sessions: SessionOrchestrationConfig
    ingest: IngestConfig
    sla: SLAConfig
    tier0: "Tier0Config"
    app: AppSettings
    db: DatabaseConfig
    auth: AuthConfig
    saml: SAMLConfig
    bot_oauth: BotOAuthConfig
    cors: CorsConfig
    providers: ProviderConfig
    people: PeopleConfig
    smtp: SMTPConfig
    deployment: DeploymentConfig
    env_file: str

    @classmethod
    def load(cls, path: pathlib.Path | str | None = None) -> AppConfig:
        env_path, env = _read_env(path)

        app = AppSettings(
            tier=_env_int(env, "OPSMENDER_TIER", 2),
            log_level=_env_str(env, "OPSMENDER_LOG_LEVEL", "INFO") or "INFO",
            log_file=_env_str(env, "OPSMENDER_LOG_FILE"),
            skill_definition_path=_env_str(
                env,
                "OPSMENDER_SKILL_DEFINITION",
                "./examples/SKILL.md",
            )
            or "./examples/SKILL.md",
            audit_output=_env_str(env, "OPSMENDER_AUDIT_LOG", "./logs/audit.jsonl")
            or "./logs/audit.jsonl",
            frontend_static_dir=_env_str(
                env,
                "OPSMENDER_FRONTEND_STATIC_DIR",
                "./frontend/out",
            )
            or "./frontend/out",
            api_docs_enabled=_env_bool(env, "OPSMENDER_ENABLE_API_DOCS", False),
        )
        audit = AuditConfig(
            output=app.audit_output,
            retention_days=_env_int(env, "AUDIT_RETENTION_DAYS", 90),
            archive_enabled=_env_bool(env, "AUDIT_ARCHIVE_ENABLED", False),
            archive_s3_bucket=_env_str(env, "AUDIT_ARCHIVE_S3_BUCKET"),
            archive_s3_prefix=_env_str(env, "AUDIT_ARCHIVE_S3_PREFIX", "") or "",
            archive_s3_endpoint_url=_env_str(env, "AUDIT_ARCHIVE_S3_ENDPOINT_URL"),
            archive_aws_access_key_id=_env_str(env, "AUDIT_ARCHIVE_AWS_ACCESS_KEY_ID"),
            archive_aws_access_key_secret=_env_str(
                env, "AUDIT_ARCHIVE_AWS_ACCESS_KEY_SECRET"
            ),
        )
        approvals = ApprovalConfig(
            timeout_seconds=_env_int(env, "OPSMENDER_APPROVAL_TIMEOUT_SECONDS", 900)
        )
        sessions = SessionOrchestrationConfig(
            queue_ttl_seconds=_env_int(env, "OPSMENDER_SESSION_QUEUE_TTL_SECONDS", 900),
            approval_hold_ttl_seconds=_env_int(
                env,
                "OPSMENDER_APPROVAL_HOLD_TTL_SECONDS",
                approvals.timeout_seconds,
            ),
            approval_warning_seconds=_env_int(
                env, "OPSMENDER_APPROVAL_EXTENSION_WARNING_SECONDS", 60
            ),
            sweep_interval_seconds=_env_int(
                env, "OPSMENDER_SESSION_QUEUE_SWEEP_SECONDS", 30
            ),
            follow_up_rounds=_env_int(env, "OPSMENDER_SESSION_FOLLOW_UP_ROUNDS", 1),
        )

        ingest = IngestConfig(
            rate_limit=_env_int(env, "OPSMENDER_INGEST_RATE_LIMIT", 60),
            rate_window=_env_int(env, "OPSMENDER_INGEST_RATE_WINDOW", 60),
            max_body_bytes=_env_int(
                env, "OPSMENDER_INGEST_MAX_BODY_BYTES", 1024 * 1024
            ),
        )
        sla = SLAConfig(
            poller_enabled=_env_bool(env, "OPSMENDER_SLA_POLLER_ENABLED", True),
            poll_interval_default=_env_int(
                env, "OPSMENDER_SLA_POLL_INTERVAL_DEFAULT", 300
            ),
        )
        tier0 = Tier0Config(
            max_session_seconds=_env_int(
                env, "OPSMENDER_TIER0_MAX_SESSION_SECONDS", 600
            ),
            max_node_seconds=_env_int(env, "OPSMENDER_TIER0_MAX_NODE_SECONDS", 120),
        )
        deployment = resolve_deployment_config(env)

        return cls(
            mcp_servers=_parse_mcp_servers(env),
            tiers={"default": app.tier},
            logging={"level": app.log_level},
            audit=audit,
            approvals=approvals,
            sessions=sessions,
            ingest=ingest,
            sla=sla,
            tier0=tier0,
            app=app,
            db=DatabaseConfig(
                url=_env_str(env, "OPSMENDER_DATABASE_URL"),
                local_postgres_url=_env_str(
                    env,
                    "OPSMENDER_LOCAL_POSTGRES_URL",
                    DEFAULT_LOCAL_POSTGRES_URL,
                )
                or DEFAULT_LOCAL_POSTGRES_URL,
                sqlite_url=_env_str(
                    env,
                    "OPSMENDER_SQLITE_FALLBACK_URL",
                    DEFAULT_LOCAL_SQLITE_URL,
                )
                or DEFAULT_LOCAL_SQLITE_URL,
            ),
            auth=AuthConfig(
                jwt_secret=_env_str(
                    env,
                    "OPSMENDER_JWT_SECRET",
                    "dev-secret-change-in-production",
                )
                or "dev-secret-change-in-production",
                jwt_algorithm=_env_str(env, "OPSMENDER_JWT_ALGORITHM", "HS256")
                or "HS256",
                jwt_expire_minutes=_env_int(env, "OPSMENDER_JWT_EXPIRE_MINUTES", 10080),
                signin_max_failures=_env_int(env, "OPSMENDER_SIGNIN_MAX_FAILURES", 5),
                signin_max_address_failures=_env_int(
                    env, "OPSMENDER_SIGNIN_MAX_ADDRESS_FAILURES", 100
                ),
                signin_window_seconds=_env_int(
                    env, "OPSMENDER_SIGNIN_WINDOW_SECONDS", 900
                ),
                action_link_ttl_minutes=_env_int(
                    env, "OPSMENDER_ACTION_LINK_TTL_MINUTES", 1440
                ),
            ),
            saml=SAMLConfig(
                sp_cert=_env_str(env, "OPSMENDER_SAML_SP_CERT"),
                sp_key=_env_str(env, "OPSMENDER_SAML_SP_KEY"),
                sp_entity_id=_env_str(env, "OPSMENDER_SAML_SP_ENTITY_ID"),
            ),
            bot_oauth=BotOAuthConfig(
                slack_client_id=_env_str(env, "OPSMENDER_SLACK_OAUTH_CLIENT_ID"),
                slack_client_secret=_env_str(
                    env, "OPSMENDER_SLACK_OAUTH_CLIENT_SECRET"
                ),
                discord_client_id=_env_str(env, "OPSMENDER_DISCORD_OAUTH_CLIENT_ID"),
                discord_client_secret=_env_str(
                    env, "OPSMENDER_DISCORD_OAUTH_CLIENT_SECRET"
                ),
            ),
            cors=CorsConfig(origins=_env_csv(env, "OPSMENDER_CORS_ORIGINS", "*")),
            providers=ProviderConfig(
                active_provider=_env_str(env, "OPSMENDER_MODEL_PROVIDER", "ollama")
                or "ollama",
                active_model_id=_env_str(env, "OPSMENDER_MODEL_ID", "llama3.2")
                or "llama3.2",
                ollama_base_url=_env_str(
                    env, "OLLAMA_BASE_URL", "http://localhost:11434"
                )
                or "http://localhost:11434",
                lmstudio_base_url=_env_str(env, "LMSTUDIO_BASE_URL"),
                azure_openai_endpoint=_env_str(env, "AZURE_OPENAI_ENDPOINT"),
                azure_openai_api_version=_env_str(env, "AZURE_OPENAI_API_VERSION"),
                azure_openai_deployment=_env_str(env, "AZURE_OPENAI_DEPLOYMENT"),
                openai_compatible_base_url=_env_str(
                    env, "OPSMENDER_OPENAI_COMPATIBLE_BASE_URL"
                ),
                openai_compatible_api_key_env_var=_env_str(
                    env, "OPSMENDER_OPENAI_COMPATIBLE_API_KEY_ENV_VAR"
                ),
            ),
            people=PeopleConfig(
                bootstrap_admin_email=_env_str(env, "OPSMENDER_BOOTSTRAP_ADMIN_EMAIL"),
                bootstrap_admin_password=_env_str(
                    env, "OPSMENDER_BOOTSTRAP_ADMIN_PASSWORD"
                ),
                advanced_auth_enabled=_env_bool(
                    env, "OPSMENDER_ADVANCED_AUTH_ENABLED", False
                ),
                public_base_url=_env_str(env, "OPSMENDER_PUBLIC_BASE_URL"),
            ),
            smtp=SMTPConfig(
                host=_env_str(env, "OPSMENDER_SMTP_HOST"),
                port=_env_int(env, "OPSMENDER_SMTP_PORT", 587),
                user=_env_str(env, "OPSMENDER_SMTP_USER"),
                password=_env_str(env, "OPSMENDER_SMTP_PASSWORD"),
                from_address=_env_str(env, "OPSMENDER_SMTP_FROM"),
                use_tls=_env_bool(env, "OPSMENDER_SMTP_USE_TLS", True),
            ),
            deployment=deployment,
            env_file=str(env_path),
        )


Config = AppConfig


MASKED = "[masked]"
# Settings that hold a secret although their name does not say so: the SAML
# private key, half of an access key pair, and an MCP server's environment,
# which is how a server is usually given its credentials.
_SECRET_SETTINGS = frozenset({"sp_key", "archive_aws_access_key_id", "env"})


def mask_url(url: str) -> str:
    """*url* with its user name, password and query replaced by a marker.

    The scheme, host, port and path stay. The credentials end at the last
    "@", as a database driver reads a password that holds "@", "/" or "?".
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    if "@" in rest:
        rest = f"{MASKED}@{rest.rsplit('@', 1)[1]}"
    path, query, _ = rest.partition("?")
    return f"{scheme}://{path}" + (f"?{MASKED}" if query else "")


def _secret_name(name: str) -> bool:
    return name in _SECRET_SETTINGS or _secret_key(name)


def _masked(value: Any, secret: bool) -> Any:
    if isinstance(value, dict):
        return {
            key: _masked(item, secret or _secret_name(key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        items = [_masked(item, secret) for item in value]
        # A command line: the value of a flag named like a secret, given as
        # the next argument (--token x) or after "=" (--api-key=x).
        for i, item in enumerate(value):
            if not isinstance(item, str) or not item.startswith("-"):
                continue
            flag, equals, _ = item.partition("=")
            if not _secret_name(flag.lstrip("-")):
                continue
            if equals:
                items[i] = f"{flag}={MASKED}"
            elif i + 1 < len(items) and isinstance(items[i + 1], str):
                items[i + 1] = MASKED
        return items
    if not isinstance(value, str) or not value:
        return value
    return MASKED if secret else mask_url(value)


def masked_settings(config: AppConfig) -> dict[str, Any]:
    """The settings as JSON-ready data, with no secret in them.

    A set setting whose name says it is a secret (hygiene's rule) or that is
    listed in ``_SECRET_SETTINGS`` reads ``[masked]``; an unset one stays
    unset. Every URL loses its credentials and query (``mask_url``).
    """
    return _masked(dataclasses.asdict(config), False)
