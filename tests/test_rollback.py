"""Tests for backend.workflow.rollback - Tier 0 compensating-inverse replay."""

from __future__ import annotations

import itertools
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.approvals.service import SessionStoppedError
from backend.audit.executor import audited_tool_call
from backend.audit.logger import AuditLogger
from backend.skills.parser import SkillDefinition
from tests.skill_policy_helpers import explicit_operation
from backend.workflow.rollback import (
    RollbackReport,
    RollbackStep,
    reconstruct_tool_calls,
    replay_compensating_inverses,
)


@pytest.fixture()
def skill_def():
    return SkillDefinition(
        version="1",
        environment="test",
        operations=[
            explicit_operation("get_pods", "safe"),
            explicit_operation(
                tool="cordon_node",
                classification="caution",
                reversible=True,
                compensating_inverse="uncordon_node",
            ),
            explicit_operation(
                tool="uncordon_node",
                classification="caution",
                reversible=True,
                compensating_inverse="cordon_node",
            ),
            explicit_operation(
                tool="rollout_restart",
                classification="caution",
                reversible=True,
                # no compensating_inverse: skipped
            ),
        ],
    )


def _call(tool, params, *, permitted=True, error=None):
    return {
        "tool_name": tool,
        "tool_parameters": params,
        "permitted": permitted,
        "error": error,
    }


class TestReverseOrder:
    async def test_inverses_called_in_reverse_order(self, skill_def):
        caller = AsyncMock(return_value={"ok": True})
        tool_calls = [
            _call("cordon_node", {"node": "n1"}),
            _call("cordon_node", {"node": "n2"}),
        ]
        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=caller,
        )
        # Reverse order: n2 first, then n1.
        assert caller.await_args_list[0].args == ("uncordon_node", {"node": "n2"})
        assert caller.await_args_list[1].args == ("uncordon_node", {"node": "n1"})
        assert report.succeeded == 2
        assert report.failed == 0


class TestSkipBehaviour:
    async def test_skips_tools_without_declared_inverse(self, skill_def):
        caller = AsyncMock()
        tool_calls = [_call("rollout_restart", {"deploy": "api"})]
        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=caller,
        )
        caller.assert_not_awaited()
        assert report.skipped == 1
        assert report.steps[0].status == "skipped_no_inverse"

    async def test_skips_blocked_calls(self, skill_def):
        caller = AsyncMock()
        tool_calls = [
            _call("cordon_node", {"node": "n1"}, permitted=False),
        ]
        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=caller,
        )
        caller.assert_not_awaited()
        assert report.steps[0].status == "skipped_not_permitted"

    async def test_skips_errored_calls(self, skill_def):
        caller = AsyncMock()
        tool_calls = [_call("cordon_node", {"node": "n1"}, error="boom")]
        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=caller,
        )
        caller.assert_not_awaited()
        assert report.steps[0].status == "skipped_not_permitted"


class TestFailureHandling:
    async def test_one_failure_does_not_abort_the_rest(self, skill_def):
        call_results = [RuntimeError("first boom"), {"ok": True}]

        async def flaky_caller(tool, params):
            r = call_results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        tool_calls = [
            _call("cordon_node", {"node": "n1"}),
            _call("cordon_node", {"node": "n2"}),
        ]
        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=tool_calls,
            skill_def=skill_def,
            caller=flaky_caller,
        )
        assert report.attempted == 2
        assert report.succeeded == 1
        assert report.failed == 1
        # Reverse order - n2 first (failed), then n1 (succeeded).
        assert report.steps[0].original_tool == "cordon_node"
        assert report.steps[0].status == "failed"
        assert "first boom" in (report.steps[0].error or "")
        assert report.steps[1].status == "succeeded"


class TestAuditIntegration:
    async def test_logs_start_and_end_per_successful_step(self, skill_def):
        caller = AsyncMock(return_value={"ok": True})
        logger = MagicMock()
        logger.log_tool_call_start = MagicMock()
        logger.log_tool_call_end = MagicMock()
        logger.log_tool_call_blocked = MagicMock()

        await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=[_call("cordon_node", {"node": "n1"})],
            skill_def=skill_def,
            caller=caller,
            audit_logger=logger,
        )
        logger.log_tool_call_start.assert_called_once()
        start_kwargs = logger.log_tool_call_start.call_args.kwargs
        assert start_kwargs["tool_name"] == "uncordon_node"
        assert start_kwargs["tool_parameters"]["_rollback_of"] == "cordon_node"
        logger.log_tool_call_end.assert_called_once()

    async def test_logs_blocked_for_skipped_no_inverse(self, skill_def):
        caller = AsyncMock()
        logger = MagicMock()
        logger.log_tool_call_blocked = MagicMock()

        await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=[_call("rollout_restart", {"deploy": "api"})],
            skill_def=skill_def,
            caller=caller,
            audit_logger=logger,
        )
        logger.log_tool_call_blocked.assert_called_once()
        kwargs = logger.log_tool_call_blocked.call_args.kwargs
        assert kwargs["tool_name"] == "rollout_restart"
        assert "no compensating inverse" in kwargs["block_reason"]

    async def test_broken_logger_does_not_abort_rollback(self, skill_def):
        caller = AsyncMock(return_value={"ok": True})
        logger = MagicMock()
        logger.log_tool_call_start = MagicMock(side_effect=RuntimeError("audit down"))
        logger.log_tool_call_end = MagicMock()

        report = await replay_compensating_inverses(
            session_id="s1",
            tier=0,
            tool_calls=[_call("cordon_node", {"node": "n1"})],
            skill_def=skill_def,
            caller=caller,
            audit_logger=logger,
        )
        assert report.succeeded == 1


class TestReportMath:
    def test_counts(self):
        r = RollbackReport(
            steps=[
                RollbackStep("cordon_node", "uncordon_node", {}, "succeeded"),
                RollbackStep("cordon_node", "uncordon_node", {}, "failed", "boom"),
                RollbackStep("rollout_restart", None, {}, "skipped_no_inverse"),
                RollbackStep("delete_pod", None, {}, "skipped_not_permitted"),
            ]
        )
        assert r.attempted == 2
        assert r.succeeded == 1
        assert r.failed == 1
        assert r.skipped == 2


class TestReconstructToolCalls:
    def test_reconstructs_only_successful_calls(self):
        entries = [
            {
                "entry_type": "tool_call_start",
                "tool_name": "cordon_node",
                "tool_parameters": {"node": "n1"},
                "permitted": True,
            },
            {
                "entry_type": "tool_call_end",
                "tool_name": "cordon_node",
            },
            {
                "entry_type": "tool_call_start",
                "tool_name": "delete_pod",
                "tool_parameters": {"pod": "api"},
                "permitted": True,
            },
            {
                "entry_type": "tool_call_blocked",
                "tool_name": "delete_pod",
                "permitted": False,
            },
        ]
        tool_calls = reconstruct_tool_calls(entries)
        assert tool_calls == [
            {
                "tool_name": "cordon_node",
                "tool_parameters": {"node": "n1"},
                "permitted": True,
                "error": None,
            }
        ]


# ---------------------------------------------------------------------------
# M1-231: a call the run held back after a Stop is never undone
# ---------------------------------------------------------------------------

# Calls in the order a run made them: (tool, node, sent or held back). Once a
# person stopped the session, the run's tool caller raises
# SessionStoppedError after audited_tool_call wrote the call's start; its end
# is marked not sent.
HELD_BACK_ORDERS = {
    "sent then held": [("cordon_node", "n1", True), ("cordon_node", "n2", False)],
    "held then sent": [("cordon_node", "n1", False), ("cordon_node", "n2", True)],
    "two held": [("cordon_node", "n1", False), ("cordon_node", "n2", False)],
    "sent, held, sent": [
        ("cordon_node", "n1", True),
        ("cordon_node", "n2", False),
        ("cordon_node", "n3", True),
    ],
    "held, sent, held": [
        ("cordon_node", "n1", False),
        ("cordon_node", "n2", True),
        ("cordon_node", "n3", False),
    ],
    "held, another tool, sent": [
        ("cordon_node", "n1", False),
        ("uncordon_node", "n9", True),
        ("cordon_node", "n2", True),
    ],
}


@pytest.mark.parametrize("order", list(HELD_BACK_ORDERS))
async def test_only_the_calls_that_were_sent_are_reconstructed(
    tmp_path, skill_def, order
):
    logger = AuditLogger(tmp_path / "audit.jsonl")

    async def sent(_session, _tool, _params):
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    async def held_back(_session, _tool, _params):
        raise SessionStoppedError("the session was stopped; the call was not sent")

    for tool, node, was_sent in HELD_BACK_ORDERS[order]:
        await audited_tool_call(
            session=None,
            tool_name=tool,
            tool_parameters={"node": node},
            session_id="s1",
            tier=0,
            skill_def=skill_def,
            logger=logger,
            tool_caller=sent if was_sent else held_back,
        )

    tool_calls = reconstruct_tool_calls(logger.read_by_session("s1"))
    assert [(c["tool_name"], c["tool_parameters"]["node"]) for c in tool_calls] == [
        (tool, node) for tool, node, was_sent in HELD_BACK_ORDERS[order] if was_sent
    ]


def _main_reconstruct(entries):
    """reconstruct_tool_calls as on main before M1-231: the ends of a tool go
    to its earliest starts, with nothing marked not sent."""
    entries = list(entries)
    ends: dict[str, int] = {}
    for entry in entries:
        if entry["entry_type"] == "tool_call_end":
            ends[entry["tool_name"]] = ends.get(entry["tool_name"], 0) + 1
    found = []
    for entry in entries:
        name = entry["tool_name"]
        if entry["entry_type"] != "tool_call_start" or ends.get(name, 0) <= 0:
            continue
        ends[name] -= 1
        found.append((name, entry["tool_parameters"]))
    return found


# What one event writes to the audit log: a call sent (its end), answered
# with an error, refused by the executor's own tier check or cut off mid-call
# (a start with no end), a rollback attempt that succeeded, failed or was
# skipped, and a call held back after a Stop.
_ENDS = {
    "sent": {"content": []},
    "error": {"error": "the provider failed"},
    "undo": {"rollback_of": "x", "outcome": "succeeded"},
    "held": {"error": "the session was stopped", "not_sent": True},
}
_EVENTS = [
    (kind, tool)
    for kind in (
        "sent",
        "error",
        "blocked",
        "cut off",
        "undo",
        "undo failed",
        "undo skipped",
        "held",
    )
    for tool in ("A", "B")
]


def _history(events):
    entries = []
    for number, (kind, tool) in events:
        params = {"n": number}
        if kind.startswith("undo"):
            params["_rollback_of"] = "x"
        if kind != "undo skipped":
            entries.append(
                {
                    "entry_type": "tool_call_start",
                    "tool_name": tool,
                    "permitted": True,
                    "tool_parameters": params,
                }
            )
        if kind in _ENDS:
            entries.append(
                {
                    "entry_type": "tool_call_end",
                    "tool_name": tool,
                    "result": _ENDS[kind],
                }
            )
        elif kind != "cut off":
            entries.append(
                {
                    "entry_type": "tool_call_blocked",
                    "tool_name": tool,
                    "permitted": False,
                }
            )
    return entries


def test_a_history_is_rebuilt_as_main_rebuilds_it_without_its_held_calls():
    # Every history of up to three events: with no call held back the
    # candidates and their order are main's; with some, they are what main
    # returns for the same history with the held calls taken out, so no held
    # call is ever a candidate and every other start keeps main's pairing.
    histories = 0
    for length in (1, 2, 3):
        for events in itertools.product(_EVENTS, repeat=length):
            numbered = list(enumerate(events))
            found = [
                (c["tool_name"], c["tool_parameters"])
                for c in reconstruct_tool_calls(_history(numbered))
            ]
            kept = [(n, e) for n, e in numbered if e[0] != "held"]
            assert found == _main_reconstruct(_history(kept)), events
            histories += 1
    assert histories == 16 + 16**2 + 16**3
