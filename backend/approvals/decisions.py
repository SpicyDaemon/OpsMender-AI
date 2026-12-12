"""One decision path for approval requests, from the web or from chat.

Both surfaces must refuse an expired request, record who decided, and count
the decision as the incident owner's activity (KI-046). Requests from an
incident's AI session are answered by its owner, operators of the team
handling it and admins (M1-13).
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from backend.approvals.service import answer_approval, set_waiting_session_status
from backend.db.models import ApprovalRequest, User
from backend.db.repos import (
    ApprovalRequestRepo,
    AuditEntryRepo,
    IncidentRepo,
    SessionRepo,
)


@dataclasses.dataclass
class Decision:
    # "decided" | "expired" | "not_found" | "not_pending" | "forbidden" | "failed"
    outcome: str
    request: ApprovalRequest | None
    # For ``expired``: why a person ended the session ("the session was
    # stopped"), or None when the request's time ran out (M1-135).
    ended: str | None = None


def expired_message(ended: str | None) -> str:
    """What an answer to an ``expired`` request is told: the session a
    person ended, or that the time ran out."""
    if ended is not None:
        return f"Approval request expired because {ended}"
    return "Approval request expired before it could be resolved"


async def can_decide(
    db: AsyncSession, org_id: uuid.UUID, request: ApprovalRequest, user: User
) -> bool:
    """Whether ``user`` may answer ``request``: for an incident's AI session,
    its owner, operators of the team handling it and admins."""
    from backend.paging.reassign import can_approve

    session = await SessionRepo.get_by_id(db, org_id, request.session_id)
    if session is None or session.incident_id is None:
        return True
    incident = await IncidentRepo.get_by_id(db, org_id, session.incident_id)
    return incident is None or await can_approve(db, org_id, incident, user)


def _as_utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


async def decide(
    db: AsyncSession,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    decision: str,
    resolver: User,
    resolution_note: str | None = None,
) -> Decision:
    """Approve or reject a pending request, or expire it if it's too late
    or a person stopped or cancelled its session (``expired``).

    Someone who may not answer it gets ``forbidden`` and changes nothing.
    The session's status is written only while it awaits approval (M1-135).
    """
    request = await ApprovalRequestRepo.get_by_id(db, org_id, request_id)
    if request is None:
        return Decision("not_found", None)
    if request.status != "pending":
        return Decision("not_pending", request)
    if not await can_decide(db, org_id, request, resolver):
        return Decision("forbidden", request)
    resolver_id = resolver.id

    now = datetime.now(timezone.utc)
    if now >= _as_utc(request.expires_at):
        if await ApprovalRequestRepo.resolve(db, org_id, request.id, status="expired"):
            await set_waiting_session_status(
                db, org_id, request.session_id, status="timed_out", ended_at=now
            )
        await db.commit()
        return Decision(
            "expired", await ApprovalRequestRepo.get_by_id(db, org_id, request.id)
        )

    # A Stop or a cancel that did not see the request (its run wrote it as
    # the Stop committed) left it pending: the answer is not recorded and
    # the request expires with that reason (M1-135).
    answered, ended = await answer_approval(
        db,
        org_id,
        request,
        status=decision,
        resolved_by=resolver_id,
        resolution_note=resolution_note,
    )
    if ended is not None:
        await db.commit()
        return Decision(
            "expired",
            await ApprovalRequestRepo.get_by_id(db, org_id, request.id),
            ended,
        )
    if not answered:
        return Decision("failed", request)

    await set_waiting_session_status(db, org_id, request.session_id, status="active")
    session = await SessionRepo.get_by_id(db, org_id, request.session_id)
    if session is not None and session.incident_id is not None:
        from backend.paging.escalation import record_assignee_activity

        # An approval decision by the incident's owner is activity on the lock.
        await record_assignee_activity(
            db, org_id, incident_id=session.incident_id, actor_id=resolver_id
        )
    await AuditEntryRepo.create(
        db,
        org_id,
        session_id=request.session_id,
        tier=session.tier if session is not None else 0,
        entry_type="approval_decision",
        tool_name="approval.decide",
        tool_parameters={
            "actor_id": str(resolver_id),
            "approval_id": str(request.id),
            "route": db.sync_session.info.get("admin_audit", {}).get(
                "route", "interactive_action"
            ),
        },
        result={"before": {"status": "pending"}, "after": {"status": decision}},
    )
    await db.commit()
    return Decision(
        "decided", await ApprovalRequestRepo.get_by_id(db, org_id, request.id)
    )
