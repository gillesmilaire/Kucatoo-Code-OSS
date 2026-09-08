"""
Workflow Executor (Phase 5).

Executes workflow DAGs with:
- Parallel step execution within topological levels
- All step types: agent, tool, condition, parallel, human_gate,
  transform, sleep, sub_workflow
- Exponential backoff retries
- Human-in-the-loop approval gates
- Pause/resume and state serialization

Dependencies injected via constructor (Protocol interfaces from Phase 0):
- agent_framework (Phase 3 IAgentFramework)
- tool_system (Phase 2 IToolSystem)
- memory_manager (Phase 4 IMemorySystems)
- skill_library (Phase 6 ISkillLibrary, optional — falls back to
  ``harness.skill_library`` when not given)
- harness (optional, for sub-workflow lookups and the skill library fallback)

This module holds the orchestration core (run loop, DAG levels, retries,
pause/resume/approval control, state queries). The per-step-type handlers
live in ``step_handlers.py`` (mixed in via :class:`StepHandlers`), and
template/expression evaluation in ``expressions.py``.
"""

import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Optional

from model_harness.core.interfaces import (
    IAgentFramework,
    IMemorySystems,
    IToolSystem,
)
from model_harness.workflow.dag import DAGBuilder
from model_harness.workflow.dtos import (
    ErrorHandling,
    WFStep,
    WorkflowContext,
    WorkflowDefinition5,
    WorkflowStatus,
)
from model_harness.workflow.expressions import (
    _SafeEvalError,
    resolve_template,
    safe_eval,
)
from model_harness.workflow.step_handlers import StepHandlers

logger = logging.getLogger(__name__)

__all__ = ["WorkflowExecutor", "_SafeEvalError"]


class WorkflowExecutor(StepHandlers):
    """Executes workflow DAGs with parallelism, error handling, and state management.

    AC-5.1 through AC-5.24 are implemented across the methods below.
    Each handler documents which AC it satisfies.
    """

    def __init__(
        self,
        agent_framework: Optional[IAgentFramework] = None,
        tool_system: Optional[IToolSystem] = None,
        memory_manager: Optional[IMemorySystems] = None,
        harness: Optional[Any] = None,
        skill_library: Optional[Any] = None,
    ):
        self.agent_framework = agent_framework
        self.tool_system = tool_system
        self.memory_manager = memory_manager
        self.harness = harness
        self.skill_library = skill_library
        self._running_workflows: dict[str, WorkflowContext] = {}
        self._pending_approvals: dict[str, dict] = {}
        self._step_timings: dict[str, dict[str, float]] = {}
        # Resume state for paused workflows (H9): execution_id ->
        # {"workflow": ..., "levels": [...], "next_level": int}.
        self._resume_state: dict[str, dict] = {}

    # ------------------------------------------------------------------ #
    # Main Execution Entry Point
    # ------------------------------------------------------------------ #

    async def execute(
        self,
        workflow: WorkflowDefinition5,
        initial_vars: Optional[dict] = None,
        triggered_by: str = "manual",
    ) -> WorkflowContext:
        """Execute a workflow definition.

        Args:
            workflow: The workflow to execute.
            initial_vars: Starting variables for the workflow.
            triggered_by: Source of execution trigger.

        Returns:
            WorkflowContext with execution results and status.
        """
        ctx = WorkflowContext(
            workflow_id=workflow.id,
            variables=dict(initial_vars) if initial_vars else {},
            triggered_by=triggered_by,
            started_at=datetime.now(),
            status=WorkflowStatus.RUNNING,
        )
        self._running_workflows[ctx.execution_id] = ctx
        self._step_timings[ctx.execution_id] = {}

        logger.info(
            "Starting workflow '%s' (exec=%s, steps=%d, triggered_by=%s)",
            workflow.id, ctx.execution_id, len(workflow.steps), triggered_by,
        )

        try:
            dag = DAGBuilder.build(workflow.steps)
            execution_levels = DAGBuilder.topological_sort(dag)

            await self._run_levels(
                ctx, workflow, execution_levels, start_level=0
            )

            if ctx.status not in (WorkflowStatus.PAUSED, WorkflowStatus.FAILED):
                ctx.status = WorkflowStatus.COMPLETED
                ctx.completed_at = datetime.now()
                logger.info(
                    "Workflow '%s' completed (exec=%s)",
                    workflow.id, ctx.execution_id,
                )

        except Exception as e:
            ctx.status = WorkflowStatus.FAILED
            ctx.error = str(e)
            ctx.completed_at = datetime.now()
            logger.error(
                "Workflow '%s' failed (exec=%s): %s",
                workflow.id, ctx.execution_id, e,
            )

        return ctx

    async def _run_levels(
        self,
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
        execution_levels: list,
        start_level: int = 0,
    ) -> None:
        """Execute DAG levels from ``start_level`` until done or paused.

        Shared by :meth:`execute` and :meth:`resume_workflow` (H9). When a
        pause is detected, the resume point (next level) is recorded so the
        workflow can be continued later.
        """
        for level_idx in range(start_level, len(execution_levels)):
            step_ids = execution_levels[level_idx]
            if ctx.status == WorkflowStatus.PAUSED:
                logger.info(
                    "Workflow '%s' paused at level %d (resumable)",
                    workflow.id, level_idx,
                )
                # Record what remains so resume_workflow can continue.
                self._resume_state[ctx.execution_id] = {
                    "workflow": workflow,
                    "levels": execution_levels,
                    "next_level": level_idx,
                }
                return

            ready_steps = self._collect_ready_steps(
                step_ids, workflow, ctx
            )
            if not ready_steps:
                continue

            await self._run_level(ready_steps, ctx, workflow)

            if self._check_level_failures(step_ids, ctx, workflow):
                return

    # ------------------------------------------------------------------ #
    # Level-level helpers (extracted to keep execute() under complexity limit)
    # ------------------------------------------------------------------ #

    def _collect_ready_steps(
        self,
        step_ids: list[str],
        workflow: WorkflowDefinition5,
        ctx: WorkflowContext,
    ) -> list[WFStep]:
        """Collect steps at this topological level that are ready to run."""
        ready: list[WFStep] = []
        for step_id in step_ids:
            step = next(
                (s for s in workflow.steps if s.id == step_id), None
            )
            if step is None:
                continue
            if ctx.step_statuses.get(step_id) == "completed":
                continue
            deps_ok = all(
                ctx.step_statuses.get(dep) == "completed"
                for dep in step.depends_on
            )
            if deps_ok:
                ready.append(step)
        return ready

    async def _run_level(
        self,
        ready_steps: list[WFStep],
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> None:
        """Execute all ready steps at one topological level."""
        if len(ready_steps) == 1:
            await self._execute_step(
                step=ready_steps[0], ctx=ctx, workflow=workflow,
            )
            return

        tasks = [
            self._execute_step(step=s, ctx=ctx, workflow=workflow)
            for s in ready_steps
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for i, result in enumerate(results):
            if isinstance(result, Exception):
                step_id = ready_steps[i].id
                ctx.step_statuses[step_id] = "failed"
                ctx.step_results[step_id] = {"error": str(result)}
                logger.error(
                    "Step '%s' failed with exception: %s",
                    step_id, result,
                )
                if workflow.error_handling == ErrorHandling.FAIL.value:
                    ctx.status = WorkflowStatus.FAILED
                    ctx.error = f"Step '{step_id}' failed: {result}"
                    ctx.completed_at = datetime.now()
                    return

    def _check_level_failures(
        self,
        step_ids: list[str],
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> bool:
        """Return True if a failure occurred and fail-strategy dictates abort."""
        if workflow.error_handling != ErrorHandling.FAIL.value:
            return False
        for step_id in step_ids:
            if ctx.step_statuses.get(step_id) == "failed":
                ctx.status = WorkflowStatus.FAILED
                ctx.error = f"Step '{step_id}' failed"
                ctx.completed_at = datetime.now()
                return True
        return False

    # ------------------------------------------------------------------ #
    # Single-Step Execution (retry loop; handlers live in step_handlers.py)
    # ------------------------------------------------------------------ #

    async def _execute_step(
        self,
        step: WFStep,
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> None:
        """Execute a single workflow step with retries and output mapping."""
        ctx.current_step = step.id
        ctx.step_statuses[step.id] = "running"

        step_start = time.time()
        max_attempts = step.max_retries + 1

        for attempt in range(max_attempts):
            try:
                result = await self._dispatch_step(step, ctx, workflow)

                if result and step.output_mapping:
                    self._apply_output_mapping(step, result, ctx)

                ctx.step_results[step.id] = result
                ctx.step_statuses[step.id] = "completed"

                elapsed = time.time() - step_start
                self._step_timings[ctx.execution_id][step.id] = elapsed
                logger.debug(
                    "Step '%s' completed in %.3fs (attempt %d/%d)",
                    step.id, elapsed, attempt + 1, max_attempts,
                )
                return

            except Exception as e:
                if attempt < max_attempts - 1:
                    backoff = 2 ** attempt  # 1s, 2s, 4s...
                    logger.warning(
                        "Step '%s' failed (attempt %d/%d), retrying in %ds: %s",
                        step.id, attempt + 1, max_attempts, backoff, e,
                    )
                    await asyncio.sleep(backoff)
                    continue
                else:
                    ctx.step_statuses[step.id] = "failed"
                    ctx.step_results[step.id] = {"error": str(e)}
                    self._step_timings[ctx.execution_id][step.id] = (
                        time.time() - step_start
                    )
                    logger.error(
                        "Step '%s' failed after %d attempts: %s",
                        step.id, max_attempts, e,
                    )
                    if workflow.error_handling == ErrorHandling.FAIL.value:
                        raise
                    elif workflow.error_handling == ErrorHandling.CONTINUE.value:
                        logger.info(
                            "Continuing after step '%s' failure "
                            "(error_handling=continue)",
                            step.id,
                        )
                        return
                    else:
                        raise

    # ------------------------------------------------------------------ #
    # Template / expression evaluation
    #
    # Implementations live in expressions.py; these thin methods keep the
    # historical ``executor._resolve_template`` / ``executor._safe_eval``
    # call surface working for existing callers (including tests).
    # ------------------------------------------------------------------ #

    def _resolve_template(self, template: str, variables: dict) -> str:
        """Resolve a Jinja2-style template with context variables.

        Uses Jinja2 if available, otherwise falls back to simple replacement.
        """
        return resolve_template(template, variables)

    def _safe_eval(self, expr: str, context: dict) -> Any:
        """Evaluate a Python expression without ``eval``/``exec``.

        See :func:`model_harness.workflow.expressions.safe_eval`.
        """
        return safe_eval(expr, context)

    # ------------------------------------------------------------------ #
    # Workflow Control (pause/resume/approve)
    # ------------------------------------------------------------------ #

    async def pause_workflow(self, execution_id: str) -> bool:
        """Pause a running workflow.

        Returns True if the workflow was running and is now paused.
        """
        ctx = self._running_workflows.get(execution_id)
        if ctx and ctx.status == WorkflowStatus.RUNNING:
            ctx.status = WorkflowStatus.PAUSED
            return True
        return False

    async def resume_workflow(self, execution_id: str) -> bool:
        """Resume a paused workflow, continuing from where it paused.

        Previously this only flipped ``ctx.status`` back to RUNNING, but the
        execution loop had already returned on pause — so the workflow never
        made further progress (review finding H9). Now it re-enters the
        level loop from the recorded resume point.

        Returns True if the workflow was paused and has been resumed.
        """
        ctx = self._running_workflows.get(execution_id)
        if not ctx or ctx.status != WorkflowStatus.PAUSED:
            return False

        state = self._resume_state.get(execution_id)
        if not state:
            # No recorded resume point: nothing left to execute. Just mark
            # the workflow complete.
            ctx.status = WorkflowStatus.COMPLETED
            ctx.completed_at = datetime.now()
            return True

        ctx.status = WorkflowStatus.RUNNING
        workflow = state["workflow"]
        levels = state["levels"]
        next_level = state["next_level"]
        # The recorded level is the one at which we paused; we have not
        # executed it yet, so resume AT it (not after).
        await self._run_levels(ctx, workflow, levels, start_level=next_level)

        if ctx.status not in (WorkflowStatus.PAUSED, WorkflowStatus.FAILED):
            ctx.status = WorkflowStatus.COMPLETED
            ctx.completed_at = datetime.now()
            self._resume_state.pop(execution_id, None)
        return True

    async def approve_step(
        self,
        execution_id: str,
        step_id: str,
        approved: bool,
        user: str = "unknown",
    ) -> bool:
        """Approve or reject a human gate step.

        Returns True if the approval was recorded.
        """
        ctx = self._running_workflows.get(execution_id)
        if not ctx:
            return False

        pending = self._pending_approvals.get(step_id)
        if not pending:
            return False

        pending["status"] = "approved" if approved else "rejected"
        pending["approved_by"] = user
        return True

    # ------------------------------------------------------------------ #
    # State Queries
    # ------------------------------------------------------------------ #

    def get_execution(self, execution_id: str) -> Optional[WorkflowContext]:
        """Get the context for an execution, regardless of status.

        AC-5.22: Returns full context with all step results.
        """
        return self._running_workflows.get(execution_id)

    def list_executions(self) -> list[str]:
        """Return all execution IDs."""
        return list(self._running_workflows.keys())

    def get_step_timings(self, execution_id: str) -> dict[str, float]:
        """Get per-step timing data for an execution.

        AC-5.21: Per-step timestamps and durations.
        """
        return self._step_timings.get(execution_id, {})

    def get_pending_approvals(self) -> dict[str, dict]:
        """Return all pending human-gate approvals."""
        return dict(self._pending_approvals)

    def serialize_context(self, execution_id: str) -> Optional[str]:
        """Serialize a workflow context for persistence.

        AC-5.11: WorkflowContext serialized to JSON.
        """
        ctx = self._running_workflows.get(execution_id)
        if ctx is None:
            return None
        return ctx.serialize()

    def deserialize_context(self, json_str: str) -> WorkflowContext:
        """Deserialize a workflow context from JSON.

        AC-5.11: Deserialized context preserves all state.
        """
        ctx = WorkflowContext.deserialize(json_str)
        self._running_workflows[ctx.execution_id] = ctx
        return ctx
