"""
Per-step-type execution handlers for the workflow executor.

Defines :class:`StepHandlers`, a mixin for ``WorkflowExecutor`` that owns:

- ``_dispatch_step`` — step-type routing (AGENT/TOOL/CONDITION/PARALLEL/
  HUMAN_GATE/TRANSFORM/SLEEP/SUB_WORKFLOW/SKILL)
- the ``_execute_*_step`` handlers themselves
- ``_apply_output_mapping`` — projecting step results into workflow
  variables

The mixin expects the host class to provide the executor state and
dependencies it uses (``agent_framework``, ``tool_system``,
``memory_manager``, ``harness``, ``skill_library``,
``_pending_approvals``) and the ``execute()`` entry point for
parallel/sub-workflow recursion. Extracted from ``executor.py``;
behaviour is unchanged.
"""

import asyncio
import logging
from datetime import datetime, timedelta

from model_harness.workflow.dtos import (
    WFStep,
    WFStepType,
    WorkflowContext,
    WorkflowDefinition5,
    WorkflowStatus,
)
from model_harness.workflow.expressions import resolve_template, safe_eval
from model_harness.workflow.job_runs import sum_agent_step_tokens

logger = logging.getLogger(__name__)


class StepHandlers:
    """Mixin: step-type dispatch and per-step-type execution handlers."""

    # ------------------------------------------------------------------ #
    # Step Type Dispatch
    # ------------------------------------------------------------------ #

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
            WFStepType.SKILL: lambda: self._execute_skill_step(step, ctx),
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

        goal = resolve_template(step.goal_template or "", ctx.variables)

        # Model resolution: step config wins, then a per-run override from
        # the schedule (ctx variable), then the harness default.
        agent_kwargs: dict = {}
        # Step budget: explicit step config, then a per-run override. When
        # unset, create_agent's default (and any model-profile override)
        # applies.
        max_steps = step.max_steps or ctx.variables.get("max_steps")
        if max_steps:
            agent_kwargs["max_steps"] = int(max_steps)
        agent = self.agent_framework.create_agent(
            agent_type=step.agent_type or "reflective",
            model_id=step.model_id or ctx.variables.get("model_id") or None,
            **agent_kwargs,
        )

        result = await self.agent_framework.run_agent(agent, goal)

        output = result.output if hasattr(result, "output") else str(result)
        steps_count = len(result.steps) if hasattr(result, "steps") else 0

        # Full transcript (capped): some workflows (profile-optimize) parse
        # marked content from the agent's reply, and models sometimes put
        # the deliverable in an EARLIER message and meta-commentary in the
        # final one. Concatenate final output + per-step outputs/thoughts
        # so downstream post-steps can find the markers anywhere.
        parts = [output]
        for s in getattr(result, "steps", []) or []:
            for attr in ("output", "thought"):
                text = getattr(s, attr, None)
                if text:
                    parts.append(str(text))
        output_full = "\n".join(parts)[:200000]

        # Per-run cost tracking (workflow/job_runs.py): the resolved model
        # actually used, plus token usage summed over the run's own steps
        # (None when the agent reports no usage — cost stays null, never
        # invented).
        model_used = getattr(result, "model_used", "") or (
            step.model_id or ctx.variables.get("model_id") or "")
        tokens = sum_agent_step_tokens(result)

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

        return {
            "output": output,
            "output_full": output_full,
            "agent_steps": steps_count,
            "model_used": model_used,
            "tokens": tokens,
        }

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
                resolved_args[key] = resolve_template(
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

        rendered = resolve_template(step.condition, ctx.variables)
        result = safe_eval(rendered, ctx.variables)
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
            "message": resolve_template(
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

        result = safe_eval(step.transform_fn, {"ctx": ctx.variables})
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

    async def _execute_skill_step(
        self, step: WFStep, ctx: WorkflowContext,
    ) -> dict:
        """Execute a skill step using the Phase 6 SkillLibrary (AC-6.26).

        The library is taken from the ``skill_library`` constructor
        argument, falling back to ``harness.skill_library`` so the web
        runtime (which only wires the harness) works without extra setup.
        Skill params are Jinja2-rendered against context variables, and
        the workflow variables are passed as skill context.
        """
        library = self.skill_library
        if library is None and self.harness is not None:
            library = getattr(self.harness, "skill_library", None)
        if library is None:
            raise RuntimeError(
                "SKILL step requires a skill_library to be configured "
                "(pass skill_library=... or plug one into the harness)"
            )
        if not step.skill_id:
            raise ValueError(
                f"SKILL step '{step.id}' requires a skill_id"
            )

        execute_skill = getattr(library, "execute_skill", None)
        if execute_skill is None:
            raise RuntimeError(
                "Configured skill_library does not expose execute_skill()"
            )

        resolved_params = {}
        for key, value in step.skill_params.items():
            if isinstance(value, str):
                resolved_params[key] = resolve_template(
                    value, ctx.variables,
                )
            else:
                resolved_params[key] = value

        result = await execute_skill(
            step.skill_id, resolved_params, context=dict(ctx.variables),
        )

        if hasattr(result, "success") and hasattr(result, "output"):
            return {
                "output": result.output,
                "success": result.success,
                "error": getattr(result, "error", None),
            }
        return {"output": result, "success": True}

    # ------------------------------------------------------------------ #
    # Output Mapping
    # ------------------------------------------------------------------ #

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
