"""
Data Transfer Objects for the Workflow Scheduler (Phase 5).

Defines rich step types, workflow definitions, runtime context, and scheduling
types that extend the Phase 0 interfaces with the full expressiveness needed
for DAG workflows (agent steps, tool steps, conditions, parallel branches,
human gates, transforms, and sleeps).
"""
from __future__ import annotations

import uuid
from datetime import datetime
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

# ================================================================
# Enums

# ================================================================


class WFStepType(str, Enum):
    """Step types for Phase 5 workflows.

    Extends the base Phase 0 StepType with richer semantics.
    """

    AGENT = "agent"              # Run a Phase 3 agent with a goal
    TOOL = "tool"                # Execute a Phase 2 tool
    CONDITION = "condition"      # If/else conditional branch
    PARALLEL = "parallel"        # Fan-out to parallel branches
    HUMAN_GATE = "human_gate"    # Pause for human approval
    SUB_WORKFLOW = "sub_workflow"  # Call another workflow
    TRANSFORM = "transform"      # Transform/merge data between steps
    SLEEP = "sleep"              # Wait for a duration


    SKILL = "skill"              # Execute a Phase 6 skill (AC-6.26)
class WorkflowStatus(str, Enum):
    """Runtime status of a workflow execution."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"


class ErrorHandling(str, Enum):
    """Workflow-level error handling strategy."""

    FAIL = "fail"          # Stop on first error
    CONTINUE = "continue"  # Log error, continue to next step
    RETRY = "retry"        # Retry step up to max_retries


class TriggerType(str, Enum):
    """Schedule trigger types."""

    CRON = "cron"
    INTERVAL = "interval"
    WEBHOOK = "webhook"
    EVENT = "event"


# ================================================================
# Workflow Definition DTOs
# ================================================================

@dataclass
class WFStep:
    """A single step in a Phase 5 workflow DAG.

    Each step has an id, type, and various optional configuration fields
    depending on its type.

    Attributes:
        id: Unique step identifier within the workflow.
        type: One of WFStepType values.
        label: Human-readable description.
        agent_type: Agent type for AGENT steps (e.g. "reflective").
        goal_template: Jinja2 template for the agent's goal (AGENT steps).
        model_id: Override model for AGENT steps.
        tool_name: Tool name for TOOL steps.
        tool_args: Arguments for TOOL steps (Jinja2 templates supported).
        depends_on: List of step IDs that must complete before this one.
        condition: Jinja2 template evaluating to a boolean (CONDITION steps).
        max_retries: Number of retries on failure.
        timeout_sec: Per-step timeout in seconds.
        parallel_branches: List of step-lists, each a branch (PARALLEL steps).
        approvers: List of approver identifiers (HUMAN_GATE steps).
        approval_message: Message shown to approvers.
        transform_fn: Python expression string (TRANSFORM steps).
        sleep_seconds: Duration to sleep (SLEEP steps).
        sub_workflow_id: ID of a sub-workflow to call (SUB_WORKFLOW steps).
        skill_id: ID of a skill to execute (SKILL steps).
        skill_params: Parameters for SKILL steps (Jinja2 templates supported).
        output_mapping: Dict mapping context keys to step output paths.
    """

    id: str
    type: WFStepType | str
    label: str = ""

    # Agent/Tool config
    agent_type: Optional[str] = None
    goal_template: Optional[str] = None
    model_id: Optional[str] = None
    max_steps: Optional[int] = None
    tool_name: Optional[str] = None
    tool_args: dict = field(default_factory=dict)

    # Flow control
    depends_on: list[str] = field(default_factory=list)
    condition: Optional[str] = None
    max_retries: int = 0
    timeout_sec: int = 300

    # Parallel config
    parallel_branches: list[list["WFStep"]] = field(default_factory=list)

    # Human gate config
    approvers: list[str] = field(default_factory=list)
    approval_message: str = "Please approve this step."

    # Transform config
    transform_fn: Optional[str] = None

    # Sleep config
    sleep_seconds: float = 0.0

    # Sub-workflow config
    
    # Skill config (AC-6.26)
    skill_id: Optional[str] = None
    skill_params: dict = field(default_factory=dict)
    sub_workflow_id: Optional[str] = None

    # Output mapping: {context_key: "$path"} or {context_key: literal_value}
    output_mapping: dict = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.type, str):
            self.type = WFStepType(self.type)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type.value if isinstance(self.type, WFStepType) else str(self.type),
            "label": self.label,
            "agent_type": self.agent_type,
            "goal_template": self.goal_template,
            "model_id": self.model_id,
            "tool_name": self.tool_name,
            "tool_args": dict(self.tool_args),
            "depends_on": list(self.depends_on),
            "condition": self.condition,
            "max_retries": self.max_retries,
            "timeout_sec": self.timeout_sec,
            "parallel_branches": [
                [s.to_dict() if isinstance(s, WFStep) else s for s in branch]
                for branch in self.parallel_branches
            ],
            "approvers": list(self.approvers),
            "approval_message": self.approval_message,
            "transform_fn": self.transform_fn,
            "sleep_seconds": self.sleep_seconds,
            "sub_workflow_id": self.sub_workflow_id,
            "skill_id": self.skill_id,
            "skill_params": dict(self.skill_params),
            "output_mapping": dict(self.output_mapping),
        }

    @classmethod
    def from_dict(cls, d: dict) -> WFStep:
        parallel_branches_raw = d.get("parallel_branches", [])
        parallel_branches: list[list[WFStep]] = []
        for branch in parallel_branches_raw:
            if isinstance(branch, list):
                steps_in_branch = []
                for s in branch:
                    if isinstance(s, dict):
                        steps_in_branch.append(cls.from_dict(s))
                    elif isinstance(s, WFStep):
                        steps_in_branch.append(s)
                parallel_branches.append(steps_in_branch)

        return cls(
            id=d["id"],
            type=d["type"],
            label=d.get("label", ""),
            agent_type=d.get("agent_type"),
            goal_template=d.get("goal_template"),
            model_id=d.get("model_id"),
            tool_name=d.get("tool_name"),
            tool_args=d.get("tool_args", {}),
            depends_on=d.get("depends_on", []),
            condition=d.get("condition"),
            max_retries=d.get("max_retries", 0),
            timeout_sec=d.get("timeout_sec", 300),
            parallel_branches=parallel_branches,
            approvers=d.get("approvers", []),
            approval_message=d.get("approval_message", "Please approve this step."),
            transform_fn=d.get("transform_fn"),
            sleep_seconds=d.get("sleep_seconds", 0.0),
            sub_workflow_id=d.get("sub_workflow_id"),
            skill_id=d.get("skill_id"),
            skill_params=d.get("skill_params", {}),
            output_mapping=d.get("output_mapping", {}),
        )


@dataclass
class WorkflowDefinition5:
    """Rich workflow definition for Phase 5.

    Extends the Phase 0 WorkflowDefinition with scheduling, error handling,
    tags, and timeouts.

    Attributes:
        id: Unique workflow identifier.
        name: Human-readable name.
        version: Semver version string.
        description: Description text.
        steps: List of WFStep objects forming the DAG.
        tags: Optional tags for categorization.
        timeout_minutes: Global workflow timeout.
        error_handling: "fail", "continue", or "retry".
        max_concurrency: Max parallel steps to run concurrently.
    """

    id: str
    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    steps: list[WFStep] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    timeout_minutes: int = 60
    error_handling: str = "fail"  # fail | continue | retry
    max_concurrency: int = 5

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "steps": [s.to_dict() for s in self.steps],
            "tags": list(self.tags),
            "timeout_minutes": self.timeout_minutes,
            "error_handling": self.error_handling,
            "max_concurrency": self.max_concurrency,
        }

    @classmethod
    def from_dict(cls, d: dict) -> WorkflowDefinition5:
        steps = [WFStep.from_dict(s) for s in d.get("steps", [])]
        return cls(
            id=d["id"],
            name=d.get("name", ""),
            version=d.get("version", "1.0.0"),
            description=d.get("description", ""),
            steps=steps,
            tags=d.get("tags", []),
            timeout_minutes=d.get("timeout_minutes", 60),
            error_handling=d.get("error_handling", "fail"),
            max_concurrency=d.get("max_concurrency", 5),
        )


# ================================================================
# Runtime Context DTOs
# ================================================================

@dataclass
class WorkflowContext:
    """Runtime context for a single workflow execution.

    Tracks the execution state: current step, variables, per-step results,
    and lifecycle timestamps.

    Attributes:
        workflow_id: The workflow definition ID.
        execution_id: Unique ID for this execution instance.
        status: Current WorkflowStatus.
        current_step: ID of the step being executed (or None).
        variables: Dict of workflow variables (context for Jinja2 templates).
        step_results: Dict of step_id -> result dict.
        step_statuses: Dict of step_id -> status string.
        error: Error message if the workflow failed.
        started_at: When execution started.
        completed_at: When execution completed/failed.
        triggered_by: What triggered this execution (manual, schedule, etc.).
    """

    workflow_id: str
    execution_id: str = field(
        default_factory=lambda: f"exec_{uuid.uuid4().hex[:8]}"
    )
    status: WorkflowStatus | str = WorkflowStatus.PENDING
    current_step: Optional[str] = None
    variables: dict = field(default_factory=dict)
    step_results: dict = field(default_factory=dict)
    step_statuses: dict = field(default_factory=dict)
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    triggered_by: str = "manual"

    def __post_init__(self):
        if isinstance(self.status, str):
            self.status = WorkflowStatus(self.status)

    def to_dict(self) -> dict:
        return {
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "status": self.status.value if isinstance(self.status, WorkflowStatus) else str(self.status),
            "current_step": self.current_step,
            "variables": dict(self.variables),
            "step_results": dict(self.step_results),
            "step_statuses": dict(self.step_statuses),
            "error": self.error,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "triggered_by": self.triggered_by,
        }

    @classmethod
    def from_dict(cls, d: dict) -> WorkflowContext:
        started = datetime.fromisoformat(d["started_at"]) if d.get("started_at") else None
        completed = datetime.fromisoformat(d["completed_at"]) if d.get("completed_at") else None
        return cls(
            workflow_id=d["workflow_id"],
            execution_id=d.get("execution_id", f"exec_{uuid.uuid4().hex[:8]}"),
            status=d.get("status", "pending"),
            current_step=d.get("current_step"),
            variables=d.get("variables", {}),
            step_results=d.get("step_results", {}),
            step_statuses=d.get("step_statuses", {}),
            error=d.get("error"),
            started_at=started,
            completed_at=completed,
            triggered_by=d.get("triggered_by", "manual"),
        )

    def serialize(self) -> str:
        """Serialize to JSON string for persistence."""
        import json
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def deserialize(cls, json_str: str) -> WorkflowContext:
        """Deserialize from JSON string."""
        import json
        data = json.loads(json_str)
        return cls.from_dict(data)


# ================================================================
# Scheduling DTOs
# ================================================================

@dataclass
class Schedule:
    """A scheduled workflow trigger.

    Attributes:
        id: Unique schedule identifier.
        workflow_id: The workflow to execute.
        trigger_type: One of TriggerType values.
        cron_expr: Cron expression for CRON triggers (e.g. "*/5 * * * *").
        interval_seconds: Interval in seconds for INTERVAL triggers.
        webhook_path: URL path for WEBHOOK triggers.
        event_type: Event name for EVENT triggers.
        webhook_secret: Optional shared secret for HMAC webhook auth. When
            set, incoming webhooks MUST supply a matching ``signature``.
        initial_vars: Variables passed to the workflow on trigger.
        enabled: Whether this schedule is active.
        last_run: When this schedule last triggered.
        next_run: When this schedule will next trigger.
    """

    id: str
    workflow_id: str
    trigger_type: TriggerType | str
    cron_expr: str = ""
    interval_seconds: int = 0
    webhook_path: str = ""
    event_type: str = ""
    webhook_secret: str = ""
    initial_vars: dict = field(default_factory=dict)
    # Optional model override for AGENT steps in the triggered workflow
    # ("" = the step's own model_id or the harness default). Persisted so
    # a per-job model choice survives restarts.
    model_id: str = ""
    enabled: bool = True
    last_run: Optional[datetime] = None
    next_run: Optional[datetime] = None

    def __post_init__(self):
        if isinstance(self.trigger_type, str):
            self.trigger_type = TriggerType(self.trigger_type)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "workflow_id": self.workflow_id,
            "trigger_type": self.trigger_type.value
            if isinstance(self.trigger_type, TriggerType) else str(self.trigger_type),
            "cron_expr": self.cron_expr,
            "interval_seconds": self.interval_seconds,
            "webhook_path": self.webhook_path,
            "event_type": self.event_type,
            "webhook_secret": self.webhook_secret,
            "initial_vars": dict(self.initial_vars),
            "model_id": self.model_id,
            "enabled": self.enabled,
            "last_run": self.last_run.isoformat() if self.last_run else None,
            "next_run": self.next_run.isoformat() if self.next_run else None,
        }
