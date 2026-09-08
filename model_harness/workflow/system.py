"""
WorkflowScheduler — Phase 5 facade implementing IWorkflowScheduler.

This is the public-facing interface that plugs into ModelHarness
via ``harness.use(WorkflowScheduler())``.

It composes:
  - WorkflowExecutor (DAG execution)
  - WorkflowSchedulerEngine (scheduling, triggers, persistence)

Usage::

    from model_harness.workflow import WorkflowScheduler

    scheduler = WorkflowScheduler(
        agent_framework=af,
        tool_system=ts,
        memory_manager=mm,
    )
    harness.use(scheduler)

    # Execute a workflow
    result = await scheduler.execute(workflow_def)

    # Schedule a workflow
    schedule_id = await scheduler.schedule(workflow_def, "0 9 * * 1-5")
"""

from __future__ import annotations

import logging
import uuid
from model_harness.core.interfaces import IWorkflowScheduler
from model_harness.workflow.dag import DAGBuilder
from typing import Any, Optional
from model_harness.workflow.dtos import (
    Schedule,
    TriggerType,
    WFStep,
    WorkflowContext,
    WorkflowDefinition5,
)
from model_harness.workflow.executor import WorkflowExecutor
from model_harness.workflow.scheduler import WorkflowSchedulerEngine

logger = logging.getLogger(__name__)


class WorkflowScheduler(IWorkflowScheduler):
    """Phase 5 Workflow Scheduler facade.

    Composes the DAG executor and scheduling engine into a single interface
    that plugs into ModelHarness via the IWorkflowScheduler protocol.

    Args:
        agent_framework: Phase 3 AgentFramework (optional).
        tool_system: Phase 2 ToolSystem (optional).
        memory_manager: Phase 4 MemoryManager (optional).
        skill_library: Phase 6 SkillLibrary (optional, for SKILL steps).
        harness: ModelHarness instance (optional).
        storage_path: Directory for schedule persistence.
    """

    def __init__(
        self,
        agent_framework: Any = None,
        tool_system: Any = None,
        memory_manager: Any = None,
        skill_library: Any = None,
        harness: Any = None,
        storage_path: str = "schedules",
    ) -> None:
        self.executor = WorkflowExecutor(
            agent_framework=agent_framework,
            tool_system=tool_system,
            memory_manager=memory_manager,
            harness=harness,
            skill_library=skill_library,
        )
        self.engine = WorkflowSchedulerEngine(
            executor=self.executor,
            storage_path=storage_path,
        )
        self.harness = harness

        logger.info("WorkflowScheduler initialized")

    # ------------------------------------------------------------------ #
    # IWorkflowScheduler Protocol Implementation
    # ------------------------------------------------------------------ #

    async def execute(
        self,
        workflow: Any,
        **kwargs: Any,
    ) -> dict:
        """Execute a workflow definition.

        Accepts either a WorkflowDefinition5 or a Phase 0 WorkflowDefinition.

        Args:
            workflow: Workflow definition (WorkflowDefinition5 or WorkflowDefinition).
            **kwargs: Additional arguments (initial_vars, triggered_by).

        Returns:
            Dict with execution_id, status, and step info.
        """
        wf = self._coerce_workflow(workflow)
        initial_vars = kwargs.get("initial_vars", {})
        triggered_by = kwargs.get("triggered_by", "manual")

        ctx = await self.executor.execute(
            wf,
            initial_vars=initial_vars,
            triggered_by=triggered_by,
        )
        return ctx.to_dict()

    async def schedule(
        self,
        workflow: Any,
        cron_expression: str,
        **kwargs: Any,
    ) -> str:
        """Schedule a workflow for periodic execution.

        Args:
            workflow: Workflow definition.
            cron_expression: Cron expression (e.g. "0 9 * * 1-5").
            **kwargs: initial_vars, schedule_id.

        Returns:
            Schedule ID.
        """
        wf = self._coerce_workflow(workflow)
        self.engine.register_workflow(wf)

        schedule_id = kwargs.get(
            "schedule_id", f"sched_{uuid.uuid4().hex[:8]}"
        )
        schedule = Schedule(
            id=schedule_id,
            workflow_id=wf.id,
            trigger_type=TriggerType.CRON,
            cron_expr=cron_expression,
            initial_vars=kwargs.get("initial_vars", {}),
        )
        self.engine.add_schedule(schedule)

        logger.info(
            "Scheduled workflow '%s' with cron '%s' as '%s'",
            wf.id, cron_expression, schedule_id,
        )
        return schedule_id

    async def cancel(self, schedule_id: str) -> bool:
        """Cancel a scheduled workflow.

        Returns True if the schedule was found and removed.
        """
        return self.engine.remove_schedule(schedule_id)

    def list_scheduled(self) -> list[dict]:
        """List all scheduled workflows as dicts."""
        return self.engine.list_schedules_as_dict()

    # ------------------------------------------------------------------ #
    # Extended API (beyond the IWorkflowScheduler protocol)
    # ------------------------------------------------------------------ #

    def register_workflow(self, workflow: WorkflowDefinition5) -> None:
        """Register a workflow definition for later execution/scheduling."""
        self.engine.register_workflow(workflow)

    def get_workflow(self, workflow_id: str) -> Optional[WorkflowDefinition5]:
        """Look up a registered workflow by ID."""
        return self.engine.get_workflow(workflow_id)

    def get_execution(self, execution_id: str) -> Optional[WorkflowContext]:
        """Get the full context for an execution.

        AC-5.22: Returns full context with all step results.
        """
        return self.executor.get_execution(execution_id)

    def get_step_timings(self, execution_id: str) -> dict[str, float]:
        """Get per-step timing data for an execution.

        AC-5.21: Per-step timestamps and durations.
        """
        return self.executor.get_step_timings(execution_id)

    def validate_workflow(self, steps: list[WFStep]) -> list[list[str]]:
        """Validate a workflow's DAG without executing it.

        Returns execution levels if valid.
        Raises DAGError on structural problems.
        """
        return DAGBuilder.validate(steps)

    async def pause_workflow(self, execution_id: str) -> bool:
        """Pause a running workflow."""
        return await self.executor.pause_workflow(execution_id)

    async def resume_workflow(self, execution_id: str) -> bool:
        """Resume a paused workflow."""
        return await self.executor.resume_workflow(execution_id)

    async def approve_step(
        self,
        execution_id: str,
        step_id: str,
        approved: bool = True,
        user: str = "unknown",
    ) -> bool:
        """Approve or reject a human gate step."""
        return await self.executor.approve_step(
            execution_id, step_id, approved, user
        )

    async def handle_webhook(self, path: str, payload: dict) -> Optional[dict]:
        """Handle a webhook trigger.

        Returns execution context dict, or None if no matching route.
        """
        ctx = await self.engine.handle_webhook(path, payload)
        if ctx:
            return ctx.to_dict()
        return None

    async def handle_event(
        self, event_type: str, payload: dict
    ) -> list[dict]:
        """Handle an event trigger.

        Returns list of execution context dicts for triggered workflows.
        """
        results = await self.engine.handle_event(event_type, payload)
        return [ctx.to_dict() for ctx in results]

    def add_interval_schedule(
        self,
        workflow_id: str,
        interval_seconds: int,
        **kwargs: Any,
    ) -> str:
        """Add an interval-based schedule (non-cron).

        Args:
            workflow_id: The workflow to execute.
            interval_seconds: Time between executions.
            **kwargs: schedule_id, initial_vars.

        Returns:
            Schedule ID.
        """
        schedule_id = kwargs.get(
            "schedule_id", f"sched_{uuid.uuid4().hex[:8]}"
        )
        schedule = Schedule(
            id=schedule_id,
            workflow_id=workflow_id,
            trigger_type=TriggerType.INTERVAL,
            interval_seconds=interval_seconds,
            initial_vars=kwargs.get("initial_vars", {}),
        )
        self.engine.add_schedule(schedule)
        return schedule_id

    def add_webhook_schedule(
        self,
        workflow_id: str,
        webhook_path: str,
        **kwargs: Any,
    ) -> str:
        """Add a webhook-triggered schedule.

        Args:
            workflow_id: The workflow to execute.
            webhook_path: URL path to listen on (e.g. "/webhook/github-push").
            **kwargs: schedule_id, initial_vars.

        Returns:
            Schedule ID.
        """
        schedule_id = kwargs.get(
            "schedule_id", f"sched_{uuid.uuid4().hex[:8]}"
        )
        schedule = Schedule(
            id=schedule_id,
            workflow_id=workflow_id,
            trigger_type=TriggerType.WEBHOOK,
            webhook_path=webhook_path,
            initial_vars=kwargs.get("initial_vars", {}),
        )
        self.engine.add_schedule(schedule)
        return schedule_id

    def add_event_schedule(
        self,
        workflow_id: str,
        event_type: str,
        **kwargs: Any,
    ) -> str:
        """Add an event-triggered schedule.

        Args:
            workflow_id: The workflow to execute.
            event_type: Event name to listen for.
            **kwargs: schedule_id, initial_vars.

        Returns:
            Schedule ID.
        """
        schedule_id = kwargs.get(
            "schedule_id", f"sched_{uuid.uuid4().hex[:8]}"
        )
        schedule = Schedule(
            id=schedule_id,
            workflow_id=workflow_id,
            trigger_type=TriggerType.EVENT,
            event_type=event_type,
            initial_vars=kwargs.get("initial_vars", {}),
        )
        self.engine.add_schedule(schedule)
        return schedule_id

    def serialize_context(self, execution_id: str) -> Optional[str]:
        """Serialize execution context for persistence.

        AC-5.11: Roundtrip serialization.
        """
        return self.executor.serialize_context(execution_id)

    def deserialize_context(self, json_str: str) -> WorkflowContext:
        """Deserialize execution context from JSON.

        AC-5.12: Recovery from snapshot.
        """
        return self.executor.deserialize_context(json_str)

    def get_pending_approvals(self) -> dict[str, dict]:
        """Return all pending human-gate approvals."""
        return self.executor.get_pending_approvals()

    # ------------------------------------------------------------------ #
    # Scheduler Loop Control
    # ------------------------------------------------------------------ #

    async def start_scheduler(self) -> None:
        """Start the background scheduler loop."""
        await self.engine.start()

    async def stop_scheduler(self) -> None:
        """Stop the background scheduler loop."""
        await self.engine.stop()

    @property
    def is_scheduler_running(self) -> bool:
        """Whether the scheduler loop is active."""
        return self.engine.is_running

    # ------------------------------------------------------------------ #
    # Internal Helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _coerce_workflow(workflow: Any) -> WorkflowDefinition5:
        """Convert any workflow type to WorkflowDefinition5.

        Accepts:
          - WorkflowDefinition5 (pass-through)
          - Phase 0 WorkflowDefinition (convert)
          - dict (parse)
        """
        if isinstance(workflow, WorkflowDefinition5):
            return workflow

        # Phase 0 WorkflowDefinition → convert
        from model_harness.core.interfaces import WorkflowDefinition
        if isinstance(workflow, WorkflowDefinition):
            steps = []
            for s in workflow.steps:
                steps.append(WFStep(
                    id=s.id,
                    type=s.type,
                    config=s.config,
                    depends_on=list(s.depends_on),
                ))
            return WorkflowDefinition5(
                id=workflow.id,
                name=workflow.name,
                description=workflow.description,
                steps=steps,
            )

        # dict → parse
        if isinstance(workflow, dict):
            return WorkflowDefinition5.from_dict(workflow)

        raise TypeError(
            f"Cannot coerce workflow of type {type(workflow).__name__} "
            f"to WorkflowDefinition5"
        )
