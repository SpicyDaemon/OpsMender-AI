"""Platform-agnostic command dispatcher for inbound bot messages.

Owns capability gating, identity / role enforcement, rate limiting,
audit logging, and command handlers.
"""

from __future__ import annotations

import asyncio
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_current_session_factory
from backend.api.routes.ws import publish
from backend.agent.hygiene import redact_value
from backend.api.schemas import WSMessage
from backend.bots.connectors.base import InboundMessage
from backend.bots.rate_limit import rate_limiter, resolve_per_minute
from backend.chat import respond_to_user_message
from backend.db.models import BotConnector, Incident, User
from backend.db.repos import (
    ApprovalRequestRepo,
    BotActionAuditRepo,
    BotUserLinkRepo,
    IncidentRepo,
    SessionMessageRepo,
    SessionRepo,
    UserRepo,
)


@dataclass(frozen=True)
class DispatchResult:
    reply_text: str | None
    """Text to deliver to the chat. ``None`` skips delivery (e.g. unknown chat)."""


_HELP_TEXT = (
    "OpsMender connector commands:\n"
    "/incidents - list recent incidents\n"
    "/incident <id> - show one incident\n"
    "/sessions - list recent sessions\n"
    "/session <id> - show one session\n"
    "/approvals - list pending approvals\n"
    "/approve <id> - approve a pending request\n"
    "/reject <id> - reject a pending request\n"
    "/chat <session-id> <message> - relay a message to a session co-pilot"
)

_MUTATING_COMMANDS = {"/approve", "/reject", "/chat"}
_REQUIRED_ROLES_BY_COMMAND = {
    "/approve": {"admin", "operator"},
    "/reject": {"admin", "operator"},
    "/chat": {"admin", "operator"},
}
_REQUIRED_CAPABILITY_BY_COMMAND = {
    "/approve": "approvals",
    "/reject": "approvals",
    "/chat": "copilot_chat",
}


def _has_capability(connector: BotConnector, capability: str) -> bool:
    return capability in set(connector.allowed_capabilities or [])


def _capability_denied_text(capability: str) -> str:
    return f"{capability.replace('_', ' ').title()} is not enabled for this connector."


def _chat_allowed(connector: BotConnector, chat_id: str) -> bool:
    config = connector.config or {}
    allowed = config.get("allowed_chat_ids")
    if not allowed:
        return True
    if not isinstance(allowed, list):
        return False
    return chat_id in {str(item) for item in allowed}


def _format_incident(incident: Incident) -> str:
    severity = incident.severity or "unknown"
    return (
        f"*{incident.title}*\n"
        f"ID: `{incident.id}`\n"
        f"Severity: `{severity}`\n"
        f"Status: `{incident.status}`\n"
        f"{incident.description}"
    )


def _format_incident_list(incidents: list[Incident]) -> str:
    if not incidents:
        return "No incidents found."
    lines = ["Recent incidents:"]
    for incident in incidents:
        severity = incident.severity or "unknown"
        lines.append(
            f"- `{incident.id}` {incident.title} ({severity}, {incident.status})"
        )
    return "\n".join(lines)


def _format_session(session) -> str:
    lines = [
        f"*Session `{session.id}`*",
        f"Status: `{session.status}`",
        f"Tier: `{session.tier}`",
    ]
    if session.incident_id:
        lines.append(f"Incident: `{session.incident_id}`")
    if session.model_provider or session.model_id:
        lines.append(
            f"Model: `{session.model_provider or 'unknown'} / {session.model_id or 'unknown'}`"
        )
    if session.summary:
        lines.append(f"Summary: {session.summary}")
    return "\n".join(lines)


def _format_session_list(sessions) -> str:
    if not sessions:
        return "No sessions found."
    lines = ["Recent sessions:"]
    for session in sessions:
        incident = f" incident `{session.incident_id}`" if session.incident_id else ""
        lines.append(
            f"- `{session.id}` ({session.status}, tier {session.tier}){incident}"
        )
    return "\n".join(lines)


# What the model or a provider wrote can reach a chat in the approvals list
# (M1-192). These characters are replaced so that no platform reads a value
# as a mention, a link or formatting: a backtick would end the code span the
# value is shown in, ``<`` and ``>`` make Slack's ``<!channel>`` and
# ``<url|text>``, and ``@`` starts a mention (``@everyone``, ``@here``,
# Matrix's ``@room``). Lookalike characters, not HTML entities, so the value
# reads the same on every platform: Telegram's renderer and Discord would
# show an entity as typed. An ``&`` alone forms nothing once ``<`` and ``>``
# cannot appear.
_CHAT_UNSAFE = str.maketrans({"`": "'", "<": "\u2039", ">": "\u203a", "@": "@\u200b"})
# Invisible characters a value could use to read as something else: format
# characters (a right-to-left override, isolates, joiners, marks), controls,
# surrogates, private use and unassigned code points. Dropped before the
# replacement above adds its own zero-width space after an ``@``.
_INVISIBLE = frozenset({"Cf", "Cc", "Cs", "Co", "Cn"})
# Discord refuses a message over 2,000 characters, counted in UTF-16 code
# units as Telegram counts its 4,096; the list stays under it.
_CHAT_LIMIT = 1900


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _chat_text(value: object, limit: int) -> str:
    """``value`` on one line, without invisible characters, masked like any
    tool text, made inert for every chat platform and cut to ``limit``."""
    text = " ".join(str(value).split())
    text = "".join(ch for ch in text if unicodedata.category(ch) not in _INVISIBLE)
    text, _ = redact_value(text)
    text = str(text).translate(_CHAT_UNSAFE)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _fact(parameters: dict, *names: str, limit: int = 60) -> str:
    """The first of ``names`` the parameters hold as a plain value, made
    safe for a chat by ``_chat_text``; "" when none."""
    for name in names:
        value = parameters.get(name)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        text = _chat_text(value, limit)
        if text:
            return text
    return ""


def _pinned_facts(action: dict) -> str:
    """What a chat approver needs to know the target, from the parameters
    the request holds, which carry what was read before asking (M1-152,
    M1-192): the repository, pull request, short commit and base branch;
    the pod or deployment and its namespace; the Terraform run and its
    workspace's name; the Terraform workspace and organization a run is
    queued in, the Statuspage page and status change, and the Jira issue a
    public comment goes to (M1-195). Named values only, never a whole
    parameter object."""
    parameters = action.get("tool_parameters")
    if not isinstance(parameters, dict):
        return ""
    facts: list[str] = []
    repository = "/".join(
        part
        for part in (
            _fact(parameters, "owner", "workspace", "project"),
            _fact(parameters, "repo", "repository"),
        )
        if part
    )
    if repository:
        facts.append(repository)
    pull = _fact(parameters, "pull_number", "merge_request_iid", "pull_request_id")
    if pull:
        facts.append(f"#{pull}")
    commit = _fact(
        parameters, "sha", "head_commit_id", "source_commit", "last_merge_source_commit"
    )
    if commit:
        facts.append(f"at {commit[:7]}")
    base = _fact(parameters, "base_branch")
    if base:
        facts.append(f"into {base}")
    strategy = _fact(parameters, "merge_strategy")
    if strategy:
        facts.append(f"({strategy})")
    target = _fact(parameters, "pod", "deployment")
    if target:
        namespace = _fact(parameters, "namespace")
        facts.append(f"{namespace}/{target}" if namespace else target)
    grace = _fact(parameters, "grace_period_seconds")
    if grace:
        facts.append(f"grace {grace}s")
    run = _fact(parameters, "run_id")
    if run:
        workspace = _fact(parameters, "run_workspace_name")
        workspace_id = _fact(parameters, "run_workspace_id")
        if workspace and workspace_id:
            workspace = f"{workspace} ({workspace_id})"
        facts.append(
            f"run {run} in workspace {workspace or workspace_id}"
            if workspace or workspace_id
            else f"run {run}"
        )
    # A Terraform run to queue (M1-195): the workspace and its organization.
    queued_in = _fact(parameters, "workspace_name")
    if queued_in:
        workspace_id = _fact(parameters, "workspace_id")
        organization = _fact(parameters, "workspace_organization")
        facts.append(
            f"workspace {queued_in}"
            + (f" ({workspace_id})" if workspace_id else "")
            + (f" in {organization}" if organization else "")
        )
    # A Statuspage incident update (M1-195): the page and the status change.
    page = _fact(parameters, "configured_page_id")
    if page:
        incident = _fact(parameters, "incident_name") or _fact(
            parameters, "incident_id"
        )
        change = " to ".join(
            part
            for part in (
                _fact(parameters, "current_status"),
                _fact(parameters, "status"),
            )
            if part
        )
        facts.append(
            f"page {page} incident {incident}" + (f": {change}" if change else "")
        )
    # A public Jira comment (M1-195): the issue, and that customers see it.
    issue_id = _fact(parameters, "issue_id")
    if issue_id and "issue_project" in parameters:
        key = _fact(parameters, "issue_key")
        project = _fact(parameters, "issue_project")
        facts.append(
            f"issue {key or issue_id}"
            + (f" ({issue_id})" if key else "")
            + (f" in {project}" if project else "")
            + " public comment"
        )
    if parameters.get("customer_facing") is True:
        facts.append("customer-facing")
    return " ".join(facts)


def _approval_line(request, facts_limit: int | None) -> str:
    action = request.action if isinstance(request.action, dict) else {}
    tool_name = _chat_text(
        action.get("tool_name") or action.get("name") or "action", 200
    )
    line = f"- `{request.id}` session `{request.session_id}` action `{tool_name}`"
    facts = _pinned_facts(action)
    if facts and facts_limit is not None and len(facts) > facts_limit:
        facts = facts[: facts_limit - 3] + "..."
    if facts:
        # One code span: shown as typed on Slack, Discord, Mattermost and
        # Teams, and escaped by the Telegram renderer.
        line += f": `{facts}`"
    # A request of a later planning round was planned from what the
    # session's tools returned (M1-166): say so where it can be approved.
    if (getattr(request, "evidence", None) or {}).get("source") == "tool_results":
        line += " (written after reading tool results; see the calls in OpsMender)"
    return line


def _format_approval_list(requests) -> str:
    if not requests:
        return "No pending approvals."
    header = "Pending approvals:"
    # Shorter facts first, then fewer lines with a count of the rest: a
    # message over the platform's limit is refused or cut silently.
    for facts_limit in (None, 120, 40):
        lines = [_approval_line(request, facts_limit) for request in requests]
        if _utf16_units("\n".join([header, *lines])) <= _CHAT_LIMIT:
            return "\n".join([header, *lines])
    shown: list[str] = []
    for index, line in enumerate(lines):
        rest = len(lines) - index - 1
        more = f"... and {rest} more; see Approvals in OpsMender." if rest else ""
        if _utf16_units("\n".join([header, *shown, line, more])) > _CHAT_LIMIT:
            more = f"... and {len(lines) - index} more; see Approvals in OpsMender."
            return "\n".join([header, *shown, more])
        shown.append(line)
    return "\n".join([header, *shown])


async def _audit(
    db: AsyncSession,
    org_id: uuid.UUID,
    connector: BotConnector,
    *,
    chat_id: str | None,
    command: str | None,
    status: str,
    detail: str | None = None,
    session_id: uuid.UUID | None = None,
) -> None:
    await BotActionAuditRepo.create(
        db,
        org_id,
        connector_id=connector.id,
        platform=connector.platform,
        chat_id=chat_id,
        command=command,
        status=status,
        detail=detail,
        session_id=session_id,
    )
    await db.commit()


async def _resolve_opsmender_user(
    db: AsyncSession,
    org_id: uuid.UUID,
    connector: BotConnector,
    platform_user_id: str | None,
) -> User | None:
    if platform_user_id is None:
        return None
    link = await BotUserLinkRepo.get_by_platform_user(
        db,
        org_id,
        connector_id=connector.id,
        platform_user_id=platform_user_id,
    )
    # Only a verified link speaks for an OpsMender user, as in native actions.
    if link is None or not link.verified:
        return None
    opsmender_user = await UserRepo.get_by_id(db, link.opsmender_user_id)
    if opsmender_user is None or not opsmender_user.is_active:
        return None
    return opsmender_user


@dataclass(frozen=True)
class ApprovalReply:
    """What a chat decision command answers, and how its audit row reads.

    The audit status follows the decision's outcome, never the reply's words
    (M1-123): ``ok`` only when this command decided the request; ``noop``
    when it was already decided, had expired or could not be resolved (a
    repeat executes nothing twice); ``not_found`` and ``role_denied`` as
    for the other commands.
    """

    text: str
    audit_status: str
    detail: str


async def _resolve_approval_from_bot(
    db: AsyncSession,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    decision: str,
    resolver: User,
) -> ApprovalReply:
    """The same decision path as the web: expiry, approver, lock activity."""
    from backend.api.routes.approvals import _to_ws_message
    from backend.api.routes.ws import publish
    from backend.approvals.decisions import decide

    result = await decide(
        db,
        org_id,
        request_id,
        decision=decision,
        resolver=resolver,
        resolution_note=f"{decision.capitalize()} in chat.",
    )
    if result.request is not None and result.outcome in ("decided", "expired"):
        await publish(result.request.session_id, _to_ws_message(result.request))
    if result.outcome == "not_found":
        return ApprovalReply("Approval request not found.", "not_found", decision)
    if result.outcome == "not_pending":
        return ApprovalReply(
            f"Approval request is already {result.request.status}.",
            "noop",
            f"{decision}: already {result.request.status}",
        )
    if result.outcome == "forbidden":
        from backend.paging.reassign import APPROVAL_FORBIDDEN

        return ApprovalReply(APPROVAL_FORBIDDEN, "role_denied", decision)
    if result.outcome == "expired":
        return ApprovalReply(
            "Approval request expired before it could be resolved.",
            "noop",
            f"{decision}: expired",
        )
    if result.outcome == "failed":
        return ApprovalReply(
            "Approval request could not be resolved.", "noop", f"{decision}: failed"
        )
    return ApprovalReply(f"Approval request `{request_id}` {decision}.", "ok", decision)


async def dispatch_inbound(
    db: AsyncSession,
    *,
    connector: BotConnector,
    message: InboundMessage,
) -> DispatchResult:
    org_id = connector.org_id
    chat_id = message.chat_id
    platform_user_id = message.platform_user_id

    if not _chat_allowed(connector, chat_id):
        await _audit(
            db,
            org_id,
            connector,
            chat_id=chat_id,
            command=None,
            status="chat_not_allowed",
            detail=f"from={platform_user_id}" if platform_user_id else None,
        )
        return DispatchResult(reply_text="This chat is not allowed to use OpsMender.")

    text = message.text
    command, _, raw_arg = text.partition(" ")
    command = command.split("@", 1)[0].lower()
    arg = raw_arg.strip()

    if command not in {"/start", "/help", "help"}:
        per_minute = resolve_per_minute(connector.config)
        allowed, _remaining = rate_limiter.check(
            connector.id, chat_id, per_minute=per_minute
        )
        if not allowed:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command or None,
                status="rate_limited",
                detail=f"limit={per_minute}/min",
            )
            return DispatchResult(
                reply_text=f"Rate limit hit ({per_minute}/min). Please wait a moment.",
            )

    opsmender_user: User | None = None
    capability_for_command = _REQUIRED_CAPABILITY_BY_COMMAND.get(command)
    if (
        command in _MUTATING_COMMANDS
        and capability_for_command is not None
        and _has_capability(connector, capability_for_command)
    ):
        opsmender_user = await _resolve_opsmender_user(
            db, org_id, connector, platform_user_id
        )
        if opsmender_user is None:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="unauthorized",
                detail=f"from={platform_user_id}",
            )
            return DispatchResult(
                reply_text=(
                    "This user is not linked to an OpsMender account. "
                    f"Ask an admin to link platform user `{platform_user_id}` "
                    "via `POST /bot-connectors/<id>/user-links`."
                ),
            )
        required_roles = _REQUIRED_ROLES_BY_COMMAND.get(command, set())
        if required_roles and opsmender_user.role not in required_roles:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="role_denied",
                detail=f"from={platform_user_id} role={opsmender_user.role}",
            )
            return DispatchResult(
                reply_text=(
                    f"Your OpsMender role `{opsmender_user.role}` cannot run `{command}`. "
                    f"Required: {', '.join(sorted(required_roles))}."
                ),
            )

    if command in {"/start", "/help", "help"}:
        await _audit(
            db, org_id, connector, chat_id=chat_id, command="/help", status="ok"
        )
        return DispatchResult(reply_text=_HELP_TEXT)

    if command == "/incidents":
        if not _has_capability(connector, "incident_lookup"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="incident_lookup",
            )
            return DispatchResult(reply_text=_capability_denied_text("incident_lookup"))
        incidents = list(await IncidentRepo.list_all(db, org_id, limit=5, offset=0))
        await _audit(
            db, org_id, connector, chat_id=chat_id, command=command, status="ok"
        )
        return DispatchResult(reply_text=_format_incident_list(incidents))

    if command == "/incident":
        if not _has_capability(connector, "incident_lookup"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="incident_lookup",
            )
            return DispatchResult(reply_text=_capability_denied_text("incident_lookup"))
        if not arg:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Usage: /incident <incident-id>")
        try:
            incident_id = uuid.UUID(arg)
        except ValueError:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Incident ID must be a valid UUID.")
        incident = await IncidentRepo.get_by_id(db, org_id, incident_id)
        if incident is None:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="not_found",
            )
            return DispatchResult(reply_text="Incident not found.")
        await _audit(
            db, org_id, connector, chat_id=chat_id, command=command, status="ok"
        )
        return DispatchResult(reply_text=_format_incident(incident))

    if command == "/sessions":
        if not _has_capability(connector, "session_status"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="session_status",
            )
            return DispatchResult(reply_text=_capability_denied_text("session_status"))
        sessions = list(await SessionRepo.list_all(db, org_id, limit=5, offset=0))
        await _audit(
            db, org_id, connector, chat_id=chat_id, command=command, status="ok"
        )
        return DispatchResult(reply_text=_format_session_list(sessions))

    if command == "/session":
        if not _has_capability(connector, "session_status"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="session_status",
            )
            return DispatchResult(reply_text=_capability_denied_text("session_status"))
        if not arg:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Usage: /session <session-id>")
        try:
            session_id = uuid.UUID(arg)
        except ValueError:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Session ID must be a valid UUID.")
        session = await SessionRepo.get_by_id(db, org_id, session_id)
        if session is None:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="not_found",
                session_id=session_id,
            )
            return DispatchResult(reply_text="Session not found.")
        await _audit(
            db,
            org_id,
            connector,
            chat_id=chat_id,
            command=command,
            status="ok",
            session_id=session_id,
        )
        return DispatchResult(reply_text=_format_session(session))

    if command == "/approvals":
        if not _has_capability(connector, "approvals"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="approvals",
            )
            return DispatchResult(reply_text=_capability_denied_text("approvals"))
        requests = list(
            await ApprovalRequestRepo.list(db, org_id, status="pending", limit=5)
        )
        await _audit(
            db, org_id, connector, chat_id=chat_id, command=command, status="ok"
        )
        return DispatchResult(reply_text=_format_approval_list(requests))

    if command in {"/approve", "/reject"}:
        if not _has_capability(connector, "approvals"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="approvals",
            )
            return DispatchResult(reply_text=_capability_denied_text("approvals"))
        if not arg:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text=f"Usage: {command} <approval-id>")
        try:
            request_id = uuid.UUID(arg)
        except ValueError:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Approval ID must be a valid UUID.")
        decision = "approved" if command == "/approve" else "rejected"
        reply = await _resolve_approval_from_bot(
            db, org_id, request_id, decision=decision, resolver=opsmender_user
        )
        await _audit(
            db,
            org_id,
            connector,
            chat_id=chat_id,
            command=command,
            status=reply.audit_status,
            detail=reply.detail,
        )
        return DispatchResult(reply_text=reply.text)

    if command == "/chat":
        if not _has_capability(connector, "copilot_chat"):
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="capability_denied",
                detail="copilot_chat",
            )
            return DispatchResult(reply_text=_capability_denied_text("copilot_chat"))

        session_token, _, message_body = arg.partition(" ")
        session_token = session_token.strip()
        message_body = message_body.strip()
        if not session_token or not message_body:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Usage: /chat <session-id> <message>")
        try:
            target_session_id = uuid.UUID(session_token)
        except ValueError:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="bad_args",
            )
            return DispatchResult(reply_text="Session ID must be a valid UUID.")

        target_session = await SessionRepo.get_by_id(db, org_id, target_session_id)
        if target_session is None:
            await _audit(
                db,
                org_id,
                connector,
                chat_id=chat_id,
                command=command,
                status="not_found",
                session_id=target_session_id,
            )
            return DispatchResult(reply_text="Session not found.")
        if target_session.incident_id is not None:
            from backend.paging.reassign import (
                SESSION_CONTROL_FORBIDDEN,
                can_control_session,
            )

            # The incident's owner and admins steer its AI session.
            if not await can_control_session(
                db, org_id, target_session.incident_id, opsmender_user
            ):
                await _audit(
                    db,
                    org_id,
                    connector,
                    chat_id=chat_id,
                    command=command,
                    status="role_denied",
                    session_id=target_session_id,
                )
                return DispatchResult(reply_text=SESSION_CONTROL_FORBIDDEN)

        new_msg = await SessionMessageRepo.create(
            db,
            org_id,
            session_id=target_session_id,
            role="user",
            content=f"[{connector.platform} chat {chat_id}] {message_body}",
        )
        await db.commit()

        await publish(
            target_session_id,
            WSMessage(
                type="chat_message_user",
                data={
                    "id": str(new_msg.id),
                    "session_id": str(target_session_id),
                    "role": "user",
                    "content": new_msg.content,
                    "created_at": new_msg.created_at.isoformat(),
                    "node_context": new_msg.node_context,
                },
            ),
        )

        try:
            factory = get_current_session_factory()
            asyncio.create_task(
                respond_to_user_message(
                    factory,
                    org_id=org_id,
                    session_id=target_session_id,
                    user_message_id=new_msg.id,
                )
            )
        except RuntimeError:
            pass

        await _audit(
            db,
            org_id,
            connector,
            chat_id=chat_id,
            command=command,
            status="ok",
            session_id=target_session_id,
        )
        return DispatchResult(
            reply_text=(
                f"Message relayed to session `{target_session_id}`. "
                "The co-pilot reply will appear in the OpsMender dashboard."
            ),
        )

    await _audit(
        db,
        org_id,
        connector,
        chat_id=chat_id,
        command=command or None,
        status="unknown_command",
    )
    return DispatchResult(reply_text=_HELP_TEXT)
