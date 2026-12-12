"""Audited tool-call executor for OpsMender AI.

Wraps every MCP tool call with the required pre/post audit log entries
and tier enforcement check.  This is the single entry-point that the
LangGraph ``execute`` node (Sprint 5) will use.

Execution flow
--------------
1. **Pre-log** - ``tool_call_start`` audit entry
2. **Tier check** - classify the tool via the skill definition, then
   check against the active tier
3. If **blocked** → ``tool_call_blocked`` audit entry → return
4. If **permitted** → call the MCP tool → ``tool_call_end`` audit entry
   (includes result + duration)
"""

from __future__ import annotations

import dataclasses
import inspect
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from backend.approvals.service import NOT_SENT_FIELD, SessionStoppedError
from backend.audit.logger import AuditLogger
from backend.audit.tool_results import protect_tool_result
from backend.mcp.client import call_tool
from backend.skills.parser import SkillDefinition
from backend.tiers.enforcement import EnforcementResult, check as tier_check


@dataclasses.dataclass
class AuditedToolResult:
    """Result returned by :func:`audited_tool_call`.

    Provides a unified view of what happened: was the call permitted,
    what the tier enforcement said, the MCP result (if executed), and
    how long it took.
    """

    permitted: bool
    enforcement: EnforcementResult
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    duration_ms: Optional[int] = None


async def audited_tool_call(
    *,
    session: Any,
    tool_name: str,
    tool_parameters: dict[str, Any] | None = None,
    session_id: str,
    tier: int,
    skill_def: SkillDefinition,
    logger: AuditLogger | Any,
    tool_caller: Callable[
        [Any, str, dict[str, Any]],
        Awaitable[Any],
    ]
    | None = None,
) -> AuditedToolResult:
    """Execute an MCP tool call with full audit logging.

    This function implements the core enforcement contract described in
    PROMPT_CONTEXT.md: every tool call passes through tier enforcement,
    skill-definition check, audit log entry, then MCP execution.

    Parameters
    ----------
    session:
        Active MCP ``ClientSession``.
    tool_name:
        Name of the tool to invoke.
    tool_parameters:
        Arguments forwarded to the MCP tool.
    session_id:
        Incident session identifier (for the audit log).
    tier:
        Active tier (0-3).
    skill_def:
        Loaded skill definition used for classification.
    logger:
        Audit logger instance.
    tool_caller:
        Optional MCP invocation function. Defaults to
        :func:`backend.mcp.client.call_tool`. Tier 0 uses this hook to
        route execution through the sandbox allowlist.

    Returns
    -------
    AuditedToolResult
        Unified result with enforcement decision, MCP result, and
        timing information.
    """
    params = tool_parameters or {}

    # Safety class for this tool, surfaced on the live session event stream
    # (ToolCallCard chip). "safe" | "caution" | "destructive" | "unknown".
    classification = skill_def.classify(tool_name)

    # 1. Pre-log ─────────────────────────────────────────────────────
    pending_log = logger.log_tool_call_start(
        session_id, tier, tool_name, params, classification=classification
    )
    if inspect.isawaitable(pending_log):
        await pending_log

    # 2. Tier enforcement ────────────────────────────────────────────
    enforcement = tier_check(tool_name, tier, skill_def)

    if not enforcement.permitted:
        # 3a. Blocked ────────────────────────────────────────────────
        pending_log = logger.log_tool_call_blocked(
            session_id,
            tier,
            tool_name,
            tool_parameters=params,
            block_reason=enforcement.reason,
            classification=classification,
        )
        if inspect.isawaitable(pending_log):
            await pending_log
        return AuditedToolResult(
            permitted=False,
            enforcement=enforcement,
        )

    # 3b. Permitted - execute ────────────────────────────────────────
    start = time.monotonic()
    try:
        caller = tool_caller or call_tool
        mcp_result = await caller(session, tool_name, params)

        if isinstance(mcp_result, dict):
            result_dict = mcp_result
        else:
            result_dict = {
                "content": [
                    {
                        "type": getattr(c, "type", "text"),
                        "text": (
                            c.get("text", "")
                            if isinstance(c, dict)
                            else getattr(c, "text", "")
                        ),
                    }
                    for c in (getattr(mcp_result, "content", None) or [])
                ],
                "isError": bool(getattr(mcp_result, "isError", False)),
            }
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        failure: dict[str, Any] = {"error": str(exc) or "Tool call failed."}
        if isinstance(exc, SessionStoppedError):
            # The run held the call back: its end says so, so a rollback
            # does not undo a call that was never sent (M1-231).
            failure[NOT_SENT_FIELD] = True
        audit_result = protect_tool_result(failure)
        result_dict = None
        error = audit_result.get("error") or audit_result["content"][0]["text"]
    else:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        result_dict = audit_result = protect_tool_result(result_dict)
        # A server that answers with isError rejected the call (M1-91).
        error = None
        if result_dict.get("isError"):
            content = result_dict.get("content")
            texts = [
                str(item.get("text") or "")
                for item in (content if isinstance(content, list) else [])
                if isinstance(item, dict)
            ]
            detail = " ".join(text.strip() for text in texts if text.strip())[:500]
            error = "the tool reported an error" + (f": {detail}" if detail else "")

    # 4. Post-log the same protected result returned to the caller.
    pending_log = logger.log_tool_call_end(
        session_id,
        tier,
        tool_name,
        result=audit_result,
        duration_ms=elapsed_ms,
        classification=classification,
    )
    if inspect.isawaitable(pending_log):
        await pending_log

    return AuditedToolResult(
        permitted=True,
        enforcement=enforcement,
        result=result_dict,
        error=error,
        duration_ms=elapsed_ms,
    )
