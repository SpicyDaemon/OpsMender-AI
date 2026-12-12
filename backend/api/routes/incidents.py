"""Incident endpoints.

POST /incidents - create a new incident
GET  /incidents - list incidents (filterable, paginated)
GET  /incidents/{id} - get single incident with sessions
"""

from __future__ import annotations

import os
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.auth import get_current_org, get_current_user, require_role
from backend.auth.roles import request_role
from backend.api.deps import get_db
from backend.api.schemas import (
    DEFAULT_POSTMORTEM_TEMPLATE,
    IncidentAckRequest,
    IncidentCommentCreate,
    IncidentCommentListResponse,
    IncidentCommentResponse,
    IncidentChainPanelResponse,
    IncidentChainStateResponse,
    IncidentCreate,
    IncidentCreateResponse,
    FireTestIncidentRequest,
    FireTestIncidentResponse,
    IncidentListResponse,
    IncidentStatusSeverityCount,
    IncidentPageResponse,
    IncidentPostmortemResponse,
    IncidentPostmortemUpdate,
    IncidentResponse,
    IncidentTakeRequest,
    PostmortemMemoryCandidate,
    PostmortemDraftResponse,
    PostmortemMemoryCandidatesResponse,
    IncidentTimelineItemResponse,
    IncidentTimelineResponse,
    IncidentIntegrationLinkListResponse,
    IncidentIntegrationLinkResponse,
    IncidentTicketSyncSummary,
    IncidentUpdate,
    SessionListResponse,
    SessionResponse,
)
from backend.config_loader import Config
from backend.db.models import Incident, User
from backend.db.repos import (
    AuditEntryRepo,
    BotConnectorRepo,
    IncidentAssignmentRepo,
    IncidentChainStateRepo,
    IncidentCommentRepo,
    IncidentMemoryRepo,
    IncidentIntegrationLinkRepo,
    IncidentNotificationReceiptRepo,
    IncidentPageRepo,
    IncidentRepo,
    IncidentResponderRepo,
    IncidentResponderRequestRepo,
    IngestLogRepo,
    MaintenanceWindowRepo,
    SessionRepo,
    ServiceRepo,
    SkillRepo,
    TeamRepo,
    UserRepo,
)
from backend.notifications import (
    CATEGORY_INCIDENT,
    CATEGORY_MENTION,
    emit_notification,
    emit_to_users,
    org_user_ids_with_roles,
    parse_mentions,
)
from backend.api.schemas import (
    IncidentAssignmentResponse,
    IncidentAssignRequest,
    IncidentBulkActionRequest,
    IncidentBulkActionResponse,
    IncidentBulkActionResult,
    IncidentCombineRequest,
    IncidentCombineResponse,
    MergedIncidentListResponse,
    MergedIncidentLookupRequest,
    MergedIncidentRef,
    IncidentPagingPanelResponse,
    IncidentReassignOption,
    IncidentReassignOptionsResponse,
    IncidentReassignRequest,
    IncidentResponderListResponse,
    IncidentResponderRequestListResponse,
    IncidentResponderRequestResponse,
    IncidentResponderResponse,
    IncidentRespondersAddRequest,
    PendingTakeoverResponse,
    SuppressedByMaintenanceWindow,
)
from backend.paging.service import (
    compute_priority_for_payload,
    page_new_incident,
    page_reopened_incident,
)
from backend.paging import escalation as _esc
from backend.paging import reassign as _reassign
from backend.paging import responders as _responders
from backend.skills.parser import loads as load_skill_def_text
from backend.memory.candidates import candidate_title, extract_memory_candidates
from backend.memory.tags import canonicalize_memory_tag
from backend.api.session_runner import (
    cancel_session_workflows,
    stop_incident_sessions,
)
from backend.ingest.autostart import (
    auto_start_skip_reason,
    cancel_auto_start_for_incident,
    load_auto_start_policy,
    schedule_auto_started_session,
)
from backend.ingest.collision import ingest_note_text
from backend.integrations.registry import config_flag
from backend.services.incident_events import dispatch_incident_created
from backend.services.incident_timeline import record_lifecycle_comment
from backend.services.postmortem_draft import draft_postmortem
from backend.llm.selection import choose_model_for_incident_service
from backend.bots.notifier import schedule_session_chat_event

import logging

router = APIRouter(prefix="/incidents", tags=["incidents"])

_log = logging.getLogger(__name__)


async def _emit_incident_created_notification(
    db: AsyncSession, org_id: uuid.UUID, incident
) -> None:
    try:
        user_ids = await org_user_ids_with_roles(db, org_id, ("admin", "operator"))
        await emit_to_users(
            db,
            org_id,
            user_ids,
            event_type="incident.created",
            category=CATEGORY_INCIDENT,
            title=f"New incident: {incident.title}",
            link=f"/dashboard/incidents/detail?id={incident.id}",
            incident_id=incident.id,
        )
    except Exception:  # noqa: BLE001
        _log.exception("incident.created notification failed incident=%s", incident.id)


@router.get(
    "/{incident_id}/integration-links",
    response_model=IncidentIntegrationLinkListResponse,
    summary="List external commits, pull requests, and merge requests linked to an incident",
)
async def list_incident_integration_links(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    rows = await IncidentIntegrationLinkRepo.list_for_incident(db, org_id, incident_id)
    # A ticket that ticket sync keeps in step carries the status last agreed
    # with the provider, in both vocabularies (M1-140).
    from backend.db.repos import IntegrationConnectorRepo, TicketSyncStateRepo
    from backend.services.ticket_sync import normalized_status_map

    states = {
        (state.integration_connector_id, state.external_ticket_id): state
        for state in await TicketSyncStateRepo.list_for_incident(
            db, org_id, incident_id
        )
    }
    items = []
    for row in rows:
        item = IncidentIntegrationLinkResponse.model_validate(row)
        state = states.get((row.connector_id, row.external_id))
        connector = (
            await IntegrationConnectorRepo.get_by_id(db, org_id, row.connector_id)
            if state is not None
            else None
        )
        if (
            state is not None
            and connector is not None
            and connector.is_enabled
            and config_flag(connector.config, "ticket_sync_enabled", False)
        ):
            # The ticket's status in the provider's words. The state row is
            # created with the ticket, so until a status has been agreed
            # there is nothing to report.
            synced = state.last_synced_status is not None
            status_map = normalized_status_map(connector.kind, state.status_map)
            item.ticket_sync = IncidentTicketSyncSummary(
                ticket_status=status_map.get(state.last_synced_status or ""),
                direction=state.sync_direction if synced else None,
                synced_at=state.last_synced_at if synced else None,
            )
        items.append(item)
    return IncidentIntegrationLinkListResponse(items=items, total=len(items))


async def _notify_channels(
    db: AsyncSession,
    incident_id: uuid.UUID,
    org_id: uuid.UUID,
    event_type: str,
    *,
    edit_only: bool = False,
    previous_team_id: uuid.UUID | None = None,
    previous_team_only: bool = False,
) -> None:
    """Best-effort: post an incident card to enabled Notification Channels.

    Must be called *after* the incident change is committed so the background
    delivery (which opens its own DB session) sees the new state. With
    ``edit_only`` the cards already posted are edited in place and nothing new
    is posted (see :func:`_refresh_channel_cards`). With ``previous_team_only``
    only the channels of the team the incident left (``previous_team_id``) get
    that edit; the current team's channels are left to the event scheduled
    for them.

    We first check - on the already-committed request session - whether any
    enabled channel even wants notifications. Only then do we spawn the
    fire-and-forget delivery task. This keeps the hot path cheap and, crucially,
    avoids opening a second concurrent session when there is nothing to deliver.
    Never raises into the request path - channel delivery is non-critical.
    """
    try:
        connectors = await BotConnectorRepo.list_all(db, org_id, enabled_only=True)
        wants = any(
            "notifications" in (c.allowed_capabilities or []) for c in connectors
        )
        if not wants:
            return

        from backend.api.deps import get_current_session_factory
        from backend.bots.notifier import schedule_incident_event

        factory = get_current_session_factory()
        schedule_incident_event(
            factory,
            org_id=org_id,
            event_type=event_type,
            incident_id=incident_id,
            base_url=os.environ.get("OPSMENDER_PUBLIC_URL"),
            edit_only=edit_only,
            previous_team_id=previous_team_id,
            previous_team_only=previous_team_only,
        )
    except Exception:  # pragma: no cover - delivery is best-effort
        _log.warning("incident channel notify skipped", exc_info=True)


async def _refresh_channel_cards(
    db: AsyncSession,
    incident_id: uuid.UUID,
    org_id: uuid.UUID,
    *,
    previous_team_id: uuid.UUID | None = None,
) -> None:
    """After a committed ownership change (release, take, assign, reassign,
    a service handoff, a reopen, a bulk change, a session override), edit the
    incident card already in each channel so it names who holds the incident
    now and offers Acknowledge again once nobody does.
    Platforms that cannot edit get nothing new, except link-button channels
    (Teams Workflows) when the status changed since their last card, on reopen.
    Nobody is paged. A move to another team passes the team it left, whose
    scoped channels get one last edit saying it moved (see
    :func:`backend.bots.notifier.deliver_incident_event`)."""
    await _notify_channels(
        db,
        incident_id,
        org_id,
        "incident.updated",
        edit_only=True,
        previous_team_id=previous_team_id,
    )


async def _owner_team_id(
    db: AsyncSession, org_id: uuid.UUID, incident: Incident
) -> uuid.UUID | None:
    """The team whose scoped channels hold the incident's card now: the
    team the notifier filters channels by."""
    from backend.bots.notifier import _resolve_incident_team

    return (await _resolve_incident_team(db, org_id, incident))[0]


def _tier0_max_session_seconds() -> int:
    try:
        return Config.load().tier0.max_session_seconds
    except (FileNotFoundError, ValueError):
        return 600


def _aware(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _to_session_response(session) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        incident_id=session.incident_id,
        workflow_profile_id=getattr(session, "workflow_profile_id", None),
        model_config_id=getattr(session, "model_config_id", None),
        tier=session.tier,
        model_provider=session.model_provider,
        model_id=session.model_id,
        status=session.status,
        summary=session.summary,
        queued_at=getattr(session, "queued_at", None),
        queue_expires_at=getattr(session, "queue_expires_at", None),
        queue_reason=getattr(session, "queue_reason", None),
        force_started=bool(getattr(session, "force_started", False)),
        capacity_warning=None,
        started_at=session.started_at,
        ended_at=session.ended_at,
        tier0_max_session_seconds=_tier0_max_session_seconds()
        if int(session.tier) == 0
        else None,
    )


def _assignment_title(assigned_by: str) -> str:
    if assigned_by == "self_ack":
        return "Ownership acknowledged"
    if assigned_by in ("admin_force", "team_force"):
        return "Ownership force-taken"
    if assigned_by == "manual":
        return "Ownership reassigned"
    return "Ownership updated"


def _assignment_body(assigned_by: str, actor_label: str | None) -> str | None:
    if actor_label is None:
        return None
    if assigned_by == "self_ack":
        return f"{actor_label} acknowledged the page and became the current owner."
    if assigned_by in ("admin_force", "team_force"):
        return f"{actor_label} force-took the incident from the command surface."
    if assigned_by == "manual":
        return f"{actor_label} was assigned as the current owner."
    return f"{actor_label} became the current owner."


def _user_display(user) -> tuple[str | None, str | None]:
    """(display_name, email) for a user, or (None, None) when the user is
    missing or soft-deleted - the frontend then renders 'Deleted user <id>'."""
    if user is None or getattr(user, "deleted_at", None) is not None:
        return None, None
    full = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return (full or user.username), user.email


# AI session statuses that count as "in progress" for the list indicator.
_IN_PROGRESS_SESSION_STATUSES = {"queued", "active", "awaiting_approval"}


def _resolve_ai_session(sessions) -> tuple[bool, str | None]:
    """Pick the representative AI-session state for an incident.

    ``sessions`` is the incident's sessions newest-first. An in-progress session
    (`active` / `awaiting_approval`) wins; otherwise the most recent session's
    status is reported. Returns ``(ai_session_active, ai_session_status)`` -
    ``(False, None)`` when the incident has never had a session.
    """
    if not sessions:
        return False, None
    in_progress = next(
        (s for s in sessions if s.status in _IN_PROGRESS_SESSION_STATUSES),
        None,
    )
    if in_progress is not None:
        return True, in_progress.status
    return False, sessions[0].status


def _resolve_responder_from(
    assignment,
    pages,
    user_by_id: dict,
    *,
    incident_status: str,
) -> dict:
    """Resolve responder/assignment state from already-fetched rows.

    Acknowledged (active assignment) wins; otherwise the latest escalation page
    is the current target - ``awaiting`` at the first level, ``escalated`` after.
    ``pages`` must be ordered oldest-first (latest page last). Only the
    chain's recorded pages count: delivery attempts and responder requests
    never change who the incident is awaiting. Terminal incidents retain page
    history and any existing owner, but never await a historical target.
    """
    chain_pages = [page for page in pages if page.channel == "recorded"]
    latest = chain_pages[-1] if chain_pages else None

    ack_uid = assignment.assigned_to if assignment is not None else None
    esc_uid = latest.user_id if latest is not None else None
    esc_step = latest.step_index if latest is not None else None

    if ack_uid is not None:
        state, resp_uid = "assigned", ack_uid
    elif esc_uid is not None and incident_status not in {"resolved", "merged"}:
        state = "escalated" if (esc_step or 0) > 0 else "awaiting"
        resp_uid = esc_uid
    else:
        state, resp_uid = "unassigned", None

    resp_name, resp_email = _user_display(user_by_id.get(resp_uid))
    ack_name, _ = _user_display(user_by_id.get(ack_uid))
    esc_name, _ = _user_display(user_by_id.get(esc_uid))
    return {
        "responder_user_id": resp_uid,
        "responder_display_name": resp_name,
        "responder_email": resp_email,
        "responder_state": state,
        "acknowledged_by_user_id": ack_uid,
        "acknowledged_by_display_name": ack_name,
        "escalated_to_user_id": esc_uid,
        "escalated_to_display_name": esc_name,
    }


async def _to_incident_response(
    db: AsyncSession, org_id: uuid.UUID, incident
) -> IncidentResponse:
    data = IncidentResponse.model_validate(incident).model_dump()
    team_id = incident.team_id
    if incident.service_id is not None:
        service = await ServiceRepo.get_by_id(db, org_id, incident.service_id)
        if service is not None:
            data["service_name"] = service.name
            team_id = team_id or service.team_id
    if team_id is not None:
        # A reassignment wins over the service's team.
        data["team_id"] = team_id
        team = await TeamRepo.get_by_id(db, org_id, team_id)
        data["team_name"] = team.name if team is not None else None
    # include_deleted=True: historical responder references must render a
    # fallback display (e.g. "deleted_user-<id>") rather than crashing.
    user_by_id = {
        u.id: u for u in await UserRepo.list_all(db, limit=1000, include_deleted=True)
    }
    assignment = await IncidentAssignmentRepo.get_active(db, org_id, incident.id)
    pages = list(await IncidentPageRepo.list_for_incident(db, org_id, incident.id))
    data.update(
        _resolve_responder_from(
            assignment, pages, user_by_id, incident_status=incident.status
        )
    )
    sessions = await SessionRepo.list_by_incident(db, org_id, incident.id)
    active, status = _resolve_ai_session(sessions)
    data["ai_session_active"] = active
    data["ai_session_status"] = status
    return IncidentResponse(**data)


async def _to_incident_list_response(
    db: AsyncSession, org_id: uuid.UUID, incidents
) -> list[IncidentResponse]:
    services = await ServiceRepo.list_all(db, org_id)
    teams = await TeamRepo.list_all(db, org_id)
    service_by_id = {service.id: service for service in services}
    team_by_id = {team.id: team for team in teams}
    user_by_id = {
        u.id: u for u in await UserRepo.list_all(db, limit=1000, include_deleted=True)
    }
    # Batch all per-incident lookups into one query each instead of N+1.
    incident_ids = [incident.id for incident in incidents]
    assignment_by_incident = await IncidentAssignmentRepo.get_active_for_incidents(
        db, org_id, incident_ids
    )
    pages_by_incident = await IncidentPageRepo.list_for_incidents(
        db, org_id, incident_ids
    )
    sessions_by_incident = await SessionRepo.list_for_incidents(
        db, org_id, incident_ids
    )
    responses: list[IncidentResponse] = []
    for incident in incidents:
        data = IncidentResponse.model_validate(incident).model_dump()
        team_id = incident.team_id
        if incident.service_id is not None:
            service = service_by_id.get(incident.service_id)
            if service is not None:
                data["service_name"] = service.name
                team_id = team_id or service.team_id
        if team_id is not None:
            data["team_id"] = team_id
            team = team_by_id.get(team_id)
            data["team_name"] = team.name if team is not None else None
        data.update(
            _resolve_responder_from(
                assignment_by_incident.get(incident.id),
                pages_by_incident.get(incident.id, []),
                user_by_id,
                incident_status=incident.status,
            )
        )
        active, status = _resolve_ai_session(sessions_by_incident.get(incident.id, []))
        data["ai_session_active"] = active
        data["ai_session_status"] = status
        responses.append(IncidentResponse(**data))
    return responses


async def _create_incident_record(
    db: AsyncSession,
    org_id: uuid.UUID,
    body: IncidentCreate,
):
    service = None
    if body.service_id is not None:
        service = await ServiceRepo.get_by_id(db, org_id, body.service_id)
        if service is None or not service.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Manual incidents must be linked to an active service.",
            )

    selected_model = await choose_model_for_incident_service(
        db,
        org_id,
        service_id=body.service_id,
    )

    # v1 priority comes from the selected service when one is present.
    # Synthetic test incidents may remain unbound and use severity mapping.
    payload = {
        "title": body.title,
        "description": body.description,
        "severity": body.severity,
        "source": body.external_source,
    }
    priority_result = await compute_priority_for_payload(
        db,
        org_id,
        payload,
        service_id=body.service_id,
    )
    incident = await IncidentRepo.create(
        db,
        org_id,
        title=body.title,
        description=body.description,
        severity=body.severity,
        priority=priority_result.priority,
        response_mode=priority_result.response_mode,
        service_id=body.service_id,
        ingestion_model_config_id=(
            None if selected_model is None else selected_model.id
        ),
        external_id=body.external_id,
        external_source=body.external_source,
    )
    await page_new_incident(db, org_id, incident)
    return incident


@router.post(
    "",
    response_model=IncidentCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new incident (auto-starts a T0 session; T1/T2 wait for ACK)",
)
async def create_incident(
    body: IncidentCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    if body.service_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manual incidents must be linked to an active service.",
        )
    incident = await _create_incident_record(db, org_id, body)
    await db.commit()
    await _emit_incident_created_notification(db, org_id, incident)
    await db.commit()
    await _notify_channels(db, incident.id, org_id, "incident.created")
    auto_status, reason, tier = await _resolve_auto_start_on_create(
        request, db, org_id, incident
    )
    inc_resp = await _to_incident_response(db, org_id, incident)
    return IncidentCreateResponse(
        **inc_resp.model_dump(),
        resolved_tier=tier,
        auto_start_status=auto_status,
        auto_start_reason=reason,
        auto_start_message=_auto_start_message(
            context="created", tier=tier, status=auto_status, reason=reason
        ),
    )


_TIER_LABEL = {
    0: "Tier 0 (Autonomous)",
    1: "Tier 1 (Approval Required)",
    2: "Tier 2 (Advisory Only)",
}
_AUTO_START_REASON_PRETTY = {
    "no_enabled_model": "no enabled model configured",
}


def _auto_start_message(
    *, context: str, tier: int, status: str, reason: str | None
) -> str:
    """User-facing toast copy for an auto-start outcome.

    ``context`` is ``"created"`` (incident creation) or ``"acknowledged"``.
    """
    label = _TIER_LABEL.get(tier, f"Tier {tier}")
    verb = "created" if context == "created" else "acknowledged"
    if status == "queued":
        return f"Incident {verb}. AI session auto-started under {label}."
    if status == "failed":
        pretty = _AUTO_START_REASON_PRETTY.get(reason or "", reason or "unknown error")
        return f"Incident {verb}. AI session auto-start failed: {pretty}."
    # status == "skipped"
    if reason == "auto_start_deferred_to_ack":
        return (
            "Incident created. Acknowledge it, then start the AI session "
            f"(starts under {label})."
        )
    if reason == "auto_start_deferred_to_manual_start":
        return f"Incident acknowledged. Start the AI session when ready ({label})."
    return f"Incident {verb}."


async def _resolve_auto_start_on_create(
    request: Request, db: AsyncSession, org_id: uuid.UUID, incident
) -> tuple[str, str | None, int]:
    """Decide + (for T0) schedule an AI session for a freshly created incident.

    Returns ``(status, reason, tier)``: ``queued`` (T0 session scheduled),
    ``skipped`` (T1/T2 → waits for ACK), or ``failed`` (e.g. no model). Never
    raises - incident creation must succeed regardless of the auto-start outcome.
    """
    try:
        policy = await load_auto_start_policy(
            db, org_id, request.app.state.config, incident=incident
        )
        tier = policy.session_tier
        skip = auto_start_skip_reason(incident, dedup_action="created", policy=policy)
        if skip is not None:
            await dispatch_incident_created(
                request.app,
                org_id=org_id,
                incident_id=incident.id,
                auto_start_tier=None,
            )
            return ("skipped", skip, tier)
        model = await choose_model_for_incident_service(
            db,
            org_id,
            service_id=incident.service_id,
            ingestion_model_config_id=getattr(
                incident, "ingestion_model_config_id", None
            ),
        )
        if model is None:
            _log.warning(
                "incident.auto_start: no_enabled_model incident=%s tier=%s",
                incident.id,
                tier,
            )
            await dispatch_incident_created(
                request.app,
                org_id=org_id,
                incident_id=incident.id,
                auto_start_tier=None,
            )
            return ("failed", "no_enabled_model", tier)
        if request.app.state.config.deployment.mode == "monolith":
            schedule_auto_started_session(
                request.app,
                org_id=org_id,
                incident_id=incident.id,
                tier=tier,
            )
        else:
            await dispatch_incident_created(
                request.app,
                org_id=org_id,
                incident_id=incident.id,
                auto_start_tier=tier,
            )
        _log.info("incident.auto_start: queued incident=%s tier=%s", incident.id, tier)
        return ("queued", None, tier)
    except Exception:  # noqa: BLE001 - never block incident creation
        _log.exception("incident.auto_start: resolve_failed incident=%s", incident.id)
        return ("failed", "auto_start_error", 2)


async def _resolve_auto_start_on_ack(
    request: Request, db: AsyncSession, org_id: uuid.UUID, incident
) -> tuple[str, str | None, int]:
    """Acknowledgment no longer auto-starts the AI session.

    Tier 1/2 sessions are started explicitly by an operator *after* acknowledging
    (the ACK gate in ``create_session`` enforces ack-first). A Tier 0 incident
    already started its session at creation. This returns a ``skipped`` status so
    the ACK response carries clear "now start the session" copy. Never raises.
    """
    try:
        policy = await load_auto_start_policy(
            db, org_id, request.app.state.config, incident=incident
        )
        return ("skipped", "auto_start_deferred_to_manual_start", policy.session_tier)
    except Exception:  # noqa: BLE001 - never block acknowledgment
        _log.exception(
            "incident.ack_auto_start: resolve_failed incident=%s", incident.id
        )
        return ("skipped", "auto_start_deferred_to_manual_start", 2)


@router.post(
    "/fire-test",
    response_model=FireTestIncidentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a synthetic incident and conditionally auto-start Tier 0",
)
async def fire_test_incident(
    body: FireTestIncidentRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    service_name = None
    if body.service_id is not None:
        service = await ServiceRepo.get_by_id(db, org_id, body.service_id)
        if service is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Service not found",
            )
        service_name = service.name

    scope = f" for {service_name}" if service_name else ""
    incident = await _create_incident_record(
        db,
        org_id,
        IncidentCreate(
            title=f"TEST · synthetic alert{scope}",
            description=(
                f"Synthetic alert fired from the Incidents page{scope}. "
                "Use this to verify ingestion, paging, sessions, and operator "
                "workflow end to end."
            ),
            severity="high",
            service_id=body.service_id,
            external_id=f"test-{uuid.uuid4()}",
            external_source="opsmender-test",
        ),
    )
    await db.commit()
    await _emit_incident_created_notification(db, org_id, incident)
    await db.commit()
    await _notify_channels(db, incident.id, org_id, "incident.created")
    auto_status, reason, tier = await _resolve_auto_start_on_create(
        request, db, org_id, incident
    )
    return FireTestIncidentResponse(
        incident=await _to_incident_response(db, org_id, incident),
        resolved_tier=tier,
        auto_start_status=auto_status,
        auto_start_reason=reason,
        message=_auto_start_message(
            context="created", tier=tier, status=auto_status, reason=reason
        ),
    )


@router.get(
    "",
    response_model=IncidentListResponse,
    summary="List incidents",
)
async def list_incidents(
    status_filter: list[str] | None = Query(None, alias="status"),
    severity: list[str] | None = Query(None),
    service_id: uuid.UUID | None = Query(None),
    team_id: list[uuid.UUID] | None = Query(None),
    source: list[str] | None = Query(None),
    updated_from: datetime | None = Query(None),
    updated_to: datetime | None = Query(None),
    query: str | None = Query(None, alias="q"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    # Multi-value OR filters: repeated query params (e.g. ?status=open&status=in_progress).
    # Closed is no longer a lifecycle state; an all-invalid status query
    # intentionally returns no rows instead of broadening to the full list.
    requested_statuses = status_filter
    allowed_statuses = {"open", "in_progress", "resolved", "merged"}
    status_filter = [
        value for value in (status_filter or []) if value in allowed_statuses
    ] or None

    # Drop unknown values so a stray value can't make the result empty.
    allowed_severities = {"critical", "high", "medium", "low"}
    allowed_sources = {"manual", "ingested"}
    severity = [s for s in (severity or []) if s in allowed_severities] or None
    source = [s for s in (source or []) if s in allowed_sources] or None

    # Merged (combined) incidents are folded away - hidden from the default list
    # unless the caller explicitly asks for status=merged.
    exclude_statuses = ["merged"]

    # One grouped query counts the incidents by status and severity, so a
    # caller reads "open" or "critical and open" from this request and need
    # not ask again for each number. The counts follow every filter but
    # status and severity, and never include a merged incident.
    counts = await IncidentRepo.count_by_status_and_severity(
        db,
        org_id,
        service_id=service_id,
        team_id=team_id,
        source=source,
        updated_from=updated_from,
        updated_to=updated_to,
        query=query,
        exclude_statuses=exclude_statuses,
    )
    status_severity_counts = [
        IncidentStatusSeverityCount(status=status, severity=sev, count=count)
        for (status, sev), count in sorted(
            counts.items(), key=lambda item: (item[0][0], item[0][1] or "")
        )
    ]
    if requested_statuses and status_filter is None:
        return IncidentListResponse(
            items=[], total=0, status_severity_counts=status_severity_counts
        )

    items = await IncidentRepo.list_all(
        db,
        org_id,
        status=status_filter,
        severity=severity,
        service_id=service_id,
        team_id=team_id,
        source=source,
        updated_from=updated_from,
        updated_to=updated_to,
        query=query,
        exclude_statuses=exclude_statuses,
        limit=limit,
        offset=offset,
    )
    total = await IncidentRepo.count_all(
        db,
        org_id,
        status=status_filter,
        severity=severity,
        service_id=service_id,
        team_id=team_id,
        source=source,
        updated_from=updated_from,
        updated_to=updated_to,
        query=query,
        exclude_statuses=exclude_statuses,
    )
    return IncidentListResponse(
        items=await _to_incident_list_response(db, org_id, items),
        total=total,
        status_severity_counts=status_severity_counts,
    )


async def _record_incident_deletion(
    db: AsyncSession,
    org_id: uuid.UUID,
    incident,
    user: User,
    *,
    bulk: bool,
    merged_into: uuid.UUID | None = None,
) -> None:
    """One Activity entry per permanently deleted incident, written in the same
    transaction as the deletion, so a failed write rolls the deletion back.
    ``merged_into`` names the incident it was combined into, deleted with it."""
    parameters = {
        "actor": user.username,
        "actor_id": str(user.id),
        "incident_id": str(incident.id),
        "title": incident.title,
    }
    if merged_into is not None:
        parameters["merged_into_incident_id"] = str(merged_into)
    await AuditEntryRepo.create(
        db,
        org_id,
        session_id=None,
        tier=0,
        entry_type="incident_deleted",
        tool_name="bulk_delete_incidents" if bulk else "delete_incident",
        tool_parameters=parameters,
        result={"ok": True},
    )


async def _delete_incidents(
    request: Request,
    db: AsyncSession,
    org_id: uuid.UUID,
    incidents: list,
    user: User,
    *,
    bulk: bool,
) -> None:
    """Permanently delete ``incidents`` and every incident combined into them
    (O-13): a merged incident left behind would have no primary, and its
    alert would be skipped when it fires again. Each gets its own Activity
    entry; the merged ones go first, while their pointer still names the
    incident they were combined into."""
    merged = await IncidentRepo.list_merged_tree(
        db, org_id, [incident.id for incident in incidents], for_update=True
    )
    doomed = [*merged, *incidents]
    session_ids: list[uuid.UUID] = []
    for incident in doomed:
        await cancel_auto_start_for_incident(request.app, incident_id=incident.id)
        sessions = await SessionRepo.list_by_incident(db, org_id, incident.id)
        session_ids.extend(session.id for session in sessions)
    await cancel_session_workflows(request.app, session_ids=session_ids)
    for incident in merged:
        await _record_incident_deletion(
            db,
            org_id,
            incident,
            user,
            bulk=bulk,
            merged_into=incident.merged_into_incident_id,
        )
        await IncidentRepo.delete_permanently(db, org_id, incident.id)
    for incident in incidents:
        await _record_incident_deletion(db, org_id, incident, user, bulk=bulk)
        await IncidentRepo.delete_permanently(db, org_id, incident.id)


@router.delete(
    "/{incident_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Permanently delete an incident",
)
async def delete_incident(
    incident_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id, for_update=True)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    await _delete_incidents(request, db, org_id, [incident], user, bulk=False)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/merged-into",
    response_model=MergedIncidentListResponse,
    summary="List the incidents combined into the given ones",
)
async def list_incidents_merged_into(
    body: MergedIncidentLookupRequest,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin")),
):
    """What a permanent delete of ``incident_ids`` also deletes, so its
    confirmation can name them. A POST only because a full bulk selection
    would not fit in a URL; nothing changes."""
    merged = await IncidentRepo.list_merged_tree(db, org_id, body.incident_ids)
    return MergedIncidentListResponse(
        items=[
            MergedIncidentRef(
                id=item.id,
                title=item.title,
                merged_into_incident_id=item.merged_into_incident_id,
            )
            for item in merged
        ]
    )


@router.get(
    "/{incident_id}/sessions",
    response_model=SessionListResponse,
    summary="List sessions for an incident",
)
async def list_incident_sessions(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    items = await SessionRepo.list_by_incident(db, org_id, incident_id)
    return SessionListResponse(
        items=[_to_session_response(item) for item in items],
        total=len(items),
    )


@router.get(
    "/{incident_id}",
    response_model=IncidentResponse,
    summary="Get a single incident",
)
async def get_incident(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return await _to_incident_response(db, org_id, incident)


@router.patch(
    "/{incident_id}",
    response_model=IncidentResponse,
    summary="Update incident routing and lifecycle fields",
)
async def update_incident(
    incident_id: uuid.UUID,
    body: IncidentUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    # Capture the pre-update status now: update_fields re-selects the row and
    # can refresh this identity-mapped instance to the new status, which would
    # otherwise defeat the resolved-transition guard below.
    prior_status = incident.status
    service_changed = body.service_id_set and body.service_id != incident.service_id
    # Moving an incident to another service hands it to that service's team,
    # so it follows the Reassign rule.
    if service_changed and not await _reassign.can_reassign(db, org_id, incident, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only an admin or a member of this incident's team can move it "
                "to another service."
            ),
        )
    # Resolving, reopening or any other status change follows the Resolve rule.
    status_changed = body.status is not None and body.status != prior_status
    if status_changed and not await _reassign.can_resolve(db, org_id, incident, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only an admin or a member of this incident's team can change "
                "its status. Ask one of them."
            ),
        )
    if service_changed and not (body.handoff_reason or "").strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A handoff note is required to move an incident to another service.",
        )
    if service_changed and prior_status not in _CLOSED_STATUSES:
        await IncidentChainStateRepo.get_for_incident(
            db, org_id, incident_id, for_update=True
        )
    new_service = None
    if body.service_id_set and body.service_id is not None:
        new_service = await ServiceRepo.get_by_id(db, org_id, body.service_id)
        if new_service is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Service not found",
            )
    previous_service = (
        await ServiceRepo.get_by_id(db, org_id, incident.service_id)
        if service_changed and incident.service_id is not None
        else None
    )
    previous_team_id = (
        await _owner_team_id(db, org_id, incident) if service_changed else None
    )

    updated = await IncidentRepo.update_fields(
        db,
        org_id,
        incident_id,
        status=body.status,
        severity=body.severity,
        service_id=body.service_id,
        service_id_set=body.service_id_set,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    # The new service's team handles it now, replacing any reassignment.
    if service_changed and updated.team_id is not None:
        updated.team_id = None
        await db.flush()
    # Whether the move hands the incident to another team, whose channels
    # hold its card from now on; a closed incident can move too.
    team_changed = service_changed and previous_team_id != await _owner_team_id(
        db, org_id, updated
    )
    if service_changed:
        note = (body.handoff_reason or "").strip()
        await record_lifecycle_comment(
            db,
            org_id,
            incident_id=incident_id,
            body=(
                f"Moved from {previous_service.name if previous_service else 'no service'} "
                f"to {new_service.name if new_service else 'no service'}."
                + (f" Note: {note}" if note else "")
            ),
            author_user_id=user.id,
        )

    # A service handoff re-routes a live incident only. A resolved or merged
    # incident just records the new service (KI-037).
    restarted_on_service_change = False
    if service_changed and updated.status not in _CLOSED_STATUSES:
        await IncidentAssignmentRepo.release(db, org_id, incident_id)
        # The previous team stops being chased by staged notifications.
        from backend.paging import notification_escalation as _ne

        await _ne.stop_escalation(
            db, org_id, incident_id=incident_id, status="cancelled"
        )
        if updated.response_mode in ("page", "escalate_immediate"):
            link = await _esc.select_chain_for_incident(
                db,
                org_id,
                service_id=updated.service_id,
                priority=updated.priority,
            )
            if link is not None:
                from backend.paging.channel_factory import build_channel_factory

                await _esc.restart_chain_for_handoff(
                    db,
                    org_id,
                    incident_id=updated.id,
                    chain_id=link.chain_id,
                    mode=updated.response_mode or "page",
                    channel_factory=build_channel_factory(),
                )
                restarted_on_service_change = True
            else:
                await _esc.cancel_chain(db, org_id, incident_id=incident_id)
                await record_lifecycle_comment(
                    db,
                    org_id,
                    incident_id=incident_id,
                    body="No escalation chain matches the new service and priority; no responder was paged.",
                )

    # Resolving stopped the chain, so reopening pages again (S-115). With a
    # service change at the same time, the handoff above already restarted it.
    if prior_status == "resolved" and updated.status not in _CLOSED_STATUSES:
        if service_changed:
            await record_lifecycle_comment(
                db,
                org_id,
                incident_id=incident_id,
                body=(
                    "Reopened. Paging started again from the first level."
                    if restarted_on_service_change
                    else "Reopened."
                ),
                author_user_id=user.id,
            )
        else:
            await page_reopened_incident(db, org_id, updated)

    if body.status != "resolved" and not service_changed:
        await _esc.record_assignee_activity(
            db, org_id, incident_id=incident_id, actor_id=user.id
        )
    if body.status == "resolved" and prior_status != "resolved":
        # Resolving an incident stops any AI sessions still working it.
        await stop_incident_sessions(
            request.app,
            db,
            org_id,
            incident_id,
            reason=f"Incident {body.status} by {user.username}",
        )
        await record_lifecycle_comment(
            db,
            org_id,
            incident_id=incident_id,
            body="Resolved the incident.",
            author_user_id=user.id,
        )
    # A service handoff or a reopen released the owner of a live incident.
    owner_released = (
        service_changed or prior_status == "resolved"
    ) and updated.status not in _CLOSED_STATUSES
    await db.commit()
    if body.status == "resolved" and prior_status != "resolved":
        await _notify_channels(db, incident_id, org_id, "incident.resolved")
    if owner_released:
        await _refresh_channel_cards(
            db, incident_id, org_id, previous_team_id=previous_team_id
        )
    elif team_changed and updated.status in _CLOSED_STATUSES:
        # Resolved and moved in one change: the team it left still shows a
        # live card, and the resolved event above reaches only the new team's
        # channels. Edit the old team's card to say the incident moved.
        await _notify_channels(
            db,
            incident_id,
            org_id,
            "incident.updated",
            edit_only=True,
            previous_team_id=previous_team_id,
            previous_team_only=True,
        )
    if body.status is not None and body.status != prior_status:
        from backend.services.ticket_sync import schedule_ticket_status_sync

        schedule_ticket_status_sync(
            request.app,
            org_id=org_id,
            incident_id=incident_id,
            new_status=body.status,
        )
    refreshed = await IncidentRepo.get_by_id(db, org_id, incident_id)
    assert refreshed is not None
    return await _to_incident_response(db, org_id, refreshed)


@router.get(
    "/{incident_id}/postmortem",
    response_model=IncidentPostmortemResponse,
    summary="Get an incident's postmortem markdown",
)
async def get_incident_postmortem(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    """Sprint 61 Step 4 - return the operator-authored postmortem.

    Returns the stored markdown (``null`` when none), the last edit
    timestamp, and a canonical section template so a fresh editor can
    prefill the recommended structure without the frontend hardcoding it.
    """
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return IncidentPostmortemResponse(
        incident_id=incident.id,
        postmortem_md=incident.postmortem_md,
        postmortem_updated_at=_aware(incident.postmortem_updated_at),
        template=DEFAULT_POSTMORTEM_TEMPLATE,
        can_edit=await _reassign.can_resolve(db, org_id, incident, user),
    )


@router.post(
    "/{incident_id}/postmortem/draft",
    response_model=PostmortemDraftResponse,
    summary="Draft a postmortem/RCA from the incident's AI session trail",
)
async def draft_incident_postmortem(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """v2 Phase 7 - assemble a postmortem draft from the persisted session
    progress (observations / diagnosis / plan) + lifecycle. Deterministic and
    LLM-free; returns the draft for the editor to prefill (does not save)."""
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found"
        )
    sessions = list(await SessionRepo.list_by_incident(db, org_id, incident_id))
    draft = draft_postmortem(incident, sessions)
    return PostmortemDraftResponse(
        incident_id=incident.id,
        draft=draft,
        source_session_ids=[s.id for s in sessions],
    )


@router.put(
    "/{incident_id}/postmortem",
    response_model=IncidentPostmortemResponse,
    summary="Set or clear an incident's postmortem markdown",
)
async def put_incident_postmortem(
    incident_id: uuid.UUID,
    body: IncidentPostmortemUpdate,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """Sprint 61 Step 4 - write the postmortem markdown.

    Passing an empty or whitespace-only string clears the postmortem. Admins
    and operators on the team handling the incident write it (the Resolve
    rule); everyone else reads it.
    """
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    if not await _reassign.can_resolve(db, org_id, incident, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only an admin or a member of this incident's team can write its "
                "postmortem. Ask one of them."
            ),
        )
    await IncidentRepo.set_postmortem(db, org_id, incident_id, body.postmortem_md)
    await db.commit()
    refreshed = await IncidentRepo.get_by_id(db, org_id, incident_id)
    assert refreshed is not None
    return IncidentPostmortemResponse(
        incident_id=refreshed.id,
        postmortem_md=refreshed.postmortem_md,
        postmortem_updated_at=_aware(refreshed.postmortem_updated_at),
        template=DEFAULT_POSTMORTEM_TEMPLATE,
        can_edit=True,
    )


@router.post(
    "/{incident_id}/postmortem/memory-candidates",
    response_model=PostmortemMemoryCandidatesResponse,
    summary="Create memories from the postmortem's Memory-candidates bullets",
)
async def create_postmortem_memory_candidates(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """Turn each bullet under *Memory candidates* into a recallable memory.

    Re-running is safe: a candidate whose text already matches an existing
    memory for the service is skipped. Requires a saved postmortem.
    """
    from backend.api.routes.memories import _require_operator_service_access

    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    # The memories go under the incident's service (Global when it has none),
    # so the memory rules apply: operators file only under their teams'
    # services, and Global memories need an admin.
    await _require_operator_service_access(db, org_id, user, incident.service_id)
    if not (incident.postmortem_md or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Save the postmortem before extracting memory candidates.",
        )

    candidates = extract_memory_candidates(incident.postmortem_md)
    if not candidates:
        return PostmortemMemoryCandidatesResponse(created=0, skipped=0, items=[])

    # Dedup against existing memories for the same service.
    existing = await IncidentMemoryRepo.list_for_org(
        db,
        org_id,
        service_id=incident.service_id,
        global_only=incident.service_id is None,
    )
    existing_titles = {m.title.strip().lower() for m in existing}

    tags: list[str] = []
    if isinstance(incident.severity, str) and incident.severity:
        tags.append(canonicalize_memory_tag(incident.severity))

    items: list[PostmortemMemoryCandidate] = []
    created = 0
    skipped = 0
    for candidate in candidates:
        title = candidate_title(candidate)
        if title.strip().lower() in existing_titles:
            skipped += 1
            items.append(PostmortemMemoryCandidate(title=title, created=False))
            continue
        memory = await IncidentMemoryRepo.create(
            db,
            org_id=org_id,
            service_id=incident.service_id,
            source_incident_id=incident.id,
            title=title,
            summary_md=candidate,
            tags=list(tags),
            created_by_user_id=user.id,
        )
        existing_titles.add(title.strip().lower())
        created += 1
        items.append(
            PostmortemMemoryCandidate(memory_id=memory.id, title=title, created=True)
        )

    await db.commit()
    return PostmortemMemoryCandidatesResponse(
        created=created, skipped=skipped, items=items
    )


async def _comment_to_response(db: AsyncSession, comment) -> IncidentCommentResponse:
    author_label = None
    if comment.author_user_id is not None:
        person = await UserRepo.get_by_id(db, comment.author_user_id)
        if person is not None:
            author_label = person.username
    return IncidentCommentResponse(
        id=comment.id,
        incident_id=comment.incident_id,
        body=comment.body,
        author_user_id=comment.author_user_id,
        author_label=author_label,
        source=comment.source,
        created_at=_aware(comment.created_at) or comment.created_at,
        updated_at=_aware(comment.updated_at) or comment.updated_at,
    )


@router.get(
    "/{incident_id}/comments",
    response_model=IncidentCommentListResponse,
    summary="List operator comments on an incident",
)
async def list_incident_comments(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found"
        )
    comments = await IncidentCommentRepo.list_for_incident(db, org_id, incident_id)
    items = [await _comment_to_response(db, c) for c in comments]
    return IncidentCommentListResponse(items=items, total=len(items))


@router.post(
    "/{incident_id}/comments",
    response_model=IncidentCommentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add an operator comment to an incident",
)
async def create_incident_comment(
    incident_id: uuid.UUID,
    body: IncidentCommentCreate,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found"
        )
    comment = await IncidentCommentRepo.create(
        db,
        org_id,
        incident_id=incident_id,
        body=body.body.strip(),
        author_user_id=user.id,
    )
    # Notify anyone @mentioned in the comment (resolve handles → org users).
    mentions = parse_mentions(comment.body)
    if mentions:
        members = await UserRepo.list_by_org(db, org_id)
        by_username = {m["username"].lower(): m["user_id"] for m in members}
        for handle in mentions:
            target_id = by_username.get(handle)
            if target_id is None or target_id == user.id:
                continue
            await emit_notification(
                db,
                org_id,
                target_id,
                event_type="mention.comment",
                category=CATEGORY_MENTION,
                title=f"{user.username} mentioned you",
                body=comment.body[:200],
                link=_incident_link(incident_id),
                incident_id=incident_id,
            )
    await _esc.record_assignee_activity(
        db, org_id, incident_id=incident_id, actor_id=user.id
    )
    await db.commit()
    await db.refresh(comment)
    return await _comment_to_response(db, comment)


@router.delete(
    "/{incident_id}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an incident comment (author or admin)",
)
async def delete_incident_comment(
    incident_id: uuid.UUID,
    comment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    comment = await IncidentCommentRepo.get_by_id(db, org_id, comment_id)
    if comment is None or comment.incident_id != incident_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found"
        )
    # Only the author or an admin may delete a comment.
    if request_role(user) != "admin" and comment.author_user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the author or an admin can delete this comment.",
        )
    await IncidentCommentRepo.delete(db, org_id, comment_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{incident_id}/timeline",
    response_model=IncidentTimelineResponse,
    summary="Interleaved timeline for an incident command center",
)
async def get_incident_timeline(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    sessions = list(await SessionRepo.list_by_incident(db, org_id, incident_id))
    assignments = list(
        await IncidentAssignmentRepo.list_for_incident(db, org_id, incident_id)
    )
    pages = list(await IncidentPageRepo.list_for_incident(db, org_id, incident_id))
    ingest_logs = list(await IngestLogRepo.list_for_incident(db, org_id, incident_id))
    chain_state = await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id)

    session_labels: dict[uuid.UUID, str] = {}
    session_by_id: dict[uuid.UUID, object] = {}
    for index, session in enumerate(
        sorted(sessions, key=lambda row: _aware(row.started_at) or row.started_at)
    ):
        session_labels[session.id] = f"S{index + 1}"
        session_by_id[session.id] = session

    user_ids = {assignment.assigned_to for assignment in assignments} | {
        page.user_id for page in pages
    }
    user_lookup: dict[uuid.UUID, str] = {}
    for user_id in user_ids:
        person = await UserRepo.get_by_id(db, user_id)
        if person is not None:
            user_lookup[user_id] = person.username

    skill = await SkillRepo.get_for_mcp_server(db, org_id, None)
    skill_def = load_skill_def_text(skill.content_md) if skill is not None else None

    items: list[IncidentTimelineItemResponse] = [
        IncidentTimelineItemResponse(
            id=f"incident:{incident.id}:opened",
            happened_at=_aware(incident.created_at) or incident.created_at,
            lane="response",
            event_type="incident_opened",
            title=(
                "Synthetic alert opened"
                if incident.external_source == "opsmender-test"
                else "Inbound alert opened"
                if incident.external_source
                else "Incident opened manually"
            ),
            body=incident.title,
            status=incident.status,
            metadata={
                "source": incident.external_source or "manual",
                "external_id": incident.external_id,
            },
        )
    ]

    for session in sessions:
        session_label = session_labels.get(session.id)
        provider = (
            f"{session.model_provider}/{session.model_id}"
            if session.model_provider and session.model_id
            else session.model_provider or session.model_id
        )
        items.append(
            IncidentTimelineItemResponse(
                id=f"session:{session.id}:started",
                happened_at=_aware(session.started_at) or session.started_at,
                lane="response",
                event_type="session_started",
                # The session label (S1/S2…), tier, and status ride as
                # separate structured chips on the timeline item, so the title
                # stays a plain description instead of repeating them.
                title="Session started",
                body=provider,
                session_id=session.id,
                session_label=session_label,
                session_tier=session.tier,
                status=session.status,
                metadata={
                    "model_provider": session.model_provider,
                    "model_id": session.model_id,
                },
            )
        )
        if session.ended_at is not None:
            items.append(
                IncidentTimelineItemResponse(
                    id=f"session:{session.id}:ended",
                    happened_at=_aware(session.ended_at) or session.ended_at,
                    lane="response",
                    event_type="session_ended",
                    # Status shows as a colored chip; keep the title plain.
                    title="Session ended",
                    body=session.summary,
                    session_id=session.id,
                    session_label=session_label,
                    session_tier=session.tier,
                    status=session.status,
                )
            )

        audit_entries = list(
            await AuditEntryRepo.list_by_session(db, org_id, session.id)
        )
        pending_starts: dict[str, deque] = defaultdict(deque)
        for entry in audit_entries:
            if entry.entry_type == "tool_call_start" and entry.tool_name:
                pending_starts[entry.tool_name].append(entry)
                continue
            if entry.entry_type == "tool_call_blocked" and entry.tool_name:
                # The class the check that refused the call gave it, as the
                # entry keeps it (M1-176). The skill's class of the name could
                # differ: a name refused before any matching is of no class,
                # while a pattern such as `*` matches it. An entry written
                # before keeps the skill's class.
                recorded = (
                    entry.result.get("classification")
                    if isinstance(entry.result, dict)
                    else None
                )
                items.append(
                    IncidentTimelineItemResponse(
                        id=f"audit:{entry.id}",
                        happened_at=_aware(entry.timestamp) or entry.timestamp,
                        lane="tool",
                        event_type="tool_blocked",
                        title=entry.tool_name,
                        body=entry.block_reason,
                        session_id=session.id,
                        session_label=session_label,
                        session_tier=entry.tier,
                        tool_name=entry.tool_name,
                        safety_class=(
                            recorded
                            if isinstance(recorded, str)
                            else skill_def.classify(entry.tool_name)
                            if skill_def
                            else "unknown"
                        ),
                        tier_decision="blocked",
                        status="blocked",
                        metadata=entry.tool_parameters or {},
                        json_payload=entry.tool_parameters or {},
                    )
                )
                continue
            if entry.entry_type == "tool_call_end" and entry.tool_name:
                start_entry = None
                if pending_starts[entry.tool_name]:
                    start_entry = pending_starts[entry.tool_name].popleft()
                body = None
                if entry.result and entry.result.get("error"):
                    body = str(entry.result.get("error"))
                elif entry.result and entry.result.get("isError"):
                    body = "Tool returned an error result."
                elif entry.duration_ms is not None:
                    body = f"Completed in {entry.duration_ms} ms."
                items.append(
                    IncidentTimelineItemResponse(
                        id=f"audit:{entry.id}",
                        happened_at=_aware(entry.timestamp) or entry.timestamp,
                        lane="tool",
                        event_type="tool_completed",
                        title=entry.tool_name,
                        body=body,
                        session_id=session.id,
                        session_label=session_label,
                        session_tier=entry.tier,
                        tool_name=entry.tool_name,
                        safety_class=(
                            skill_def.classify(entry.tool_name)
                            if skill_def
                            else "unknown"
                        ),
                        tier_decision="permitted",
                        duration_ms=entry.duration_ms,
                        status=(
                            "error"
                            if entry.result
                            and (
                                entry.result.get("error") or entry.result.get("isError")
                            )
                            else "completed"
                        ),
                        metadata=start_entry.tool_parameters
                        if start_entry is not None
                        else {},
                        json_payload=entry.result or {},
                    )
                )

    for assignment in assignments:
        actor_label = user_lookup.get(assignment.assigned_to)
        items.append(
            IncidentTimelineItemResponse(
                id=f"assignment:{assignment.id}:assigned",
                happened_at=_aware(assignment.assigned_at) or assignment.assigned_at,
                lane="response",
                event_type="ownership_assigned",
                title=_assignment_title(assignment.assigned_by),
                body=_assignment_body(assignment.assigned_by, actor_label),
                actor_user_id=assignment.assigned_to,
                actor_label=actor_label,
                metadata={"assigned_by": assignment.assigned_by},
            )
        )
        if assignment.released_at is not None:
            items.append(
                IncidentTimelineItemResponse(
                    id=f"assignment:{assignment.id}:released",
                    happened_at=_aware(assignment.released_at)
                    or assignment.released_at,
                    lane="response",
                    event_type="ownership_released",
                    title="Ownership released",
                    body=(
                        f"{actor_label} was removed as the active owner."
                        if actor_label
                        else "The active owner was released."
                    ),
                    actor_user_id=assignment.assigned_to,
                    actor_label=actor_label,
                )
            )

    for page in pages:
        if page.channel == _responders.RESPONDER_CHANNEL:
            # The lifecycle comment already says who was asked, and by whom.
            continue
        actor_label = user_lookup.get(page.user_id)
        # Responder requests have no chain and no level.
        responder_request = page.chain_id is None and page.step_index is None
        items.append(
            IncidentTimelineItemResponse(
                id=f"page:{page.id}:sent",
                happened_at=_aware(page.sent_at) or page.sent_at,
                lane="response",
                event_type=(
                    "responder_requested"
                    if responder_request
                    else "escalation_step_fired"
                ),
                title=(
                    "Responder request"
                    if responder_request
                    else f"Escalation step {(page.step_index or 0) + 1} fired"
                ),
                body=(
                    f"Did not {'reach' if responder_request else 'page'} "
                    f"{actor_label or str(page.user_id)[:8]}: "
                    f"{_SKIP_REASONS.get(page.delivery_error or '', (page.delivery_error or 'skipped').replace('_', ' '))}."
                    if page.delivery_status == "skipped"
                    else (
                        f"Asked {actor_label or str(page.user_id)[:8]} to help via {page.channel}."
                        if responder_request
                        else f"Paged {actor_label or str(page.user_id)[:8]} via {page.channel}."
                    )
                ),
                actor_user_id=page.user_id,
                actor_label=actor_label,
                status=page.delivery_status,
                metadata={
                    "step_index": page.step_index,
                    "channel": page.channel,
                    "delivery_error": page.delivery_error,
                },
            )
        )
        if page.ack_at is not None:
            items.append(
                IncidentTimelineItemResponse(
                    id=f"page:{page.id}:ack",
                    happened_at=_aware(page.ack_at) or page.ack_at,
                    lane="response",
                    event_type="page_acknowledged",
                    title="Page acknowledged",
                    body=(
                        f"{actor_label or str(page.user_id)[:8]} acknowledged via {page.ack_via or 'chat'}."
                    ),
                    actor_user_id=page.user_id,
                    actor_label=actor_label,
                    status="acknowledged",
                    metadata={"ack_via": page.ack_via},
                )
            )

    for log in ingest_logs:
        # A skipped delivery can carry an explanatory note (a cross-service
        # collision, a repeated recovery). That is not a failure.
        skipped_note = log.dedup_action == "skipped" and bool(log.error)
        items.append(
            IncidentTimelineItemResponse(
                id=f"ingest:{log.id}",
                happened_at=_aware(log.created_at) or log.created_at,
                lane="evidence",
                event_type="alert_evidence",
                title=f"{log.provider} payload received",
                body=(
                    f"Dedup action: skipped. {ingest_note_text(log.error)}"
                    if skipped_note
                    else f"Dedup action: {log.dedup_action}."
                    if log.dedup_action
                    else "Inbound payload captured."
                ),
                status=(
                    log.dedup_action
                    if skipped_note
                    else log.error and "error" or log.dedup_action
                ),
                metadata={"error": log.error},
                json_payload=log.raw_payload,
            )
        )

    if incident.status == "resolved":
        items.append(
            IncidentTimelineItemResponse(
                id=f"incident:{incident.id}:final",
                happened_at=_aware(incident.updated_at) or incident.updated_at,
                lane="response",
                event_type="incident_status_changed",
                title=f"Incident {incident.status.replace('_', ' ')}",
                body=(
                    "Escalation chain finished."
                    if chain_state is not None and chain_state.finished_at is not None
                    else None
                ),
                status=incident.status,
            )
        )

    # v1.2 - operator comments on the timeline.
    comments = await IncidentCommentRepo.list_for_incident(db, org_id, incident_id)
    for comment in comments:
        author_label = None
        if comment.author_user_id is not None:
            author_label = user_lookup.get(comment.author_user_id)
            if author_label is None:
                person = await UserRepo.get_by_id(db, comment.author_user_id)
                author_label = person.username if person is not None else None
        items.append(
            IncidentTimelineItemResponse(
                id=f"comment:{comment.id}",
                happened_at=_aware(comment.created_at) or comment.created_at,
                lane="comment",
                event_type="comment",
                title=f"{author_label} commented" if author_label else "Comment",
                body=comment.body,
                actor_user_id=comment.author_user_id,
                actor_label=author_label,
                metadata={"source": comment.source},
            )
        )

    # v1.2 - notification history: every incident channel post is a timeline event.
    receipts = await IncidentNotificationReceiptRepo.list_for_incident(
        db, org_id, incident_id
    )
    for receipt in receipts:
        platform_label = (receipt.platform or "channel").replace("_", " ").title()
        lifecycle = (
            (receipt.lifecycle_event or "")
            .replace("incident.", "")
            .replace("session.", "session ")
            .replace("_", " ")
            .strip()
        )
        body = (
            f"{lifecycle} → {receipt.external_channel_id}"
            if receipt.external_channel_id
            else (lifecycle or None)
        )
        # M1-100: a card held by a channel's post limit, and one never posted
        # because the channel no longer takes the incident.
        if receipt.delivery_status == "held":
            title = f"Held for {platform_label}"
        elif receipt.delivery_status == "dropped":
            title = f"Not posted to {platform_label}"
        else:
            title = f"Notified {platform_label}"
        items.append(
            IncidentTimelineItemResponse(
                id=f"notification:{receipt.id}",
                happened_at=_aware(receipt.last_sent_at) or receipt.last_sent_at,
                lane="notification",
                event_type="notification_sent",
                title=title,
                body=body,
                status=receipt.delivery_status,
                metadata={
                    "platform": receipt.platform,
                    "lifecycle_event": receipt.lifecycle_event,
                    "channel": receipt.external_channel_id,
                },
            )
        )

    items.sort(key=lambda item: item.happened_at, reverse=True)
    return IncidentTimelineResponse(items=items, total=len(items))


# ---------------------------------------------------------------------------
# Paging panel + incident assignment (Sprint 33)
# ---------------------------------------------------------------------------


# Why a page was recorded as skipped, in words for the incident timeline.
_SKIP_REASONS = {
    "dedup": "already paged on this channel recently",
    "no_recipient": "no address for this channel",
    "channel_unconfigured": "this channel isn't set up",
    "quiet_hours": "quiet hours",
    "maintenance_window": "maintenance window",
    "teams_rebuilding": "Teams delivery is being rebuilt",
    "channel_posts_only": (
        "a Microsoft Teams (Workflows) channel takes incident cards, not personal pages"
    ),
}


def _incident_link(incident_id: uuid.UUID) -> str:
    """In-app link to the incident page (the static export has no
    ``/dashboard/incidents/<id>`` route)."""
    return f"/dashboard/incidents/detail?id={incident_id}"


async def _owner_name(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> str:
    """The current owner's username, for messages about the lock they hold."""
    active = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
    owner = await UserRepo.get_by_id(db, active.assigned_to) if active else None
    return owner.username if owner else "Someone else"


async def _owner_holds_detail(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> str:
    """Who holds the incident, and how to ask for it."""
    owner = await _owner_name(db, org_id, incident_id)
    if await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id) is None:
        # Without an Escalation Chain a takeover request has nowhere to wait
        # for the owner's answer (P2/P3 notify).
        return (
            f"{owner} owns this incident. Ask them to release it, or use Force "
            "take with a reason."
        )
    return (
        f"{owner} owns this incident. "
        "Request a takeover: they have five minutes to hand it over."
    )


async def _owner_changed_detail(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> str:
    """Why an assignment was refused when the owner changed after its check
    (O-19): who holds the incident now, or that nobody does."""
    if await IncidentAssignmentRepo.get_active(db, org_id, incident_id) is None:
        return (
            "The owner changed while you were assigning this incident. "
            "Reload it and try again."
        )
    return await _owner_holds_detail(db, org_id, incident_id)


_CLOSED_STATUSES = ("resolved", "merged")

_CLOSED_MEANWHILE = (
    "The incident was resolved or merged while you were assigning it. "
    "Reload it to see where it stands."
)


async def _acknowledge_refusal(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID, outcome
) -> str | None:
    """Why an acknowledgement outcome refuses the change, or None when it
    went through: someone else holds the incident, the owner changed after
    the check (O-19), or it closed meanwhile. Nothing was written."""
    if outcome.status == "owned_by_other":
        return await _owner_holds_detail(db, org_id, incident_id)
    if outcome.status == "owner_changed":
        return await _owner_changed_detail(db, org_id, incident_id)
    if outcome.status == "closed":
        return _CLOSED_MEANWHILE
    return None


def _ensure_open(incident) -> None:
    if incident.status in _CLOSED_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"The incident is {incident.status}.",
        )


async def _ensure_eligible_owner(db, org_id, user_id: uuid.UUID) -> None:
    if not await _esc.is_eligible_owner(db, org_id, user_id):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="That user can't own incidents (a viewer, inactive or not a member).",
        )


async def _authorize_assignment(
    db: AsyncSession,
    org_id: uuid.UUID,
    incident,
    actor: User,
    target_id: uuid.UUID,
    note: str | None,
):
    """Check who may assign ``target_id`` before anything is written.

    Taking it yourself needs ``can_take`` and no other active owner (they are
    asked through a takeover request instead). Assigning someone else needs an
    admin, or an operator of the handling team assigning another member of
    that team. Replacing a current owner also needs a note. Returns the active
    assignment and whether this replaces someone else.
    """

    active = await IncidentAssignmentRepo.get_active(db, org_id, incident.id)
    replacing = active is not None and active.assigned_to not in (target_id, actor.id)
    if target_id == actor.id:
        if not await _reassign.can_take(db, org_id, incident, actor):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=_reassign.TAKE_FORBIDDEN
            )
        if replacing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=await _owner_holds_detail(db, org_id, incident.id),
            )
        return active, False
    if request_role(actor) != "admin":
        if not await _reassign.can_reassign(db, org_id, incident, actor):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Only an admin or an operator of the team handling this "
                    "incident can assign it to someone else."
                ),
            )
        if await _reassign.on_incident_team(db, org_id, incident, target_id) is False:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Assign it to a member of the team handling this incident.",
            )
    if replacing and not (note or "").strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"{await _owner_name(db, org_id, incident.id)} owns this incident. "
                "Add a note to tell them why you're assigning it to someone else."
            ),
        )
    return active, replacing


async def _replacement_note(
    db: AsyncSession, org_id: uuid.UUID, incident_id, target_id, note: str
) -> str:
    target = await UserRepo.get_by_id(db, target_id)
    previous = await _owner_name(db, org_id, incident_id)
    name = target.username if target is not None else "someone else"
    return (
        f"Assigned the incident to {name}, replacing {previous}. Note: {note.strip()}"
    )


async def _notify_replaced_owner(
    db: AsyncSession,
    org_id: uuid.UUID,
    incident,
    previous_owner_id,
    actor: User,
    note: str,
) -> None:
    await emit_notification(
        db,
        org_id,
        previous_owner_id,
        event_type="incident.reassigned",
        category=CATEGORY_INCIDENT,
        title=f"You no longer own: {incident.title}",
        body=f"{actor.username} assigned it to someone else. Note: {note.strip()}",
        link=_incident_link(incident.id),
        incident_id=incident.id,
    )


async def _ensure_can_act_on_incident(db, org_id, user, incident) -> None:
    """Allow admins/operators globally OR the active assignee (D-021 #9)."""

    if request_role(user) in ("admin", "operator"):
        return
    active = await IncidentAssignmentRepo.get_active(db, org_id, incident.id)
    if active is not None and active.assigned_to == user.id:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Insufficient permissions for this incident",
    )


@router.get(
    "/{incident_id}/paging",
    response_model=IncidentPagingPanelResponse,
    summary="Paging panel for an incident",
)
async def get_incident_paging(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    assignment = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
    suppressed = None
    if incident.suppressed_by_maintenance_window_id is not None:
        mw = await MaintenanceWindowRepo.get_by_id(
            db, org_id, incident.suppressed_by_maintenance_window_id
        )
        if mw is not None:
            suppressed = SuppressedByMaintenanceWindow(
                id=mw.id,
                name=mw.name,
                starts_at=mw.starts_at,
                ends_at=mw.ends_at,
                scope_type=mw.scope_type,
            )
    return IncidentPagingPanelResponse(
        incident_id=incident_id,
        priority=incident.priority,
        response_mode=incident.response_mode,
        service_id=incident.service_id,
        assignment=(
            IncidentAssignmentResponse.model_validate(assignment)
            if assignment is not None
            else None
        ),
        suppressed_by_maintenance_window=suppressed,
        pending_takeover=await _pending_takeover(db, org_id, incident_id),
        can_force_take=(
            await _esc.can_force_takeover(
                db,
                org_id,
                incident=incident,
                active=assignment,
                actor_id=user.id,
                is_admin=request_role(user) == "admin",
            )
            if request_role(user) in ("admin", "operator")
            else False
        ),
        can_take=await _reassign.can_take(db, org_id, incident, user),
        can_reassign=await _reassign.can_reassign(db, org_id, incident, user),
        can_resolve=await _reassign.can_resolve(db, org_id, incident, user),
        can_control_session=await _reassign.can_control_session(
            db, org_id, incident.id, user
        ),
        can_approve=await _reassign.can_approve(db, org_id, incident, user),
        can_manage_responders=await _responders.can_manage_responders(
            db, org_id, incident, user
        ),
        responders=await _responder_items(db, org_id, incident_id),
        responder_requests=await _responder_request_items(db, org_id, incident_id),
        responder_limit=_responders.RESPONDER_LIMIT,
    )


async def _responder_items(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> list[IncidentResponderResponse]:
    rows = await IncidentResponderRepo.list_for_incident(db, org_id, incident_id)
    names: dict[uuid.UUID, str] = {}
    for user_id in {row.user_id for row in rows} | {
        row.added_by for row in rows if row.added_by is not None
    }:
        person = await UserRepo.get_by_id(db, user_id)
        names[user_id] = (
            person.username
            if person is not None
            else f"Deleted user {str(user_id)[:8]}"
        )
    return [
        IncidentResponderResponse(
            user_id=row.user_id,
            username=names[row.user_id],
            added_by_user_id=row.added_by,
            added_by_username=names.get(row.added_by) if row.added_by else None,
            added_at=row.added_at,
        )
        for row in rows
    ]


async def _request_response(db: AsyncSession, row) -> IncidentResponderRequestResponse:
    async def name(user_id):
        person = await UserRepo.get_by_id(db, user_id)
        return (
            person.username
            if person is not None
            else f"Deleted user {str(user_id)[:8]}"
        )

    return IncidentResponderRequestResponse(
        id=row.id,
        incident_id=row.incident_id,
        user_id=row.user_id,
        username=await name(row.user_id),
        requested_by_user_id=row.requested_by,
        requested_by_username=(
            await name(row.requested_by) if row.requested_by is not None else None
        ),
        status=row.status,
        message=row.message,
        created_at=row.created_at,
        expires_at=row.expires_at,
        decided_at=row.decided_at,
    )


async def _responder_request_items(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> list[IncidentResponderRequestResponse]:
    rows = await IncidentResponderRequestRepo.list_pending_for_incident(
        db, org_id, incident_id
    )
    return [await _request_response(db, row) for row in rows]


async def _pending_takeover(
    db: AsyncSession, org_id: uuid.UUID, incident_id: uuid.UUID
) -> PendingTakeoverResponse | None:
    """A live takeover request, so the owner can hand the incident over."""
    state = await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id)
    if state is None or state.pending_takeover_user_id is None:
        return None
    expires = state.pending_takeover_expires_at
    if expires is None:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= datetime.now(timezone.utc):
        return None
    requester = await UserRepo.get_by_id(db, state.pending_takeover_user_id)
    if requester is None:
        return None
    return PendingTakeoverResponse(
        user_id=requester.id, username=requester.username, expires_at=expires
    )


@router.post(
    "/{incident_id}/assign",
    response_model=IncidentAssignmentResponse,
    summary="Take over an incident (or assign someone else)",
)
async def assign_incident(
    incident_id: uuid.UUID,
    body: IncidentAssignRequest,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    # Self-takeover: any authenticated user may grab an unassigned incident
    # via self_ack (incident-scoped authority kicks in afterwards).
    target_user_id = body.user_id or user.id
    if target_user_id != user.id and request_role(user) not in ("admin", "operator"):
        raise HTTPException(
            status_code=403,
            detail="Only admin/operator can assign other users",
        )

    _ensure_open(incident)
    if target_user_id != user.id:
        await _ensure_eligible_owner(db, org_id, target_user_id)
    active, replacing = await _authorize_assignment(
        db, org_id, incident, user, target_user_id, body.note
    )
    note = (
        await _replacement_note(db, org_id, incident_id, target_user_id, body.note)
        if replacing
        else None
    )

    # Taking or assigning ownership acknowledges the incident: paging stops
    # and the owner holds the D-021 lock (KI-021). Taking it for yourself
    # while someone else holds that lock goes through the takeover request
    # instead (S-112); assigning someone else is an explicit reassignment,
    # and it replaces only the owner checked above (O-19).
    outcome = await _esc.acknowledge(
        db,
        org_id,
        incident_id=incident_id,
        assignee_id=target_user_id,
        actor_id=user.id,
        via="web_ui",
        assigned_by="self_ack" if target_user_id == user.id else "manual",
        replace_owner=target_user_id != user.id,
        note=note,
        expected_owner_id=active.assigned_to if active else None,
    )
    if refusal := await _acknowledge_refusal(db, org_id, incident_id, outcome):
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=refusal)
    assignment = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
    assert assignment is not None
    # Notify the assignee when someone else assigns them (self-ack is silent).
    if target_user_id != user.id:
        await emit_notification(
            db,
            org_id,
            target_user_id,
            event_type="incident.assigned",
            category=CATEGORY_INCIDENT,
            title=f"You were assigned: {incident.title}",
            body=f"{user.username} assigned this incident to you.",
            link=_incident_link(incident_id),
            incident_id=incident_id,
        )
    if replacing:
        await _notify_replaced_owner(
            db, org_id, incident, active.assigned_to, user, body.note
        )
    await db.commit()
    await _refresh_channel_cards(db, incident_id, org_id)
    await db.refresh(assignment)
    return IncidentAssignmentResponse.model_validate(assignment)


@router.post(
    "/{incident_id}/release",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Release the active assignment",
)
async def release_incident(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    await _ensure_can_act_on_incident(db, org_id, user, incident)
    active = await IncidentAssignmentRepo.get_active(db, org_id, incident_id)
    if (
        active is not None
        and active.assigned_to != user.id
        and request_role(user) != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the owner or an admin can release this incident.",
        )
    from backend.paging.channel_factory import build_channel_factory

    released = await _esc.release_ownership(
        db,
        org_id,
        incident_id=incident_id,
        actor_id=user.id,
        channel_factory=build_channel_factory(),
    )
    if not released:
        raise HTTPException(status_code=404, detail="No active assignment")
    await db.commit()
    await _refresh_channel_cards(db, incident_id, org_id)
    from fastapi import Response

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/bulk",
    response_model=IncidentBulkActionResponse,
    summary="Run a single action across a set of incidents (Sprint 50)",
)
async def bulk_incident_action(
    body: IncidentBulkActionRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """Apply ``action`` to every id in ``incident_ids``.

    Lifecycle and delete actions are atomic. Legacy acknowledge/reassign
    actions retain per-row result reporting. Both apply the per-incident
    `/assign` rule to each row (who may take or assign, and the note needed to
    replace an owner).

    Acknowledge = acknowledge for the current user (or ``user_id``) through
    the same path as ``/incidents/{id}/ack`` - paging stops and the owner
    holds the lock - AND advance status from ``open`` → ``in_progress``.
    Reassign changes the owner the same way. Resolved and merged incidents
    are reported as failures.

    Resolve/reopen/delete are validated atomically before any row is changed.
    Admins may run them across services. Operators may resolve or reopen only
    when every selected incident belongs to the same service and their team
    handles each one.
    """
    action = body.action
    unique_ids = list(dict.fromkeys(body.incident_ids))

    if action == "handoff":
        return await _bulk_handoff(db, org_id, unique_ids, body, user)

    if action in {"resolve", "reopen", "delete"}:
        incidents_by_id = {}
        # Acquire deletion locks in a stable order for overlapping selections.
        lookup_ids = sorted(unique_ids, key=str) if action == "delete" else unique_ids
        for incident_id in lookup_ids:
            incident = await IncidentRepo.get_by_id(
                db, org_id, incident_id, for_update=action == "delete"
            )
            if incident is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Incident {incident_id} not found",
                )
            incidents_by_id[incident_id] = incident
        incidents = [incidents_by_id[incident_id] for incident_id in unique_ids]

        if action == "delete":
            if request_role(user) != "admin":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only Admins can permanently delete incidents.",
                )
        elif request_role(user) == "operator":
            service_ids = {incident.service_id for incident in incidents}
            if len(service_ids) != 1 or None in service_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "Operators can update incident status only when every "
                        "selected incident belongs to the same service."
                    ),
                )

        allowed_statuses = (
            {"open", "in_progress"} if action == "resolve" else {"resolved"}
        )
        if action != "delete":
            for incident in incidents:
                if not await _reassign.can_resolve(db, org_id, incident, user):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=_reassign.RESOLVE_FORBIDDEN,
                    )
            invalid = [
                incident
                for incident in incidents
                if incident.status not in allowed_statuses
            ]
            if invalid:
                expected = "open or in progress" if action == "resolve" else "resolved"
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"All selected incidents must be {expected} for "
                        f"the {action} action."
                    ),
                )

        if action == "delete":
            await _delete_incidents(
                request, db, org_id, list(incidents), user, bulk=True
            )
        else:
            next_status = "resolved" if action == "resolve" else "open"
            for incident in incidents:
                await IncidentRepo.update_status(db, org_id, incident.id, next_status)
                if action == "resolve":
                    await stop_incident_sessions(
                        request.app,
                        db,
                        org_id,
                        incident.id,
                        reason=f"Incident resolved by {user.username}",
                    )
                else:
                    # Resolving stopped the chain; reopening pages again (S-115).
                    await page_reopened_incident(db, org_id, incident)

        await db.commit()
        if action != "delete":
            from backend.services.ticket_sync import schedule_ticket_status_sync

            for incident in incidents:
                schedule_ticket_status_sync(
                    request.app,
                    org_id=org_id,
                    incident_id=incident.id,
                    new_status=next_status,
                )
        if action == "resolve":
            for incident in incidents:
                await _notify_channels(db, incident.id, org_id, "incident.resolved")
        if action == "reopen":
            # Reopening released any owner; the cards offer Acknowledge again.
            for incident in incidents:
                await _refresh_channel_cards(db, incident.id, org_id)
        return IncidentBulkActionResponse(
            action=action,
            succeeded=len(incidents),
            failed=0,
            items=[
                IncidentBulkActionResult(incident_id=incident.id, ok=True)
                for incident in incidents
            ],
        )

    # Role gate for reassign - match the per-incident /assign route.
    if action == "reassign":
        if body.user_id is None:
            raise HTTPException(
                status_code=400,
                detail="reassign requires user_id",
            )
        if body.user_id != user.id and request_role(user) not in ("admin", "operator"):
            raise HTTPException(
                status_code=403,
                detail="Only admin/operator can reassign other users",
            )
    if action in {"acknowledge", "reassign"} and body.user_id not in (
        None,
        user.id,
    ):
        await _ensure_eligible_owner(db, org_id, body.user_id)

    items: list[IncidentBulkActionResult] = []
    succeeded = 0
    failed = 0
    for incident_id in body.incident_ids:
        try:
            incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
            if incident is None:
                items.append(
                    IncidentBulkActionResult(
                        incident_id=incident_id, ok=False, error="not found"
                    )
                )
                failed += 1
                continue

            if action == "acknowledge":
                target = body.user_id or user.id
                _ensure_open(incident)
                # Acknowledging for someone else assigns them: same rule as a
                # single assignment. A refusal fails this item before anything
                # is written.
                active, replacing = await _authorize_assignment(
                    db, org_id, incident, user, target, body.note
                )
                note = (
                    await _replacement_note(db, org_id, incident_id, target, body.note)
                    if replacing
                    else None
                )
                outcome = await _esc.acknowledge(
                    db,
                    org_id,
                    incident_id=incident_id,
                    assignee_id=target,
                    actor_id=user.id,
                    via="web_ui",
                    assigned_by="self_ack" if target == user.id else "manual",
                    replace_owner=target != user.id,
                    note=note,
                    expected_owner_id=active.assigned_to if active else None,
                )
                if refusal := await _acknowledge_refusal(
                    db, org_id, incident_id, outcome
                ):
                    items.append(
                        IncidentBulkActionResult(
                            incident_id=incident_id, ok=False, error=refusal
                        )
                    )
                    failed += 1
                    continue
                if replacing:
                    await _notify_replaced_owner(
                        db, org_id, incident, active.assigned_to, user, body.note
                    )
                if target != user.id:
                    await emit_notification(
                        db,
                        org_id,
                        target,
                        event_type="incident.assigned",
                        category=CATEGORY_INCIDENT,
                        title=f"You were assigned: {incident.title}",
                        body=f"{user.username} assigned this incident to you.",
                        link=_incident_link(incident_id),
                        incident_id=incident_id,
                    )
                if incident.status == "open":
                    await IncidentRepo.update_status(
                        db, org_id, incident_id, "in_progress"
                    )
            elif action == "reassign":
                _ensure_open(incident)
                # Same rule as a single assignment; a refusal fails this item
                # before anything is written.
                active, replacing = await _authorize_assignment(
                    db, org_id, incident, user, body.user_id, body.note
                )
                note = (
                    await _replacement_note(
                        db, org_id, incident_id, body.user_id, body.note
                    )
                    if replacing
                    else None
                )
                outcome = await _esc.acknowledge(
                    db,
                    org_id,
                    incident_id=incident_id,
                    assignee_id=body.user_id,  # already validated above
                    actor_id=user.id,
                    via="web_ui",
                    assigned_by="manual",
                    replace_owner=True,
                    note=note,
                    expected_owner_id=active.assigned_to if active else None,
                )
                if refusal := await _acknowledge_refusal(
                    db, org_id, incident_id, outcome
                ):
                    items.append(
                        IncidentBulkActionResult(
                            incident_id=incident_id, ok=False, error=refusal
                        )
                    )
                    failed += 1
                    continue
                if replacing:
                    await _notify_replaced_owner(
                        db, org_id, incident, active.assigned_to, user, body.note
                    )
                if body.user_id != user.id:
                    await emit_notification(
                        db,
                        org_id,
                        body.user_id,
                        event_type="incident.assigned",
                        category=CATEGORY_INCIDENT,
                        title=f"You were assigned: {incident.title}",
                        body=f"{user.username} assigned this incident to you.",
                        link=_incident_link(incident_id),
                        incident_id=incident_id,
                    )
            items.append(IncidentBulkActionResult(incident_id=incident_id, ok=True))
            succeeded += 1
        except HTTPException as exc:
            items.append(
                IncidentBulkActionResult(
                    incident_id=incident_id,
                    ok=False,
                    error=str(exc.detail),
                )
            )
            failed += 1
        except Exception as exc:  # noqa: BLE001
            items.append(
                IncidentBulkActionResult(
                    incident_id=incident_id, ok=False, error=str(exc)
                )
            )
            failed += 1

    if succeeded > 0:
        await db.commit()
        # The channel cards name each incident's owner now.
        for item in items:
            if item.ok:
                await _refresh_channel_cards(db, item.incident_id, org_id)
    return IncidentBulkActionResponse(
        action=action, succeeded=succeeded, failed=failed, items=items
    )


@router.post(
    "/{primary_id}/combine",
    response_model=IncidentCombineResponse,
    summary="Combine (merge) secondary incidents into a primary",
)
async def combine_incidents(
    primary_id: uuid.UUID,
    body: IncidentCombineRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """Fold one or more *secondary* incidents into a *primary* incident.

    Each secondary's comments move to the primary (so the combined timeline
    reads as one), its in-progress AI sessions are stopped, its active
    assignment is released, and it transitions to a terminal ``merged`` state
    pointing at the primary - it is never deleted, so the audit trail and
    external fingerprint survive. A system note is added to the primary for each
    folded incident, plus the operator's optional ``note``.
    """
    primary = await IncidentRepo.get_by_id(db, org_id, primary_id)
    if primary is None:
        raise HTTPException(status_code=404, detail="Primary incident not found")
    if primary.status == "merged":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Primary incident is itself merged into another incident.",
        )

    secondary_ids = [sid for sid in dict.fromkeys(body.secondary_ids)]
    if primary_id in secondary_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An incident cannot be combined into itself.",
        )

    secondaries = []
    for sid in secondary_ids:
        sec = await IncidentRepo.get_by_id(db, org_id, sid)
        if sec is None:
            raise HTTPException(
                status_code=404, detail=f"Secondary incident {sid} not found"
            )
        if sec.status == "merged":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Incident {sid} is already merged.",
            )
        # Combining closes the secondary, so it follows the Resolve rule.
        if not await _reassign.can_resolve(db, org_id, sec, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f'Only an admin or a member of the team handling "{sec.title}" '
                    "can combine it into another incident."
                ),
            )
        secondaries.append(sec)

    moved_comments = 0
    stopped_sessions = 0
    for sec in secondaries:
        stopped_sessions += await stop_incident_sessions(
            request.app,
            db,
            org_id,
            sec.id,
            reason=f"Combined into incident {primary_id} by {user.username}",
        )
        moved_comments += await IncidentCommentRepo.repoint(
            db, org_id, from_incident_id=sec.id, to_incident_id=primary_id
        )
        # Capture the secondary's assignee before releasing, so we can tell
        # them their incident was folded into the primary.
        sec_assignment = await IncidentAssignmentRepo.get_active(db, org_id, sec.id)
        sec_assignee = sec_assignment.assigned_to if sec_assignment else None
        await IncidentAssignmentRepo.release(db, org_id, sec.id)
        await IncidentRepo.combine_into(db, org_id, sec.id, primary_id=primary_id)
        if sec_assignee is not None and sec_assignee != user.id:
            await emit_notification(
                db,
                org_id,
                sec_assignee,
                event_type="incident.combined",
                category=CATEGORY_INCIDENT,
                title=f"Incident combined: {sec.title}",
                body=(
                    f"{user.username} combined this incident into “{primary.title}”."
                ),
                link=_incident_link(primary_id),
                incident_id=primary_id,
            )
        await IncidentCommentRepo.create(
            db,
            org_id,
            incident_id=primary_id,
            body=(
                f"Combined incident “{sec.title}” "
                f"({str(sec.id)[:8]}…) into this incident."
            ),
            author_user_id=user.id,
        )

    if body.note and body.note.strip():
        await IncidentCommentRepo.create(
            db,
            org_id,
            incident_id=primary_id,
            body=body.note.strip(),
            author_user_id=user.id,
        )

    await db.commit()
    for sid in secondary_ids:
        await _notify_channels(db, sid, org_id, "incident.resolved")

    refreshed = await IncidentRepo.get_by_id(db, org_id, primary_id)
    assert refreshed is not None
    return IncidentCombineResponse(
        primary=await _to_incident_response(db, org_id, refreshed),
        merged_incident_ids=secondary_ids,
        moved_comments=moved_comments,
        stopped_sessions=stopped_sessions,
    )


@router.get(
    "/{primary_id}/merged",
    response_model=IncidentListResponse,
    summary="List secondary incidents combined into this one",
)
async def list_merged_incidents(
    primary_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    primary = await IncidentRepo.get_by_id(db, org_id, primary_id)
    if primary is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    merged = await IncidentRepo.list_merged_into(db, org_id, primary_id)
    return IncidentListResponse(
        items=await _to_incident_list_response(db, org_id, merged),
        total=len(merged),
    )


# ---------------------------------------------------------------------------
# Escalation chain actions (Sprint 34)
# ---------------------------------------------------------------------------


@router.get(
    "/{incident_id}/chain",
    response_model=IncidentChainPanelResponse,
    summary="Chain state + page log for an incident",
)
async def get_incident_chain(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(get_current_user),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    state = await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id)
    pages = await IncidentPageRepo.list_for_incident(db, org_id, incident_id)
    return IncidentChainPanelResponse(
        incident_id=incident_id,
        state=(
            IncidentChainStateResponse.model_validate(state)
            if state is not None
            else None
        ),
        pages=[IncidentPageResponse.model_validate(p) for p in pages],
    )


@router.post(
    "/{incident_id}/ack",
    response_model=IncidentChainPanelResponse,
    summary="Ack an incident (button click / slash command / web UI / API)",
)
async def ack_incident(
    incident_id: uuid.UUID,
    body: IncidentAckRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ensure_open(incident)
    if not await _reassign.can_take(db, org_id, incident, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=_reassign.TAKE_FORBIDDEN
        )
    cancelled_queued = await SessionRepo.cancel_queued_for_incident(
        db,
        org_id,
        incident_id,
        reason="Incident was acknowledged before AI capacity became available.",
    )
    outcome = await _esc.acknowledge(
        db,
        org_id,
        incident_id=incident_id,
        assignee_id=user.id,
        via=body.via,
    )
    if outcome.status == "owned_by_other":
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=await _owner_holds_detail(db, org_id, incident_id),
        )
    await db.commit()
    for session in cancelled_queued:
        schedule_session_chat_event(
            request.app.state.session_factory,
            org_id=org_id,
            task_registry=request.app.state.background_tasks,
            event_type="session.queue_cancelled",
            session_id=session.id,
        )
    await _notify_channels(db, incident_id, org_id, "incident.acknowledged")
    # Transition linked tickets to the acknowledged-mapped status. The
    # no-backward guardrail in the sync service protects already-progressed
    # tickets.
    from backend.services.ticket_sync import schedule_ticket_status_sync

    schedule_ticket_status_sync(
        request.app,
        org_id=org_id,
        incident_id=incident_id,
        new_status="acknowledged",
    )
    # T1/T2 sessions start on acknowledgment (T0 already started at creation).
    # Duplicate acks are safe - an active session short-circuits this.
    auto_status, reason, tier = await _resolve_auto_start_on_ack(
        request, db, org_id, incident
    )
    state = await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id)
    pages = await IncidentPageRepo.list_for_incident(db, org_id, incident_id)
    return IncidentChainPanelResponse(
        incident_id=incident_id,
        state=(
            IncidentChainStateResponse.model_validate(state)
            if state is not None
            else None
        ),
        pages=[IncidentPageResponse.model_validate(p) for p in pages],
        auto_start_status=auto_status,
        auto_start_reason=reason,
        resolved_tier=tier,
        auto_start_message=_auto_start_message(
            context="acknowledged", tier=tier, status=auto_status, reason=reason
        ),
    )


@router.post(
    "/{incident_id}/take",
    response_model=IncidentChainPanelResponse,
    summary="Request takeover, confirm one, or force-take with a reason",
)
async def take_incident(
    incident_id: uuid.UUID,
    body: IncidentTakeRequest,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    _ensure_open(incident)
    if body.force:
        reason = (body.reason or "").strip()
        if not reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Explain why you need to force-take this incident.",
            )
        result = await _esc.handle_force_takeover(
            db,
            org_id,
            incident_id=incident_id,
            actor_id=user.id,
            reason=reason,
            is_admin=request_role(user) == "admin",
        )
        if result != "taken":
            await db.rollback()
            raise HTTPException(
                status_code=(
                    status.HTTP_403_FORBIDDEN
                    if result == "forbidden"
                    else status.HTTP_409_CONFLICT
                ),
                detail={
                    "forbidden": "Only an admin or a member of the owner's service team can force-take this incident.",
                    "not_owned_by_other": "Nobody else owns this incident. Use Take instead.",
                    "closed": "The incident is closed.",
                }[result],
            )
    elif body.confirm:
        # Only the current owner can hand the incident over (KI-032).
        result = await _esc.handle_takeover_confirm(
            db, org_id, incident_id=incident_id, actor_id=user.id
        )
        if result == "not_owner":
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the current owner can confirm a takeover.",
            )
        if result in {"none", "expired", "ineligible"}:
            # An expired or ineligible request is cleared; keep that.
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "none": "There is no pending takeover request.",
                    "expired": "The takeover request expired.",
                    "ineligible": "The requester can no longer own incidents.",
                }[result],
            )
    else:
        if not await _reassign.can_take(db, org_id, incident, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=_reassign.TAKE_FORBIDDEN
            )
        result = await _esc.handle_takeover_request(
            db, org_id, incident_id=incident_id, requester_id=user.id
        )
        if result == "requires_admin":
            # No Escalation Chain holds this incident, so a takeover request
            # has nowhere to wait for the owner's answer (P2/P3 notify).
            owner = await _owner_name(db, org_id, incident_id)
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{owner} owns this incident, and without an Escalation Chain "
                    "a takeover request can't wait for their answer. Use Force "
                    "take with a reason."
                ),
            )
    await db.commit()
    if result in {"assigned", "confirmed", "taken"}:
        await _refresh_channel_cards(db, incident_id, org_id)
    state = await IncidentChainStateRepo.get_for_incident(db, org_id, incident_id)
    pages = await IncidentPageRepo.list_for_incident(db, org_id, incident_id)
    return IncidentChainPanelResponse(
        incident_id=incident_id,
        state=(
            IncidentChainStateResponse.model_validate(state)
            if state is not None
            else None
        ),
        pages=[IncidentPageResponse.model_validate(p) for p in pages],
    )


# ---------------------------------------------------------------------------
# Reassign to another team, and add responders
# ---------------------------------------------------------------------------

_REASSIGN_FORBIDDEN = (
    "Only an admin or a member of this incident's team can reassign it."
)


async def _bulk_handoff(
    db: AsyncSession,
    org_id: uuid.UUID,
    incident_ids: list[uuid.UUID],
    body: IncidentBulkActionRequest,
    user: User,
) -> IncidentBulkActionResponse:
    """Hand every selected incident to one team with one note, or none.

    Locks each incident's chain state and row in sorted id order (the same
    order as every ownership change), checks them all, then hands each off
    exactly as the single Reassign does.
    """
    note = (body.note or "").strip()
    if body.team_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Choose the team to hand these incidents to.",
        )
    if not note:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A note for the new team is required.",
        )
    team = await TeamRepo.get_by_id(db, org_id, body.team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    incidents: dict[uuid.UUID, Incident] = {}
    for incident_id in sorted(incident_ids, key=str):
        await IncidentChainStateRepo.get_for_incident(
            db, org_id, incident_id, for_update=True
        )
        incident = await IncidentRepo.get_by_id(
            db, org_id, incident_id, for_update=True
        )
        if incident is None:
            raise HTTPException(
                status_code=404, detail=f"Incident {incident_id} not found"
            )
        incidents[incident_id] = incident
    for incident in incidents.values():
        if incident.status in _CLOSED_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'"{incident.title}" is {incident.status}; nothing was handed off.',
            )
        if not await _reassign.can_reassign(db, org_id, incident, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f'Only an admin or a member of its team can hand off "{incident.title}"; '
                    "nothing was handed off."
                ),
            )
        if await _reassign.incident_team_id(db, org_id, incident) == team.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f'{team.name} already handles "{incident.title}"; nothing was '
                    "handed off."
                ),
            )
    previous_team_ids = {
        incident_id: await _owner_team_id(db, org_id, incident)
        for incident_id, incident in incidents.items()
    }
    from backend.paging.channel_factory import build_channel_factory

    try:
        for incident_id in incident_ids:
            await _reassign.reassign_to_team(
                db,
                org_id,
                incident=incidents[incident_id],
                team=team,
                actor=user,
                note=note,
                channel_factory=build_channel_factory(),
            )
    except PermissionError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "You can no longer hand off one of these incidents; nothing was "
                "handed off."
            ),
        ) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{exc} Nothing was handed off.",
        ) from exc
    await db.commit()
    for incident_id in incident_ids:
        await _refresh_channel_cards(
            db,
            incident_id,
            org_id,
            previous_team_id=previous_team_ids[incident_id],
        )
    return IncidentBulkActionResponse(
        action="handoff",
        succeeded=len(incident_ids),
        failed=0,
        items=[
            IncidentBulkActionResult(incident_id=incident_id, ok=True)
            for incident_id in incident_ids
        ],
    )


_RESPONDERS_FORBIDDEN = (
    "Only an admin, the owner, or a member of this incident's team can "
    "change its responders."
)


@router.get(
    "/{incident_id}/reassign-options",
    response_model=IncidentReassignOptionsResponse,
    summary="Teams this incident can be reassigned to",
)
async def get_reassign_options(
    incident_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if not await _reassign.can_reassign(db, org_id, incident, user):
        raise HTTPException(status_code=403, detail=_REASSIGN_FORBIDDEN)
    current_id = await _reassign.incident_team_id(db, org_id, incident)
    current = (
        await TeamRepo.get_by_id(db, org_id, current_id)
        if current_id is not None
        else None
    )
    options = await _reassign.reassign_options(db, org_id, incident)
    return IncidentReassignOptionsResponse(
        current_team_id=current_id,
        current_team_name=current.name if current is not None else None,
        pages=_reassign.pages_on_reassign(incident),
        options=[
            IncidentReassignOption(
                team_id=option.team.id,
                team_name=option.team.name,
                chain_id=option.chain.id if option.chain is not None else None,
                chain_name=option.chain.name if option.chain is not None else None,
                note=option.note,
            )
            for option in options
        ],
    )


@router.post(
    "/{incident_id}/reassign",
    response_model=IncidentResponse,
    summary="Reassign an incident to another team",
)
async def reassign_incident(
    incident_id: uuid.UUID,
    body: IncidentReassignRequest,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ensure_open(incident)
    if not await _reassign.can_reassign(db, org_id, incident, user):
        raise HTTPException(status_code=403, detail=_REASSIGN_FORBIDDEN)
    team = await TeamRepo.get_by_id(db, org_id, body.team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    previous_team_id = await _owner_team_id(db, org_id, incident)
    from backend.paging.channel_factory import build_channel_factory

    try:
        await _reassign.reassign_to_team(
            db,
            org_id,
            incident=incident,
            team=team,
            actor=user,
            note=body.note,
            channel_factory=build_channel_factory(),
        )
    except PermissionError as exc:
        await db.rollback()
        raise HTTPException(status_code=403, detail=_REASSIGN_FORBIDDEN) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await db.commit()
    await _refresh_channel_cards(
        db, incident_id, org_id, previous_team_id=previous_team_id
    )
    refreshed = await IncidentRepo.get_by_id(db, org_id, incident_id)
    return await _to_incident_response(db, org_id, refreshed)


@router.post(
    "/{incident_id}/responders",
    response_model=IncidentResponderListResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ask up to three people to help with an incident",
)
async def add_incident_responders(
    incident_id: uuid.UUID,
    body: IncidentRespondersAddRequest,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ensure_open(incident)
    if not await _responders.can_manage_responders(db, org_id, incident, user):
        raise HTTPException(status_code=403, detail=_RESPONDERS_FORBIDDEN)
    from backend.paging.channel_factory import build_channel_factory

    try:
        await _responders.add_responders(
            db,
            org_id,
            incident=incident,
            user_ids=body.user_ids,
            actor=user,
            message=(body.message or "").strip() or None,
            channel_factory=build_channel_factory(),
        )
    except _responders.ResponderError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await db.commit()
    return IncidentResponderListResponse(
        items=await _responder_items(db, org_id, incident_id),
        limit=_responders.RESPONDER_LIMIT,
    )


@router.post(
    "/{incident_id}/responder-requests",
    response_model=IncidentResponderRequestListResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ask people from other teams to join as responders",
)
async def request_incident_responders(
    incident_id: uuid.UUID,
    body: IncidentRespondersAddRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    """Each person gets an Inbox notice and an email, and only they accept or
    decline. A pending request holds a responder slot for 30 minutes."""

    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ensure_open(incident)
    if not await _responders.can_manage_responders(db, org_id, incident, user):
        raise HTTPException(status_code=403, detail=_RESPONDERS_FORBIDDEN)
    try:
        created = await _responders.request_responders(
            db,
            org_id,
            incident=incident,
            user_ids=body.user_ids,
            actor=user,
            message=(body.message or "").strip() or None,
        )
    except _responders.ResponderError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await db.commit()
    # Email after the requests are saved, so a slow or failed send can't
    # undo them.
    # The link uses the configured public URL only, never the request's Host
    # or forwarded headers, which the caller controls.
    config = request.app.state.config
    public_url = config.people.public_base_url or os.environ.get("OPSMENDER_PUBLIC_URL")
    await _responders.send_request_emails(
        db,
        org_id,
        requests=created,
        incident=incident,
        actor=user,
        base_url=public_url,
        config=config,
    )
    return IncidentResponderRequestListResponse(
        items=await _responder_request_items(db, org_id, incident_id),
        limit=_responders.RESPONDER_LIMIT,
    )


async def _answer_responder_request(
    db: AsyncSession,
    org_id: uuid.UUID,
    incident_id: uuid.UUID,
    request_id: uuid.UUID,
    user: User,
    *,
    accept: bool,
) -> IncidentResponderRequestResponse:
    try:
        row = await _responders.answer_request(
            db,
            org_id,
            incident_id=incident_id,
            request_id=request_id,
            user=user,
            accept=accept,
        )
    except _responders.ResponderError as exc:
        if exc.detail == "This request expired.":
            await db.commit()  # keep the expiry and its notice
        else:
            await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await db.commit()
    return await _request_response(db, row)


@router.post(
    "/{incident_id}/responder-requests/{request_id}/accept",
    response_model=IncidentResponderRequestResponse,
    summary="Accept a request to join as a responder",
)
async def accept_responder_request(
    incident_id: uuid.UUID,
    request_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    return await _answer_responder_request(
        db, org_id, incident_id, request_id, user, accept=True
    )


@router.post(
    "/{incident_id}/responder-requests/{request_id}/decline",
    response_model=IncidentResponderRequestResponse,
    summary="Decline a request to join as a responder",
)
async def decline_responder_request(
    incident_id: uuid.UUID,
    request_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    return await _answer_responder_request(
        db, org_id, incident_id, request_id, user, accept=False
    )


@router.delete(
    "/{incident_id}/responders/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a responder, or leave as one",
)
async def remove_incident_responder(
    incident_id: uuid.UUID,
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    org_id: uuid.UUID = Depends(get_current_org),
    user: User = Depends(require_role("admin", "operator")),
):
    incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ensure_open(incident)
    if user.id != user_id and not await _responders.can_manage_responders(
        db, org_id, incident, user
    ):
        raise HTTPException(status_code=403, detail=_RESPONDERS_FORBIDDEN)
    try:
        removed = await _responders.remove_responder(
            db, org_id, incident=incident, user_id=user_id, actor=user
        )
    except _responders.ResponderError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if not removed:
        raise HTTPException(
            status_code=404, detail="That person isn't a responder on this incident."
        )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
