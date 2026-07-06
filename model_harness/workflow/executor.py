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
- memory_manager (Phase 4 IMemoryManager)
- harness (optional, for sub-workflow lookups)
"""

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Optional

from model_harness.core.interfaces import (
    IAgentFramework,
    IMemoryManager,
    IToolSystem,
)
from model_harness.workflow.dag import DAGBuilder, DAGError
from model_harness.workflow.dtos import (
    ErrorHandling,
    Schedule,
    TriggerType,
    WFStep,
    WFStepType,
    WorkflowContext,
    WorkflowDefinition5,
    WorkflowStatus,
)

logger = logging.getLogger(__name__)


class WorkflowExecutor:
    """Executes workflow DAGs with parallelism, error handling, and state management.

    AC-5.1 through AC-5.24 are implemented across the methods below.
    Each handler documents which AC it satisfies.
    """

    def __init__(
        self,
        agent_framework: Optional[IAgentFramework] = None,
        tool_system: Optional[IToolSystem] = None,
        memory_manager: Optional[IMemoryManager] = None,
        harness: Optional[Any] = None,
    ):
        self.agent_framework = agent_framework
        self.tool_system = tool_system
        self.memory_manager = memory_manager
        self.harness = harness
        self._running_workflows: dict[str, WorkflowContext] = {}
        self._pending_approvals: dict[str, dict] = {}
        self._step_timings: dict[str, dict[str, float]] = {}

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

            for level_idx, step_ids in enumerate(execution_levels):
                if ctx.status == WorkflowStatus.PAUSED:
                    logger.info(
                        "Workflow '%s' paused at level %d",
                        workflow.id, level_idx,
                    )
                    break

                ready_steps = self._collect_ready_steps(
                    step_ids, workflow, ctx
                )
                if not ready_steps:
                    continue

                await self._run_level(ready_steps, ctx, workflow)

                if self._check_level_failures(step_ids, ctx, workflow):
                    return ctx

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
    # Step Execution Dispatch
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

    async def _dispatch_step(
        self,
        step: WFStep,
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> dict:
        """Dispatch step execution to the correct handler based on type."""
        handlers = {
            WFStepType.AGENT: lambda: self._execute_agent_step(step, ctx),
            WFStepType.TOOL: lambda: self._execute_tool_step(step, ctx),
            WFStepType.CONDITION: lambda: self._execute_condition_step(step, ctx),
            WFStepType.PARALLEL: lambda: self._execute_parallel_step(
                step, ctx, workflow,
            ),
            WFStepType.HUMAN_GATE: lambda: self._execute_human_gate_step(
                step, ctx,
            ),
            WFStepType.TRANSFORM: lambda: self._execute_transform_step(
                step, ctx,
            ),
            WFStepType.SLEEP: lambda: self._execute_sleep_step(step, ctx),
            WFStepType.SUB_WORKFLOW: lambda: self._execute_sub_workflow_step(
                step, ctx, workflow,
            ),
        }
        handler = handlers.get(step.type)
        if handler is None:
            raise ValueError(f"Unknown step type: {step.type}")
        return await handler()

    # ------------------------------------------------------------------ #
    # Step Type Handlers
    # ------------------------------------------------------------------ #

    async def _execute_agent_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Execute an agent step using the Phase 3 AgentFramework.

        AC-5.4: Invokes agent with goal_template rendered from context variables.
        """
        if not self.agent_framework:
            raise RuntimeError(
                "AGENT step requires an agent_framework to be configured"
            )

        goal = self._resolve_template(step.goal_template or "", ctx.variables)

        agent = self.agent_framework.create_agent(
            agent_type=step.agent_type or "reflective",
            model_id=step.model_id,
        )

        result = await self.agent_framework.run_agent(agent, goal)

        output = result.output if hasattr(result, "output") else str(result)
        steps_count = len(result.steps) if hasattr(result, "steps") else 0

        if self.memory_manager and output:
            try:
                await self.memory_manager.remember(
                    content=(
                        f"Workflow {ctx.workflow_id} step {step.id}: "
                        f"{goal} -> {output[:200]}"
                    ),
                    importance=0.6,
                    session_id=ctx.execution_id,
                    metadata={
                        "workflow_id": ctx.workflow_id,
                        "step_id": step.id,
                    },
                )
            except Exception as e:
                logger.debug(
                    "Memory store failed for step %s: %s", step.id, e,
                )

        return {"output": output, "agent_steps": steps_count}

    async def _execute_tool_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Execute a single tool step using the Phase 2 ToolSystem.

        AC-5.5: Invokes tool with resolved args; result stored correctly.
        """
        if not self.tool_system:
            raise RuntimeError(
                "TOOL step requires a tool_system to be configured"
            )

        resolved_args = {}
        for key, value in step.tool_args.items():
            if isinstance(value, str):
                resolved_args[key] = self._resolve_template(
                    value, ctx.variables,
                )
            else:
                resolved_args[key] = value

        result = await self.tool_system.execute_tool(
            step.tool_name, **resolved_args,
        )

        if hasattr(result, "success") and hasattr(result, "output"):
            return {
                "output": result.output,
                "success": result.success,
                "error": result.error,
            }
        else:
            return {"output": result, "success": True}

    async def _execute_condition_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Evaluate a condition and return the boolean result.

        AC-5.6: Condition template is rendered and evaluated; result is bool.
        """
        if not step.condition:
            return {"condition_result": True}

        rendered = self._resolve_template(step.condition, ctx.variables)
        result = self._safe_eval(rendered, ctx.variables)
        return {"condition_result": bool(result)}

    async def _execute_parallel_step(
        self, step: WFStep, ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> dict:
        """Execute parallel branches concurrently.

        AC-5.7: All branches execute concurrently (asyncio.gather);
        total time approx max(branch_times).
        """
        branch_results = []
        tasks = []

        for i, branch in enumerate(step.parallel_branches):
            sub_workflow = WorkflowDefinition5(
                id=f"{ctx.workflow_id}_branch_{i}",
                name=f"Branch {i}",
                steps=list(branch),
                max_concurrency=workflow.max_concurrency,
                error_handling=workflow.error_handling,
            )
            tasks.append(
                self.execute(
                    sub_workflow,
                    initial_vars=dict(ctx.variables),
                    triggered_by=f"parallel:{ctx.execution_id}",
                )
            )

        results = await asyncio.gather(*tasks, return_exceptions=True)

        for i, result in enumerate(results):
            if isinstance(result, Exception):
                branch_results.append({
                    "branch": i,
                    "status": "failed",
                    "error": str(result),
                })
            else:
                branch_results.append({
                    "branch": i,
                    "status": (
                        result.status.value
                        if hasattr(result.status, "value")
                        else str(result.status)
                    ),
                    "results": result.step_results,
                })

        return {"branches": branch_results}

    async def _execute_human_gate_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Pause workflow and wait for human approval.

        AC-5.8: Workflow pauses at gate, resumes when approval received
        within timeout.
        """
        ctx.status = WorkflowStatus.PAUSED

        approval_request = {
            "workflow_id": ctx.workflow_id,
            "execution_id": ctx.execution_id,
            "step_id": step.id,
            "message": self._resolve_template(
                step.approval_message, ctx.variables,
            ),
            "approvers": list(step.approvers),
            "created_at": datetime.now().isoformat(),
            "status": "pending",
        }
        self._pending_approvals[step.id] = approval_request

        logger.info(
            "Workflow '%s' paused at human gate '%s' "
            "(exec=%s, approvers=%s)",
            ctx.workflow_id, step.id, ctx.execution_id, step.approvers,
        )

        timeout = datetime.now() + timedelta(hours=1)
        poll_interval = 0.5  # seconds (for testing; production: 5s)
        while datetime.now() < timeout:
            if ctx.status != WorkflowStatus.PAUSED:
                break

            check = self._pending_approvals.get(step.id)
            if check and check["status"] in ("approved", "rejected"):
                ctx.status = WorkflowStatus.RUNNING
                result = dict(check)
                del self._pending_approvals[step.id]
                logger.info(
                    "Human gate '%s' %s by %s",
                    step.id, check["status"],
                    check.get("approved_by", "unknown"),
                )
                return result

            await asyncio.sleep(poll_interval)

        ctx.status = WorkflowStatus.RUNNING
        result = {"status": "timeout", "message": "Approval timed out"}
        self._pending_approvals.pop(step.id, None)
        logger.warning("Human gate '%s' timed out", step.id)
        return result

    async def _execute_transform_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Execute a data transformation step.

        AC-5.9: Executes Python expression in sandboxed context.
        """
        if not step.transform_fn:
            return {"transformed": True, "output": ctx.variables}

        result = self._safe_eval(step.transform_fn, {"ctx": ctx.variables})
        return {"transformed": True, "output": result}

    async def _execute_sleep_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Sleep for the specified duration.

        AC-5.10: Workflow pauses for sleep_seconds (+/-100ms).
        """
        await asyncio.sleep(step.sleep_seconds)
        return {"slept": step.sleep_seconds}

    async def _execute_sub_workflow_step(
        self,
        step: WFStep,
        ctx: WorkflowContext,
        workflow: WorkflowDefinition5,
    ) -> dict:
        """Execute a sub-workflow step.

        Loads the sub-workflow definition from the harness or scheduler
        and executes it with the current context.
        """
        if not step.sub_workflow_id:
            return {"output": None}

        if self.harness and hasattr(self.harness, "workflow_scheduler"):
            ws = self.harness.workflow_scheduler
            if hasattr(ws, "get_workflow"):
                sub_wf = ws.get_workflow(step.sub_workflow_id)
                if sub_wf:
                    sub_ctx = await self.execute(
                        sub_wf,
                        initial_vars=dict(ctx.variables),
                        triggered_by=f"sub_workflow:{ctx.execution_id}",
                    )
                    return {
                        "output": sub_ctx.step_results,
                        "status": (
                            sub_ctx.status.value
                            if hasattr(sub_ctx.status, "value")
                            else str(sub_ctx.status)
                        ),
                    }

        return {"output": None, "status": "skipped"}

    # ------------------------------------------------------------------ #
    # Template Resolution
    # ------------------------------------------------------------------ #

    def _resolve_template(self, template: str, variables: dict) -> str:
        """Resolve a Jinja2-style template with context variables.

        Uses Jinja2 if available, otherwise falls back to simple replacement.
        """
        if not template:
            return ""

        try:
            from jinja2 import Template
            return Template(template).render(**variables)
        except ImportError:
            result = template
            for key, value in variables.items():
                result = result.replace("{{ " + key + " }}", str(value))
                result = result.replace("{{" + key + "}}", str(value))
            return result
        except Exception:
            return template

    def _safe_eval(self, expr: str, context: dict) -> Any:
        """Safely evaluate a Python expression.

        Uses a restricted namespace with no builtins.
        """
        expr = expr.strip()
        if expr.lower() == "true":
            return True
        if expr.lower() == "false":
            return False
        try:
            return float(expr)
        except (ValueError, TypeError):
            pass

        safe_builtins = {
            "len": len, "str": str, "int": int, "float": float,
            "bool": bool, "sum": sum, "abs": abs, "min": min, "max": max,
            "sorted": sorted, "list": list, "dict": dict, "round": round,
            "True": True, "False": False, "None": None,
        }
        try:
            return eval(expr, {"__builtins__": safe_builtins}, context)  # noqa: S307
        except Exception:
            return expr

    def _apply_output_mapping(
        self, step: WFStep, result: dict, ctx: WorkflowContext,
    ) -> None:
        """Apply step output_mapping to set context variables.

        Output mapping entries can be:
          - "$.key" -> extract result["key"]
          - "$.output" -> extract result["output"]
          - literal value -> set as-is
        """
        for ctx_key, mapping_value in step.output_mapping.items():
            if isinstance(mapping_value, str) and mapping_value.startswith("$"):
                path = mapping_value[1:]
                if path.startswith("."):
                    path = path[1:]
                value = result
                for part in path.split("."):
                    if isinstance(value, dict):
                        value = value.get(part)
                    else:
                        value = None
                        break
                ctx.variables[ctx_key] = value
            else:
                ctx.variables[ctx_key] = mapping_value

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
        """Resume a paused workflow.

        Returns True if the workflow was paused and is now running.
        """
        ctx = self._running_workflows.get(execution_id)
        if ctx and ctx.status == WorkflowStatus.PAUSED:
            ctx.status = WorkflowStatus.RUNNING
            return True
        return False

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
