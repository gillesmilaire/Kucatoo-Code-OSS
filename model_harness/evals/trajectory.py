"""
Trajectory evaluation for the agent eval harness.

Grades the *process* of an agent run, not just the final output:

  - tool selection correctness: expected sequence (ordered subsequence)
    and expected set (unordered containment) against the observed
    tool-call trajectory.
  - loop/thrash detection: the same tool called repeatedly with
    identical args (consecutive repeats >= threshold).
  - step efficiency: actual steps vs. the declared step budget.

Pure functions over ToolCallRecord lists — no agent or model access,
so everything is trivially testable offline.
"""

from __future__ import annotations

import json
from typing import Any, Optional, Sequence

from model_harness.evals.dtos import ToolCallRecord, TrajectoryGrade

# Args summaries longer than this are truncated (display only; the
# signature used for thrash detection uses the full canonical form).
ARGS_SUMMARY_MAX = 200


def make_record(index: int, name: str, args: Any) -> ToolCallRecord:
    """Build a ToolCallRecord with a canonical JSON args summary."""
    if args is None:
        args = {}
    try:
        summary = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        summary = str(args)
    return ToolCallRecord(
        index=index,
        name=str(name),
        args_summary=summary[:ARGS_SUMMARY_MAX],
        args=args if isinstance(args, dict) else None,
    )


def _is_subsequence(needle: Sequence[str], haystack: Sequence[str]) -> bool:
    """True if every element of ``needle`` appears in ``haystack`` in order."""
    it = iter(haystack)
    return all(any(n == h for h in it) for n in needle)


def detect_thrash(
    records: Sequence[ToolCallRecord],
    threshold: int = 3,
) -> tuple[bool, Optional[str], int]:
    """Detect consecutive identical tool calls (same name + same args).

    Returns:
        (thrash_detected, thrash_tool_name, max_consecutive_repeats)
    """
    max_run = 0
    run = 0
    prev_sig: Optional[str] = None
    thrash_tool: Optional[str] = None
    for rec in records:
        sig = rec.signature()
        if sig == prev_sig:
            run += 1
        else:
            run = 1
            prev_sig = sig
        if run > max_run:
            max_run = run
            if run >= threshold:
                thrash_tool = rec.name
    return max_run >= threshold, thrash_tool, max_run


def grade_trajectory(
    records: Sequence[ToolCallRecord],
    *,
    expected_sequence: Optional[Sequence[str]] = None,
    expected_set: Optional[Sequence[str]] = None,
    expected_steps: Optional[int] = None,
    actual_steps: int = 0,
    thrash_threshold: int = 3,
) -> TrajectoryGrade:
    """Grade one observed trajectory against the declared expectations.

    Args:
        records: observed tool calls, in execution order.
        expected_sequence: tool names that must appear in order
            (subsequence match — extra calls in between are allowed).
        expected_set: tool names that must all appear at least once.
        expected_steps: step budget for the efficiency score
            (``min(1, expected/actual)``); None skips efficiency.
        actual_steps: steps the agent actually used.
        thrash_threshold: consecutive identical calls that count as thrash.
    """
    names = [r.name for r in records]

    sequence_match: Optional[bool] = None
    if expected_sequence:
        sequence_match = _is_subsequence(list(expected_sequence), names)

    set_match: Optional[bool] = None
    missing: list[str] = []
    if expected_set:
        present = set(names)
        missing = [t for t in expected_set if t not in present]
        set_match = not missing

    thrash, thrash_tool, max_run = detect_thrash(records, thrash_threshold)

    efficiency: Optional[float] = None
    if expected_steps is not None and actual_steps > 0:
        efficiency = min(1.0, expected_steps / actual_steps)

    return TrajectoryGrade(
        tool_calls=list(records),
        tool_names=names,
        sequence_match=sequence_match,
        set_match=set_match,
        missing_tools=missing,
        thrash_detected=thrash,
        thrash_tool=thrash_tool,
        max_consecutive_repeats=max_run,
        efficiency=efficiency,
    )


def suite_trajectory_stats(grades: Sequence[TrajectoryGrade]) -> dict:
    """Aggregate trajectory grades across a suite (for the report)."""
    total = len(grades)
    thrash_count = sum(1 for g in grades if g.thrash_detected)
    efficiencies = [g.efficiency for g in grades if g.efficiency is not None]
    tool_calls = sum(len(g.tool_calls) for g in grades)
    return {
        "tasks": total,
        "total_tool_calls": tool_calls,
        "thrash_tasks": thrash_count,
        "thrash_rate": (thrash_count / total) if total else 0.0,
        "mean_efficiency": (
            round(sum(efficiencies) / len(efficiencies), 4) if efficiencies else None
        ),
    }
