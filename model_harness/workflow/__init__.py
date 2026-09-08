"""
Workflow Scheduler (Phase 5) — DAG-based Workflow Engine & Scheduler.

Provides:
  - WorkflowScheduler: IWorkflowScheduler facade
  - WorkflowExecutor: DAG executor with parallelism, retries, human gates
  - WorkflowSchedulerEngine: Cron/interval/webhook scheduling
  - Rich data types for workflow definitions and runtime context

Usage:
    from model_harness.workflow import WorkflowScheduler, WorkflowDefinition5

    scheduler = WorkflowScheduler(
        agent_framework=af, tool_system=ts, memory_manager=mm
    )
    harness.use(scheduler)

    result = await scheduler.execute(workflow_def)
"""

from model_harness.workflow.dtos import (
    WFStepType,
    WFStep,
    WorkflowDefinition5,
    WorkflowContext,
    TriggerType,
    Schedule,
    WorkflowStatus,
)
from model_harness.workflow.dag import DAGBuilder, DAGError
from model_harness.workflow.executor import WorkflowExecutor
from model_harness.workflow.scheduler import WorkflowSchedulerEngine
from model_harness.workflow.system import WorkflowScheduler

__all__ = [
    "WFStepType",
    "WFStep",
    "WorkflowDefinition5",
    "WorkflowContext",
    "TriggerType",
    "Schedule",
    "WorkflowStatus",
    "DAGBuilder",
    "DAGError",
    "WorkflowExecutor",
    "WorkflowSchedulerEngine",
    "WorkflowScheduler",
]
