# Model Harness — Phase 5: Workflow Engine & Scheduler

> **PRD Series**: Model-Harness  
> **Phase**: 5 — Workflow Engine & Scheduler  
> **Target Models**: `glm-5.2-code`, `kimi-for-coding`, `kimi-for-coding-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`  
> **Status**: Draft v1.1  
> **Estimated Effort**: 3–4 sprints (6–8 weeks)  
> **Depends on**: Phase 3 (Agent Framework), Phase 4 (Memory Systems)

---

## 1. Executive Summary

### 1.1 Problem Statement

The agent framework handles single goals, but real-world automation requires:

- **Multi-step pipelines**: Chain agents/tools in a directed acyclic graph (DAG)
- **Conditional branching**: Different paths based on previous step results
- **Scheduling**: Run workflows on cron, webhook, or event triggers
- **State management**: Persist workflow state across runs (pause/resume)
- **Parallel execution**: Run independent steps concurrently
- **Human-in-the-loop**: Pause for approval on critical decisions

### 1.2 Vision

A **Workflow Engine** that enables declarative, executable pipelines combining agents, tools, and human approval gates, with flexible scheduling.

### 1.3 Success Metrics

| Metric | Target | Measurement |
|--------|--------|-------------|
| Workflow execution success | > 90% | E2E test suite |
| Parallel step speedup | Linear with parallelism | Benchmark vs. sequential |
| Schedule accuracy | < 1s drift | Cron trigger tests |
| Human-in-the-loop response time | < 5 min | p95 approval time |
| Pause/resume reliability | 100% | Serialization roundtrip |

---

## 2. Architecture

```
┌────────────────────────────────────────────────────────────────┐
│                    Workflow Engine Core                       │
│                                                               │
│  ┌──────────────────────────────────────────────────────────┐ │
│  │              Workflow Definition (YAML/Python DSL)     │ │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐  │ │
│  │  │ Step     │ │ Branch   │ │ Parallel │ │ Human    │  │ │
│  │  │ (Agent)  │ │ (If/Else)│ │ (Fan-out)│ │ Gate     │  │ │
│  │  └──────────┘ └──────────┘ └──────────┘ └──────────┘  │ │
│  └──────────────────────────────────────────────────────────┘ │
│                                                               │
│  ┌──────────────────────────────────────────────────────────┐ │
│  │              Workflow Executor                          │ │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐  │ │
│  │  │ DAG      │ │ State    │ │ Context  │ │ Error    │  │ │
│  │  │ Runner   │ │ Manager  │ │ Injector │ │ Handler  │  │ │
│  │  └──────────┘ └──────────┘ └──────────┘ └──────────┘  │ │
│  └──────────────────────────────────────────────────────────┘ │
│                                                               │
│  ┌──────────────────────────────────────────────────────────┐ │
│  │              Scheduler                                  │ │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐  │ │
│  │  │ Cron     │ │ Event    │ │ Webhook  │ │ Queue    │  │ │
│  │  │ Trigger  │ │ Trigger  │ │ Listener │ │ Manager  │  │ │
│  │  └──────────┘ └──────────┘ └──────────┘ └──────────┘  │ │
│  └──────────────────────────────────────────────────────────┘ │
│                                                               │
├──────────────────────────────────────────────────────────────-┤
│              Phase 3: Agents  │  Phase 2: Tools              │
│              Phase 4: Memory  │  Phase 1: Mesh               │
└──────────────────────────────────────────────────────────────-┘
```

---

## 3. Detailed Design

### 3.1 Workflow Definition

```python
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Any, Callable
import asyncio
from datetime import datetime, timedelta

class StepType(str, Enum):
    AGENT = "agent"            # Run an agent with a goal
    TOOL = "tool"              # Execute a single tool
    CONDITION = "condition"    # If/else branch
    PARALLEL = "parallel"      # Fan-out to parallel branches
    HUMAN_GATE = "human_gate"  # Pause for human approval
    SUB_WORKFLOW = "sub_workflow"  # Call another workflow
    TRANSFORM = "transform"    # Transform/merge data between steps
    SLEEP = "sleep"            # Wait for specified duration

@dataclass
class WorkflowStep:
    """A single step in a workflow DAG."""
    id: str
    type: StepType
    label: str = ""
    
    # Agent/Tool config
    agent_type: Optional[str] = None
    goal_template: Optional[str] = None
    tool_name: Optional[str] = None
    tool_args: dict = field(default_factory=dict)
    
    # Flow control
    depends_on: list[str] = field(default_factory=list)  # Step IDs this step depends on
    condition: Optional[str] = None  # Jinja2 template evaluating to bool
    max_retries: int = 0
    timeout_sec: int = 300
    
    # Parallel config
    parallel_branches: list[list[WorkflowStep]] = field(default_factory=list)
    
    # Human gate config
    approvers: list[str] = field(default_factory=list)
    approval_message: str = "Please approve this step."
    
    # Transform config
    transform_fn: Optional[str] = None  # Python expression or function name
    
    # Sleep config
    sleep_seconds: float = 0.0
    
    # Output mapping
    output_mapping: dict = field(default_factory=dict)  # Step output → context key

@dataclass
class WorkflowDefinition:
    """Complete workflow definition."""
    id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    steps: list[WorkflowStep] = field(default_factory=list)
    start_step: str = ""
    tags: list[str] = field(default_factory=list)
    timeout_minutes: int = 60
    error_handling: str = "fail"  # fail | continue | retry
    max_concurrency: int = 5
```

### 3.2 Workflow Executor

```python
@dataclass
class WorkflowContext:
    """Runtime context for a workflow execution."""
    workflow_id: str
    execution_id: str = field(default_factory=lambda: f"exec_{uuid.uuid4().hex[:8]}")
    status: str = "pending"  # pending | running | paused | completed | failed
    current_step: Optional[str] = None
    variables: dict = field(default_factory=dict)
    step_results: dict = field(default_factory=dict)
    step_statuses: dict = field(default_factory=dict)
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    triggered_by: str = "manual"

class WorkflowExecutor:
    """Executes workflow DAGs with parallelism, error handling, and state management."""

    def __init__(
        self,
        harness: "ModelHarness",
        agent_registry: "AgentRegistry",
        tool_registry: "ToolRegistry",
        tool_executor: "ToolExecutor",
        memory_manager: Optional["MemoryManager"] = None,
    ):
        self.harness = harness
        self.agents = agent_registry
        self.tools = tool_registry
        self.executor = tool_executor
        self.memory = memory_manager
        self._running_workflows: dict[str, WorkflowContext] = {}
        self._pending_approvals: dict = {}  # FIX: instance attribute, not class attribute

    async def execute(
        self,
        workflow: WorkflowDefinition,
        initial_vars: Optional[dict] = None,
        triggered_by: str = "manual",
    ) -> WorkflowContext:
        """Execute a workflow definition."""
        ctx = WorkflowContext(
            workflow_id=workflow.id,
            variables=initial_vars or {},
            triggered_by=triggered_by,
            started_at=datetime.now(),
            status="running",
        )
        self._running_workflows[ctx.execution_id] = ctx

        try:
            # Build dependency graph
            dag = self._build_dag(workflow)
            execution_order = self._topological_sort(dag)

            # Execute steps in order, respecting dependencies
            for step_ids in execution_order:
                # Check for pause
                if ctx.status == "paused":
                    break

                # Run steps that can be parallel
                tasks = []
                for step_id in step_ids:
                    step = next(s for s in workflow.steps if s.id == step_id)
                    # Check dependencies completed
                    deps_ok = all(
                        ctx.step_statuses.get(dep) == "completed"
                        for dep in step.depends_on
                    )
                    if deps_ok and ctx.step_statuses.get(step_id) != "completed":
                        tasks.append(self._execute_step(step, ctx, workflow))

                if tasks:
                    # Filter completed steps
                    tasks = [t for t in tasks if t is not None]
                    if tasks:
                        results = await asyncio.gather(*tasks, return_exceptions=True)
                        for result in results:
                            if isinstance(result, Exception):
                                raise result

                # Check error
                for step_id, status in ctx.step_statuses.items():
                    if status == "failed" and workflow.error_handling == "fail":
                        ctx.status = "failed"
                        return ctx

            if ctx.status != "paused" and ctx.status != "failed":
                ctx.status = "completed"
                ctx.completed_at = datetime.now()

        except Exception as e:
            ctx.status = "failed"
            ctx.error = str(e)
            ctx.completed_at = datetime.now()

        return ctx

    async def _execute_step(
        self, step: WorkflowStep, ctx: WorkflowContext, workflow: WorkflowDefinition
    ):
        """Execute a single workflow step."""
        ctx.current_step = step.id
        ctx.step_statuses[step.id] = "running"

        try:
            result = None

            if step.type == StepType.AGENT:
                result = await self._execute_agent_step(step, ctx)
            elif step.type == StepType.TOOL:
                result = await self._execute_tool_step(step, ctx)
            elif step.type == StepType.CONDITION:
                result = await self._execute_condition_step(step, ctx)
            elif step.type == StepType.PARALLEL:
                result = await self._execute_parallel_step(step, ctx)
            elif step.type == StepType.HUMAN_GATE:
                result = await self._execute_human_gate_step(step, ctx)
            elif step.type == StepType.TRANSFORM:
                result = await self._execute_transform_step(step, ctx)
            elif step.type == StepType.SLEEP:
                await asyncio.sleep(step.sleep_seconds)
                result = {"slept": step.sleep_seconds}

            # Apply output mapping
            if result and step.output_mapping:
                for key, value in step.output_mapping.items():
                    if isinstance(value, str) and value.startswith("$"):
                        ctx.variables[key] = self._resolve_template(value, result)
                    else:
                        ctx.variables[key] = value

            ctx.step_results[step.id] = result
            ctx.step_statuses[step.id] = "completed"

        except Exception as e:
            ctx.step_statuses[step.id] = "failed"
            ctx.step_results[step.id] = {"error": str(e)}
            if step.max_retries > 0:
                for attempt in range(step.max_retries):
                    try:
                        # Retry logic
                        result = await self._execute_step(step, ctx, workflow)
                        ctx.step_statuses[step.id] = "completed"
                        return
                    except Exception:
                        continue
            raise

    async def _execute_agent_step(
        self, step: WorkflowStep, ctx: WorkflowContext
    ) -> dict:
        """Execute an agent step."""
        goal = self._resolve_template(step.goal_template, ctx.variables)
        
        agent = self.agents.create(
            agent_type=step.agent_type or "reflective",
            harness=self.harness,
            tool_registry=self.tools,
            tool_executor=self.executor,
        )

        final_output = None
        async for step_result in agent.run(goal):
            if step_result.status == "completed":
                final_output = step_result.output

        # Store in memory if available
        if self.memory and final_output:
            await self.memory.remember(
                content=f"Workflow {ctx.workflow_id} step {step.id}: {goal} → {final_output[:200]}",
                importance=0.6,
                metadata={"workflow_id": ctx.workflow_id, "step_id": step.id},
            )

        return {"output": final_output, "agent_steps": len(agent.state.steps)}

    async def _execute_tool_step(
        self, step: WorkflowStep, ctx: WorkflowContext
    ) -> dict:
        """Execute a single tool step."""
        resolved_args = {}
        for key, value in step.tool_args.items():
            if isinstance(value, str):
                resolved_args[key] = self._resolve_template(value, ctx.variables)
            else:
                resolved_args[key] = value

        tool = self.tools.get(step.tool_name)
        if not tool:
            raise ValueError(f"Unknown tool: '{step.tool_name}'")

        result = await self.executor.execute(tool, resolved_args)
        return result

    async def _execute_condition_step(
        self, step: WorkflowStep, ctx: WorkflowContext
    ) -> dict:
        """Evaluate a condition and determine which branch to follow."""
        from jinja2 import Template
        
        condition_result = Template(step.condition).render(ctx.variables)
        # Evaluate string as Python expression
        result = eval(condition_result, {"__builtins__": {}}, ctx.variables)
        return {"condition_result": bool(result)}

    async def _execute_parallel_step(
        self, step: WorkflowStep, ctx: WorkflowContext
    ) -> dict:
        """Execute parallel branches concurrently."""
        branch_results = []
        tasks = []
        
        for i, branch in enumerate(step.parallel_branches):
            # Create sub-workflow for each branch
            sub_workflow = WorkflowDefinition(
                id=f"{ctx.workflow_id}_branch_{i}",
                name=f"Branch {i}",
                steps=branch,
                start_step=branch[0].id if branch else "",
            )
            tasks.append(self.execute(sub_workflow, dict(ctx.variables)))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        for i, result in enumerate(results):
            branch_results.append({
                "branch": i,
                "status": result.status if not isinstance(result, Exception) else "failed",
                "error": str(result) if isinstance(result, Exception) else None,
            })

        return {"branches": branch_results}

    async def _execute_human_gate_step(
        self, step: WorkflowStep, ctx: WorkflowContext
    ) -> dict:
        """Pause workflow and wait for human approval."""
        ctx.status = "paused"
        
        # Store approval request
        approval_request = {
            "workflow_id": ctx.workflow_id,
            "execution_id": ctx.execution_id,
            "step_id": step.id,
            "message": self._resolve_template(step.approval_message, ctx.variables),
            "approvers": step.approvers,
            "created_at": datetime.now().isoformat(),
            "status": "pending",
        }
        
        # In production, this would notify approvers via webhook/email
        # For now, we store it and wait
        self._pending_approvals[step.id] = approval_request
        
        # Poll for approval (5 second intervals, 1 hour timeout)
        timeout = datetime.now() + timedelta(hours=1)
        while datetime.now() < timeout:
            if ctx.status != "paused":
                break
            # Check if approval was submitted via API
            check = self._pending_approvals.get(step.id)
            if check and check["status"] in ("approved", "rejected"):
                ctx.status = "running"
                result = check
                del self._pending_approvals[step.id]
                return result
            await asyncio.sleep(5)
        
        # Timeout
        result = {"status": "timeout", "message": "Approval timed out"}
        ctx.status = "running"
        return result

    def _resolve_template(self, template: str, variables: dict) -> str:
        """Resolve Jinja2-style templates with context variables."""
        from jinja2 import Template
        return Template(template).render(variables)

    def _build_dag(self, workflow: WorkflowDefinition) -> dict[str, list[str]]:
        """Build adjacency list from workflow dependencies.

        Returns a dict mapping each step id to its list of dependency step ids.
        """
        dag: dict[str, list[str]] = {}
        for step in workflow.steps:
            dag[step.id] = list(step.depends_on)
        return dag

    def _topological_sort(self, dag: dict[str, list[str]]) -> list[list[str]]:
        """Kahn's algorithm producing level-grouped execution order.

        Returns a list of "levels", where each level is a list of step ids
        that can execute in parallel (all their dependencies are in earlier levels).

        Raises ValueError if a cycle is detected.
        """
        # Build reverse adjacency (successors) and in-degree
        in_degree: dict[str, int] = {node: 0 for node in dag}
        successors: dict[str, list[str]] = {node: [] for node in dag}
        for node, deps in dag.items():
            for dep in deps:
                if dep in successors:
                    successors[dep].append(node)
            in_degree[node] = len(deps)

        levels: list[list[str]] = []
        queue = [node for node, deg in in_degree.items() if deg == 0]
        processed = 0

        while queue:
            levels.append(list(queue))
            next_queue: list[str] = []
            for node in queue:
                for succ in successors[node]:
                    in_degree[succ] -= 1
                    if in_degree[succ] == 0:
                        next_queue.append(succ)
                processed += 1
            queue = next_queue

        # Cycle detection
        if processed != len(dag):
            unprocessed = [n for n, d in in_degree.items() if d > 0]
            raise ValueError(
                f"Cycle detected in workflow DAG. "
                f"Nodes in cycle: {' → '.join(unprocessed)}"
            )

        return levels

    async def pause_workflow(self, execution_id: str) -> bool:
        """Pause a running workflow."""
        ctx = self._running_workflows.get(execution_id)
        if ctx and ctx.status == "running":
            ctx.status = "paused"
            return True
        return False

    async def resume_workflow(self, execution_id: str) -> bool:
        """Resume a paused workflow."""
        ctx = self._running_workflows.get(execution_id)
        if ctx and ctx.status == "paused":
            ctx.status = "running"
            return True
        return False

    async def approve_step(self, execution_id: str, step_id: str, approved: bool, user: str):
        """Approve or reject a human gate step."""
        if execution_id in self._running_workflows:
            pending = self._pending_approvals.get(step_id)
            if pending:
                pending["status"] = "approved" if approved else "rejected"
                pending["approved_by"] = user

### 3.3 Workflow YAML DSL

```yaml
# workflows/code-review.yaml
workflow:
  id: "code-review-pipeline"
  name: "Code Review Pipeline"
  version: "1.0.0"
  description: "Review code changes, run tests, and generate report"
  timeout_minutes: 30
  error_handling: "fail"

steps:
  - id: "understand_code"
    type: "agent"
    label: "Understand the code changes"
    agent_type: "reflective"
    goal_template: "Read and understand the code in file '{{ filepath }}'. Identify what it does and any obvious issues."
    depends_on: []
    output_mapping:
      code_summary: "$.output"

  - id: "run_tests"
    type: "tool"
    label: "Run existing tests"
    tool_name: "execute_python"
    tool_args:
      code: "import subprocess; result = subprocess.run(['pytest', '{{ test_path }}', '-v'], capture_output=True, text=True, timeout=30); print(result.stdout); print(result.stderr)"
      timeout_sec: 35
    depends_on: []
    output_mapping:
      test_results: "$.output"

  - id: "analyze_issues"
    type: "agent"
    label: "Analyze code issues"
    agent_type: "reflective"
    goal_template: |
      Based on the code summary ({{ code_summary }}) and test results ({{ test_results }}), 
      identify:
      1. Code quality issues
      2. Potential bugs
      3. Performance concerns
      4. Test coverage gaps
      Provide specific line references.
    depends_on: ["understand_code", "run_tests"]
    max_retries: 2
    output_mapping:
      issues: "$.output"

  - id: "generate_report"
    type: "tool"
    label: "Generate review report"
    tool_name: "write_file"
    tool_args:
      filepath: "reports/review_{{ filepath | basename }}.md"
      content: "{{ issues }}"
    depends_on: ["analyze_issues"]
    output_mapping:
      report_path: "$.output"

  - id: "human_approval"
    type: "human_gate"
    label: "Senior developer approval"
    approvers: ["tech-lead@team.com"]
    approval_message: "Code review completed for {{ filepath }}. Issues found: {{ issues[:200] }}...\nReport: {{ report_path }}"
    depends_on: ["generate_report"]
```

### 3.4 Scheduler

```python
from dataclasses import dataclass
from datetime import datetime, timedelta
import asyncio
import json
import hashlib

class TriggerType(str, Enum):
    CRON = "cron"
    INTERVAL = "interval"
    WEBHOOK = "webhook"
    EVENT = "event"

@dataclass
class Schedule:
    """A scheduled workflow trigger."""
    id: str
    workflow_id: str
    trigger_type: TriggerType
    cron_expr: str = ""         # For CRON: "*/5 * * * *"
    interval_seconds: int = 0   # For INTERVAL
    webhook_path: str = ""      # For WEBHOOK: "/webhook/github-push"
    event_type: str = ""        # For EVENT: "file.created"
    initial_vars: dict = field(default_factory=dict)
    enabled: bool = True
    last_run: Optional[datetime] = None
    next_run: Optional[datetime] = None

class WorkflowScheduler:
    """Schedules and triggers workflow executions."""

    def __init__(self, executor: WorkflowExecutor, storage_path: str = "schedules/"):
        self.executor = executor
        self.storage_path = Path(storage_path)
        self.storage_path.mkdir(parents=True, exist_ok=True)
        self._schedules: dict[str, Schedule] = {}
        self._running = False
        self._webhook_routes: dict[str, str] = {}  # path → schedule_id

    def add_schedule(self, schedule: Schedule):
        """Register a new schedule."""
        self._schedules[schedule.id] = schedule
        self._persist_schedule(schedule)
        
        if schedule.trigger_type == TriggerType.WEBHOOK and schedule.webhook_path:
            self._webhook_routes[schedule.webhook_path] = schedule.id

    async def start(self):
        """Start the scheduler loop."""
        self._running = True
        self._load_schedules()
        
        while self._running:
            now = datetime.now()
            
            for schedule in self._schedules.values():
                if not schedule.enabled:
                    continue
                    
                if self._should_run(schedule, now):
                    schedule.last_run = now
                    schedule.next_run = self._compute_next_run(schedule)
                    self._persist_schedule(schedule)
                    
                    # Trigger workflow execution (non-blocking)
                    asyncio.create_task(
                        self._trigger_workflow(schedule)
                    )
            
            await asyncio.sleep(1)  # Check every second

    async def stop(self):
        self._running = False

    def _should_run(self, schedule: Schedule, now: datetime) -> bool:
        """Check if a schedule should trigger now."""
        if schedule.trigger_type == TriggerType.CRON:
            return self._check_cron(schedule.cron_expr, now, schedule.last_run)
        elif schedule.trigger_type == TriggerType.INTERVAL:
            if schedule.last_run is None:
                return True
            return (now - schedule.last_run).total_seconds() >= schedule.interval_seconds
        return False

    def _check_cron(self, cron_expr: str, now: datetime, last_run: Optional[datetime]) -> bool:
        """Simple cron matching."""
        from croniter import croniter
        
        if last_run is None:
            return True
        
        base = croniter(cron_expr, last_run)
        next_time = base.get_next(datetime)
        return next_time <= now

    def _compute_next_run(self, schedule: Schedule) -> Optional[datetime]:
        """Compute the next run time."""
        now = datetime.now()
        if schedule.trigger_type == TriggerType.CRON:
            from croniter import croniter
            base = croniter(schedule.cron_expr, now)
            return base.get_next(datetime)
        elif schedule.trigger_type == TriggerType.INTERVAL:
            return now + timedelta(seconds=schedule.interval_seconds)
        return None

    async def _trigger_workflow(self, schedule: Schedule):
        """Execute the scheduled workflow."""
        workflow_def = self._load_workflow(schedule.workflow_id)
        if workflow_def:
            ctx = await self.executor.execute(
                workflow_def,
                initial_vars=schedule.initial_vars,
                triggered_by=f"schedule:{schedule.id}",
            )

    async def handle_webhook(self, path: str, payload: dict) -> Optional[WorkflowContext]:
        """Handle an incoming webhook."""
        schedule_id = self._webhook_routes.get(path)
        if not schedule_id:
            return None
        
        schedule = self._schedules.get(schedule_id)
        if not schedule:
            return None
        
        # Merge webhook payload into initial vars
        vars = {**schedule.initial_vars, **payload}
        workflow_def = self._load_workflow(schedule.workflow_id)
        if workflow_def:
            return await self.executor.execute(
                workflow_def,
                initial_vars=vars,
                triggered_by=f"webhook:{path}",
            )
        return None

    def _persist_schedule(self, schedule: Schedule):
        filepath = self.storage_path / f"{schedule.id}.json"
        data = {
            "id": schedule.id,
            "workflow_id": schedule.workflow_id,
            "trigger_type": schedule.trigger_type.value,
            "cron_expr": schedule.cron_expr,
            "interval_seconds": schedule.interval_seconds,
            "webhook_path": schedule.webhook_path,
            "event_type": schedule.event_type,
            "initial_vars": schedule.initial_vars,
            "enabled": schedule.enabled,
            "last_run": schedule.last_run.isoformat() if schedule.last_run else None,
            "next_run": schedule.next_run.isoformat() if schedule.next_run else None,
        }
        filepath.write_text(json.dumps(data, ensure_ascii=False, indent=2))

    def _load_schedules(self):
        for filepath in self.storage_path.glob("*.json"):
            data = json.loads(filepath.read_text())
            schedule = Schedule(
                id=data["id"],
                workflow_id=data["workflow_id"],
                trigger_type=TriggerType(data["trigger_type"]),
                cron_expr=data.get("cron_expr", ""),
                interval_seconds=data.get("interval_seconds", 0),
                webhook_path=data.get("webhook_path", ""),
                event_type=data.get("event_type", ""),
                initial_vars=data.get("initial_vars", {}),
                enabled=data.get("enabled", True),
                last_run=datetime.fromisoformat(data["last_run"]) if data.get("last_run") else None,
                next_run=datetime.fromisoformat(data["next_run"]) if data.get("next_run") else None,
            )
            self._schedules[schedule.id] = schedule
            if schedule.webhook_path:
                self._webhook_routes[schedule.webhook_path] = schedule.id

    def _load_workflow(self, workflow_id: str) -> Optional[WorkflowDefinition]:
        """Load workflow definition from YAML file."""
        yaml_path = Path(f"workflows/{workflow_id}.yaml")
        if not yaml_path.exists():
            return None
        
        import yaml
        data = yaml.safe_load(yaml_path.read_text())
        return self._yaml_to_workflow(data)

    def _yaml_to_workflow(self, data: dict) -> WorkflowDefinition:
        """Convert YAML dict to WorkflowDefinition."""
        wf_data = data["workflow"]
        steps = []
        for s in wf_data.get("steps", []):
            steps.append(WorkflowStep(
                id=s["id"],
                type=StepType(s["type"]),
                label=s.get("label", ""),
                agent_type=s.get("agent_type"),
                goal_template=s.get("goal_template"),
                tool_name=s.get("tool_name"),
                tool_args=s.get("tool_args", {}),
                depends_on=s.get("depends_on", []),
                condition=s.get("condition"),
                max_retries=s.get("max_retries", 0),
                timeout_sec=s.get("timeout_sec", 300),
                parallel_branches=s.get("parallel_branches", []),
                approvers=s.get("approvers", []),
                approval_message=s.get("approval_message", "Please approve."),
                output_mapping=s.get("output_mapping", {}),
            ))
        
        return WorkflowDefinition(
            id=wf_data["id"],
            name=wf_data.get("name", ""),
            version=wf_data.get("version", "1.0.0"),
            description=wf_data.get("description", ""),
            steps=steps,
            tags=wf_data.get("tags", []),
            timeout_minutes=wf_data.get("timeout_minutes", 60),
            error_handling=wf_data.get("error_handling", "fail"),
        )
```

---

## 4. API Endpoints

```python
# === Workflow Management API ===

@app.route("/api/workflow/execute", methods=["POST"])
async def execute_workflow():
    """Execute a workflow by ID."""
    data = request.json
    workflow_id = data.get("workflow_id")
    initial_vars = data.get("variables", {})
    
    workflow_def = scheduler._load_workflow(workflow_id)
    if not workflow_def:
        return jsonify({"error": f"Workflow '{workflow_id}' not found"}), 404
    
    ctx = await executor.execute(workflow_def, initial_vars)
    return jsonify({
        "execution_id": ctx.execution_id,
        "status": ctx.status,
        "step_statuses": ctx.step_statuses,
    })

@app.route("/api/workflow/status/<execution_id>", methods=["GET"])
async def workflow_status(execution_id: str):
    """Get status of a workflow execution."""
    ctx = executor._running_workflows.get(execution_id)
    if not ctx:
        return jsonify({"error": "Execution not found"}), 404
    
    return jsonify({
        "execution_id": ctx.execution_id,
        "workflow_id": ctx.workflow_id,
        "status": ctx.status,
        "current_step": ctx.current_step,
        "step_statuses": ctx.step_statuses,
        "error": ctx.error,
        "started_at": ctx.started_at.isoformat() if ctx.started_at else None,
        "completed_at": ctx.completed_at.isoformat() if ctx.completed_at else None,
    })

@app.route("/api/workflow/pause/<execution_id>", methods=["POST"])
async def pause_workflow(execution_id: str):
    result = await executor.pause_workflow(execution_id)
    return jsonify({"success": result})

@app.route("/api/workflow/resume/<execution_id>", methods=["POST"])
async def resume_workflow(execution_id: str):
    result = await executor.resume_workflow(execution_id)
    return jsonify({"success": result})

@app.route("/api/workflow/approve", methods=["POST"])
async def approve_step():
    data = request.json
    await executor.approve_step(
        execution_id=data["execution_id"],
        step_id=data["step_id"],
        approved=data.get("approved", True),
        user=data.get("user", "unknown"),
    )
    return jsonify({"success": True})


# === Schedule Management API ===

@app.route("/api/schedule", methods=["POST"])
async def create_schedule():
    data = request.json
    schedule = Schedule(
        id=data.get("id", f"sched_{uuid.uuid4().hex[:8]}"),
        workflow_id=data["workflow_id"],
        trigger_type=TriggerType(data["trigger_type"]),
        cron_expr=data.get("cron_expr", ""),
        interval_seconds=data.get("interval_seconds", 0),
        webhook_path=data.get("webhook_path", ""),
        initial_vars=data.get("initial_vars", {}),
    )
    scheduler.add_schedule(schedule)
    return jsonify({"id": schedule.id}), 201

@app.route("/api/webhook/<path:webhook_path>", methods=["POST"])
async def webhook_handler(webhook_path: str):
    payload = request.json or {}
    ctx = await scheduler.handle_webhook(f"/webhook/{webhook_path}", payload)
    if ctx:
        return jsonify({"execution_id": ctx.execution_id, "status": ctx.status})
    return jsonify({"error": "No matching webhook schedule"}), 404
```

---

## 5. Implementation Plan

### Sprint 1: Workflow Definition & DAG (Weeks 1–2)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `WorkflowStep` + `WorkflowDefinition` dataclasses | Dev | 4 | Data models |
| `StepType` enum (agent, tool, condition, parallel, human) | Dev | 2 | Step types |
| YAML workflow parser | Dev | 6 | YAML → WorkflowDefinition |
| DAG builder + topological sort | Dev | 5 | Dependency resolution |
| Unit tests for DAG sorting | Dev | 4 | Test suite |

### Sprint 2: Workflow Executor (Weeks 3–4)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| `WorkflowExecutor` with step execution | Dev | 10 | Core executor |
| Agent step execution | Dev | 4 | Phase 3 integration |
| Tool step execution | Dev | 3 | Phase 2 integration |
| Condition (if/else) branching | Dev | 4 | Conditional logic |
| Parallel branch execution | Dev | 5 | asyncio.gather fan-out |
| Jinja2 template resolution | Dev | 3 | Variable injection |

### Sprint 3: Human-in-the-Loop + Scheduler (Weeks 5–6)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| Human gate step (pause/resume) | Dev | 8 | Approval workflow |
| Approval API endpoint | Dev | 4 | REST API |
| `WorkflowScheduler` with cron | Dev | 8 | Scheduling engine |
| Webhook listener | Dev | 5 | Event-driven triggers |
| Schedule persistence + recovery | Dev | 4 | Crash-safe schedules |
| Workflow management API | Dev | 4 | CRUD endpoints |

### Sprint 4: Integration & Testing (Weeks 7–8)

| Task | Owner | Est. Hours | Deliverable |
|------|-------|-----------|-------------|
| E2E: code review pipeline workflow | Dev | 8 | Full workflow test |
| E2E: parallel branch execution | Dev | 6 | Concurrency test |
| E2E: human gate approval flow | Dev | 6 | HITL test |
| E2E: scheduled cron workflow | Dev | 5 | Schedule test |
| Error recovery: step retry | Dev | 4 | Resilience |
| Performance benchmark: 100-step DAG | Dev | 4 | Throughput report |
| Documentation + workflow authoring guide | TL | 6 | Developer docs |

---

## 6. Example Workflows

### 6.1 Daily Report Generator

```yaml
workflow:
  id: "daily-report"
  name: "Daily Status Report"
  schedule: "0 8 * * 1-5"  # Weekdays at 8 AM
  
steps:
  - id: "gather_data"
    type: "tool"
    tool_name: "web_search"
    tool_args: { query: "latest updates in AI industry", top_k: 10 }
    
  - id: "summarize"
    type: "agent"
    agent_type: "reflective"
    goal_template: "Summarize these AI news items: {{ gather_data.output }}"
    depends_on: ["gather_data"]
    
  - id: "write_report"
    type: "tool"
    tool_name: "write_file"
    tool_args: { filepath: "reports/daily-{{ now.strftime('%Y-%m-%d') }}.md", content: "{{ summarize.output }}" }
    depends_on: ["summarize"]
```

### 6.2 Bug Triage Pipeline

```yaml
workflow:
  id: "bug-triage"
  name: "Automated Bug Triage"
  webhook: "/webhook/github/issues"
  
steps:
  - id: "read_bug_report"
    type: "tool"
    tool_name: "read_file"
    tool_args: { filepath: "{{ issue_body_path }}" }
    
  - id: "classify_severity"
    type: "agent"
    goal_template: "Classify this bug report as CRITICAL/HIGH/MEDIUM/LOW: {{ read_bug_report.output }}"
    depends_on: ["read_bug_report"]
    
  - id: "find_similar_bugs"
    type: "agent"
    goal_template: "Search memory for similar past bugs related to: {{ issue_title }}"
    depends_on: ["read_bug_report"]
    
  - id: "assign_developer"
    type: "agent"
    goal_template: |
      Based on bug severity ({{ classify_severity.output }}) 
      and similar past bugs ({{ find_similar_bugs.output }}),
      recommend an assignee and provide triage notes.
    depends_on: ["classify_severity", "find_similar_bugs"]
    
  - id: "notify_team"
    type: "human_gate"
    message: "Bug triage completed. Recommendation: {{ assign_developer.output }}"
    approvers: ["oncall@team.com"]
    depends_on: ["assign_developer"]
```

---

## 7. Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|------|-----------|--------|------------|
| DAG deadlock (circular dependency) | Low | Critical | Topological sort fails; validate at definition time |
| Parallel step resource contention | Medium | Medium | Max concurrency limit; per-step timeout |
| Human gate never resolves | Medium | Medium | Auto-timeout (1h default); notification escalation |
| Cron drift over long periods | Low | Low | Use `croniter` library; next_run always recomputed |
| Workflow state corruption on crash | Medium | High | Snapshot state after each step; recovery on restart |

---

## 8. Acceptance Criteria

### DAG Correctness
- [ ] **AC-5.1**: Workflow with steps A→B, A→C, B→D, C→D: D correctly waits for both B and C; A executes first; topological sort produces valid ordering
- [ ] **AC-5.2**: Circular dependency (A→B, B→C, C→A): rejected at definition-validation time with clear error "Cycle detected: A→B→C→A"
- [ ] **AC-5.3**: Workflow with 50 steps and complex dependencies: topological sort completes in under 10ms

### Step Execution
- [ ] **AC-5.4**: AGENT step: invokes Phase 3 agent with goal_template rendered from context variables (Jinja2); agent result stored in `ctx.step_results`
- [ ] **AC-5.5**: TOOL step: invokes Phase 2 tool with args; result stored correctly
- [ ] **AC-5.6**: CONDITION step with `condition="{{ score > 0.8 }}"`: score=0.9 takes true_branch; score=0.5 takes false_branch
- [ ] **AC-5.7**: PARALLEL step with 3 branches: all 3 execute concurrently (asyncio.gather); total time ≈ max(branch_times), not sum
- [ ] **AC-5.8**: HUMAN_GATE step: workflow pauses at gate, emits notification; resumes when approval signal received within 1h timeout
- [ ] **AC-5.9**: TRANSFORM step with `transform_fn="lambda ctx: {'total': sum(ctx['results'])}"`: executes Python expression in sandboxed context
- [ ] **AC-5.10**: SLEEP step with `sleep_seconds=2.0`: workflow pauses exactly 2.0s (±100ms) before continuing

### State Management
- [ ] **AC-5.11**: Workflow paused → `WorkflowContext` serialized to JSON → deserialized → resume from `current_step` — all variables, step_results, step_statuses preserved
- [ ] **AC-5.12**: Workflow killed mid-execution → on restart, reads last snapshot → resumes from last completed step (idempotent: re-executes incomplete step, skips completed)
- [ ] **AC-5.13**: Corrupted snapshot file → workflow starts fresh with warning log; does not crash

### Error Handling
- [ ] **AC-5.14**: `error_handling="fail"`: step fails → workflow immediately stops, status=FAILED, error field populated
- [ ] **AC-5.15**: `error_handling="continue"`: step fails → error logged to step_results, workflow continues to next dependent step
- [ ] **AC-5.16**: `error_handling="retry"` with `max_retries=3`: step retries up to 3 times with exponential backoff (1s, 2s, 4s); fails on 4th attempt

### Scheduler
- [ ] **AC-5.17**: Cron trigger `"0 9 * * 1"` (9 AM Monday): workflow fires at correct time, ≤ 1s drift from scheduled moment
- [ ] **AC-5.18**: Event trigger via `emit_event("deploy_complete")`: workflow listening for that event type starts within 1s of emit
- [ ] **AC-5.19**: Webhook listener POST to `/workflows/webhook/{workflow_id}`: triggers execution, returns `execution_id`
- [ ] **AC-5.20**: Queue manager: 5 workflows triggered simultaneously with `max_concurrency=2` → 2 execute immediately, 3 queued; next starts when one completes

### Execution Tracking
- [ ] **AC-5.21**: `WorkflowContext` records `started_at`, `completed_at`, per-step timestamps and durations — audit trail complete
- [ ] **AC-5.22**: `get_execution(execution_id)` returns full context with all step results, regardless of status (completed/failed/paused)

### Integration Handoff
- [ ] **AC-5.23**: Workflow AGENT step uses Phase 3 AgentRegistry and Phase 2 ToolRegistry — all injected via constructor
- [ ] **AC-5.24**: Workflow cross-step context sharing uses Phase 4 MemoryManager with `session_id` scoping

---

*End of Phase 5 PRD. Next: Phase 6 — Skills Library.*
