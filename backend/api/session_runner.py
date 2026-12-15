"""API-driven session workflow runner.

Turns a created DB session row into a live workflow execution task:

* resolves the incident, model, MCP server, and skill context
* builds the LangGraph workflow
* streams node/tool/approval/session events over WebSocket
* persists audit + session status updates
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import pathlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from backend.agent.graph import build_graph
from backend.agent.grounding import UNREADABLE_PLAN, facts_from_state, ground_summary
from backend.agent.nodes import NO_MODEL_ANSWER
from backend.agent.service_context import format_service_context
from backend.agent.timeouts import Tier0TimeConfig, ainvoke_with_session_timeout
from backend.api.routes.ws import publish
from backend.api.schemas import WSMessage
from backend.approvals import ApprovalService
from backend.approvals.service import (
    NOT_SENT,
    SessionStoppedError,
    session_end_reason,
)
from backend.audit.logger import AuditEntryType, blocked_result
from backend.config_loader import AppConfig, MCPServerConfig
from backend.db.models import Session as SessionModel
from backend.db.repos import (
    ApprovalRequestRepo,
    AuditEntryRepo,
    IncidentAssignmentRepo,
    IncidentRepo,
    ModelConfigRepo,
    SessionMessageRepo,
    SessionRepo,
    SkillRepo,
    ServiceRepo,
    UserRepo,
    WorkflowProfileRepo,
)
from backend.llm.base import LLM
from backend.llm.factory import create_llm
from backend.mcp.pool import MCPServerPool
from backend.mcp.client import call_tool as mcp_call_tool
from backend.mcp.client import list_tools as mcp_list_tools
from backend.mcp.client import tool_plan_description
from backend.skills.parser import (
    SkillDefinition,
    load as load_skill_def,
    loads as load_skill_def_text,
)
from backend.tiers.enforcement import check as tier_check, normalize_tier
from backend.tiers.sandbox import build_sandbox_for_session
from backend.bots.notifier import schedule_session_chat_event
from backend.services.app_processes import record_runner
from backend.services.incident_timeline import record_lifecycle_comment
from backend.integrations.tools import (
    IntegrationToolRuntime,
    merge_integration_skill,
)
from backend.workflow.rollback import (
    reconstruct_tool_calls,
    replay_compensating_inverses,
)

log = logging.getLogger(__name__)

# Graph recursion limit for non-Tier-0 sessions. Tier 1 is interactive: each
# operator redirect loops plan -> tier_gate once, so the limit must sit
# comfortably above ``MAX_TIER1_REDIRECTS`` worth of loop steps plus the base
# pipeline and the later planning rounds (three steps each, at most
# ``MAX_FOLLOW_UP_ROUNDS``, M1-111). Tier 0 uses its own wall-clock timeout
# instead.
_INTERACTIVE_RECURSION_LIMIT = 60


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _publish_node_event(
    session_id: uuid.UUID,
    node_name: str,
    status: str,
) -> None:
    await publish(
        session_id,
        WSMessage(
            type="node_transition",
            data={"node": node_name, "status": status},
        ),
    )


class LiveAuditLogger:
    """DB-backed audit logger that also emits live WebSocket events."""

    def __init__(
        self,
        factory,
        *,
        org_id: uuid.UUID,
        session_id: uuid.UUID,
        publisher: Callable[[uuid.UUID, WSMessage], Awaitable[None]] = publish,
    ) -> None:
        self._factory = factory
        self._org_id = org_id
        self._session_id = session_id
        self._publisher = publisher

    async def log_tool_call_start(
        self,
        session_id: str,
        tier: int,
        tool_name: str,
        tool_parameters: dict | None = None,
        classification: str | None = None,
    ) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=AuditEntryType.TOOL_CALL_START.value,
                tool_name=tool_name,
                tool_parameters=tool_parameters,
                permitted=True,
            )
            await db.commit()
        await self._publisher(
            self._session_id,
            WSMessage(
                type="tool_call",
                data={
                    "tool_name": tool_name,
                    "parameters": tool_parameters or {},
                    "permitted": True,
                    "phase": "start",
                    "classification": classification,
                },
            ),
        )
        return str(entry.id)

    async def log_tool_call_end(
        self,
        session_id: str,
        tier: int,
        tool_name: str,
        result: dict | None = None,
        duration_ms: int | None = None,
        classification: str | None = None,
    ) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=AuditEntryType.TOOL_CALL_END.value,
                tool_name=tool_name,
                result=result,
                permitted=True,
                duration_ms=duration_ms,
            )
            await db.commit()
        await self._publisher(
            self._session_id,
            WSMessage(
                type="tool_call",
                data={
                    "tool_name": tool_name,
                    "permitted": True,
                    "phase": "end",
                    "result": result or {},
                    "duration_ms": duration_ms,
                    "classification": classification,
                },
            ),
        )
        return str(entry.id)

    async def log_tool_call_blocked(
        self,
        session_id: str,
        tier: int,
        tool_name: str,
        tool_parameters: dict | None = None,
        block_reason: str | None = None,
        classification: str | None = None,
    ) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=AuditEntryType.TOOL_CALL_BLOCKED.value,
                tool_name=tool_name,
                tool_parameters=tool_parameters,
                result=blocked_result(classification),
                permitted=False,
                block_reason=block_reason,
            )
            await db.commit()
        await self._publisher(
            self._session_id,
            WSMessage(
                type="tool_call",
                data={
                    "tool_name": tool_name,
                    "parameters": tool_parameters or {},
                    "permitted": False,
                    "block_reason": block_reason,
                    "phase": "blocked",
                    "classification": classification,
                },
            ),
        )
        return str(entry.id)

    async def log_session_start(self, session_id: str, tier: int) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=AuditEntryType.SESSION_START.value,
                permitted=True,
            )
            session_row = await SessionRepo.get_by_id(
                db, self._org_id, uuid.UUID(session_id)
            )
            if session_row is not None:
                await record_lifecycle_comment(
                    db,
                    self._org_id,
                    incident_id=session_row.incident_id,
                    body="AI session started.",
                )
            await db.commit()
        return str(entry.id)

    async def log_session_end(self, session_id: str, tier: int) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=AuditEntryType.SESSION_END.value,
                permitted=True,
            )
            session_row = await SessionRepo.get_by_id(
                db, self._org_id, uuid.UUID(session_id)
            )
            if session_row is not None:
                await record_lifecycle_comment(
                    db,
                    self._org_id,
                    incident_id=session_row.incident_id,
                    body="AI session ended.",
                )
            await db.commit()
        return str(entry.id)

    async def log_workflow_step(
        self,
        session_id: str,
        tier: int,
        entry_type: AuditEntryType,
        tool_name: str,
        *,
        tool_parameters: dict | None = None,
        result: dict | None = None,
        permitted: bool = True,
        block_reason: str | None = None,
        classification: str | None = None,
    ) -> str:
        async with self._factory() as db:
            entry = await AuditEntryRepo.create(
                db,
                org_id=self._org_id,
                session_id=uuid.UUID(session_id),
                tier=tier,
                entry_type=entry_type.value,
                tool_name=tool_name,
                tool_parameters=tool_parameters,
                result=result,
                permitted=permitted,
                block_reason=block_reason,
            )
            await db.commit()
        await self._publisher(
            self._session_id,
            WSMessage(
                type="tool_call",
                data={
                    "tool_name": tool_name,
                    "parameters": tool_parameters or {},
                    "permitted": permitted,
                    "phase": entry_type.value,
                    "result": result or {},
                    "block_reason": block_reason,
                    "classification": classification,
                },
            ),
        )
        return str(entry.id)

    async def read_by_session(self, session_id: str):
        async with self._factory() as db:
            return await AuditEntryRepo.list_by_session(
                db, self._org_id, uuid.UUID(session_id)
            )


def build_combined_tool_caller(
    integration_runtime: IntegrationToolRuntime,
    mcp_caller: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Route each tool call to the runtime that implements it.

    This is dispatch by name, not priority: ``integration_runtime.owns`` only
    matches native ``integration__*`` names, and every other name goes to the
    MCP caller. When an MCP server and a native connector cover the same
    system, both tool surfaces reach the model and it chooses by description
    (see ``backend/integrations/overlap.py``). Only the native route links
    tickets to the incident. Do not turn this into an arbitration hook.
    """

    async def _combined_tool_caller(
        active_session,
        tool_name: str,
        params: dict[str, Any],
    ):
        if integration_runtime.owns(tool_name):
            return await integration_runtime.call_tool(
                active_session, tool_name, params
            )
        return await mcp_caller(active_session, tool_name, params)

    return _combined_tool_caller


async def _session_row(factory, org_id: uuid.UUID, session_id: uuid.UUID):
    """The session's row, read in a database session of its own."""
    async with factory() as db:
        return await SessionRepo.get_by_id(db, org_id, session_id)


def _refused_once_ended(
    caller: Callable[..., Awaitable[Any]],
    factory,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
) -> Callable[..., Awaitable[Any]]:
    """``caller``, refusing every tool call once a person stopped or
    cancelled the session, at every tier, as a CLI run's tool caller does
    (M1-231). The Stop cancels the run on a single-process install, but not
    a run on a distributed worker, which otherwise went on calling tools.

    One read of the session's row before each call. A call is refused too
    when the read finds no row: the session was deleted with its incident.
    A refused call raises ``SessionStoppedError``, which
    ``audited_tool_call`` records as the call's end, marked not sent, so no
    rollback undoes it. A read that fails lets the call run as before, with
    a warning in the log: a database error does not turn every call into a
    refusal (a CLI run's read lets the call run too). An Override is not
    seen here: the app's run is not bound to a tier."""

    async def call(active_session, tool_name: str, params: dict[str, Any]):
        try:
            row = await _session_row(factory, org_id, session_id)
        except Exception:
            log.warning(
                "session %s: its status could not be read before a tool call; "
                "the call runs",
                session_id,
                exc_info=True,
            )
        else:
            ended = (
                "the session no longer exists"
                if row is None
                else session_end_reason(row)
            )
            if ended is not None:
                raise SessionStoppedError(f"{ended}; {NOT_SENT}")
        return await caller(active_session, tool_name, params)

    return call


async def _await_maybe(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _llm_from_config(cfg) -> LLM:  # type: ignore[no-untyped-def]
    """Build an LLM client from a full ModelConfig row.

    Carries through provider connection settings (``base_url``,
    ``api_key_env_var``, ``api_version``, ``provider_meta``) that providers like
    ``openai_compatible`` / ``azure_openai`` require.
    """
    return create_llm(
        provider=cfg.provider,
        model_id=cfg.model_id,
        max_tokens=cfg.max_tokens,
        api_key_env_var=cfg.api_key_env_var,
        base_url=cfg.base_url,
        api_version=cfg.api_version,
        provider_meta=cfg.provider_meta,
    )


async def _resolve_llm(factory, session) -> LLM:  # type: ignore[no-untyped-def]
    async with factory() as db:
        if getattr(session, "model_config_id", None) is not None:
            pinned_cfg = await ModelConfigRepo.get_by_id(
                db, session.org_id, session.model_config_id
            )
            if pinned_cfg is not None:
                return _llm_from_config(pinned_cfg)
        if not session.model_provider:
            default_cfg = await ModelConfigRepo.get_default(db, session.org_id)
            if default_cfg is not None:
                return _llm_from_config(default_cfg)
            return create_llm(
                provider="stub",
                response=NO_MODEL_ANSWER,
            )

        # The session persists only provider + model_id, so recover the full
        # ModelConfig (base_url, api keys, version, provider_meta) by matching
        # the stored provider/model_id. Without this, providers that need a
        # base_url (openai_compatible, azure_openai) fail at workflow start.
        matched = next(
            (
                cfg
                for cfg in await ModelConfigRepo.list_all(db, session.org_id)
                if cfg.provider == session.model_provider
                and cfg.model_id == session.model_id
            ),
            None,
        )
        if matched is not None:
            return _llm_from_config(matched)

    return create_llm(
        provider=session.model_provider,
        model_id=session.model_id,
    )


async def _resolve_incident_and_messages(factory, session):  # type: ignore[no-untyped-def]
    async with factory() as db:
        incident = None
        if session.incident_id is not None:
            incident = await IncidentRepo.get_by_id(
                db, session.org_id, session.incident_id
            )
        pending_messages = list(
            await SessionMessageRepo.list_pending_user(db, session.org_id, session.id)
        )
        return incident, pending_messages


async def _mark_messages_consumed(
    factory, org_id: uuid.UUID, session_id: uuid.UUID, node_context: str
) -> None:
    async with factory() as db:
        await SessionMessageRepo.mark_consumed(
            db, org_id, session_id, node_context=node_context
        )
        await db.commit()


async def _resolve_mcp_context(
    factory,
    org_id: uuid.UUID,
    pool: MCPServerPool,
    config: AppConfig,
    *,
    mcp_server_ids: list[uuid.UUID] | None = None,
) -> tuple[MCPServerConfig | None, SkillDefinition, list[str]]:
    # The pool answers from the database only when it knows the workspace;
    # without it, it hands back the environment fallback and every server
    # registered through the app is invisible to the session (M1-86).
    servers = await pool.list_servers(org_id, active_only=True)
    server_by_name = {server.name: server for server in servers}
    allowed_names: list[str] = []

    async with factory() as db:
        if mcp_server_ids:
            from backend.db.repos import MCPServerRepo

            for server_id in mcp_server_ids:
                server_row = await MCPServerRepo.get_by_id(db, org_id, server_id)
                if server_row is not None and server_row.name in server_by_name:
                    allowed_names.append(server_row.name)

    selected_server = server_by_name[allowed_names[0]] if allowed_names else None

    # A service-scoped allowlist that yields no usable server is different from
    # having no service context at all. It must not borrow a global/example
    # skill: connector tools bring their own capability-derived policy, and
    # unknown operations remain denied. This covers both an explicitly empty
    # allowlist and one whose servers are all inactive or deleted - in the
    # latter case the session has no MCP tools either, so inheriting an
    # unrelated skill's default tier and operations would be equally wrong.
    if mcp_server_ids is not None and not allowed_names:
        return (
            selected_server,
            SkillDefinition(
                version="1",
                environment="service-integrations",
                operations=[],
                default_tier=2,
            ),
            allowed_names,
        )

    async with factory() as db:
        server_id = None
        if selected_server is not None:
            from backend.db.repos import MCPServerRepo

            server_row = await MCPServerRepo.get_by_name(
                db, org_id, selected_server.name
            )
            server_id = None if server_row is None else server_row.id
        skill_row = await SkillRepo.get_for_mcp_server(db, org_id, server_id)

    if skill_row is not None:
        return selected_server, load_skill_def_text(skill_row.content_md), allowed_names

    skill_path = pathlib.Path(config.app.skill_definition_path)
    if skill_path.is_file():
        return selected_server, load_skill_def(skill_path), allowed_names
    return selected_server, load_skill_def("examples/SKILL.md"), allowed_names


def _build_incident_description(
    incident,
    pending_messages,
) -> str:  # type: ignore[no-untyped-def]
    lines: list[str] = []
    if incident is not None:
        lines.append(incident.description)
    if pending_messages:
        lines.append("")
        lines.append("Operator context:")
        for msg in pending_messages:
            lines.append(f"- {msg.content.strip()}")
    return "\n".join(line for line in lines if line is not None).strip()


def _incident_payload(  # type: ignore[no-untyped-def]
    incident, owner_name: str | None = None
) -> dict[str, Any]:
    if incident is None:
        return {
            "title": "",
            "description": "",
            "status": "open",
            "severity": None,
            "owner": None,
        }
    return {
        "id": str(incident.id),
        "title": incident.title,
        "description": incident.description,
        "status": incident.status,
        "severity": incident.severity,
        "owner": owner_name,
    }


async def _incident_owner_name(factory, org_id: uuid.UUID, incident) -> str | None:  # type: ignore[no-untyped-def]
    """Who holds the incident right now, by name, or None when nobody does."""
    if incident is None:
        return None
    async with factory() as db:
        active = await IncidentAssignmentRepo.get_active(db, org_id, incident.id)
        if active is None:
            return None
        user = await UserRepo.get_by_id(db, active.assigned_to)
    if user is None or getattr(user, "deleted_at", None) is not None:
        return None
    full = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return full or user.username or str(active.assigned_to)


async def _grounded_summary(  # type: ignore[no-untyped-def]
    factory, org_id: uuid.UUID, session, result: dict[str, Any]
) -> str | None:
    """The model's summary with the stored incident state first and any
    contradiction answered (M1-82). The incident is read again here, after the
    graph, so the state is the one the session ends on."""
    summary = result.get("summary")
    if session.incident_id is None or not summary:
        return summary
    async with factory() as db:
        incident = await IncidentRepo.get_by_id(db, org_id, session.incident_id)
    if incident is None:
        return summary
    owner_name = await _incident_owner_name(factory, org_id, incident)
    facts = facts_from_state(
        result, incident_status=incident.status, owner_name=owner_name or ""
    )
    grounded, corrections = ground_summary(summary, facts)
    if corrections:
        log.info(
            "session %s summary corrected against the record: %s",
            session.id,
            "; ".join(corrections),
        )
    return grounded


async def _allowed_mcp_ids_for_incident(
    factory,
    org_id: uuid.UUID,
    incident,
) -> list[uuid.UUID] | None:
    if incident is None or getattr(incident, "service_id", None) is None:
        return None
    async with factory() as db:
        service = await ServiceRepo.get_by_id(db, org_id, incident.service_id)
    if service is None:
        return None
    raw_ids = getattr(service, "mcp_server_ids", None)
    ids: list[uuid.UUID] = []
    for raw in raw_ids or []:
        try:
            ids.append(raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    return ids


async def _allowed_integration_ids_for_incident(
    factory,
    org_id: uuid.UUID,
    incident,
) -> set[uuid.UUID]:
    """Resolve a session's strict integration allowlist.

    The incident's service decides which connectors its sessions may use; an
    empty set means none. Without a service (no incident, no service, or a
    deleted one) there is nothing to allow, so the session gets no
    integrations (S-107). It used to get every enabled connector."""

    if incident is None or getattr(incident, "service_id", None) is None:
        return set()
    async with factory() as db:
        service = await ServiceRepo.get_by_id(db, org_id, incident.service_id)
    if service is None:
        return set()
    allowed: set[uuid.UUID] = set()
    for raw in getattr(service, "allowed_integration_connector_ids", None) or []:
        try:
            allowed.add(raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    return allowed


async def _service_context_for_incident(
    factory,
    org_id: uuid.UUID,
    incident,
    allowed_mcp_names: list[str],
    integration_kinds: list[str],
) -> str:
    """Build the agent's ``## Service context`` block for the incident's service."""
    if incident is None or getattr(incident, "service_id", None) is None:
        return ""
    async with factory() as db:
        service = await ServiceRepo.get_by_id(db, org_id, incident.service_id)
    if service is None:
        return ""
    return format_service_context(
        name=service.name,
        priority=getattr(service, "priority", None),
        description=getattr(service, "description", None),
        allowed_mcp_names=allowed_mcp_names,
        integration_kinds=integration_kinds,
    )


async def _record_advisory_only_status(
    factory,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    has_service: bool = True,
) -> dict[str, Any]:
    """Persist a non-error transcript line for a session with no tool source.

    A service with no usable MCP server or connector, or a session whose
    incident has no service at all (M1-108): either way nothing can run, and
    the transcript says so before the first node runs."""
    if has_service:
        content = (
            "No MCP servers and no integration tools are available for this service, "
            "so the session runs advisory-only."
        )
    else:
        content = (
            "This session has no service, so no MCP servers and no integration "
            "tools are attached and it runs advisory-only."
        )
    return await _record_status_line(
        factory,
        org_id,
        session_id,
        content=content,
        node_context="tool_availability",
    )


async def _record_status_line(
    factory,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    content: str,
    node_context: str,
) -> dict[str, Any]:
    """Persist a non-error assistant line in the session transcript."""
    async with factory() as db:
        message = await SessionMessageRepo.create(
            db,
            org_id,
            session_id=session_id,
            role="assistant",
            content=content,
            consumed_by_workflow=True,
            node_context=node_context,
        )
        await db.commit()
        await db.refresh(message)
    return {
        "id": str(message.id),
        "session_id": str(session_id),
        "role": "assistant",
        "content": content,
        "created_at": message.created_at.isoformat(),
        "node_context": message.node_context,
    }


def _progress_snapshot(result: dict[str, Any]) -> dict[str, Any] | None:
    """Build a resumable progress snapshot from the final graph state (v2 Phase
    7) - the findings/decisions a revisitor or postmortem draft needs. Returns
    None when the graph produced nothing worth persisting."""
    snapshot: dict[str, Any] = {}
    for key in ("observations", "diagnosis", "plan", "workflow_result", "rollback"):
        value = result.get(key)
        if value:
            snapshot[key] = value
    return snapshot or None


async def _set_session_terminal_state(
    app,
    factory,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    status: str,
    summary: str | None = None,
    progress: dict | None = None,
) -> None:
    async with factory() as db:
        await SessionRepo.set_status(
            db,
            org_id,
            session_id,
            status=status,
            summary=summary,
            ended_at=_utcnow(),
            progress=progress,
        )
        await db.commit()
    from backend.services.session_orchestration import schedule_queue_drain

    schedule_queue_drain(app, org_id=org_id)


async def _session_snapshot(factory, session_id: uuid.UUID):
    async with factory() as db:
        # Load session globally to resolve its organization context
        return await db.get(SessionModel, session_id)


async def _auto_rollback_tier0(
    *,
    factory,
    org_id: uuid.UUID,
    pool: MCPServerPool,
    session_id: uuid.UUID,
    session_tier: int,
    server_name: str | None,
    skill_def: SkillDefinition,
    audit_logger: LiveAuditLogger,
) -> dict[str, Any] | None:
    if session_tier != 0 or server_name is None:
        return None

    entries = await audit_logger.read_by_session(str(session_id))
    tool_calls = reconstruct_tool_calls(entries)
    if not tool_calls:
        return None

    async with pool.connect(org_id, server_name) as mcp_session:
        sandbox = await build_sandbox_for_session(mcp_session, skill_def)
        report = await replay_compensating_inverses(
            session_id=str(session_id),
            tier=session_tier,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=lambda tool_name, params: sandbox.call_tool(
                mcp_session, tool_name, params
            ),
            audit_logger=audit_logger,
        )
    return {
        "attempted": report.attempted,
        "succeeded": report.succeeded,
        "failed": report.failed,
        "skipped": report.skipped,
    }


async def run_session_workflow(
    app: FastAPI,
    *,
    session_id: uuid.UUID,
) -> None:
    """Execute one session workflow in the background."""

    semaphore = getattr(app.state, "session_workflow_semaphore", None)
    if semaphore is not None:
        async with semaphore:
            await _run_session_workflow_inner(app, session_id=session_id)
        return

    await _run_session_workflow_inner(app, session_id=session_id)


async def _run_session_workflow_inner(
    app: FastAPI,
    *,
    session_id: uuid.UUID,
) -> None:
    """Execute one session workflow after concurrency admission."""

    config: AppConfig = app.state.config
    factory = app.state.session_factory
    pool: MCPServerPool = app.state.mcp_pool

    startup_delay = getattr(app.state, "workflow_start_delay_seconds", 0.15)
    if startup_delay > 0:
        await asyncio.sleep(startup_delay)

    try:
        session = await _session_snapshot(factory, session_id)
        if session is None:
            raise RuntimeError(f"Session not found: {session_id}")

        org_id = session.org_id
        await record_runner(factory, session_id)

        llm = await _resolve_llm(factory, session)
        incident, pending_messages = await _resolve_incident_and_messages(
            factory, session
        )
        if pending_messages:
            await _mark_messages_consumed(factory, org_id, session_id, "workflow_start")

        mcp_server_ids = await _allowed_mcp_ids_for_incident(
            factory,
            org_id,
            incident,
        )
        (
            selected_server,
            skill_def,
            allowed_mcp_server_names,
        ) = await _resolve_mcp_context(
            factory,
            org_id,
            pool,
            config,
            mcp_server_ids=mcp_server_ids,
        )
        allowed_integration_ids = await _allowed_integration_ids_for_incident(
            factory, org_id, incident
        )
        integration_runtime = await IntegrationToolRuntime.create(
            factory, org_id, allowed_connector_ids=allowed_integration_ids
        )
        skill_def = merge_integration_skill(
            skill_def,
            integration_runtime.descriptors,
            integration_runtime.connector_instructions,
        )
        audit_logger = LiveAuditLogger(factory, org_id=org_id, session_id=session_id)
        # Whenever no tool source is attached the transcript says so (M1-108):
        # before, only a service with no usable source was announced, and a
        # session whose incident has no service said nothing.
        if not allowed_mcp_server_names and not integration_runtime.descriptors:
            status_message = await _record_advisory_only_status(
                factory,
                org_id,
                session_id,
                has_service=mcp_server_ids is not None,
            )
            await publish(
                session_id,
                WSMessage(type="chat_message_assistant", data=status_message),
            )

        def notify_session_status(sid: uuid.UUID, status: str) -> None:
            schedule_session_chat_event(
                factory,
                org_id=org_id,
                task_registry=app.state.background_tasks,
                event_type=f"session.{status}",
                session_id=sid,
            )
            if status == "timed_out":
                from backend.services.session_orchestration import (
                    schedule_queue_drain,
                )

                schedule_queue_drain(app, org_id=org_id)

        approval_service = ApprovalService(
            factory,
            org_id=org_id,
            timeout_seconds=config.sessions.approval_hold_ttl_seconds,
            publisher=lambda sid, event: publish(sid, WSMessage(**event)),
            status_notifier=notify_session_status,
            # A connector action's target is read before anyone is asked,
            # and the request names what was read (M1-152).
            pin_action=integration_runtime.pin_action,
        )

        incident_description = _build_incident_description(incident, pending_messages)
        # v1.2 Phase 5 - ground the agent in the incident's service (name,
        # priority, description, allowed MCP servers) from the first observe.
        service_context = await _service_context_for_incident(
            factory,
            org_id,
            incident,
            allowed_mcp_server_names,
            sorted(
                {
                    descriptor.name.split("__", 3)[1]
                    for descriptor in integration_runtime.descriptors
                    if descriptor.name.startswith("integration__")
                    and len(descriptor.name.split("__", 3)) >= 3
                }
            ),
        )
        if service_context:
            incident_description = (
                f"{incident_description}\n\n{service_context}".strip()
            )
        # Normalize the stored tier to the 3-tier model (legacy Tier 3 -> 2)
        # so the gate, sandbox, and logs all use the effective autonomy tier.
        effective_tier = normalize_tier(int(session.tier))
        initial_state = {
            "session_id": str(session_id),
            "tier": effective_tier,
            "incident_description": incident_description,
            "incident": _incident_payload(
                incident, await _incident_owner_name(factory, org_id, incident)
            ),
            "preferred_mcp_servers": allowed_mcp_server_names,
            "message_history": [
                {
                    "id": str(msg.id),
                    "role": msg.role,
                    "content": msg.content,
                    "created_at": msg.created_at.isoformat(),
                    "node_context": msg.node_context,
                }
                for msg in pending_messages
            ],
            "pending_user_messages": [
                {
                    "id": str(msg.id),
                    "role": msg.role,
                    "content": msg.content,
                    "created_at": msg.created_at.isoformat(),
                    "node_context": msg.node_context,
                }
                for msg in pending_messages
            ],
            # Tier 1 interactive redirect loop state (seeded empty).
            "operator_guidance": [],
            "redirect_requested": False,
            "redirect_count": 0,
            "rejected_requests": [],
        }

        graph_kwargs: dict[str, Any] = {
            "tier": effective_tier,
            "skill_def": skill_def,
            "llm": llm,
            "approval_service": approval_service,
            # M1-89: the tier gate writes the actions it blocks to the audit
            # log, also when no tool source is attached.
            "audit_logger": audit_logger,
            "node_event_publisher": lambda node_name, status, _payload=None: (
                _publish_node_event(session_id, node_name, status)
            ),
            # M1-111: how many times the session plans again after its calls
            # returned; the graph holds the value within its hard cap.
            "follow_up_rounds": config.sessions.follow_up_rounds,
            # Sprint 45 - feed memory into the graph so the recall node can
            # query org + service scope. service_id may be None for unbound
            # incidents; recall handles that case (global memories still
            # surface).
            "memory_factory": factory,
            "org_id": org_id,
            "service_id": getattr(incident, "service_id", None),
            "source_incident_id": getattr(incident, "id", None),
        }
        if session.workflow_profile_id is not None:
            async with factory() as db:
                workflow_profile = await WorkflowProfileRepo.get_by_id(
                    db, org_id, session.workflow_profile_id
                )
            if workflow_profile is not None:
                graph_kwargs["node_order"] = list(workflow_profile.node_order or [])
                graph_kwargs["workflow_enabled"] = bool(
                    workflow_profile.workflow_enabled
                )
        server_name = None if selected_server is None else selected_server.name
        if effective_tier == 0:
            graph_kwargs["tier0_time_config"] = Tier0TimeConfig(
                max_session_seconds=config.tier0.max_session_seconds,
                max_node_seconds=config.tier0.max_node_seconds,
            )

        if selected_server is not None:
            # The pool resolves the server for the workspace it belongs to
            # (M1-86); without the workspace the call cannot even be made.
            async with pool.connect(org_id, selected_server.name) as mcp_session:
                server_name = selected_server.name
                mcp_tools = await mcp_list_tools(mcp_session)
                mcp_tool_names = [tool.name for tool in mcp_tools]
                mcp_descriptions = {
                    tool.name: tool_plan_description(tool) for tool in mcp_tools
                }
                integration_tool_names = [
                    descriptor.name for descriptor in integration_runtime.descriptors
                ]
                mcp_caller = mcp_call_tool
                if effective_tier == 0:
                    sandbox = await build_sandbox_for_session(mcp_session, skill_def)
                    mcp_tool_names = sorted(sandbox.allowed_tool_names)
                    integration_tool_names = [
                        name
                        for name in integration_tool_names
                        if tier_check(name, 0, skill_def).permitted
                    ]
                    mcp_caller = sandbox.call_tool

                graph_kwargs["plan_tool_names"] = sorted(
                    [*mcp_tool_names, *integration_tool_names]
                )
                graph_kwargs["plan_tool_descriptions"] = {
                    **mcp_descriptions,
                    **integration_runtime.descriptions,
                }
                graph_kwargs["tool_caller"] = _refused_once_ended(
                    build_combined_tool_caller(integration_runtime, mcp_caller),
                    factory,
                    org_id,
                    session_id,
                )
                graph_kwargs["mcp_session"] = mcp_session
                graph_kwargs["audit_logger"] = audit_logger

                graph = build_graph(**graph_kwargs)
                await _await_maybe(
                    audit_logger.log_session_start(str(session_id), int(session.tier))
                )
                if int(session.tier) == 0:
                    result = await ainvoke_with_session_timeout(
                        graph,
                        initial_state,
                        seconds=config.tier0.max_session_seconds,
                    )
                else:
                    result = await graph.ainvoke(initial_state)
        else:
            integration_tool_names = [
                descriptor.name for descriptor in integration_runtime.descriptors
            ]
            if effective_tier == 0:
                integration_tool_names = [
                    name
                    for name in integration_tool_names
                    if tier_check(name, 0, skill_def).permitted
                ]
            if integration_tool_names:
                graph_kwargs["plan_tool_names"] = sorted(integration_tool_names)
                graph_kwargs["plan_tool_descriptions"] = (
                    integration_runtime.descriptions
                )
                graph_kwargs["tool_caller"] = _refused_once_ended(
                    integration_runtime.call_tool, factory, org_id, session_id
                )
                graph_kwargs["mcp_session"] = integration_runtime
                graph_kwargs["audit_logger"] = audit_logger
            graph = build_graph(**graph_kwargs)
            await _await_maybe(
                audit_logger.log_session_start(str(session_id), int(session.tier))
            )
            if int(session.tier) == 0:
                result = await ainvoke_with_session_timeout(
                    graph,
                    initial_state,
                    seconds=config.tier0.max_session_seconds,
                )
            else:
                result = await graph.ainvoke(
                    initial_state,
                    {"recursion_limit": _INTERACTIVE_RECURSION_LIMIT},
                )

        if result.get("plan_unreadable"):
            # M1-92: an answer the plan step could not read used to leave an
            # empty plan and no trace; the transcript now says so.
            status_message = await _record_status_line(
                factory,
                org_id,
                session_id,
                content=UNREADABLE_PLAN,
                node_context="plan",
            )
            await publish(
                session_id,
                WSMessage(type="chat_message_assistant", data=status_message),
            )

        rollback_summary = None
        final_status = result.get("status", "completed")
        if final_status in {"failed", "timed_out"}:
            rollback_summary = await _auto_rollback_tier0(
                factory=factory,
                org_id=org_id,
                pool=pool,
                session_id=session_id,
                session_tier=int(session.tier),
                server_name=server_name,
                skill_def=skill_def,
                audit_logger=audit_logger,
            )
            if rollback_summary is not None:
                result["rollback"] = rollback_summary

        result["summary"] = await _grounded_summary(factory, org_id, session, result)
        await _set_session_terminal_state(
            app,
            factory,
            org_id,
            session_id,
            status=final_status,
            summary=result.get("summary"),
            progress=_progress_snapshot(result),
        )
        schedule_session_chat_event(
            factory,
            org_id=org_id,
            task_registry=app.state.background_tasks,
            event_type=f"session.{final_status}",
            session_id=session_id,
        )
        await _await_maybe(
            audit_logger.log_session_end(str(session_id), int(session.tier))
        )
        await publish(
            session_id,
            WSMessage(
                type="session_end",
                data={
                    "status": final_status,
                    "summary": result.get("summary"),
                    "rollback": rollback_summary,
                },
            ),
        )

    except Exception as exc:  # noqa: BLE001
        log.exception("session workflow failed for %s", session_id)
        # Try to resolve org_id from session if we haven't yet
        try:
            session = await _session_snapshot(factory, session_id)
            org_id = session.org_id if session else None
        except Exception:
            org_id = None

        if org_id:
            await _set_session_terminal_state(
                app,
                factory,
                org_id,
                session_id,
                status="failed",
                summary=f"Workflow failed: {exc}",
            )
            schedule_session_chat_event(
                factory,
                org_id=org_id,
                task_registry=app.state.background_tasks,
                event_type="session.failed",
                session_id=session_id,
            )
        await publish(
            session_id,
            WSMessage(
                type="error",
                data={"source": "workflow", "detail": str(exc)},
            ),
        )
        await publish(
            session_id,
            WSMessage(
                type="session_end",
                data={"status": "failed", "summary": f"Workflow failed: {exc}"},
            ),
        )


def schedule_session_workflow(app: FastAPI, *, session_id: uuid.UUID) -> asyncio.Task:
    """Schedule the background task and track it on app state."""
    task = asyncio.create_task(
        run_session_workflow(app, session_id=session_id),
        name=f"session-workflow:{session_id}",
    )
    tasks: set[asyncio.Task] = app.state.session_tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


async def cancel_session_workflows(
    app: FastAPI,
    *,
    session_ids: list[uuid.UUID],
) -> None:
    """Cancel tracked workflow tasks before their sessions are deleted."""
    names = {f"session-workflow:{session_id}" for session_id in session_ids}
    tasks = [
        task
        for task in list(app.state.session_tasks)
        if not task.done() and task.get_name() in names
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def cancel_session_workflow(app: FastAPI, *, session_id: uuid.UUID) -> bool:
    """Hard-abort the running workflow task for *session_id* (intercept).

    Returns True if a live (not-yet-finished) task was found and cancelled.
    Cancellation raises ``CancelledError`` inside the workflow, which - unlike a
    normal exception - is **not** caught by the runner's ``except Exception``
    block, so the runner does not overwrite the terminal status the caller sets
    (e.g. ``stopped``). Does not await: the caller sets state authoritatively.
    """
    name = f"session-workflow:{session_id}"
    cancelled = False
    for task in list(app.state.session_tasks):
        if not task.done() and task.get_name() == name:
            task.cancel()
            cancelled = True
    return cancelled


# Session statuses that count as "in progress" (mirrors the sessions route).
_RUNNING_SESSION_STATUSES = {"queued", "active", "awaiting_approval"}


async def stop_incident_sessions(
    app: FastAPI,
    db: AsyncSession,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
    *,
    reason: str,
) -> int:
    """Hard-abort every in-progress AI session linked to an incident.

    Used when an incident is resolved: there's no value (and, at Tier 0, real
    risk) in the agent continuing to work a closed-out incident. Mirrors the
    ``/sessions/{id}/stop`` intercept for each running session - cancels the
    workflow task, expires dangling pending approvals, sets the session to
    ``stopped`` (with ``ended_at``), and emits a ``session_end`` WS event.

    Does not commit - the caller commits as part of the resolve transaction.
    Never raises: stopping sessions must not block the resolve. Returns the
    number of sessions stopped.
    """
    stopped = 0
    try:
        sessions = await SessionRepo.list_by_incident(db, org_id, incident_id)
    except Exception:
        log.exception(
            "incident.resolve_stop_sessions: list_failed incident=%s", incident_id
        )
        return 0
    for session in sessions:
        if session.status not in _RUNNING_SESSION_STATUSES:
            continue
        try:
            was_queued = session.status == "queued"
            cancel_session_workflow(app, session_id=session.id)
            pending = await ApprovalRequestRepo.list_pending(
                db, org_id, session_id=session.id
            )
            for req in pending:
                await ApprovalRequestRepo.resolve(db, org_id, req.id, status="expired")
            await SessionRepo.set_status(
                db,
                org_id,
                session.id,
                status="cancelled" if was_queued else "stopped",
                ended_at=datetime.now(timezone.utc),
            )
            if was_queued:
                from backend.services.session_orchestration import (
                    notify_capacity_event,
                )

                await notify_capacity_event(
                    db,
                    org_id,
                    session=session,
                    event_type="session.queue_cancelled",
                    title="Queued AI session cancelled",
                    body=reason,
                )
            stopped += 1
            await publish(
                session.id,
                WSMessage(
                    type="session_end",
                    data={
                        "status": ("cancelled" if was_queued else "stopped"),
                        "summary": reason,
                    },
                ),
            )
        except Exception:
            log.exception(
                "incident.resolve_stop_sessions: stop_failed incident=%s session=%s",
                incident_id,
                session.id,
            )
    if stopped:
        from backend.services.session_orchestration import schedule_queue_drain

        schedule_queue_drain(app, org_id=org_id)
    return stopped
