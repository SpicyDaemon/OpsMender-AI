"""Durable capacity admission, priority queueing, and queue draining."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.approvals.service import set_waiting_session_status
from backend.bots.notifier import schedule_session_chat_event
from backend.db.models import (
    AppProcess,
    Incident,
    ModelConfig,
    Organization,
    Session,
)
from backend.db.repos import (
    ApprovalRequestRepo,
    AuditEntryRepo,
    IncidentAssignmentRepo,
    IncidentPageRepo,
    IncidentRepo,
    ModelConfigRepo,
    SessionRepo,
)
from backend.llm.selection import (
    choose_model_config_by_identity,
    choose_model_for_incident_service,
    has_active_model_configs,
)
from backend.notifications import (
    CATEGORY_APPROVAL,
    CATEGORY_SESSION,
    emit_to_users,
    org_user_ids_with_roles,
)
from backend.services.app_processes import (
    FORGET_SECONDS,
    RUNNING_STATUSES,
    ProcessHeartbeat,
    database_clock,
    runner,
    runner_id,
)
from backend.services.incident_timeline import record_lifecycle_comment

log = logging.getLogger(__name__)

INTERRUPTED_SUMMARY = "Stopped: the app restarted while this session was running."

# The incident timeline note for each status a released session was in.
INTERRUPTED_NOTES = {
    "active": (
        "The app restarted while an AI session was working on this "
        "incident, so the session was stopped. Nothing it was doing "
        "was retried."
    ),
    "awaiting_approval": (
        "The app restarted while an AI session on this incident was "
        "waiting for an approval, so the session was stopped and its "
        "approval request can no longer be answered. The action it asked "
        "for was not run."
    ),
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@dataclass(slots=True)
class SessionAdmission:
    session: Session
    queued: bool = False
    warning: str | None = None
    takeover: bool = False
    start_required: bool = False
    created: bool = False
    started_from_queue: bool = False


async def notify_capacity_event(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    session: Session,
    event_type: str,
    title: str,
    body: str,
) -> None:
    user_ids: set[uuid.UUID] = set()
    if session.incident_id is not None:
        assignment = await IncidentAssignmentRepo.get_active(
            db, org_id, session.incident_id
        )
        if assignment is not None:
            user_ids.add(assignment.assigned_to)
        pages = await IncidentPageRepo.list_for_incident(
            db, org_id, session.incident_id
        )
        user_ids.update(page.user_id for page in pages)
    if not user_ids:
        user_ids.update(
            await org_user_ids_with_roles(db, org_id, ("admin", "operator"))
        )
    await emit_to_users(
        db,
        org_id,
        user_ids,
        event_type=event_type,
        category=CATEGORY_SESSION,
        title=title,
        body=body,
        link=f"/dashboard/sessions/detail?id={session.id}",
        incident_id=session.incident_id,
        session_id=session.id,
    )


async def _force_candidate(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    incident: Incident | None,
    requested_provider: str | None,
    requested_model_id: str | None,
) -> tuple[ModelConfig | None, int, int]:
    model: ModelConfig | None = None
    if requested_provider and requested_model_id:
        model, _ = await choose_model_config_by_identity(
            db,
            org_id,
            provider=requested_provider,
            model_id=requested_model_id,
        )
    elif incident is not None:
        model = await choose_model_for_incident_service(
            db,
            org_id,
            service_id=incident.service_id,
            ingestion_model_config_id=incident.ingestion_model_config_id,
        )
    if model is None:
        return None, 0, 0
    occupancy = (await SessionRepo.active_occupancy_by_model_config(db, org_id)).get(
        model.id, 0
    )
    return model, occupancy, int(model.max_concurrent_sessions or 0)


async def admit_session(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    incident: Incident | None,
    tier: int,
    workflow_profile_id: uuid.UUID | None = None,
    requested_provider: str | None = None,
    requested_model_id: str | None = None,
    force: bool = False,
    actor_user_id: uuid.UUID | None = None,
    queue_ttl_seconds: int = 900,
    takeover_existing: bool = False,
) -> SessionAdmission:
    """Create or take over a session under the capacity policy."""
    existing = (
        await SessionRepo.get_nonterminal_for_incident(db, org_id, incident.id)
        if incident is not None
        else None
    )
    if existing is not None:
        if existing.status == "queued" and force:
            if actor_user_id is None:
                raise ValueError("force start requires an actor")
            model, occupancy, cap = await _force_candidate(
                db,
                org_id,
                incident=incident,
                requested_provider=requested_provider,
                requested_model_id=requested_model_id,
            )
            if model is None:
                raise ValueError("No configured model is available to force")
            warning = (
                f"Model {model.name} is at {occupancy}/{cap}; forcing this "
                "session exceeds its configured limit."
            )
            existing.status = "active"
            existing.runner_id = runner_id()
            existing.model_config_id = model.id
            existing.model_provider = model.provider
            existing.model_id = model.model_id
            existing.started_at = _utcnow()
            existing.queue_reason = None
            existing.force_started = True
            existing.force_started_by = actor_user_id
            existing.force_start_occupancy = occupancy
            existing.force_start_cap = cap
            await AuditEntryRepo.create(
                db,
                org_id,
                session_id=existing.id,
                tier=tier,
                entry_type="session_force_start",
                result={
                    "actor_user_id": str(actor_user_id),
                    "incident_id": str(incident.id) if incident else None,
                    "model_config_id": str(model.id),
                    "occupancy": occupancy,
                    "cap": cap,
                    "from_queue": True,
                },
                permitted=True,
            )
            await notify_capacity_event(
                db,
                org_id,
                session=existing,
                event_type="session.started_from_queue",
                title=f"AI session started: {incident.title}",
                body=f"An operator forced a start on {model.name}.",
            )
            return SessionAdmission(
                session=existing,
                warning=warning,
                takeover=True,
                start_required=True,
                started_from_queue=True,
            )
        start_required = takeover_existing and existing.status != "queued"
        if start_required:
            # The caller runs the session again here (M1-270).
            existing.runner_id = runner_id()
        return SessionAdmission(
            session=existing,
            queued=existing.status == "queued",
            warning=(
                "The existing AI session will be taken over."
                if takeover_existing and existing.status != "queued"
                else "An existing AI session was retained for this incident."
                if existing.status != "queued"
                else "This incident already has an AI session waiting for capacity."
            ),
            takeover=takeover_existing,
            start_required=start_required,
        )

    model: ModelConfig | None = None
    has_saved_match = False
    requested_config_id: uuid.UUID | None = None
    if requested_provider and requested_model_id:
        model, has_saved_match = await choose_model_config_by_identity(
            db,
            org_id,
            provider=requested_provider,
            model_id=requested_model_id,
            respect_capacity=True,
        )
        if has_saved_match:
            saved, _ = await choose_model_config_by_identity(
                db,
                org_id,
                provider=requested_provider,
                model_id=requested_model_id,
            )
            requested_config_id = None if saved is None else saved.id
    elif incident is not None:
        model = await choose_model_for_incident_service(
            db,
            org_id,
            service_id=incident.service_id,
            ingestion_model_config_id=incident.ingestion_model_config_id,
            respect_capacity=True,
        )

    configured = await has_active_model_configs(db, org_id)
    at_capacity = (
        configured and model is None and (incident is not None or has_saved_match)
    )

    warning: str | None = None
    force_occupancy: int | None = None
    force_cap: int | None = None
    if at_capacity and force:
        if actor_user_id is None:
            raise ValueError("force start requires an actor")
        model, force_occupancy, force_cap = await _force_candidate(
            db,
            org_id,
            incident=incident,
            requested_provider=requested_provider,
            requested_model_id=requested_model_id,
        )
        if model is None:
            raise ValueError("No configured model is available to force")
        warning = (
            f"Model {model.name} is at {force_occupancy}/{force_cap}; "
            "forcing this session exceeds its configured limit."
        )

    if at_capacity and not force:
        if incident is None:
            raise ValueError("All configured incident-response models are at capacity")
        if incident.status != "open" or incident.acknowledged_at is not None:
            raise ValueError(
                "The incident was already acknowledged or closed; a delayed "
                "AI session will not be queued."
            )
        now = _utcnow()
        session = await SessionRepo.create(
            db,
            org_id,
            tier=tier,
            incident_id=incident.id,
            workflow_profile_id=workflow_profile_id,
            requested_model_config_id=requested_config_id,
            status="queued",
            queued_at=now,
            queue_expires_at=now + timedelta(seconds=queue_ttl_seconds),
            queue_reason="model_capacity",
        )
        await notify_capacity_event(
            db,
            org_id,
            session=session,
            event_type="session.queued",
            title=f"AI session queued: {incident.title}",
            body="All configured incident-response models are at capacity.",
        )
        return SessionAdmission(session=session, queued=True, created=True)

    session = await SessionRepo.create(
        db,
        org_id,
        tier=tier,
        incident_id=None if incident is None else incident.id,
        workflow_profile_id=workflow_profile_id,
        model_config_id=None if model is None else model.id,
        requested_model_config_id=requested_config_id,
        model_provider=(requested_provider if model is None else model.provider),
        model_id=requested_model_id if model is None else model.model_id,
        force_started=warning is not None,
        force_started_by=actor_user_id if warning else None,
        force_start_occupancy=force_occupancy,
        force_start_cap=force_cap,
        runner_id=runner_id(),
    )
    if warning is not None:
        await AuditEntryRepo.create(
            db,
            org_id,
            session_id=session.id,
            tier=tier,
            entry_type="session_force_start",
            result={
                "actor_user_id": str(actor_user_id),
                "incident_id": (str(incident.id) if incident is not None else None),
                "model_config_id": str(model.id),
                "occupancy": force_occupancy,
                "cap": force_cap,
            },
            permitted=True,
        )
    return SessionAdmission(
        session=session,
        warning=warning,
        start_required=incident is not None,
        created=True,
    )


async def dispatch_session_ready(app, session_id: uuid.UUID) -> None:
    """Run locally or notify a distributed worker that a session is admitted."""
    deployment = app.state.config.deployment
    if deployment.mode == "monolith" or deployment.service_role == "worker":
        from backend.api.session_runner import schedule_session_workflow

        schedule_session_workflow(app, session_id=session_id)
        return
    publisher = app.state.incident_event_publisher
    await publisher.publish_session_ready(session_id)


async def drain_session_queue(app, *, org_id: uuid.UUID | None = None) -> int:
    """Admit queued sessions by priority/FIFO until no capacity remains."""
    factory = app.state.session_factory
    async with factory() as db:
        queued_ids = [
            item.id
            for item in await SessionRepo.list_queued_for_drain(db, org_id, limit=200)
        ]

    started: list[tuple[uuid.UUID, uuid.UUID]] = []
    notified: list[tuple[uuid.UUID, uuid.UUID, str]] = []
    now = _utcnow()
    for session_id in queued_ids:
        async with factory() as db:
            session = await SessionRepo.get_by_id_global_for_update(db, session_id)
            if session is None or session.status != "queued":
                continue
            incident = (
                await IncidentRepo.get_by_id(db, session.org_id, session.incident_id)
                if session.incident_id is not None
                else None
            )
            expiry = _aware(session.queue_expires_at)
            if expiry is not None and now >= expiry:
                await SessionRepo.set_status(
                    db,
                    session.org_id,
                    session.id,
                    status="cancelled",
                    summary="AI session queue wait expired.",
                    ended_at=now,
                )
                await notify_capacity_event(
                    db,
                    session.org_id,
                    session=session,
                    event_type="session.queue_expired",
                    title="Queued AI session expired",
                    body="The session was dropped after waiting too long for capacity.",
                )
                await db.commit()
                notified.append((session.org_id, session.id, "session.queue_expired"))
                continue
            if (
                incident is None
                or incident.status != "open"
                or incident.acknowledged_at is not None
            ):
                await SessionRepo.set_status(
                    db,
                    session.org_id,
                    session.id,
                    status="cancelled",
                    summary="Incident was handled before AI capacity became available.",
                    ended_at=now,
                )
                await notify_capacity_event(
                    db,
                    session.org_id,
                    session=session,
                    event_type="session.queue_cancelled",
                    title="Queued AI session cancelled",
                    body="The incident was already acknowledged or closed.",
                )
                await db.commit()
                notified.append((session.org_id, session.id, "session.queue_cancelled"))
                continue

            model: ModelConfig | None = None
            if session.requested_model_config_id is not None:
                requested = await ModelConfigRepo.get_by_id(
                    db, session.org_id, session.requested_model_config_id
                )
                if requested is not None:
                    model, _ = await choose_model_config_by_identity(
                        db,
                        session.org_id,
                        provider=requested.provider,
                        model_id=requested.model_id,
                        respect_capacity=True,
                    )
            else:
                model = await choose_model_for_incident_service(
                    db,
                    session.org_id,
                    service_id=incident.service_id,
                    ingestion_model_config_id=incident.ingestion_model_config_id,
                    respect_capacity=True,
                )
            if model is None:
                continue
            admitted = await SessionRepo.admit_queued(
                db,
                session.org_id,
                session.id,
                model_config_id=model.id,
                model_provider=model.provider,
                model_id=model.model_id,
                started_at=now,
                runner_id=runner_id(),
            )
            if not admitted:
                continue
            await notify_capacity_event(
                db,
                session.org_id,
                session=session,
                event_type="session.started_from_queue",
                title=f"AI session started: {incident.title}",
                body=f"Capacity became available on {model.name}.",
            )
            await db.commit()
            started.append((session.org_id, session.id))

    for event_org_id, session_id, event_type in notified:
        schedule_session_chat_event(
            factory,
            org_id=event_org_id,
            task_registry=app.state.background_tasks,
            event_type=event_type,
            session_id=session_id,
        )
    for event_org_id, session_id in started:
        schedule_session_chat_event(
            factory,
            org_id=event_org_id,
            task_registry=app.state.background_tasks,
            event_type="session.started_from_queue",
            session_id=session_id,
        )
        await dispatch_session_ready(app, session_id)
    return len(started)


def schedule_queue_drain(app, *, org_id: uuid.UUID | None = None) -> asyncio.Task:
    async def delayed_drain() -> int:
        # Callers often schedule immediately before their transaction commits.
        await asyncio.sleep(0.1)
        return await drain_session_queue(app, org_id=org_id)

    task = asyncio.create_task(
        delayed_drain(),
        name=f"session-queue-drain:{org_id or 'all'}",
    )
    app.state.background_tasks.add(task)
    task.add_done_callback(app.state.background_tasks.discard)
    return task


async def sweep_approval_holds(app) -> int:
    """Prompt near-expiry approvals and expire abandoned slot holds."""
    factory = app.state.session_factory
    now = _utcnow()
    warned = 0
    expired_count = 0
    async with factory() as db:
        from backend.db.repos import OrganizationRepo

        orgs = await OrganizationRepo.list_all(db)
    for org in orgs:
        async with factory() as db:
            pending = await ApprovalRequestRepo.list_pending(db, org.id)
            for request in pending:
                expires_at = _aware(request.expires_at)
                if expires_at is None:
                    continue
                remaining = (expires_at - now).total_seconds()
                if remaining <= 0:
                    # A request can outlive its session's Stop or its run's
                    # end: the session times out only while it still awaits
                    # approval (M1-135).
                    if await ApprovalRequestRepo.resolve(
                        db, org.id, request.id, status="expired"
                    ):
                        await set_waiting_session_status(
                            db,
                            org.id,
                            request.session_id,
                            status="timed_out",
                            ended_at=now,
                        )
                    expired_count += 1
                    continue
                if (
                    remaining <= app.state.config.sessions.approval_warning_seconds
                    and request.extension_notified_at is None
                    and await ApprovalRequestRepo.mark_extension_notified(
                        db, org.id, request.id, at=now
                    )
                ):
                    session = await SessionRepo.get_by_id(
                        db, org.id, request.session_id
                    )
                    user_ids = await org_user_ids_with_roles(
                        db, org.id, ("admin", "operator")
                    )
                    await emit_to_users(
                        db,
                        org.id,
                        user_ids,
                        event_type="approval.extension_requested",
                        category=CATEGORY_APPROVAL,
                        title="Extend AI session approval hold?",
                        body=(
                            "This approval will expire in about a minute and "
                            "release its model slot."
                        ),
                        link="/dashboard/approvals",
                        incident_id=(None if session is None else session.incident_id),
                        session_id=request.session_id,
                    )
                    warned += 1
            await db.commit()
    if warned:
        log.info("session.approval_hold warnings=%s", warned)
    if expired_count:
        log.info("session.approval_hold expired=%s", expired_count)
        schedule_queue_drain(app)
    return warned


async def release_interrupted_sessions(
    factory, *, own_id: uuid.UUID | None = None
) -> int:
    """At a monolith's start, before any scheduler runs, stop the sessions
    no live process runs (EC-D05, M1-239, M1-270).

    A run lives in the process that runs it and nothing resumes it once that
    process is gone, also a run that waited for an approval: answered, its
    session would be active with nothing running. Such a session keeps a
    slot against its model's concurrency cap. Released here: a session
    ``active`` or ``awaiting_approval`` whose process deleted its row when
    it shut down in order, and, as before processes were recorded, an
    ``active`` one that has none recorded. A session whose process still
    has a row is left, even a stale one: only the periodic check judges
    staleness (``release_sessions_of_gone_processes``). Returns how many
    sessions were stopped.
    """
    return await _release(factory, own_id=own_id, judge=None)


async def release_sessions_of_gone_processes(
    factory, heartbeat: ProcessHeartbeat
) -> int:
    """The periodic check, with the queue drain in every monolith process:
    stop the sessions of a process that deleted its row, and, while this
    process may judge staleness (``ProcessHeartbeat.may_judge_stale``), of
    one whose row was not written for the stale period by the database's
    clock; such rows not written for a day are deleted. A session no
    process is recorded for is never touched here, and neither are this
    process's own (M1-270). Returns how many sessions were stopped."""
    return await _release(factory, own_id=heartbeat.id, judge=heartbeat)


async def _release(
    factory,
    *,
    own_id: uuid.UUID | None,
    judge: ProcessHeartbeat | None,
) -> int:
    """Stop the sessions whose process is gone: its row deleted, or, when
    ``judge`` (the periodic check) may judge, not written for its stale
    period. Without a judge (at startup) also the ``active`` ones with no
    process recorded.

    Several processes may run this at once. Each session is stopped in its
    own transaction, which expires its pending requests and then stops it,
    in the order a Stop and an answer write them, with an UPDATE that
    repeats every condition it was chosen by, the process id it read
    included: only the first transaction stops it and writes its timeline
    note, and one that finds it changed (stopped, answered, taken over or
    overridden by a live process) rolls back, leaving its requests to that
    change."""
    startup = judge is None
    async with factory() as db:
        live_process = exists().where(AppProcess.id == Session.runner_id)
        if judge is not None and judge.on_time_for() >= judge.stale:
            # Judged with the database's clock, which wrote every row, and
            # only while this process's own last write is fresh on it.
            db_now, own_seen = await database_clock(db, judge.id)
            if judge.may_judge_stale(db_now, own_seen):
                live_process = live_process.where(
                    AppProcess.last_seen_at >= db_now - timedelta(seconds=judge.stale)
                )
                await db.execute(
                    delete(AppProcess).where(
                        AppProcess.last_seen_at
                        < db_now - timedelta(seconds=FORGET_SECONDS),
                        AppProcess.id != own_id,
                    )
                )
        process_gone = and_(Session.runner_id.is_not(None), ~live_process)
        if own_id is not None:
            process_gone = and_(process_gone, Session.runner_id != own_id)
        released = process_gone
        if startup:
            none_recorded = and_(
                Session.runner_id.is_(None), Session.status == "active"
            )
            released = or_(process_gone, none_recorded)
        # Through ix_sessions_org_status_queued, one workspace at a time,
        # with no parameter per workspace. In id order, sorted here: no
        # ORDER BY that could make the planner read every session by its
        # primary key instead.
        chosen = sorted(
            (
                await db.execute(
                    select(
                        Session.id,
                        Session.org_id,
                        Session.incident_id,
                        Session.status,
                        Session.runner_id,
                    ).where(
                        Session.org_id.in_(select(Organization.id)),
                        Session.status.in_(RUNNING_STATUSES),
                        released,
                    )
                )
            ).all()
        )
        await db.commit()

    now = _utcnow()
    stopped: list[str] = []
    for session_id, org_id, incident_id, status, chosen_runner in chosen:
        # Another transaction that wrote the session meanwhile (an Override
        # or a takeover writes only the process id) makes this one write
        # nothing: PostgreSQL rechecks these conditions on the new row.
        same_runner = (
            Session.runner_id.is_(None)
            if chosen_runner is None
            else Session.runner_id == chosen_runner
        )
        try:
            async with factory() as db:
                for request in await ApprovalRequestRepo.list_pending(
                    db, org_id, session_id=session_id
                ):
                    await ApprovalRequestRepo.resolve(
                        db, org_id, request.id, status="expired"
                    )
                written = await db.execute(
                    update(Session)
                    .where(
                        Session.id == session_id,
                        Session.status == status,
                        same_runner,
                        released,
                    )
                    .values(status="stopped", summary=INTERRUPTED_SUMMARY, ended_at=now)
                    .execution_options(synchronize_session=False)
                )
                if not written.rowcount:
                    await db.rollback()
                    continue
                await record_lifecycle_comment(
                    db, org_id, incident_id=incident_id, body=INTERRUPTED_NOTES[status]
                )
                await db.commit()
        except Exception:  # noqa: BLE001
            # Left for the next check; the others go on.
            log.warning("session.release_failed session=%s", session_id, exc_info=True)
            continue
        stopped.append(status)
    if stopped:
        waiting = stopped.count("awaiting_approval")
        log.warning(
            "%s stopped=%s active=%s awaiting_approval=%s",
            "session.startup_release" if startup else "session.gone_process_release",
            len(stopped),
            len(stopped) - waiting,
            waiting,
        )
    return len(stopped)


class SessionQueueScheduler:
    def __init__(self, app, *, poll_interval_seconds: int = 30) -> None:
        self._app = app
        self._poll_interval_seconds = poll_interval_seconds
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name="opsmender-session-queue-scheduler"
            )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            # A monolith process records itself; the slots this frees are
            # drained next (M1-270). A failure here does not hold up the
            # drain and the approval hold sweep.
            heartbeat = runner()
            if heartbeat is not None:
                try:
                    await release_sessions_of_gone_processes(
                        self._app.state.session_factory, heartbeat
                    )
                except Exception:
                    log.exception("session release check failed")
            try:
                await drain_session_queue(self._app)
                await sweep_approval_holds(self._app)
            except Exception:
                log.exception("session queue scheduler tick failed")
            await asyncio.sleep(self._poll_interval_seconds)
