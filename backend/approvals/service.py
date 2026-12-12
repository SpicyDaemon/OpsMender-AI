"""Shared approval service for Tier 1 destructive actions."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.db.models import ApprovalRequest, Session
from backend.db.repos import ApprovalRequestRepo, SessionRepo
from backend.notifications import (
    CATEGORY_APPROVAL,
    emit_to_users,
    org_user_ids_with_roles,
)

# Statuses a person set by stopping or cancelling the session.
SESSION_ENDED_BY_A_PERSON = frozenset({"stopped", "cancelled"})

# The one status an answered or expired approval moves a session out of.
# A stopped, cancelled, completed, failed or timed-out session keeps its
# status and its end time (M1-135).
SESSION_AWAITING_APPROVAL = "awaiting_approval"


async def set_waiting_session_status(
    db: AsyncSession,
    org_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    status: str,
    ended_at: datetime | None = None,
) -> None:
    """Write the status an answer (``active``) or an expiry (``timed_out``
    and its end time) gives a session, only while it still awaits approval.
    A single conditional UPDATE, shared by the approvals route and the chat
    bots (``decide``), ``opsmender approvals`` and the approval-hold sweep,
    so a Stop, a cancel or the run's end that committed first is never
    overwritten (M1-135)."""
    values: dict[str, Any] = {"status": status}
    if ended_at is not None:
        values["ended_at"] = ended_at
    await db.execute(
        update(Session)
        .where(Session.org_id == org_id)
        .where(Session.id == session_id)
        .where(Session.status == SESSION_AWAITING_APPROVAL)
        .values(**values)
    )


# The end of a run's error for a tool call it held back because the session
# ended (a CLI run's and an app run's, M1-231).
NOT_SENT = "the call was not sent"
# The field ``audited_tool_call`` sets (to True) in the recorded end of such a
# call, so a rollback never undoes a call that was not sent (M1-231).
NOT_SENT_FIELD = "not_sent"


class SessionStoppedError(Exception):
    """Raised by a run's tool caller once a person ended its session, and by
    a stopped CLI run's model. Inside ``audited_tool_call`` it becomes the
    call's end, with the stop as its error; from the model it ends the
    graph."""


def session_end_reason(session: Session | None, tier: int | None = None) -> str | None:
    """Why a run may no longer act for *session*, or ``None`` while it may.

    A person ended the session (Stop, or a queued session cancelled), or, for
    a run that drives the session at *tier*, an Override moved it to another
    tier and the app runs it from there (M1-105)."""
    if session is None:
        return None
    if session.status in SESSION_ENDED_BY_A_PERSON:
        return f"the session was {session.status}"
    if tier is not None and int(session.tier) != tier:
        return f"the session was overridden to Tier {int(session.tier)}"
    return None


async def answer_approval(
    db: AsyncSession,
    org_id: uuid.UUID,
    request: ApprovalRequest,
    *,
    status: str,
    resolved_by: uuid.UUID | None = None,
    resolution_note: str | None = None,
) -> tuple[bool, str | None]:
    """Record an answer (approved, rejected or redirected) to a pending
    request unless a person stopped or cancelled its session, for
    ``decide`` and ``opsmender approvals``. One UPDATE carries both
    conditions, so a Stop that committed before it is always seen; a Stop
    after it is a Stop after the answer (M1-135).

    ``(True, None)``: the answer was recorded. Otherwise nothing was
    answered: ``(False, reason)`` when a person ended the session, and the
    request is then expired with the reason as its note; ``(False, None)``
    when the request was no longer pending."""
    values: dict[str, Any] = {
        "status": status,
        "resolved_at": _utcnow(),
        "resolved_by": resolved_by,
    }
    if resolution_note is not None:
        values["resolution_note"] = resolution_note
    ended_by_a_person = exists().where(
        Session.id == ApprovalRequest.session_id,
        Session.status.in_(SESSION_ENDED_BY_A_PERSON),
    )
    answered = await db.execute(
        update(ApprovalRequest)
        .where(ApprovalRequest.org_id == org_id)
        .where(ApprovalRequest.id == request.id)
        .where(ApprovalRequest.status == "pending")
        .where(~ended_by_a_person)
        .values(**values)
    )
    if answered.rowcount:
        return True, None
    session = (
        await db.execute(
            select(Session)
            .where(Session.org_id == org_id, Session.id == request.session_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    ended = session_end_reason(session)
    if ended is not None and await ApprovalRequestRepo.resolve(
        db,
        org_id,
        request.id,
        status="expired",
        resolution_note=f"Expired because {ended}.",
    ):
        return False, ended
    return False, None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _action_summary(action: dict[str, Any]) -> str:
    """Short human label for an approval action dict (notification body).
    A session's action and a workflow step name the tool as ``tool_name``
    (M1-169); the other keys are older shapes. The name is the model's
    text: it is kept to one line of at most 200 characters."""
    if not isinstance(action, dict):
        return "Review the proposed action."
    for key in ("tool_name", "tool", "name", "action"):
        tool = action.get(key)
        if isinstance(tool, str) and tool.strip():
            return f"Tool: {' '.join(tool.split())[:200]}"
    return "Review the proposed action."


WRITTEN_FROM_RESULTS = "Written after reading tool results. "


def asked_parameters(request: ApprovalRequest, fallback: Any) -> Any:
    """The parameters of the call an approval request was for, as the
    request stores them and the operator saw them (M1-152). ``fallback``
    is the caller's own copy, for a request without them."""
    action = getattr(request, "action", None)
    held = action.get("tool_parameters") if isinstance(action, dict) else None
    return held if isinstance(held, dict) else fallback


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ApprovalNotAsked(Exception):
    """An approval service declined to ask, because the session it belongs to
    has ended or was overridden (M1-105), or because the action's target
    could not be read before asking (M1-152). No request was left pending.
    The tier gate and a workflow step block the action with this exception's
    text as the reason and go on, so what the same step already recorded is
    kept."""


@dataclass
class ApprovalResolution:
    """Final resolution for one approval request.

    ``guidance`` carries the operator's free-text steering when the request was
    resolved with the Tier 1 ``redirected`` decision; ``None`` otherwise.

    A resolution with a ``block_reason`` is not acted on, whatever the
    request's status: a wait the session's end cut short carries one also
    for a request answered approved or redirected (M1-231).
    """

    request: ApprovalRequest
    block_reason: str | None = None
    guidance: str | None = None


class ApprovalService:
    """Create, publish, and wait on approval requests."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        org_id: uuid.UUID,
        timeout_seconds: int = 900,
        poll_interval_seconds: float = 1.0,
        publisher: Callable[[uuid.UUID, dict[str, Any]], Awaitable[None]] | None = None,
        status_notifier: Callable[[uuid.UUID, str], None] | None = None,
        now_fn: Callable[[], datetime] = _utcnow,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        session_tier: int | None = None,
        pin_action: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        # ``pin_action`` reads an action's target before anyone is asked and
        # returns the action with what it read among its parameters, so the
        # request shows it and the approved call sends it (M1-152). It
        # raises ``ApprovalNotAsked`` when the target cannot be read.
        self._pin_action = pin_action
        # ``session_tier`` binds the service to a run that drives its session
        # at that tier (the CLI's): once an Override moves the session to
        # another tier, the service neither asks nor writes the session.
        self._session_factory = session_factory
        self._org_id = org_id
        self._session_tier = session_tier
        self._timeout_seconds = timeout_seconds
        self._poll_interval_seconds = poll_interval_seconds
        self._publisher = publisher
        self._status_notifier = status_notifier
        self._now_fn = now_fn
        self._sleep_fn = sleep_fn

    async def request_and_wait(
        self,
        *,
        session_id: uuid.UUID,
        action: dict[str, Any],
        justification: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> ApprovalResolution:
        """Create an approval request and wait until it resolves.

        ``evidence`` is what a request of a later planning round was written
        from (M1-166); it is stored with the request for the operator.

        With ``pin_action`` the request holds the action as it returned it.
        The caller runs the parameters of the stored request
        (``asked_parameters``), so what the operator approved is what runs."""
        if self._pin_action is not None:
            action = await self._pin_action(action)
        expires_at = self._now_fn() + timedelta(seconds=self._timeout_seconds)

        async with self._session_factory() as db:
            request = await ApprovalRequestRepo.create(
                db,
                self._org_id,
                session_id=session_id,
                action=action,
                justification=justification,
                evidence=evidence,
                expires_at=expires_at,
            )
            # One conditional write, so a Stop that committed after the
            # caller last read the session is never turned back into
            # awaiting_approval; then nobody is asked (M1-105).
            if not await self._set_session_status(
                db, session_id, status="awaiting_approval"
            ):
                await db.rollback()
                session = await SessionRepo.get_by_id(db, self._org_id, session_id)
                reason = session_end_reason(session, self._session_tier)
                raise ApprovalNotAsked(
                    f"{reason or 'the session has ended'}; the approval was not asked"
                )
            # Notify everyone who can act on it (admins + operators) that a
            # Tier 1 action is waiting. Best-effort; never blocks the approval.
            session = await SessionRepo.get_by_id(db, self._org_id, session_id)
            incident_id = session.incident_id if session else None
            approver_ids = await org_user_ids_with_roles(
                db, self._org_id, ("admin", "operator")
            )
            await emit_to_users(
                db,
                self._org_id,
                approver_ids,
                event_type="approval.requested",
                category=CATEGORY_APPROVAL,
                title="Approval needed for an AI action",
                # A request of a later round was planned from tool output
                # (M1-166): the notification says so before the model's words.
                body=(WRITTEN_FROM_RESULTS if evidence else "")
                + (justification or _action_summary(action)),
                link=(f"/dashboard/incidents/{incident_id}" if incident_id else None),
                incident_id=incident_id,
                session_id=session_id,
            )
            await db.commit()
            persisted_request = await ApprovalRequestRepo.get_by_id(
                db, self._org_id, request.id
            )
            if persisted_request is None:
                raise RuntimeError(
                    f"Approval request not found after create: {request.id}"
                )
            request = persisted_request
        self._notify_session_status(session_id, "awaiting_approval")

        await self._publish(
            session_id,
            {
                "type": "approval_requested",
                "data": self._request_payload(request),
            },
        )

        while True:
            async with self._session_factory() as db:
                request = await ApprovalRequestRepo.get_by_id(
                    db, self._org_id, request.id
                )
                if request is None:
                    raise RuntimeError(f"Approval request not found: {request.id}")

                if request.status != "pending":
                    next_status = await self._sync_session_status(db, request)
                    await db.commit()
                    persisted_request = await ApprovalRequestRepo.get_by_id(
                        db, self._org_id, request.id
                    )
                    if persisted_request is None:
                        raise RuntimeError(
                            f"Approval request not found after resolve: {request.id}"
                        )
                    request = persisted_request
                    self._notify_session_status(session_id, next_status)
                    await self._publish(
                        session_id,
                        {
                            "type": "approval_resolved",
                            "data": self._request_payload(request),
                        },
                    )
                    # The session's status was not written: a person ended
                    # it, or an Override moved a run bound to its tier. An
                    # answer read after that, approved included, ends the
                    # wait as the session's end did; the request keeps the
                    # answer as it was given (M1-231).
                    if next_status is None:
                        session = await SessionRepo.get_by_id(
                            db, self._org_id, session_id
                        )
                        ended = session_end_reason(session, self._session_tier)
                        if ended is not None:
                            return self._ended_resolution(request, ended)
                    return ApprovalResolution(
                        request=request,
                        block_reason=self._block_reason(request.status),
                        guidance=(
                            request.resolution_note
                            if request.status == "redirected"
                            else None
                        ),
                    )

                # A Stop or an Override expires the pending requests it can
                # see; one created as it committed is expired here, so the
                # wait never outlives the session (M1-105). The next pass
                # reports it (an answer that landed first is kept).
                session = await SessionRepo.get_by_id(db, self._org_id, session_id)
                if session_end_reason(session, self._session_tier) is not None:
                    await ApprovalRequestRepo.resolve(
                        db, self._org_id, request.id, status="expired"
                    )
                    await db.commit()
                    continue

                if self._now_fn() >= _as_utc(request.expires_at):
                    await ApprovalRequestRepo.resolve(
                        db, self._org_id, request.id, status="expired"
                    )
                    expired = await ApprovalRequestRepo.get_by_id(
                        db, self._org_id, request.id
                    )
                    if expired is None:
                        raise RuntimeError(f"Approval request not found: {request.id}")
                    next_status = await self._sync_session_status(db, expired)
                    await db.commit()
                    persisted_expired = await ApprovalRequestRepo.get_by_id(
                        db, self._org_id, expired.id
                    )
                    if persisted_expired is None:
                        raise RuntimeError(
                            f"Approval request not found after expiry: {expired.id}"
                        )
                    expired = persisted_expired
                    self._notify_session_status(session_id, next_status)
                    await self._publish(
                        session_id,
                        {
                            "type": "approval_resolved",
                            "data": self._request_payload(expired),
                        },
                    )
                    return ApprovalResolution(
                        request=expired,
                        block_reason=self._block_reason("expired"),
                    )

            await self._sleep_fn(self._poll_interval_seconds)

    async def _set_session_status(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
        *,
        status: str,
        ended_at: datetime | None = None,
    ) -> bool:
        """Write the session's status unless a person ended it or, for a
        service bound to a tier, an Override moved it. A single conditional
        UPDATE, so a Stop that commits in between is never overwritten
        (M1-105). True when the row was written."""
        values: dict[str, Any] = {"status": status}
        if ended_at is not None:
            values["ended_at"] = ended_at
        stmt = (
            update(Session)
            .where(Session.org_id == self._org_id)
            .where(Session.id == session_id)
            .where(Session.status.notin_(SESSION_ENDED_BY_A_PERSON))
            .values(**values)
        )
        if self._session_tier is not None:
            stmt = stmt.where(Session.tier == self._session_tier)
        result = await db.execute(stmt)
        return bool(result.rowcount)

    async def _sync_session_status(
        self,
        db: AsyncSession,
        request: ApprovalRequest,
    ) -> str | None:
        # A person who stopped the session ended it: the approval the stop
        # expired, or one answered as it stopped, does not bring it back as
        # timed out or active, and no new status is announced (M1-105).
        if request.status == "expired":
            written = await self._set_session_status(
                db,
                request.session_id,
                status="timed_out",
                ended_at=self._now_fn(),
            )
            return "timed_out" if written else None

        # approved / rejected / redirected all return the session to "active":
        # the workflow keeps running (execute the approved action, skip the
        # rejected one, or loop back to plan with redirect guidance).
        written = await self._set_session_status(
            db, request.session_id, status="active"
        )
        return "active" if written else None

    def _ended_resolution(
        self, request: ApprovalRequest, ended: str
    ) -> ApprovalResolution:
        """The resolution of a wait the session's end cut short."""
        return ApprovalResolution(
            request=request,
            block_reason=f"{ended} during the approval wait",
        )

    def _notify_session_status(self, session_id: uuid.UUID, status: str | None) -> None:
        if self._status_notifier is not None and status is not None:
            self._status_notifier(session_id, status)

    async def _publish(self, session_id: uuid.UUID, event: dict[str, Any]) -> None:
        if self._publisher is not None:
            await self._publisher(session_id, event)

    def _request_payload(self, request: ApprovalRequest) -> dict[str, Any]:
        return {
            "id": str(request.id),
            "session_id": str(request.session_id),
            "action": request.action,
            "justification": request.justification,
            "evidence": getattr(request, "evidence", None),
            "status": request.status,
            "resolution_note": request.resolution_note,
            "requested_at": request.requested_at.isoformat(),
            "resolved_at": (
                request.resolved_at.isoformat() if request.resolved_at else None
            ),
            "resolved_by": str(request.resolved_by) if request.resolved_by else None,
            "expires_at": _as_utc(request.expires_at).isoformat(),
            "extension_count": request.extension_count,
            "extension_notified_at": (
                _as_utc(request.extension_notified_at).isoformat()
                if request.extension_notified_at
                else None
            ),
        }

    @staticmethod
    def _block_reason(status: str) -> str | None:
        if status == "rejected":
            return "Approval rejected by human operator"
        if status == "expired":
            return "Approval timed out before human response"
        # "redirected" is not a block - the workflow re-plans with guidance.
        return None
