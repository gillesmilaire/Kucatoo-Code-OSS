"""
Data Transfer Objects (DTOs) for the Agent Evaluation Harness.

This module defines the core data structures used across the eval
subsystem:

  - GoldenExample / GoldenSuite: golden-task dataset entries
  - ToolCallRecord: one entry in an observed tool-call trajectory
  - TrajectoryGrade: per-task trajectory grading result
  - JudgeResult: LLM-as-judge grading result
  - TaskResult / SuiteResult: runner outputs aggregated by the report

All DTOs support JSON serialization (to_dict/from_dict), matching the
conventions of the other model_harness subsystems (skills, agents).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from model_harness.core.interfaces import HarnessError


# ================================================================
# Error Hierarchy
# ================================================================

class EvalError(HarnessError):
    """Base error for eval-subsystem exceptions."""

    def __init__(self, code: str, message: str, task_id: str = ""):
        self.task_id = task_id
        super().__init__(code, message, phase="EVAL")


class DatasetError(EvalError):
    """Raised when a golden dataset fails validation."""

    def __init__(self, message: str, task_id: str = ""):
        super().__init__(
            code="DATASET_VALIDATION_ERROR",
            message=message,
            task_id=task_id,
        )


class DatasetNotFoundError(EvalError):
    """Raised when a suite file does not exist."""

    def __init__(self, path: str):
        super().__init__(
            code="DATASET_NOT_FOUND",
            message=f"Suite file not found: {path}",
        )


class AgentRunError(EvalError):
    """Raised when an agent run fails catastrophically during an eval."""

    def __init__(self, task_id: str, message: str):
        super().__init__(
            code="AGENT_RUN_ERROR",
            message=f"Task '{task_id}' agent run failed: {message}",
            task_id=task_id,
        )


# ================================================================
# Golden dataset DTOs
# ================================================================

@dataclass
class GoldenExample:
    """A single golden task with its expected-outcome spec.

    At least one expectation must be present:
      - expected_tool_sequence: tool names that must appear in the
        trajectory, in this order (subsequence match, not necessarily
        contiguous).
      - expected_tool_set: tool names that must all appear at least
        once, in any order.
      - expected_tool_alternatives: groups of tool names; each group
        passes when at least ONE of its tools appears (use when several
        tools legitimately serve the same purpose, e.g. list_files /
        file_tree / find_files).
      - required_substrings: strings that must all appear in the final
        output (case-insensitive).
      - rubric: free-text rubric for LLM-as-judge grading.
      - max_steps / max_tokens: efficiency budgets.

    ``demo`` is an optional free-form payload used by the bundled
    offline demo (scripted adapter responses); it is not an
    expectation and is ignored by the grader.

    ``split`` is an optional marker ("visible" | "heldout") used by the
    optimization-loop suites (flash_opt_suite.json): the optimizer model
    only ever sees visible-split task ids; the held-out slice is the
    adoption gate. Not an expectation; ignored by the grader.
    """

    SPLITS = ("visible", "heldout")

    id: str
    query: str
    expected_tool_sequence: Optional[list[str]] = None
    expected_tool_set: Optional[list[str]] = None
    expected_tool_alternatives: Optional[list[list[str]]] = None
    required_substrings: Optional[list[str]] = None
    rubric: Optional[str] = None
    max_steps: Optional[int] = None
    max_tokens: Optional[int] = None
    demo: Optional[dict] = None
    split: Optional[str] = None

    def expectation_names(self) -> list[str]:
        """Names of the expectation types declared by this example."""
        names: list[str] = []
        if self.expected_tool_sequence:
            names.append("tool_sequence")
        if self.expected_tool_set:
            names.append("tool_set")
        if self.expected_tool_alternatives:
            names.append("tool_alternatives")
        if self.required_substrings:
            names.append("substrings")
        if self.rubric:
            names.append("judge")
        if self.max_steps is not None:
            names.append("max_steps")
        if self.max_tokens is not None:
            names.append("max_tokens")
        return names

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "query": self.query,
            "expected_tool_sequence": (
                list(self.expected_tool_sequence)
                if self.expected_tool_sequence is not None else None
            ),
            "expected_tool_alternatives": (
                [list(g) for g in self.expected_tool_alternatives]
                if self.expected_tool_alternatives else None
            ),
            "expected_tool_set": (
                list(self.expected_tool_set)
                if self.expected_tool_set is not None else None
            ),
            "required_substrings": (
                list(self.required_substrings)
                if self.required_substrings is not None else None
            ),
            "rubric": self.rubric,
            "max_steps": self.max_steps,
            "max_tokens": self.max_tokens,
            "demo": dict(self.demo) if self.demo is not None else None,
            "split": self.split,
        }

    @classmethod
    def from_dict(cls, d: dict) -> GoldenExample:
        """Deserialize and validate. Raises DatasetError on malformed input."""
        if not isinstance(d, dict):
            raise DatasetError(f"Golden example must be a JSON object, got {type(d).__name__}")

        task_id = d.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise DatasetError("Golden example requires a non-empty string 'id'")
        task_id = task_id.strip()

        def _err(msg: str) -> DatasetError:
            return DatasetError(msg, task_id=task_id)

        query = d.get("query", d.get("input"))
        if not isinstance(query, str) or not query.strip():
            raise _err(f"Task '{task_id}' requires a non-empty string 'query'")

        def _str_list(key: str) -> Optional[list[str]]:
            val = d.get(key)
            if val is None:
                return None
            if (
                not isinstance(val, list)
                or not val
                or any(not isinstance(v, str) or not v for v in val)
            ):
                raise _err(f"Task '{task_id}': '{key}' must be a non-empty list of strings")
            return list(val)

        expected_tool_sequence = _str_list("expected_tool_sequence")
        expected_tool_set = _str_list("expected_tool_set")
        required_substrings = _str_list("required_substrings")

        alternatives_raw = d.get("expected_tool_alternatives")
        expected_tool_alternatives = None
        if alternatives_raw is not None:
            if (not isinstance(alternatives_raw, list)
                    or not alternatives_raw
                    or any(not isinstance(g, list) or not g
                           or any(not isinstance(t, str) or not t for t in g)
                           for g in alternatives_raw)):
                raise _err(
                    f"Task '{task_id}': 'expected_tool_alternatives' must "
                    "be a non-empty list of non-empty string lists")
            expected_tool_alternatives = [list(g) for g in alternatives_raw]

        rubric = d.get("rubric")
        if rubric is not None and (not isinstance(rubric, str) or not rubric.strip()):
            raise _err(f"Task '{task_id}': 'rubric' must be a non-empty string")

        def _pos_int(key: str) -> Optional[int]:
            val = d.get(key)
            if val is None:
                return None
            if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
                raise _err(f"Task '{task_id}': '{key}' must be a positive integer")
            return val

        max_steps = _pos_int("max_steps")
        max_tokens = _pos_int("max_tokens")

        demo = d.get("demo")
        if demo is not None and not isinstance(demo, dict):
            raise _err(f"Task '{task_id}': 'demo' must be an object when present")

        split = d.get("split")
        if split is not None and split not in cls.SPLITS:
            raise _err(
                f"Task '{task_id}': 'split' must be one of "
                f"{', '.join(cls.SPLITS)} when present"
            )

        if not any([
            expected_tool_sequence, expected_tool_set,
            expected_tool_alternatives, required_substrings,
            rubric, max_steps is not None, max_tokens is not None,
        ]):
            raise _err(
                f"Task '{task_id}' declares no expectations — at least one of "
                "expected_tool_sequence, expected_tool_set, expected_tool_alternatives, required_substrings, "
                "rubric, max_steps, max_tokens is required"
            )

        return cls(
            id=task_id,
            query=query.strip(),
            expected_tool_sequence=expected_tool_sequence,
            expected_tool_set=expected_tool_set,
            expected_tool_alternatives=expected_tool_alternatives,
            required_substrings=required_substrings,
            rubric=rubric.strip() if isinstance(rubric, str) else None,
            max_steps=max_steps,
            max_tokens=max_tokens,
            demo=demo,
            split=split,
        )


@dataclass
class GoldenSuite:
    """A named suite of golden tasks."""

    name: str = "unnamed-suite"
    version: str = "1.0"
    description: str = ""
    tasks: list[GoldenExample] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "tasks": [t.to_dict() for t in self.tasks],
        }

    @classmethod
    def from_dict(cls, d: dict) -> GoldenSuite:
        if not isinstance(d, dict):
            raise DatasetError("Suite must be a JSON object")
        raw_tasks = d.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise DatasetError("Suite requires a non-empty 'tasks' list")
        tasks = [GoldenExample.from_dict(t) for t in raw_tasks]
        seen: set[str] = set()
        for t in tasks:
            if t.id in seen:
                raise DatasetError(f"Duplicate task id '{t.id}'", task_id=t.id)
            seen.add(t.id)
        return cls(
            name=str(d.get("name", "unnamed-suite")),
            version=str(d.get("version", "1.0")),
            description=str(d.get("description", "")),
            tasks=tasks,
        )

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


# ================================================================
# Trajectory DTOs
# ================================================================

@dataclass
class ToolCallRecord:
    """One observed tool call in an agent's trajectory."""

    index: int = 0
    name: str = ""
    args_summary: str = ""   # canonical JSON, truncated for display
    args: Optional[dict] = None

    def signature(self) -> str:
        """Hashable identity for loop/thrash detection (name + canonical args)."""
        return f"{self.name}::{self.args_summary}"

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "name": self.name,
            "args_summary": self.args_summary,
        }


@dataclass
class TrajectoryGrade:
    """Grading result for a single tool-call trajectory."""

    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    tool_names: list[str] = field(default_factory=list)
    # None when the corresponding expectation was not declared.
    sequence_match: Optional[bool] = None
    set_match: Optional[bool] = None
    missing_tools: list[str] = field(default_factory=list)
    thrash_detected: bool = False
    thrash_tool: Optional[str] = None
    max_consecutive_repeats: int = 0
    # Step efficiency: expected_steps / actual_steps, capped at 1.0.
    # None when no step expectation was declared.
    efficiency: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "tool_calls": [r.to_dict() for r in self.tool_calls],
            "tool_names": list(self.tool_names),
            "sequence_match": self.sequence_match,
            "set_match": self.set_match,
            "missing_tools": list(self.missing_tools),
            "thrash_detected": self.thrash_detected,
            "thrash_tool": self.thrash_tool,
            "max_consecutive_repeats": self.max_consecutive_repeats,
            "efficiency": self.efficiency,
        }


# ================================================================
# Judge DTO
# ================================================================

@dataclass
class JudgeResult:
    """Result of an LLM-as-judge rubric grading."""

    score: Optional[int] = None      # 1-5, None when unparseable
    rationale: str = ""
    raw_response: str = ""
    parse_ok: bool = False
    passed: Optional[bool] = None    # score >= threshold; None if no score

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "rationale": self.rationale,
            "raw_response": self.raw_response,
            "parse_ok": self.parse_ok,
            "passed": self.passed,
        }


# ================================================================
# Runner result DTOs
# ================================================================

@dataclass
class TaskResult:
    """Full per-task eval result captured by the runner."""

    task_id: str = ""
    query: str = ""
    passed: bool = False
    final_output: str = ""
    trajectory: TrajectoryGrade = field(default_factory=TrajectoryGrade)
    steps_used: int = 0
    tokens_used: int = 0
    wall_time_sec: float = 0.0
    # expectation name -> True/False; only declared expectations appear.
    checks: dict[str, bool] = field(default_factory=dict)
    judge: Optional[JudgeResult] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "query": self.query,
            "passed": self.passed,
            "final_output": self.final_output,
            "trajectory": self.trajectory.to_dict(),
            "steps_used": self.steps_used,
            "tokens_used": self.tokens_used,
            "wall_time_sec": round(self.wall_time_sec, 4),
            "checks": dict(self.checks),
            "judge": self.judge.to_dict() if self.judge else None,
            "error": self.error,
        }


@dataclass
class SuiteResult:
    """Aggregated result of running a full golden suite."""

    suite_name: str = ""
    suite_version: str = ""
    task_results: list[TaskResult] = field(default_factory=list)
    wall_time_sec: float = 0.0

    @property
    def passed_count(self) -> int:
        return sum(1 for r in self.task_results if r.passed)

    @property
    def total_count(self) -> int:
        return len(self.task_results)

    def to_dict(self) -> dict:
        return {
            "suite_name": self.suite_name,
            "suite_version": self.suite_version,
            "wall_time_sec": round(self.wall_time_sec, 4),
            "passed": self.passed_count,
            "total": self.total_count,
            "tasks": [r.to_dict() for r in self.task_results],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)
