"""
Eval runner: executes a golden suite against an agent and captures
per-task outcomes.

The runner is agent-agnostic. It depends on an ``agent_factory``
callable that, given a GoldenExample, returns an object with the small
surface shared by BaseAgent and scripted fakes::

    agent.run(goal: str) -> async iterator of step objects

where each step has ``step_number``, ``action``, ``action_input``,
``output``, ``status`` and ``token_usage`` (the AgentStep DTO from
model_harness.agents satisfies this). If the agent exposes a ``state``
with ``get_final_output()`` (AgentState does), that is preferred for the
final output.

Captured per task: final output, full tool-call trajectory (name +
args summary + order), steps used, tokens used, wall time, and
pass/fail per declared expectation type. The optional RubricJudge adds
a judge check for tasks that declare a rubric.
"""

from __future__ import annotations

import inspect
import logging
import time
from typing import Any, Callable, Optional

from model_harness.evals.dtos import (
    GoldenExample,
    GoldenSuite,
    SuiteResult,
    TaskResult,
)
from model_harness.evals.trajectory import grade_trajectory, make_record

logger = logging.getLogger(__name__)

# agent_factory: GoldenExample -> agent-like (see module docstring).
AgentFactory = Callable[[GoldenExample], Any]


class EvalRunner:
    """Run golden suites against agents produced by an injected factory."""

    def __init__(
        self,
        agent_factory: AgentFactory,
        judge: Optional[Any] = None,
        thrash_threshold: int = 3,
        on_task_done: Optional[Callable[[int, int, "TaskResult"], None]] = None,
    ):
        """
        Args:
            agent_factory: builds a fresh agent per task.
            judge: optional RubricJudge; when set, tasks declaring a
                rubric get a judge check in addition to the deterministic
                expectations.
            thrash_threshold: consecutive identical tool calls counted
                as thrash by the trajectory grader.
            on_task_done: optional progress callback invoked after each
                task as (completed, total, result). Used for live progress
                (CLI stderr lines, the Jobs page spinner progress file);
                callback errors are logged and never fail the run.
        """
        self.agent_factory = agent_factory
        self.judge = judge
        self.thrash_threshold = thrash_threshold
        self.on_task_done = on_task_done

    async def run_suite(self, suite: GoldenSuite) -> SuiteResult:
        """Run every task in the suite sequentially and aggregate."""
        start = time.perf_counter()
        results: list[TaskResult] = []
        total = len(suite.tasks)
        for completed, example in enumerate(suite.tasks, start=1):
            result = await self.run_task(example)
            results.append(result)
            if self.on_task_done is not None:
                try:
                    self.on_task_done(completed, total, result)
                except Exception:
                    logger.warning(
                        "on_task_done callback failed for %s",
                        example.id, exc_info=True,
                    )
        return SuiteResult(
            suite_name=suite.name,
            suite_version=suite.version,
            task_results=results,
            wall_time_sec=time.perf_counter() - start,
        )

    async def run_task(self, example: GoldenExample) -> TaskResult:
        """Run one golden task and grade it against its expectations."""
        result = TaskResult(task_id=example.id, query=example.query)
        start = time.perf_counter()
        try:
            agent = self.agent_factory(example)
            steps = await self._collect_steps(agent, example.query)
        except Exception as e:
            result.error = f"{type(e).__name__}: {e}"
            result.wall_time_sec = time.perf_counter() - start
            result.passed = False
            logger.warning("Eval task %s failed to run: %s", example.id, result.error)
            return result
        result.wall_time_sec = time.perf_counter() - start

        # ── Extract run facts ──────────────────────────────────────
        result.final_output = self._final_output(agent, steps)
        # "Steps used" = real loop iterations: unique yielded step objects
        # past the initial planning step (0) that consumed model tokens.
        counted = [
            s for s in steps
            if getattr(s, "step_number", 0) >= 1
            and getattr(s, "token_usage", None)
        ]
        result.steps_used = len(counted)
        result.tokens_used = sum(
            int(s.token_usage.get("total_tokens", 0) or 0) for s in counted
        )

        records = []
        for s in steps:
            action = getattr(s, "action", None)
            if action:
                records.append(
                    make_record(len(records), action, getattr(s, "action_input", None))
                )

        # Step budget for the efficiency score: max_steps if declared.
        result.trajectory = grade_trajectory(
            records,
            expected_sequence=example.expected_tool_sequence,
            expected_set=example.expected_tool_set,
            expected_steps=example.max_steps,
            actual_steps=result.steps_used,
            thrash_threshold=self.thrash_threshold,
        )

        # ── Deterministic expectation checks ───────────────────────
        checks = result.checks
        # Cap-stops get their own check: when the agent never finishes,
        # "substrings failed" alone misreads as a content problem.
        final_lc = (result.final_output or "").lower()
        checks["completed"] = "stopped at the max steps cap" not in final_lc
        if example.expected_tool_sequence:
            checks["tool_sequence"] = bool(result.trajectory.sequence_match)
        if example.expected_tool_set:
            checks["tool_set"] = bool(result.trajectory.set_match)
        if example.expected_tool_alternatives:
            names = set(result.trajectory.tool_names or [])
            checks["tool_alternatives"] = all(
                any(tool in names for tool in group)
                for group in example.expected_tool_alternatives
            )
        if example.required_substrings:
            output_lc = result.final_output.lower()
            checks["substrings"] = all(
                sub.lower() in output_lc for sub in example.required_substrings
            )
        if example.max_steps is not None:
            checks["max_steps"] = result.steps_used <= example.max_steps
        if example.max_tokens is not None:
            checks["max_tokens"] = result.tokens_used <= example.max_tokens

        # ── Optional judge check ───────────────────────────────────
        if example.rubric and self.judge is not None:
            result.judge = await self.judge.grade(
                example.query, result.final_output, example.rubric,
            )
            checks["judge"] = bool(result.judge.passed)

        result.passed = all(checks.values()) if checks else False
        return result

    @staticmethod
    async def _collect_steps(agent: Any, query: str) -> list[Any]:
        """Drain the agent's step stream, deduping re-yielded step objects.

        The ReAct loop yields the same AgentStep object several times as
        it mutates through THINKING → ACTING → OBSERVING; identity
        dedupe keeps one reference per distinct step (final state).
        """
        seen: dict[int, Any] = {}
        stream = agent.run(query)
        if inspect.isawaitable(stream) and not hasattr(stream, "__aiter__"):
            stream = await stream
        async for step in stream:
            seen[id(step)] = step
        steps = list(seen.values())
        steps.sort(key=lambda s: getattr(s, "step_number", 0))
        return steps

    @staticmethod
    def _final_output(agent: Any, steps: list[Any]) -> str:
        state = getattr(agent, "state", None)
        getter = getattr(state, "get_final_output", None)
        if callable(getter):
            try:
                output = getter()
                if output:
                    return str(output)
            except Exception:
                pass
        for step in reversed(steps):
            output = getattr(step, "output", None)
            if output:
                return str(output)
        return ""
