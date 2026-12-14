"""Entry point for the ``opsmender`` command.

Supports subcommands and global options.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import pathlib
import re
import sys

import contextlib
import os
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend.audit.logger import AuditEntry, AuditLogger
from backend.approvals import ApprovalNotAsked, ApprovalService
from backend.approvals.decisions import expired_message
from backend.approvals.service import (
    NOT_SENT,
    SessionStoppedError,
    answer_approval,
    session_end_reason,
    set_waiting_session_status,
)
from backend.config_loader import Config, mask_url, masked_settings, using_env_file
from backend.db.engine import get_engine, get_session_factory, resolve_database_url
from backend.db.models import Organization
from backend.db.models import Session as SessionRow
from backend.db.repos import (
    DEFAULT_CHANGED_MEANWHILE,
    ApprovalRequestRepo,
    MCPServerRepo,
    ModelConfigRepo,
    SessionMessageRepo,
    SessionRepo,
)
from backend.llm import ProviderRegistry
from backend.logging_config import redact_log_text, tail_lines
from backend.mcp.client import call_tool as mcp_call_tool
from backend.mcp.client import connect, list_tools, tool_plan_description
from backend.mcp.pool import MCPServerPool
from backend.services.app_processes import ProcessHeartbeat
from backend.tiers.enforcement import load_skill_for_mcp_server
from backend.tiers.sandbox import build_sandbox_for_session
from backend.workflow.rollback import (
    reconstruct_tool_calls,
    replay_compensating_inverses,
)


def _at_least_one(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {count}")
    return count


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opsmender", description="OpsMender AI CLI")
    parser.add_argument(
        "--config",
        default=None,
        help="Path to environment file (default: .env)",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Show version and exit",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="Validate config and MCP server connectivity")

    # -- serve --------------------------------------------------------------
    serve_parser = sub.add_parser(
        "serve",
        help="Start the HTTP + WebSocket API (and embedded frontend)",
    )
    serve_parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Bind host (default: 0.0.0.0)",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port (default: 8000)",
    )
    serve_parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload (dev only; ignored in a frozen binary)",
    )
    serve_parser.add_argument(
        "--skip-migrations",
        "--no-migrate",
        dest="skip_migrations",
        action="store_true",
        help="Don't initialize or migrate the database before starting the server",
    )

    # -- run ----------------------------------------------------------------
    run_parser = sub.add_parser("run", help="Run an incident response session")
    run_parser.add_argument(
        "--incident",
        required=True,
        help="Incident description (what happened)",
    )
    run_parser.add_argument(
        "--tier",
        type=int,
        default=None,
        help="Override tier level (0-3). Defaults to config value.",
    )
    run_parser.add_argument(
        "--skill-file",
        default="examples/SKILL.md",
        help="Path to SKILL.md file (default: examples/SKILL.md)",
    )
    run_parser.add_argument(
        "--model",
        default=None,
        help="Anthropic model ID (default: claude-sonnet-4-20250514)",
    )
    run_parser.add_argument(
        "--mcp-server",
        default=None,
        help="Name of the MCP server to use (default: first active server in DB/env)",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run with stub LLM and no MCP (offline mode)",
    )
    run_parser.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="Write final state to a JSON file",
    )

    # -- config -------------------------------------------------------------
    config_parser = sub.add_parser("config", help="View or validate configuration")
    config_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output configuration as JSON, secrets and URL credentials masked",
    )
    config_parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate config and skill file, report errors",
    )
    config_parser.add_argument(
        "--skill-file",
        default=None,
        help="Skill file to validate (used with --validate)",
    )
    config_sub = config_parser.add_subparsers(dest="config_command")

    model_parser = config_sub.add_parser(
        "model",
        help="Discover providers or set the default model configuration",
    )
    model_sub = model_parser.add_subparsers(dest="model_command")

    model_list = model_sub.add_parser("list", help="List available provider models")
    model_list.add_argument(
        "--provider",
        choices=[
            "anthropic",
            "openai",
            "azure_openai",
            "bedrock",
            "vertex_ai",
            "ollama",
            "lmstudio",
            "openai_compatible",
            "qwen",
            "deepseek",
            "kimi",
        ],
        default=None,
        help="Filter to one provider",
    )
    model_list.add_argument(
        "--model-id",
        default=None,
        help="Override the probe model ID",
    )
    model_list.add_argument(
        "--api-key-env-var",
        default=None,
        help="Override the API key environment variable used for discovery",
    )
    model_list.add_argument(
        "--base-url",
        default=None,
        help="Override the provider base URL",
    )
    model_list.add_argument(
        "--api-version",
        default=None,
        help="Override the provider API version",
    )
    model_list.add_argument(
        "--region",
        default=None,
        help="Provider region override (required for AWS Bedrock discovery)",
    )
    model_list.add_argument(
        "--profile",
        default=None,
        help="Optional shared AWS profile name for Bedrock discovery",
    )
    model_list.add_argument(
        "--project",
        default=None,
        help="GCP project override (required for Vertex AI discovery)",
    )
    model_list.add_argument(
        "--location",
        default=None,
        help="GCP location override (required for Vertex AI discovery)",
    )
    model_list.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output provider discovery results as JSON",
    )

    model_set = model_sub.add_parser(
        "set",
        help="Validate and save the default model configuration",
    )
    model_set.add_argument(
        "--name",
        default=None,
        help="Config name to create or update (default: provider:model_id)",
    )
    model_set.add_argument(
        "--provider",
        required=True,
        choices=[
            "anthropic",
            "openai",
            "azure_openai",
            "bedrock",
            "vertex_ai",
            "ollama",
            "lmstudio",
            "openai_compatible",
            "qwen",
            "deepseek",
            "kimi",
        ],
        help="LLM provider to configure",
    )
    model_set.add_argument(
        "--model-id",
        required=True,
        help="Model identifier or deployment name",
    )
    model_set.add_argument(
        "--api-key-env-var",
        default=None,
        help="Environment variable containing the provider API key",
    )
    model_set.add_argument(
        "--base-url",
        default=None,
        help="Provider base URL or local runtime endpoint",
    )
    model_set.add_argument(
        "--api-version",
        default=None,
        help="Azure/OpenAI API version override",
    )
    model_set.add_argument(
        "--region",
        default=None,
        help="Provider region (required for AWS Bedrock)",
    )
    model_set.add_argument(
        "--profile",
        default=None,
        help="Optional shared AWS profile name for Bedrock",
    )
    model_set.add_argument(
        "--project",
        default=None,
        help="GCP project (required for Vertex AI)",
    )
    model_set.add_argument(
        "--location",
        default=None,
        help="GCP location (required for Vertex AI)",
    )
    model_set.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Default max_tokens value to persist",
    )
    model_set.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Default temperature value to persist",
    )
    model_set.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output the saved model config as JSON",
    )

    model_bootstrap = model_sub.add_parser(
        "bootstrap",
        help="Bootstrap the first default model config with prompts or flags",
    )
    model_bootstrap.add_argument(
        "--name",
        default=None,
        help="Config name to create or update (default: provider:model_id)",
    )
    model_bootstrap.add_argument(
        "--provider",
        choices=[
            "anthropic",
            "openai",
            "azure_openai",
            "bedrock",
            "vertex_ai",
            "ollama",
            "lmstudio",
            "openai_compatible",
            "qwen",
            "deepseek",
            "kimi",
        ],
        default=None,
        help="LLM provider to configure",
    )
    model_bootstrap.add_argument(
        "--model-id",
        default=None,
        help="Model identifier or deployment name",
    )
    model_bootstrap.add_argument(
        "--api-key-env-var",
        default=None,
        help="Environment variable containing the provider API key",
    )
    model_bootstrap.add_argument(
        "--base-url",
        default=None,
        help="Provider base URL or local runtime endpoint",
    )
    model_bootstrap.add_argument(
        "--api-version",
        default=None,
        help="Azure/OpenAI API version override",
    )
    model_bootstrap.add_argument(
        "--region",
        default=None,
        help="Provider region (required for AWS Bedrock)",
    )
    model_bootstrap.add_argument(
        "--profile",
        default=None,
        help="Optional shared AWS profile name for Bedrock",
    )
    model_bootstrap.add_argument(
        "--project",
        default=None,
        help="GCP project (required for Vertex AI)",
    )
    model_bootstrap.add_argument(
        "--location",
        default=None,
        help="GCP location (required for Vertex AI)",
    )
    model_bootstrap.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Default max_tokens value to persist",
    )
    model_bootstrap.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Default temperature value to persist",
    )
    model_bootstrap.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output the saved model config as JSON",
    )

    # -- audit --------------------------------------------------------------
    audit_parser = sub.add_parser("audit", help="View the audit log")
    audit_parser.add_argument(
        "--last",
        type=int,
        metavar="N",
        default=None,
        help="Show the last N entries (default: show all)",
    )
    audit_parser.add_argument(
        "--session",
        type=str,
        metavar="ID",
        default=None,
        help="Filter entries by session ID",
    )
    audit_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output entries as JSON lines instead of a table",
    )

    # -- approvals ----------------------------------------------------------
    approvals_parser = sub.add_parser(
        "approvals",
        help="List or resolve Tier 1 approval requests",
    )
    approvals_sub = approvals_parser.add_subparsers(dest="approvals_command")

    approvals_list = approvals_sub.add_parser("list", help="List approval requests")
    approvals_list.add_argument(
        "--status",
        default=None,
        choices=["pending", "approved", "rejected", "expired"],
        help="Filter by approval status",
    )
    approvals_list.add_argument(
        "--session",
        type=str,
        metavar="ID",
        default=None,
        help="Filter by session ID",
    )
    approvals_list.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output approval requests as JSON",
    )

    approvals_approve = approvals_sub.add_parser(
        "approve", help="Approve a pending request"
    )
    approvals_approve.add_argument("request_id", help="Approval request ID")
    approvals_approve.add_argument(
        "--user-id",
        default=None,
        help="Resolver user ID to record on the approval",
    )
    approvals_approve.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output the resolved request as JSON",
    )

    approvals_reject = approvals_sub.add_parser(
        "reject", help="Reject a pending request"
    )
    approvals_reject.add_argument("request_id", help="Approval request ID")
    approvals_reject.add_argument(
        "--user-id",
        default=None,
        help="Resolver user ID to record on the approval",
    )
    approvals_reject.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output the resolved request as JSON",
    )

    # -- doctor -------------------------------------------------------------
    doctor_parser = sub.add_parser(
        "doctor",
        help="Production-readiness checks, with the server log's recent "
        "warnings and errors",
    )
    doctor_parser.add_argument(
        "--logs",
        type=_at_least_one,
        metavar="N",
        default=None,
        help="Also print the last N lines of each server log file, masked",
    )

    # -- rotate-secrets -----------------------------------------------------
    rotate_parser = sub.add_parser(
        "rotate-secrets",
        help="Re-encrypt every stored secret from the old secret key to the "
        "current one, in one transaction",
        # "--old-key VALUE" must not pass for "--old-key-env": the value would
        # be read as a variable's name.
        allow_abbrev=False,
    )
    rotate_parser.add_argument(
        "--old-key-env",
        required=True,
        metavar="NAME",
        help="Name of the environment variable that holds the old key's text "
        "(the earlier OPSMENDER_SECRET_KEY, or the earlier OPSMENDER_JWT_SECRET "
        "where no OPSMENDER_SECRET_KEY was set). Never the key itself.",
    )
    rotate_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read and count as a run would, failing the same way, and write nothing",
    )
    rotate_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output the counts as JSON",
    )
    # Its own errors (a missing --old-key-env, "--dry-run=x") quote nothing.
    rotate_parser.error = _refuse_rotate_arguments

    # -- mcp ----------------------------------------------------------------
    mcp_parser = sub.add_parser(
        "mcp",
        help="mcp.json file mirror utilities (Sprint 42 step 7)",
    )
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_command")

    mcp_export = mcp_sub.add_parser(
        "export",
        help="Write the current DB state for an org to mcp.json",
    )
    mcp_export.add_argument(
        "--path",
        default=None,
        help="Output path (default: $OPSMENDER_MCP_CONFIG_PATH or ~/.opsmender/mcp.json)",
    )
    mcp_export.add_argument(
        "--org-id",
        default=None,
        help="Org UUID to export. Defaults to $OPSMENDER_MCP_JSON_ORG_ID or the only org when exactly one exists.",
    )

    mcp_reload = mcp_sub.add_parser(
        "reload",
        help="Apply mcp.json deltas back into the DB (dry-run by default)",
    )
    mcp_reload.add_argument(
        "--path", default=None, help="Input path (same default as export)"
    )
    mcp_reload.add_argument(
        "--org-id", default=None, help="Org UUID (same default as export)"
    )
    mcp_reload.add_argument(
        "--apply",
        action="store_true",
        help="Actually commit the changes. Default is a dry-run that prints the plan.",
    )
    mcp_reload.add_argument(
        "--prune",
        action="store_true",
        help="Also delete DB servers that are not in the file. Default keeps DB-only servers.",
    )

    # -- saml ---------------------------------------------------------------
    saml_parser = sub.add_parser(
        "saml",
        help="SAML SP utilities (Sprint 30)",
    )
    saml_sub = saml_parser.add_subparsers(dest="saml_command")
    saml_keys = saml_sub.add_parser(
        "gen-sp-keys",
        help="Generate a self-signed SP signing keypair (PEM, stdout)",
    )
    saml_keys.add_argument(
        "--cn",
        default="opsmender-sp",
        help="Subject Common Name on the cert (default: opsmender-sp)",
    )
    saml_keys.add_argument(
        "--days",
        type=int,
        default=3650,
        help="Cert validity in days (default: 3650 = 10y)",
    )

    return parser


def _refuse_rotate_arguments(_message: str = "") -> None:
    """argparse's error for ``rotate-secrets``, without argparse's message:
    it quotes what it could not read, which may be the old key."""
    sys.stderr.write(
        "usage: opsmender rotate-secrets --old-key-env NAME [--dry-run] [--json]\n"
        "opsmender rotate-secrets: error: the arguments could not be read; "
        "they are not repeated here, as one may be a key. --old-key-env takes "
        "the name of a variable that holds the old key, never the key.\n"
    )
    sys.exit(2)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    # parse_args, except that rotate-secrets does not echo what it rejects.
    parser = _build_parser()
    args, extras = parser.parse_known_args(argv)
    if extras:
        if args.command == "rotate-secrets":
            _refuse_rotate_arguments()
        parser.error(f"unrecognized arguments: {' '.join(extras)}")
    return args


# -- check subcommand --------------------------------------------------------


async def _check_server(
    server_cfg, timeout: float = 10.0, *, pool=None, org_id=None
) -> tuple[str, bool, str]:
    """Try to connect to one MCP server and list its tools.

    With *org_id*, the server is a workspace server and opens through
    *pool*, as a session opens it.

    Returns (server_name, success, detail_message).
    """
    try:
        async with (
            connect(server_cfg)
            if org_id is None
            else pool.connect(org_id, server_cfg.name)
        ) as session:
            tools = await list_tools(session)
            tool_names = [t.name for t in tools]
            return (
                server_cfg.name,
                True,
                f"{len(tools)} tools: {', '.join(tool_names) if tool_names else '(none)'}",
            )
    except Exception as exc:
        return server_cfg.name, False, str(exc)


async def _run_check(cfg: Config) -> int:
    """Validate config and test connectivity to the MCP servers `run` uses.

    These are the active servers of the instance's workspace, resolved
    through :class:`MCPServerPool` as `opsmender run` resolves them (M1-183).
    The environment's servers are checked instead when the workspace has
    none, or when there is no reachable database or no workspace.
    """
    session_factory = None
    engine = None
    try:
        engine = get_engine(_database_url(cfg))
        session_factory = get_session_factory(engine)
    except Exception:
        session_factory = None

    pool = MCPServerPool(session_factory, env_fallback=cfg.mcp_servers)
    try:
        # The workspace, looked up as `run` looks it up.
        org_id: uuid.UUID | None = None
        if session_factory is not None:
            try:
                async with session_factory() as db:
                    org = (
                        await db.execute(
                            select(Organization)
                            .order_by(Organization.created_at)
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    org_id = org.id if org is not None else None
            except Exception:
                org_id = None
        servers = await pool.list_servers(org_id, active_only=True)
        # Left out of the list, as `run` leaves them out, but named (M1-211).
        unreadable = await pool.unreadable_servers(org_id, active_only=True)
        if not servers:
            servers = await pool.list_servers(None, active_only=True)
        environment = await pool.list_servers(None, active_only=True)
        cannot = f", {len(unreadable)} that cannot be read" if unreadable else ""
        print(f"Config OK: {len(servers)} MCP server(s) available{cannot}\n")

        if not servers and not unreadable:
            print(
                "No MCP servers configured. Add one from the dashboard "
                "(/dashboard/config) or seed OPSMENDER_MCP_SERVERS_JSON in your .env "
                "as a fallback."
            )
            return 0

        all_ok = True
        for server in servers:
            # A workspace server opens through the pool, which adds a stored
            # OAuth token, as in `run`; an environment server as configured.
            server_org = None if any(server is env for env in environment) else org_id
            name, ok, detail = await _check_server(server, pool=pool, org_id=server_org)
            status = "OK" if ok else "FAIL"
            print(f"  [{status}] {name} ({server.transport}): {detail}")
            if not ok:
                all_ok = False
        from backend.db.models import UnreadableMCPSecret

        for name, transport, detail in unreadable:
            print(f"  [FAIL] {name} ({transport}): {detail}")
            print(f"         {UnreadableMCPSecret.REMEDY}")
            all_ok = False

        print()
        if all_ok:
            print("All servers reachable.")
        else:
            print("Some servers failed. Check config and server availability.")
        return 0 if all_ok else 1
    finally:
        if engine is not None:
            await engine.dispose()


# -- audit subcommand --------------------------------------------------------


def _format_entry(entry: AuditEntry) -> str:
    """Format a single audit entry as a human-readable line."""
    ts = entry.timestamp[:19].replace("T", " ")  # trim to seconds
    status = "PASS" if entry.permitted else "FAIL"
    etype = entry.entry_type.value
    tool = entry.tool_name or "-"
    duration = f"{entry.duration_ms}ms" if entry.duration_ms is not None else "-"
    reason = ""
    if entry.block_reason:
        reason = f"  reason={entry.block_reason}"
    return f"{ts}  [{status}] {etype:<20s}  tier={entry.tier}  tool={tool}  dur={duration}  session={entry.session_id[:12]}{reason}"


def _run_audit(cfg: Config, args: argparse.Namespace) -> int:
    """Display audit log entries."""
    log_path = pathlib.Path(cfg.audit.output)
    if not log_path.is_file():
        print(f"Audit log not found: {log_path}")
        print("No audit entries recorded yet.")
        return 0

    logger = AuditLogger(log_path)

    # Apply filters
    if args.session:
        entries = logger.read_by_session(args.session)
    elif args.last:
        entries = logger.read_last(args.last)
    else:
        entries = logger.read_all()

    if not entries:
        print("No audit entries found.")
        return 0

    if args.json_output:
        for entry in entries:
            print(json.dumps(entry.to_dict(), default=str))
    else:
        print(f"Audit log: {log_path} ({len(entries)} entries)\n")
        for entry in entries:
            print(_format_entry(entry))
        print()

    return 0


def _database_url(cfg: Config) -> str:
    return resolve_database_url(cfg.db)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _approval_to_dict(request) -> dict[str, object]:
    return {
        "id": str(request.id),
        "session_id": str(request.session_id),
        "action": request.action,
        "justification": request.justification,
        "evidence": getattr(request, "evidence", None),
        "status": request.status,
        "requested_at": request.requested_at.isoformat(),
        "resolved_at": request.resolved_at.isoformat() if request.resolved_at else None,
        "resolved_by": str(request.resolved_by) if request.resolved_by else None,
        "expires_at": _as_utc(request.expires_at).isoformat(),
    }


def _format_approval(request) -> str:
    expires = _as_utc(request.expires_at).isoformat(timespec="seconds")
    line = (
        f"{str(request.id)[:12]}  status={request.status:<8s}  "
        f"session={str(request.session_id)[:12]}  expires={expires}  "
        f"tool={request.action.get('tool_name', '?')}"
    )
    # A request of a later planning round was planned from what the session's
    # tools returned (M1-166); --json shows the calls behind it.
    evidence = getattr(request, "evidence", None) or {}
    if evidence.get("source") == "tool_results":
        line += f"  from=tool_results  calls={len(evidence.get('calls') or [])}"
    return line


def _model_config_to_dict(config) -> dict[str, object]:
    return {
        "id": str(config.id),
        "name": config.name,
        "provider": config.provider,
        "model_id": config.model_id,
        "api_key_env_var": config.api_key_env_var,
        "base_url": config.base_url,
        "api_version": config.api_version,
        "provider_meta": config.provider_meta,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "is_default": config.is_default,
        "created_at": config.created_at.isoformat(),
    }


def _format_provider_models(item: dict[str, object]) -> str:
    models = item.get("models") or []
    model_text = ", ".join(str(model) for model in models[:8]) if models else "(none)"
    if len(models) > 8:
        model_text = f"{model_text}, ..."
    status = "available" if item.get("available") else "unavailable"
    detail = (
        model_text if item.get("available") else item.get("error") or "unknown error"
    )
    return f"{item['provider']:<13s} {status:<11s} {detail}"


def _format_model_config(config) -> str:
    default = " default" if config.is_default else ""
    provider_meta = config.provider_meta or {}
    detail = ""
    if config.provider == "bedrock":
        region = provider_meta.get("region")
        profile = provider_meta.get("profile")
        if region:
            detail += f"  region={region}"
        if profile:
            detail += f"  profile={profile}"
    if config.provider == "vertex_ai":
        project = provider_meta.get("project")
        location = provider_meta.get("location")
        if project:
            detail += f"  project={project}"
        if location:
            detail += f"  location={location}"
    return (
        f"{config.name}  provider={config.provider}  model={config.model_id}"
        f"{detail}"
        f"{default}"
    )


def _warnings_to_dict(warnings) -> list[dict[str, str]]:
    return [{"code": warning.code, "message": warning.message} for warning in warnings]


def _print_model_validation_warnings(warnings) -> None:
    for warning in warnings:
        print(f"Warning: {warning.message}", file=sys.stderr)


def _prompt_value(prompt: str, *, default: str | None = None) -> str:
    suffix = "" if default in (None, "") else f" [{default}]"
    raw = input(f"{prompt}{suffix}: ").strip()
    if raw:
        return raw
    return default or ""


def _provider_meta_from_args(args: argparse.Namespace) -> dict[str, str] | None:
    meta = {
        key: value
        for key, value in {
            "region": getattr(args, "region", None),
            "profile": getattr(args, "profile", None),
            "project": getattr(args, "project", None),
            "location": getattr(args, "location", None),
        }.items()
        if isinstance(value, str) and value.strip()
    }
    return meta or None


def _bootstrap_model_args(
    args: argparse.Namespace,
    registry: ProviderRegistry,
) -> argparse.Namespace:
    provider = args.provider or _prompt_value(
        "Provider (anthropic/openai/azure_openai/bedrock/vertex_ai/ollama/"
        "lmstudio/openai_compatible/qwen/deepseek/kimi)",
        default="openai",
    )
    spec = registry.get_spec(provider)

    model_id = args.model_id or _prompt_value(
        "Model ID or deployment name",
        default=spec.default_model_id,
    )
    api_key_env_var = args.api_key_env_var
    if spec.requires_api_key:
        api_key_env_var = api_key_env_var or _prompt_value(
            "API key env var reference",
            default=spec.default_api_key_env_var,
        )
    base_url = args.base_url
    if spec.requires_base_url:
        base_url = base_url or _prompt_value("Base URL")
    api_version = args.api_version
    if spec.requires_api_version:
        api_version = api_version or _prompt_value("API version")
    region = args.region
    if provider == "bedrock":
        region = region or _prompt_value("AWS region", default="us-east-1")
    profile = args.profile
    if provider == "bedrock" and profile is None:
        profile = _prompt_value("AWS profile name (optional)", default="")
    project = args.project
    if provider == "vertex_ai":
        project = project or _prompt_value("GCP project ID")
    location = args.location
    if provider == "vertex_ai":
        location = location or _prompt_value("GCP location", default="us-central1")

    args.provider = provider
    args.model_id = model_id
    args.api_key_env_var = api_key_env_var or None
    args.base_url = base_url or None
    args.api_version = api_version or None
    args.region = region or None
    args.profile = profile or None
    args.project = project or None
    args.location = location or None
    args.name = args.name or f"{provider}:{model_id}"
    return args


# How often a CLI Tier 1 run reads its session row for a dashboard Stop.
STOP_POLL_SECONDS = 2.0


# Statuses a person (or the app's restart) set by ending the session.
_SESSION_ENDED = ("stopped", "cancelled")


STOPPED_MESSAGE = (
    "The session was stopped (from the dashboard, or by the app's restart); "
    "nothing more was asked or sent."
)
INTERRUPTED_MESSAGE = (
    "The run was interrupted in the terminal; its pending approvals expired."
)
# Why a run interrupted in the terminal (Ctrl-C) may no longer act.
INTERRUPTED = "the run was interrupted in the terminal"


async def _to_its_end(coro):
    """Await *coro* to its end, then pass on a cancellation that came
    meanwhile. The first Ctrl-C cancels the run's task, and on SQLite a query
    cut off midway keeps its lock, so the run's own close could not commit
    after it (M1-105)."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class _SessionStopWatch:
    """Ends a CLI Tier 1 run when its session is stopped or overridden.

    The run's session row lives in the workspace, so the dashboard's Stop marks
    it stopped and expires its pending approvals, and its Override moves it to
    another tier for the app to run, but neither can cancel this process
    (M1-105). The run reads the row before the graph starts, before and after
    every approval wait, before every tool call and every
    ``STOP_POLL_SECONDS`` while the model works. Once a read finds the row
    stopped or at another tier, nothing more is asked or sent: an approval is
    not asked and its action is blocked, a tool call is recorded as not sent,
    and the next model request is refused, which ends the graph. A tool call
    or a model request already in flight is never cut off; it completes. The
    graph's state is kept after every step, so the record of a stopped run is
    the graph's own, as a finished run's is. The app leaves the row while
    this process writes its heartbeat; a row the app stopped because the
    heartbeat stopped coming (M1-270) is honoured the same way. Ctrl-C ends
    the run the same way without a read, and the graph is cancelled only
    once the run's row is closed (``halt``)."""

    def __init__(
        self, session_factory, org_id: uuid.UUID, session_id: str, tier: int
    ) -> None:
        self._factory = session_factory
        self._org_id = org_id
        self._session_id = uuid.UUID(session_id)
        self._tier = tier
        # Why the run may no longer act ("the session was stopped", "the
        # session was overridden to Tier 2"), once a read found it.
        self.ended: str | None = None
        self._task: asyncio.Future | None = None
        # The calls this run held back, as (tool name, error), so the
        # printout tells them from a call a server answered with an error.
        self.held_back: list[tuple[str, str]] = []

    @property
    def stopped(self) -> bool:
        return self.ended is not None

    def message(self) -> str:
        if self.ended is not None and "overridden" in self.ended:
            return (
                f"{self.ended[0].upper()}{self.ended[1:]} from the dashboard, and "
                "the app runs it from here; nothing more was asked or sent."
            )
        return STOPPED_MESSAGE

    async def is_stopped(self) -> bool:
        if self.ended is not None:
            return True
        try:
            row = await _to_its_end(self._read_row())
        except Exception:
            return False
        # A Ctrl-C may have ended the run while the row was read.
        if self.ended is None:
            self.ended = session_end_reason(row, self._tier)
        return self.stopped

    async def _read_row(self):
        async with self._factory() as db:
            return await SessionRepo.get_by_id(db, self._org_id, self._session_id)

    def interrupt(self) -> None:
        """Ctrl-C: nothing more is asked or sent from here."""
        if self.ended is None:
            self.ended = INTERRUPTED

    async def halt(self) -> None:
        """Cancel the graph of an interrupted run, once its row is closed."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def approvals(self, inner):
        watch = self

        class _StopAwareApprovals:
            async def request_and_wait(self, **kwargs):
                # Once stopped nobody is asked: the gate or the workflow blocks
                # the action and goes on, so nothing the node recorded is lost.
                # The service checks again as it writes, for a Stop that lands
                # in between.
                if await watch.is_stopped():
                    raise ApprovalNotAsked(f"{watch.ended}; the approval was not asked")
                try:
                    return await inner.request_and_wait(**kwargs)
                finally:
                    # Keep the flag current for the model, after the wait and
                    # when the service found the session ended as it wrote the
                    # request; an approval granted as the session stopped is
                    # refused at its tool call.
                    await watch.is_stopped()

        return _StopAwareApprovals()

    def llm(self, inner):
        """The model, refusing a new request once the run is stopped. The
        flag is read, not the row: the poll and the checks keep it current,
        and the model is called from a worker thread."""
        watch = self

        class _StopAwareLLM:
            def __getattr__(self, name):
                return getattr(inner, name)

            def invoke(self, prompt):
                if watch.stopped:
                    raise SessionStoppedError(f"{watch.ended}; the model was not asked")
                return inner.invoke(prompt)

        return _StopAwareLLM()

    def tool_caller(self, inner):
        async def call(session, tool_name, params):
            # audited_tool_call records this as the call's end, so the audit
            # log pairs the start with a "not sent" end.
            if await self.is_stopped():
                held_back = f"{self.ended}; {NOT_SENT}"
                self.held_back.append((tool_name, held_back))
                raise SessionStoppedError(held_back)
            return await inner(session, tool_name, params)

        return call

    async def run(self, graph, initial_state: dict) -> dict:
        """The graph's result, its status set to stopped when the session was
        stopped or overridden.

        The graph's state is kept after every step. When the stop ends the
        graph, the result is the last state it reached: its tool calls are the
        execute node's records (parameters kept, output redacted, a call the
        server rejected shown as failed), as in a finished run. The poll only
        refreshes the stopped flag; the run ends at its next approval, tool
        call or model request, and a stop that lands after the last of those
        is found by the final read. So the run never reports a stopped session
        as completed or failed, and nothing is cut off. A cancellation (Ctrl-C)
        ends the run without a read; the graph keeps running until ``halt``,
        so none of its queries is cut off before the run's row is closed."""
        latest = {"state": initial_state}

        async def follow():
            # A stop during setup (the model, the MCP connection) is read
            # before the first model request.
            if await self.is_stopped():
                return latest["state"]
            async for state in graph.astream(initial_state, stream_mode="values"):
                latest["state"] = state
            return latest["state"]

        task = asyncio.ensure_future(follow())
        self._task = task
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=STOP_POLL_SECONDS)
                if done:
                    break
                await self.is_stopped()
        except asyncio.CancelledError:
            self.interrupt()
            raise
        try:
            result = await task
        except Exception:
            if not await self.is_stopped():
                raise
            result = latest["state"]
        if await self.is_stopped():
            result = {
                **result,
                "status": "stopped",
                "summary": result.get("summary") or self.message(),
            }
        return result


async def _close_cli_session(
    session_factory,
    org_id,
    session_id: str,
    *,
    tier: int,
    status: str,
    summary: str | None,
) -> None:
    """Close the CLI's Tier 1 session row under the workspace and expire its
    pending approvals, so nothing is left for a person to approve that no run
    would act on. A row a person (or the app's restart) already ended, or one
    an Override gave to the app, is left alone: the update skips a stopped or
    cancelled row and one at another tier, so it never overwrites the
    dashboard's Stop or the app's run. A Ctrl-C during the close lets it
    finish first."""
    if session_factory is None or org_id is None:
        return

    async def close() -> None:
        async with session_factory() as db:
            closed = await db.execute(
                update(SessionRow)
                .where(SessionRow.org_id == org_id)
                .where(SessionRow.id == uuid.UUID(session_id))
                .where(SessionRow.status.notin_(_SESSION_ENDED))
                .where(SessionRow.tier == tier)
                .values(
                    status=status, summary=summary, ended_at=datetime.now(timezone.utc)
                )
            )
            if closed.rowcount:
                for pending in await ApprovalRequestRepo.list_pending(
                    db, org_id, session_id=uuid.UUID(session_id)
                ):
                    await ApprovalRequestRepo.resolve(
                        db, org_id, pending.id, status="expired"
                    )
            await db.commit()

    try:
        await _to_its_end(close())
    except Exception:
        pass  # DB may not have tables (e.g. local SQLite without migrations)


async def _workspace_skill(session_factory, org_id, server_name: str):
    """The skill the workspace gave *server_name*: its own, or the
    workspace's global skill, as a dashboard session uses; None when the
    workspace has neither."""
    async with session_factory() as db:
        row = await MCPServerRepo.get_by_name(db, org_id, server_name)
        return await load_skill_for_mcp_server(
            db, org_id, None if row is None else row.id
        )


async def _resolve_cli_org(db) -> uuid.UUID:
    result = await db.execute(
        select(Organization).order_by(Organization.created_at).limit(1)
    )
    org = result.scalar_one_or_none()
    if org:
        return org.id
    return uuid.UUID("00000000-0000-0000-0000-000000000000")


async def _persist_model_config(cfg: Config, args: argparse.Namespace):
    registry = ProviderRegistry()
    validation = registry.validate_model_config(
        provider=args.provider,
        model_id=args.model_id,
        api_key_env_var=args.api_key_env_var,
        base_url=args.base_url,
        api_version=args.api_version,
        provider_meta=_provider_meta_from_args(args),
        allow_unverified=True,
    )

    engine = get_engine(_database_url(cfg))
    factory = get_session_factory(engine)
    try:
        async with factory() as db:
            name = args.name or f"{args.provider}:{args.model_id}"
            org_id = await _resolve_cli_org(db)
            saved = await ModelConfigRepo.upsert(
                db,
                org_id,
                name=name,
                provider=args.provider,
                model_id=args.model_id,
                api_key_env_var=args.api_key_env_var,
                base_url=args.base_url,
                api_version=args.api_version,
                provider_meta=_provider_meta_from_args(args),
                max_tokens=args.max_tokens,
                temperature=args.temperature,
            )
            await ModelConfigRepo.set_default(db, org_id, saved.id)
            await db.commit()
            refreshed = await ModelConfigRepo.get_by_id(db, org_id, saved.id)
            if refreshed is None:
                raise RuntimeError("Saved model config could not be reloaded.")
            await db.refresh(refreshed)
            return refreshed, validation.warnings
    finally:
        await engine.dispose()


async def _run_approvals(cfg: Config, args: argparse.Namespace) -> int:
    if not args.approvals_command:
        print("Usage: opsmender approvals {list,approve,reject} ...", file=sys.stderr)
        return 1

    engine = get_engine(_database_url(cfg))
    factory = get_session_factory(engine)

    try:
        async with factory() as db:
            if args.approvals_command == "list":
                session_id = uuid.UUID(args.session) if args.session else None
                org_id = await _resolve_cli_org(db)
                items = await ApprovalRequestRepo.list(
                    db,
                    org_id,
                    status=args.status,
                    session_id=session_id,
                )
                if args.json_output:
                    print(
                        json.dumps(
                            [_approval_to_dict(item) for item in items], indent=2
                        )
                    )
                elif not items:
                    print("No approval requests found.")
                else:
                    for item in items:
                        print(_format_approval(item))
                return 0

            request_id = uuid.UUID(args.request_id)
            resolved_by = uuid.UUID(args.user_id) if args.user_id else None
            decision = "approved" if args.approvals_command == "approve" else "rejected"
            org_id = await _resolve_cli_org(db)
            request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
            if request is None:
                print(f"Approval request not found: {request_id}", file=sys.stderr)
                return 1
            # As decide() does: a request no longer pending is refused, even
            # past its expiry, and one whose session a person stopped or
            # cancelled expires unanswered. The session's status is written
            # only while it awaits approval (M1-135).
            if request.status != "pending":
                print(
                    f"Approval request is already {request.status}: {request_id}",
                    file=sys.stderr,
                )
                return 1
            now = datetime.now(timezone.utc)
            if now >= _as_utc(request.expires_at):
                if await ApprovalRequestRepo.resolve(
                    db, org_id, request_id, status="expired"
                ):
                    await set_waiting_session_status(
                        db,
                        org_id,
                        request.session_id,
                        status="timed_out",
                        ended_at=now,
                    )
                await db.commit()
                print(
                    f"Approval request expired before it could be resolved: {request_id}",
                    file=sys.stderr,
                )
                return 1

            updated, ended = await answer_approval(
                db, org_id, request, status=decision, resolved_by=resolved_by
            )
            if ended is not None:
                await db.commit()
                print(f"{expired_message(ended)}: {request_id}", file=sys.stderr)
                return 1
            if not updated:
                # Read again what won the race, not the status read above.
                db.expire(request)
                request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
                if request is None:
                    print(f"Approval request not found: {request_id}", file=sys.stderr)
                    return 1
                print(
                    f"Approval request is already {request.status}: {request_id}",
                    file=sys.stderr,
                )
                return 1

            request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
            if request is None:
                print(f"Approval request not found: {request_id}", file=sys.stderr)
                return 1

            await set_waiting_session_status(
                db, org_id, request.session_id, status="active"
            )
            await db.commit()
            await db.refresh(request)

            if args.json_output:
                print(json.dumps(_approval_to_dict(request), indent=2))
            else:
                print(_format_approval(request))
            return 0
    except ValueError as exc:
        print(f"Invalid UUID: {exc}", file=sys.stderr)
        return 1
    except (OSError, SQLAlchemyError) as exc:
        print(
            "Approval command failed: database unavailable. "
            "Set OPSMENDER_DATABASE_URL or use the local DB fallback for approval commands. "
            f"Details: {exc}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(f"Approval command failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


# -- config subcommand -------------------------------------------------------


def _run_config(cfg: Config, args: argparse.Namespace) -> int:
    """Display or validate the current configuration."""
    if getattr(args, "config_command", None) == "model":
        return asyncio.run(_run_config_model(cfg, args))

    if args.json_output:
        print(json.dumps(masked_settings(cfg), indent=2))
        return 0

    if args.validate:
        return _validate_config(cfg, args)

    # Default: human-readable summary
    print(f"Env file:     {args.config or '.env'}")
    print(f"Tier:        {cfg.tiers.get('default', '(not set)')}")
    print(f"Log level:   {cfg.logging.get('level', '(not set)')}")
    print(f"Audit log:   {cfg.audit.output}")
    print(f"MCP servers: {len(cfg.mcp_servers)}")
    for s in cfg.mcp_servers:
        detail = s.command if s.transport == "stdio" else mask_url(s.url)
        print(f"  - {s.name} ({s.transport}) -> {detail}")
    if not cfg.mcp_servers:
        print("  (none configured)")
    return 0


def _validate_config(cfg: Config, args: argparse.Namespace) -> int:
    """Validate config and optionally a skill file. Return 0 if valid."""
    errors: list[str] = []

    # Tier validation
    default_tier = cfg.tiers.get("default")
    if default_tier not in (0, 1, 2, 3):
        errors.append(f"tiers.default must be 0-3, got {default_tier}")

    # Audit path writable check
    audit_path = pathlib.Path(cfg.audit.output)
    audit_dir = audit_path.parent
    if audit_dir.exists() and not os.access(audit_dir, os.W_OK):
        errors.append(f"Audit directory not writable: {audit_dir}")

    # MCP server configs
    for s in cfg.mcp_servers:
        if s.transport == "stdio" and not s.command:
            errors.append(f"MCP server '{s.name}': stdio requires 'command'")
        if s.transport in ("sse", "http") and not s.url:
            errors.append(f"MCP server '{s.name}': {s.transport} requires 'url'")

    # Skill file validation (optional)
    skill_path = args.skill_file
    if skill_path:
        from backend.skills.parser import load as load_skill_def

        p = pathlib.Path(skill_path)
        if not p.is_file():
            errors.append(f"Skill file not found: {p}")
        else:
            try:
                skill_def = load_skill_def(p)
                print(f"Skill file:  {p} ({len(skill_def.operations)} operations)")
            except Exception as exc:
                errors.append(f"Skill file parse error: {exc}")

    if errors:
        print("Validation FAILED:\n")
        for err in errors:
            print(f"  x {err}")
        return 1

    print("Validation OK. The configuration is valid.")
    return 0


async def _run_config_model(cfg: Config, args: argparse.Namespace) -> int:
    if not args.model_command:
        print("Usage: opsmender config model {list,set,bootstrap} ...", file=sys.stderr)
        return 1

    registry = ProviderRegistry()

    if args.model_command == "list":
        try:
            items = registry.discover_models(
                provider=args.provider,
                model_id=args.model_id,
                api_key_env_var=args.api_key_env_var,
                base_url=args.base_url,
                api_version=args.api_version,
                provider_meta=_provider_meta_from_args(args),
            )
        except ValueError as exc:
            print(f"Model discovery failed: {exc}", file=sys.stderr)
            return 1

        if args.json_output:
            print(json.dumps({"items": items, "total": len(items)}, indent=2))
        elif not items:
            print("No providers found.")
        else:
            for item in items:
                print(_format_provider_models(item))
        return 0

    try:
        if args.model_command == "bootstrap":
            args = _bootstrap_model_args(args, registry)
        saved, warnings = await _persist_model_config(cfg, args)
    except ValueError as exc:
        print(f"Model config validation failed: {exc}", file=sys.stderr)
        return 1
    except IntegrityError:
        # The one-default index refused the choice (M1-220); nothing was saved.
        print(
            f"Model config command failed: {DEFAULT_CHANGED_MEANWHILE}", file=sys.stderr
        )
        return 1
    except (OSError, SQLAlchemyError, RuntimeError) as exc:
        print(
            "Model config command failed: database unavailable. "
            "Set OPSMENDER_DATABASE_URL or use the local DB fallback for model config commands. "
            f"Details: {exc}",
            file=sys.stderr,
        )
        return 1

    if args.json_output:
        print(
            json.dumps(
                {
                    "config": _model_config_to_dict(saved),
                    "warnings": _warnings_to_dict(warnings),
                },
                indent=2,
            )
        )
    else:
        print(_format_model_config(saved))
        _print_model_validation_warnings(warnings)
    return 0


# -- run subcommand ----------------------------------------------------------


async def _run_incident(cfg: Config, args: argparse.Namespace) -> int:
    """Execute a full incident response session."""
    from backend.agent.graph import build_graph
    from backend.agent.llm import AnthropicLLM, StubLLM
    from backend.skills.parser import load as load_skill_def

    # 1. Load skill definition
    skill_path = pathlib.Path(args.skill_file)
    if not skill_path.is_file():
        print(f"Skill file not found: {skill_path}", file=sys.stderr)
        return 1
    skill_def = load_skill_def(skill_path)
    # The skill the saved state names: this file, or the workspace's skill
    # when that governs the run instead (M1-105).
    skill_source = str(skill_path)

    # 2. Determine tier
    tier = args.tier if args.tier is not None else cfg.tiers.get("default", 2)
    if tier not in (0, 1, 2, 3):
        print(f"Invalid tier: {tier}. Must be 0-3.", file=sys.stderr)
        return 1

    # 3. Session setup
    session_id = str(uuid.uuid4())
    audit_logger = AuditLogger(cfg.audit.output)
    db_engine = None
    session_factory = None
    approval_service = None
    # A Tier 1 run's own process, recorded with its session row (M1-270).
    heartbeat: ProcessHeartbeat | None = None
    created: list[str] = []

    async def close_database() -> None:
        # The process's row goes before the engine, once it was written with
        # the session's.
        if heartbeat is not None and created:
            await _to_its_end(heartbeat.stop())
        if db_engine is not None:
            await db_engine.dispose()

    # The MCP pool needs a session factory.  Create one eagerly so the pool
    # can resolve DB-backed servers even when tier != 1.
    try:
        db_engine = get_engine(_database_url(cfg))
        session_factory = get_session_factory(db_engine)
    except Exception:
        db_engine = None
        session_factory = None

    # The workspace the session, its approvals and the server lookup belong
    # to (M1-105): the single organization of this instance, when the
    # database answers. A dry run outside Tier 1 opens no server and writes
    # no row, so it does not ask.
    org_id: uuid.UUID | None = None
    if session_factory is not None and (tier == 1 or not args.dry_run):
        try:
            async with session_factory() as db:
                # Only a workspace that exists: on a fresh SQLite database the
                # organization is created by the first `opsmender serve`, and a
                # session written under a placeholder id would be lost to it.
                org = (
                    await db.execute(
                        select(Organization).order_by(Organization.created_at).limit(1)
                    )
                ).scalar_one_or_none()
                org_id = org.id if org is not None else None
        except Exception:
            org_id = None

    if tier == 1:
        if session_factory is None or org_id is None:
            if db_engine is not None:
                await db_engine.dispose()
            print(
                "Tier 1 approval flow requires a reachable database with a "
                "workspace (start `opsmender serve` once to create it).",
                file=sys.stderr,
            )
            return 1
        heartbeat = ProcessHeartbeat(session_factory, kind="cli")

        async def open_row() -> None:
            async with session_factory() as db:
                # This process is recorded with the session, so the app
                # leaves the session while the run writes its heartbeat and
                # releases it once the run's process is gone (M1-270).
                await heartbeat.write(db)
                row = await SessionRepo.create(
                    db,
                    org_id,
                    tier=tier,
                    model_provider="stub" if args.dry_run else "anthropic",
                    model_id=args.model or "claude-sonnet-4-20250514",
                    runner_id=heartbeat.id,
                )
                row_id = str(row.id)
                # The incident is the session's briefing, as for a session the
                # dashboard starts without an incident: the session page shows
                # what the run is about, and the app's run after an Override
                # works on it (M1-105).
                await SessionMessageRepo.create(
                    db,
                    org_id,
                    session_id=row.id,
                    role="user",
                    content=args.incident,
                    node_context="initial_briefing",
                )
                await db.commit()
            created.append(row_id)

        try:
            await _to_its_end(open_row())
            heartbeat.keep_fresh()
            session_id = created[0]
            approval_service = ApprovalService(
                session_factory,
                org_id=org_id,
                timeout_seconds=cfg.approvals.timeout_seconds,
                # The run drives the row at this tier; after an Override the
                # service neither asks nor writes it (M1-105).
                session_tier=tier,
            )
        except asyncio.CancelledError:
            # Ctrl-C as the row was written: it is closed as interrupted.
            if created:
                await _close_cli_session(
                    session_factory,
                    org_id,
                    created[0],
                    tier=tier,
                    status="stopped",
                    summary=INTERRUPTED_MESSAGE,
                )
            await close_database()
            raise
        except Exception as exc:
            await close_database()
            print(
                "Tier 1 approval flow requires a reachable database. "
                f"Connection/setup failed: {exc}",
                file=sys.stderr,
            )
            return 1

    # 4. Create LLM
    if args.dry_run:
        llm = StubLLM()
        print("Dry-run mode: using stub LLM (no API calls)")
    else:
        model_kwargs = {}
        if args.model:
            model_kwargs["model"] = args.model
        try:
            llm = AnthropicLLM(**model_kwargs)
        except (ImportError, EnvironmentError) as exc:
            if tier == 1:
                await _close_cli_session(
                    session_factory,
                    org_id,
                    session_id,
                    tier=tier,
                    status="failed",
                    summary=f"LLM setup failed: {exc}",
                )
            await close_database()
            print(f"LLM setup failed: {exc}", file=sys.stderr)
            return 1

    print(f"Session:  {session_id}")
    print(f"Tier:     {tier}")
    print(f"Skill:    {skill_path}")
    print(f"Incident: {args.incident}")
    print()

    # 5. Connect to MCP server(s) if available.  We resolve through the
    # MCPServerPool so DB-backed servers and `.env` fallbacks both work.
    mcp_session = None
    tier0_sandbox = None
    plan_tool_names: list[str] | None = None
    plan_tool_descriptions: dict[str, str] | None = None
    mcp_ctx = contextlib.AsyncExitStack()
    stop_watch = None
    # How far the run got: its session start is in the audit log, and its own
    # end (the session end and the close) has begun. An interruption or a
    # failure after that leaves the run's end as it is.
    started = False
    finishing = False

    try:
        await mcp_ctx.__aenter__()

        if not args.dry_run:
            pool = MCPServerPool(session_factory, env_fallback=cfg.mcp_servers)
            # The pool answers from the database only when it knows the
            # workspace; without it, only the environment fallback is seen.
            # A workspace server is used only while it is active, as in a
            # dashboard session.
            if args.mcp_server:
                server = next(
                    (
                        found
                        for found in await pool.list_servers(org_id, active_only=True)
                        if found.name == args.mcp_server
                    ),
                    None,
                ) or await pool.get_server(None, args.mcp_server)
                if server is None:
                    # The run ends here; a Ctrl-C during the close keeps it.
                    finishing = True
                    if tier == 1:
                        await _close_cli_session(
                            session_factory,
                            org_id,
                            session_id,
                            tier=tier,
                            status="failed",
                            summary=f"MCP server '{args.mcp_server}' not found.",
                        )
                    print(
                        f"MCP server '{args.mcp_server}' is not an active server "
                        "of the workspace or the environment.",
                        file=sys.stderr,
                    )
                    return 1
            else:
                servers = await pool.list_servers(org_id, active_only=True)
                if not servers:
                    # Nothing registered in the workspace: the servers from
                    # the environment, as the command used before.
                    servers = await pool.list_servers(None, active_only=True)
                server = servers[0] if servers else None
            # The pool hands a server from the environment back as configured,
            # and a workspace server (even one it found only because the
            # database failed) as a new config. A workspace server opens
            # through the pool, which adds the OAuth token an OAuth-connected
            # server keeps outside its row (refreshing it first), and runs
            # under the skill the workspace gave it, as in a dashboard
            # session; a server from the environment opens as configured,
            # under --skill-file.
            environment = await pool.list_servers(None, active_only=True)
            server_org = (
                None
                if server is None or any(server is env for env in environment)
                else org_id
            )

            if server is not None:
                print(
                    f"Connecting to MCP server: {server.name} ({server.transport})..."
                )
                try:
                    if server_org is not None:
                        # The workspace's policy for its server, not the local
                        # file; a lookup that fails opens nothing.
                        workspace_skill = await _workspace_skill(
                            session_factory, server_org, server.name
                        )
                        if workspace_skill is not None:
                            skill_def = workspace_skill
                            skill_source = f"the workspace's skill for {server.name}"
                            print(f"Skill:    {skill_source}, in place of {skill_path}")
                    mcp_session = await mcp_ctx.enter_async_context(
                        connect(server)
                        if server_org is None
                        else pool.connect(server_org, server.name)
                    )
                    print(f"Connected to {server.name}.\n")
                    if tier == 0:
                        tier0_sandbox = await build_sandbox_for_session(
                            mcp_session, skill_def
                        )
                        plan_tool_names = sorted(tier0_sandbox.allowed_tool_names)
                        print(
                            "Tier 0 sandbox allowlist: "
                            f"{len(plan_tool_names)} tool(s) visible to the workflow."
                        )
                        if plan_tool_names:
                            print(", ".join(plan_tool_names))
                        else:
                            print("(no rollback-safe tools available)")
                        print()
                    else:
                        # The plan offers the server's tools, with their
                        # arguments, as the session runner does (M1-105);
                        # before, it listed the skill's entries instead.
                        tools = await list_tools(mcp_session)
                        plan_tool_names = sorted(tool.name for tool in tools)
                        plan_tool_descriptions = {
                            tool.name: tool_plan_description(tool) for tool in tools
                        }
                        print(
                            f"{len(plan_tool_names)} tool(s) offered to the plan "
                            f"from {server.name}.\n"
                        )
                except Exception as exc:
                    print(f"MCP connection failed: {exc}", file=sys.stderr)
                    print("Continuing without MCP (no tool execution).\n")
                    mcp_session = None

        # 6. Log session start
        audit_logger.log_session_start(session_id, tier)
        started = True

        # 7. Build and invoke the workflow graph.
        # Tier 0 sessions get hard per-node + session wall clocks - see
        # backend/agent/timeouts.py.
        from backend.agent.timeouts import (
            Tier0TimeConfig,
            ainvoke_with_session_timeout,
        )

        tier0_time_config: Tier0TimeConfig | None = None
        if tier == 0:
            tier0_time_config = Tier0TimeConfig(
                max_session_seconds=cfg.tier0.max_session_seconds,
                max_node_seconds=cfg.tier0.max_node_seconds,
            )
            print(
                f"Tier 0 time limits: {tier0_time_config.max_session_seconds}s session, "
                f"{tier0_time_config.max_node_seconds}s per node\n"
            )

        tool_caller = tier0_sandbox.call_tool if tier0_sandbox is not None else None
        if tier == 1 and approval_service is not None:
            # The Tier 1 session row is in the workspace: honour a dashboard
            # Stop (M1-105).
            stop_watch = _SessionStopWatch(session_factory, org_id, session_id, tier)
            approval_service = stop_watch.approvals(approval_service)
            tool_caller = stop_watch.tool_caller(tool_caller or mcp_call_tool)
            llm = stop_watch.llm(llm)

        graph = build_graph(
            tier=tier,
            skill_def=skill_def,
            llm=llm,
            mcp_session=mcp_session,
            audit_logger=audit_logger if mcp_session else None,
            approval_service=approval_service,
            tier0_time_config=tier0_time_config,
            plan_tool_names=plan_tool_names,
            plan_tool_descriptions=plan_tool_descriptions,
            tool_caller=tool_caller,
            follow_up_rounds=cfg.sessions.follow_up_rounds,
        )

        print(
            "Running workflow: observe -> diagnose -> plan -> tier_gate -> execute -> verify -> summarize\n"
        )

        initial_state = {
            "session_id": session_id,
            "tier": tier,
            "incident_description": args.incident,
            "skill_definition_path": skill_source,
        }
        if tier0_time_config is not None:
            result = await ainvoke_with_session_timeout(
                graph,
                initial_state,
                seconds=tier0_time_config.max_session_seconds,
            )
        elif stop_watch is not None:
            result = await stop_watch.run(graph, initial_state)
            if stop_watch.stopped:
                print(f"{stop_watch.message()}\n")
        else:
            result = await graph.ainvoke(initial_state)

        # 8. Tier 0 auto-rollback on failure / timeout.
        if (
            tier == 0
            and mcp_session is not None
            and tier0_sandbox is not None
            and result.get("status") in {"failed", "timed_out"}
        ):
            rollback_candidates = reconstruct_tool_calls(
                audit_logger.read_by_session(session_id)
            )
            if rollback_candidates:
                rollback_report = await replay_compensating_inverses(
                    session_id=session_id,
                    tier=tier,
                    tool_calls=rollback_candidates,
                    skill_def=skill_def,
                    caller=lambda tool_name, params: tier0_sandbox.call_tool(
                        mcp_session, tool_name, params
                    ),
                    audit_logger=audit_logger,
                )
                result["rollback"] = {
                    "attempted": rollback_report.attempted,
                    "succeeded": rollback_report.succeeded,
                    "failed": rollback_report.failed,
                    "skipped": rollback_report.skipped,
                    "steps": [
                        {
                            "original_tool": step.original_tool,
                            "inverse_tool": step.inverse_tool,
                            "parameters": step.parameters,
                            "status": step.status,
                            "error": step.error,
                        }
                        for step in rollback_report.steps
                    ],
                }
                print(
                    "Tier 0 auto-rollback: "
                    f"{rollback_report.succeeded} succeeded, "
                    f"{rollback_report.failed} failed, "
                    f"{rollback_report.skipped} skipped.\n"
                )

        # 9. Log session end
        finishing = True
        audit_logger.log_session_end(session_id, tier)
        # Only a Tier 1 run has a session row. The close names the workspace
        # (M1-105): without it the row stayed active after every run. A row
        # the dashboard stopped or overrode is left as it is.
        if tier == 1 and result.get("status") != "stopped":
            await _close_cli_session(
                session_factory,
                org_id,
                session_id,
                tier=tier,
                status=result.get("status", "completed"),
                summary=result.get("summary"),
            )

        # 10. Display results
        _print_result(result, stop_watch.held_back if stop_watch is not None else ())

        # 11. Optionally write to file
        if args.output:
            out_path = pathlib.Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("w", encoding="utf-8") as f:
                json.dump(result, f, indent=2, default=str)
            print(f"\nFull state written to: {out_path}")

        return 0

    except asyncio.CancelledError:
        # Ctrl-C (M1-105): nothing more is asked or sent, and the row is
        # closed as stopped with its pending approvals expired before the
        # graph is cancelled, so none of the graph's queries is cut off before
        # the close commits.
        if stop_watch is not None:
            stop_watch.interrupt()
        if not finishing and tier == 1:
            await _close_cli_session(
                session_factory,
                org_id,
                session_id,
                tier=tier,
                status="stopped",
                summary=INTERRUPTED_MESSAGE,
            )
        if stop_watch is not None:
            await stop_watch.halt()
        # Logged once the graph has stopped, so every entry it wrote comes
        # before the session's end.
        if started and not finishing:
            audit_logger.log_session_end(session_id, tier)
        raise
    except Exception as exc:
        if not finishing:
            if started:
                audit_logger.log_session_end(session_id, tier)
            if tier == 1:
                await _close_cli_session(
                    session_factory,
                    org_id,
                    session_id,
                    tier=tier,
                    status="failed",
                    summary=str(exc),
                )
        print(f"\nWorkflow failed: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            await mcp_ctx.__aexit__(None, None, None)
        finally:
            await close_database()


def _print_result(result: dict, held_back=()) -> None:
    """Print a human-readable summary of the workflow result. *held_back*
    lists the calls a stopped run refused to send, as (tool name, error)."""
    print("=" * 60)
    print("INCIDENT RESPONSE COMPLETE")
    print("=" * 60)

    if result.get("summary"):
        print(f"\n--- Summary ---\n{result['summary']}")

    if result.get("diagnosis"):
        print(f"\n--- Diagnosis ---\n{result['diagnosis']}")

    if result.get("verification"):
        print(f"\n--- Verification ---\n{result['verification']}")

    approved = result.get("approved_actions", [])
    blocked = result.get("blocked_actions", [])
    tool_calls = result.get("tool_calls", [])
    # Calls a stopped run held back were recorded but never sent: a record
    # whose tool and error match one the run refused, each refusal once. A
    # run sends nothing after its first refusal, so its refusals are the last
    # records with their tool and error; matching from the end, a call a
    # server answered with the same text, which came before them, keeps its
    # own label. A workflow step that was blocked never ran (M1-105).
    unmatched = list(held_back)
    not_sent = []
    for tc in reversed(tool_calls):
        key = (tc.get("tool_name"), tc.get("error"))
        if key in unmatched:
            unmatched.remove(key)
            not_sent.append(tc)
    blocked_steps = [
        tc for tc in tool_calls if tc.get("workflow_step_status") == "blocked"
    ]

    print("\n--- Actions ---")
    print(f"Planned:  {len(approved) + len(blocked)}")
    print(f"Approved: {len(approved)}")
    print(f"Blocked:  {len(blocked) + len(blocked_steps)}")
    print(f"Executed: {len(tool_calls) - len(not_sent) - len(blocked_steps)}")
    if not_sent:
        print(f"Not sent: {len(not_sent)}")

    if blocked:
        print("\nBlocked actions:")
        for action in blocked:
            name = action.get("tool_name", "?")
            reason = action.get("block_reason", "unknown")
            print(f"  ✗ {name}: {reason}")

    if tool_calls:
        print("\nExecuted tool calls:")
        for tc in tool_calls:
            name = tc.get("tool_name", "?")
            if any(tc is held for held in not_sent):
                print(f"  - {name} [not sent]")
                continue
            if tc in blocked_steps:
                print(f"  ✗ {name} [blocked]: {tc.get('block_reason') or 'unknown'}")
                continue
            status = "error" if tc.get("error") else "ok"
            dur = f" ({tc['duration_ms']}ms)" if tc.get("duration_ms") else ""
            print(f"  {'✓' if status == 'ok' else '✗'} {name} [{status}]{dur}")

    print(f"\nStatus: {result.get('status', 'unknown')}")
    print(f"Session: {result.get('session_id', 'unknown')}")


# -- serve -------------------------------------------------------------------


def _run_serve(args: argparse.Namespace) -> int:
    """Start uvicorn against ``backend.api.app:create_app``.

    PostgreSQL keeps the Alembic upgrade path. SQLite evaluation databases use
    the ORM schema and are stamped at the bundled migration head. In a frozen
    binary ``backend.resource.bootstrap_bundled_env`` has already pointed the
    config at the embedded static-export and skill files.
    """
    import uvicorn
    from alembic import command
    from alembic.config import Config as AlembicConfig

    from backend.config_loader import SERVE_ENV_FILE, AppConfig
    from backend.db.bootstrap import initialize_sqlite_schema
    from backend.db.engine import get_engine, resolve_database_url
    from backend.resource import is_frozen, resource_path

    # ``main`` has pointed ``AppConfig.load()`` at the --config file.
    try:
        database_url = resolve_database_url(AppConfig.load().db)
    except Exception as exc:  # noqa: BLE001
        print(f"Database configuration failed: {exc}", file=sys.stderr)
        return 1

    # Lock the app factory and Alembic environment to the same resolved URL.
    os.environ["OPSMENDER_DATABASE_URL"] = database_url
    sqlite_evaluation = database_url.startswith("sqlite")
    if sqlite_evaluation:
        os.environ["OPSMENDER_ENVIRONMENT"] = "development"
        print(
            "SQLite is for local evaluation only. Configure "
            "OPSMENDER_DATABASE_URL with PostgreSQL for production."
        )

    if not args.skip_migrations:
        alembic_ini = resource_path("alembic.ini")
        if not alembic_ini.is_file():
            print(
                f"Warning: alembic.ini not found at {alembic_ini}; "
                "skipping database initialization",
                file=sys.stderr,
            )
        else:
            alembic_cfg = AlembicConfig(str(alembic_ini))
            # This command is embedded in the running CLI process. Alembic must
            # not replace application or test logging handlers while stamping.
            alembic_cfg.attributes["configure_logger"] = False
            alembic_cfg.set_main_option(
                "script_location",
                str(resource_path("backend/db/migrations")),
            )
            try:
                if sqlite_evaluation:

                    async def initialize_sqlite() -> None:
                        engine = get_engine(database_url)
                        try:
                            await initialize_sqlite_schema(engine)
                        finally:
                            await engine.dispose()

                    asyncio.run(initialize_sqlite())
                    command.stamp(alembic_cfg, "head")
                else:
                    command.upgrade(alembic_cfg, "head")
            except Exception as exc:  # noqa: BLE001
                action = (
                    "SQLite initialization" if sqlite_evaluation else "Alembic upgrade"
                )
                print(f"{action} failed: {exc}", file=sys.stderr)
                return 1

    # Reload only makes sense when running from source.
    reload = bool(args.reload) and not is_frozen()

    # uvicorn's reloader runs the app in a process it starts, where the
    # --config override set in this one is gone: the file goes there in the
    # environment, and only while the server runs.
    previous = os.environ.get(SERVE_ENV_FILE)
    if args.config:
        os.environ[SERVE_ENV_FILE] = str(args.config)
    try:
        uvicorn.run(
            "backend.api.app:create_app",
            factory=True,
            host=args.host,
            port=args.port,
            reload=reload,
        )
    finally:
        if previous is None:
            os.environ.pop(SERVE_ENV_FILE, None)
        else:
            os.environ[SERVE_ENV_FILE] = previous
    return 0


# -- main --------------------------------------------------------------------


_DOCTOR_LINE_MAX = 500
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def _say(text: str = "", *, label: str = "") -> None:
    """Print one line of doctor output: *label* (a check's name, which the
    code sets) as it is, then *text* masked; ASCII only (cp1252 consoles and
    redirected output), no control characters (log text cannot drive the
    terminal), and at most 500 characters."""
    line = label + redact_log_text(text)
    line = line.encode("ascii", "backslashreplace").decode()
    line = _CONTROL_CHARS.sub(lambda m: f"\\x{ord(m[0]):02x}", line)
    if len(line) > _DOCTOR_LINE_MAX:
        line = line[: _DOCTOR_LINE_MAX - 3] + "..."
    print(line)


async def _run_doctor(
    cfg: Config | None,
    args: argparse.Namespace,
    config_error: Exception | None = None,
) -> int:
    """Run every check in ``backend.doctor``, print a status line per result,
    then the evidence from the server's log. Without a configuration (it
    could not be loaded) only that failure and the log are shown; the log is
    found through the env file the loader read."""

    from backend import doctor as doctor_module
    from backend.config_loader import _read_env

    env = None
    if cfg is None:
        try:
            env = _read_env(args.config)[1]
        except OSError:  # the env file named by --config does not exist
            env = None
        results = [
            doctor_module.CheckResult(
                "Configuration", "fail", doctor_module.describe_error(config_error)
            ),
            doctor_module.check_application_log(None, env=env),
        ]
    else:
        factory = None
        engine = None
        engine_error = None
        database_url = None
        try:
            database_url = _database_url(cfg)
            engine = get_engine(database_url)
            factory = get_session_factory(engine)
        except Exception as exc:  # noqa: BLE001
            engine_error = exc

        try:
            results = await doctor_module.run_all_checks(
                cfg, factory, database_url=database_url, engine_error=engine_error
            )
        finally:
            if engine is not None:
                await engine.dispose()

    _say("OpsMender doctor: production readiness checks")
    _say()
    for result in results:
        _say(result.detail, label=f"  {result.glyph} {result.name}: ")
    _say()

    evidence = [line for result in results for line in result.evidence]
    if evidence:
        _say("Recent warnings and errors (masked, newest last):")
        for line in evidence:
            _say(f"  {line}")
        if args.logs is None:
            _say("Run doctor with --logs 100 to see the full lines.")
        _say()

    if args.logs is not None:
        _, files = doctor_module.log_files(cfg, env)
        if not files:
            _say("No server log file to show; see the Application log check.")
            _say()
        for path in files:
            try:
                lines = tail_lines(path, args.logs)
            except OSError as exc:
                _say(f"{path.absolute()}: {doctor_module.describe_error(exc)}")
                _say()
                continue
            _say(f"Last {len(lines)} lines of {path.absolute()} (masked):")
            for line in lines:
                _say(f"  {line}")
            _say()

    rc = doctor_module.exit_code(results)
    warn_count = sum(1 for r in results if r.status == "warn")
    fail_count = sum(1 for r in results if r.status == "fail")
    summary_bits = [f"{len(results) - warn_count - fail_count} ok"]
    if warn_count:
        summary_bits.append(f"{warn_count} warn")
    if fail_count:
        summary_bits.append(f"{fail_count} fail")
    _say("Summary: " + ", ".join(summary_bits))
    return rc


async def _run_rotate_secrets(cfg: Config, args: argparse.Namespace) -> int:
    """``opsmender rotate-secrets``: every stored secret the old key opens is
    re-encrypted with the current key in one transaction (M1-197). The old
    key is read from the variable ``--old-key-env`` names, in the process
    environment or else the env file the configuration loads, as every
    setting is (M1-203); no key and no stored value is ever printed. Not
    recorded in the audit log, like every administrative CLI change
    (``approvals approve``, ``config model set``, ``mcp reload --apply``)."""
    from backend.auth.secrets import current_key, key_for_seed
    from backend.auth.stored_secrets import UnreadableSecret, rotate
    from backend.config_loader import _DEFAULT_JWT_SECRETS, read_setting
    from backend.doctor import _count, describe_error

    old_seed, old_source = read_setting(args.old_key_env) or ("", "")
    if not old_seed:
        # The name is not echoed: it may be the key typed in its place.
        print(
            "Refused: --old-key-env names a variable that is not set or is "
            "empty, in the environment and in the env file. Put the old key's "
            "text (the earlier OPSMENDER_SECRET_KEY, or the earlier "
            "OPSMENDER_JWT_SECRET where no OPSMENDER_SECRET_KEY was in force) "
            "in a variable and give the variable's name, not the key. Nothing "
            "was read.",
            file=sys.stderr,
        )
        return 1
    try:
        old_key = key_for_seed(old_seed)
    except UnicodeError:
        print(
            f"Refused: {args.old_key_env} does not hold valid UTF-8 text, so "
            "it cannot be the old key. Nothing was read.",
            file=sys.stderr,
        )
        return 1
    try:
        key, source = current_key()
    except RuntimeError as exc:
        print(f"Refused: {exc} Nothing was read.", file=sys.stderr)
        return 1
    except UnicodeError:
        print(
            "Refused: the current key's variable does not hold valid UTF-8 "
            "text. Nothing was read.",
            file=sys.stderr,
        )
        return 1
    # Not OPSMENDER_SECRET_KEY, so the key comes from the JWT secret the
    # configuration holds; judged as the server's startup guard judges it.
    if (
        not source.startswith("OPSMENDER_SECRET_KEY")
        and (cfg.auth.jwt_secret or "").strip() in _DEFAULT_JWT_SECRETS
        and cfg.deployment.environment == "production"
    ):
        print(
            f"Refused: the current key comes from {source}, a placeholder that "
            "a production server refuses to start with. Set "
            "OPSMENDER_SECRET_KEY (or a real OPSMENDER_JWT_SECRET) first. "
            "Nothing was read.",
            file=sys.stderr,
        )
        return 1
    if old_key == key:
        print(
            f"Refused: {args.old_key_env} holds the current key (from "
            f"{source}). Set the new key first, and put the old one in "
            f"{args.old_key_env}. Nothing was read.",
            file=sys.stderr,
        )
        return 1

    engine = None
    try:
        engine = get_engine(_database_url(cfg))
        counts = await rotate(
            get_session_factory(engine), old_key, dry_run=args.dry_run
        )
    except UnreadableSecret as exc:
        print(
            f"{exc} Find the key that wrote it and run again, or enter that "
            "value again in OpsMender and run again.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - never print a stored value
        print(
            f"Rotation failed: {describe_error(exc)}. Running it again is "
            "safe: it rewrites only what the old key still opens.",
            file=sys.stderr,
        )
        return 1
    finally:
        if engine is not None:
            await engine.dispose()

    totals = {
        field: sum(getattr(c, field) for c in counts.values())
        for field in ("rewritten", "already_current", "skipped")
    }
    if args.json_output:
        print(
            json.dumps(
                {
                    "dry_run": args.dry_run,
                    "current_key_from": source,
                    "old_key_from": old_source,
                    "tables": {
                        table: {
                            "rewritten": c.rewritten,
                            "already_current": c.already_current,
                            "skipped": c.skipped,
                        }
                        for table, c in counts.items()
                    },
                    **totals,
                },
                indent=2,
            )
        )
        return 0

    print(
        f"Stored secrets: the current key from {source}, the old key from {old_source}."
    )
    for table, c in counts.items():
        print(
            f"  {table}: {c.rewritten} rewritten, {c.already_current} already "
            f"current, {c.skipped} skipped"
        )
    rewritten = _count(totals["rewritten"], "value")
    rest = (
        f"({totals['already_current']} already current, {totals['skipped']} "
        "skipped: empty, or not encrypted)"
    )
    if args.dry_run:
        print(f"Dry run: {rewritten} would be rewritten; nothing was written {rest}.")
    else:
        print(
            f"Rewrote {rewritten} in one transaction {rest}. Check with "
            "`opsmender doctor`."
        )
    return 0


async def _resolve_mcp_org_id(
    factory, raw_arg: str | None
) -> tuple[uuid.UUID | None, str | None]:
    """Resolve the org UUID for `opsmender mcp ...`.

    Precedence: ``--org-id`` argument, then ``OPSMENDER_MCP_JSON_ORG_ID``
    env var, then the only org in the DB when exactly one exists.
    Returns ``(org_id, error_message)`` - exactly one is non-None.
    """

    from backend.db.repos import OrganizationRepo

    raw = raw_arg or os.environ.get("OPSMENDER_MCP_JSON_ORG_ID")
    if raw:
        try:
            return uuid.UUID(raw.strip()), None
        except ValueError:
            return None, f"--org-id is not a valid UUID: {raw!r}"

    async with factory() as session:
        orgs = await OrganizationRepo.list_all(session)
    if not orgs:
        return None, "No organizations exist in the database."
    if len(orgs) > 1:
        names = ", ".join(f"{o.id} ({o.name})" for o in orgs)
        return None, (
            "Multiple organizations exist; pass --org-id or set "
            f"OPSMENDER_MCP_JSON_ORG_ID. Known: {names}"
        )
    return orgs[0].id, None


async def _run_mcp(cfg: Config, args: argparse.Namespace) -> int:
    """Dispatch ``opsmender mcp <export|reload>`` (Sprint 42 step 7)."""

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.mcp.mcp_json import MCPJSONSyncer, default_path

    if args.mcp_command not in {"export", "reload"}:
        _build_parser().parse_args(["mcp", "--help"])
        return 0

    path = pathlib.Path(args.path).expanduser() if args.path else default_path()

    engine = create_async_engine(_database_url(cfg), echo=False)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        org_id, err = await _resolve_mcp_org_id(factory, args.org_id)
        if err is not None:
            print(f"opsmender mcp: {err}", file=sys.stderr)
            return 2

        # CLI invocations bypass the OPSMENDER_MCP_JSON_SYNC opt-in flag -
        # the operator just typed the command, that's consent enough.
        syncer = MCPJSONSyncer(factory, path=path, enabled=True)

        if args.mcp_command == "export":
            # A server it cannot read keeps its entry in the file; without
            # one to keep, nothing is written (M1-223).
            exported = await syncer.export_org(org_id, keep_all=True)
            for message in exported.unreadable:
                print(f"opsmender mcp: {message}", file=sys.stderr)
            if exported.unreadable and not exported.written:
                print("opsmender mcp: Nothing was exported.", file=sys.stderr)
                return 1
            print(f"Exported MCP servers for org {org_id} to {path}")
            return 1 if exported.unreadable else 0

        # reload
        result = await syncer.reconcile_on_startup(
            org_id,
            prune=args.prune,
            dry_run=not args.apply,
        )

        print(f"mcp reload: file={path} org={org_id}")
        print(f"  created: {len(result.created)}")
        for name in result.created:
            print(f"    + {name}")
        print(f"  updated: {len(result.updated)}")
        for name in result.updated:
            print(f"    ~ {name}")
        if result.replaced_unreadable:
            print(
                "  unreadable values replaced by the file's: "
                f"{len(result.replaced_unreadable)}"
            )
            for name in result.replaced_unreadable:
                print(f"    ~ {name}")
        print(f"  db-only: {len(result.db_only)}")
        for name in result.db_only:
            marker = "-" if name in result.deleted else "·"
            print(f"    {marker} {name}")
        if args.prune:
            print(f"  deleted: {len(result.deleted)}")
        if result.errors:
            print(f"  errors:  {len(result.errors)}")
            for msg in result.errors:
                print(f"    ! {msg}")

        if not args.apply:
            print("(Dry run: nothing was written. Re-run with --apply to commit.)")
        if result.errors:
            return 1
        return 0
    finally:
        await engine.dispose()


def _run_saml_gen_sp_keys(args: argparse.Namespace) -> int:
    """Emit a self-signed SP keypair (PEM cert + key) to stdout.

    Designed for ``opsmender saml gen-sp-keys``. The output is meant to be copied into
    ``OPSMENDER_SAML_SP_CERT`` / ``OPSMENDER_SAML_SP_KEY`` in the operator's secret store -
    we never persist it to disk on the user's behalf to avoid silent leakage.
    """
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        print(
            "cryptography is not installed. Install with: uv sync",
            file=sys.stderr,
        )
        return 1

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, args.cn)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=args.days))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()

    print("# === SAML SP CERT (copy into OPSMENDER_SAML_SP_CERT) ===")
    print(cert_pem)
    print("# === SAML SP KEY  (copy into OPSMENDER_SAML_SP_KEY) ===")
    print(key_pem)
    print(
        "# Reminder: store these in your secret manager and inject as env "
        "vars. OpsMender does not persist the keypair on disk."
    )
    return 0


def main(argv: list[str] | None = None) -> None:
    # When running as a PyInstaller bundle, point env vars at the extracted
    # resources (frontend/out, examples/SKILL.md). Must run BEFORE Config.load.
    from backend.resource import bootstrap_bundled_env

    bootstrap_bundled_env()

    args = _parse_args(argv)

    if args.version:
        print(importlib.metadata.version("opsmender"))
        sys.exit(0)

    # Every command, the server included, reads the --config file wherever
    # the configuration is loaded without a path, so the secret key is the
    # same for all of them (M1-203). Restored afterwards, also on exit, for
    # callers that run several commands in one process.
    with using_env_file(args.config):
        _run_command(args)


def _run_command(args: argparse.Namespace) -> None:
    # `serve` doesn't need the Config object loaded eagerly - the FastAPI app
    # factory reads its own AppConfig inside uvicorn's worker. Loading it here
    # would couple CLI startup to ~optional dependencies like asyncpg.
    if args.command == "serve":
        sys.exit(_run_serve(args))

    try:
        cfg = Config.load(args.config)
    except Exception as exc:
        if args.command == "doctor":
            # The failure is the doctor's first finding; the log still shows.
            sys.exit(asyncio.run(_run_doctor(None, args, config_error=exc)))
        print(f"Error loading config: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.command == "check":
        rc = asyncio.run(_run_check(cfg))
        sys.exit(rc)

    if args.command == "config":
        rc = _run_config(cfg, args)
        sys.exit(rc)

    if args.command == "run":
        rc = asyncio.run(_run_incident(cfg, args))
        sys.exit(rc)

    if args.command == "audit":
        rc = _run_audit(cfg, args)
        sys.exit(rc)

    if args.command == "approvals":
        rc = asyncio.run(_run_approvals(cfg, args))
        sys.exit(rc)

    if args.command == "doctor":
        rc = asyncio.run(_run_doctor(cfg, args))
        sys.exit(rc)

    if args.command == "rotate-secrets":
        rc = asyncio.run(_run_rotate_secrets(cfg, args))
        sys.exit(rc)

    if args.command == "mcp":
        rc = asyncio.run(_run_mcp(cfg, args))
        sys.exit(rc)

    if args.command == "saml":
        if args.saml_command == "gen-sp-keys":
            sys.exit(_run_saml_gen_sp_keys(args))
        # No subcommand - print saml help.
        _build_parser().parse_args(["saml", "--help"])
        sys.exit(0)

    # No subcommand - print help
    _build_parser().print_help()


if __name__ == "__main__":
    main()
