# Phase 5 — Workflow Engine & Scheduler: Test Suite & Validation Guide

> **Status**: Complete  
> **Test File**: `tests/test_phase5.py` (1,516 lines, 74 tests)  
> **Modules Under Test**: `model_harness/workflow/` (dtos.py, dag.py, executor.py, scheduler.py, system.py)  
> **PRD**: `guidance-library/Model-Harness_5-WORKFLOW-SCHEDULER.md`

---

## 1. Test Suite Overview

| Section | Class | Tests | Acceptance Criteria |
|---------|-------|-------|---------------------|
| DAG Correctness | `TestDAGCorrectness` | 7 | AC-5.1, AC-5.2, AC-5.3 |
| Step Execution | `TestStepExecution` | 11 | AC-5.4 – AC-5.10 |
| State Management | `TestStateManagement` | 4 | AC-5.11, AC-5.12, AC-5.13 |
| Error Handling | `TestErrorHandling` | 4 | AC-5.14, AC-5.15, AC-5.16 |
| Scheduler | `TestScheduler` | 7 | AC-5.17 – AC-5.20 |
| Execution Tracking | `TestExecutionTracking` | 3 | AC-5.21, AC-5.22 |
| Integration Handoff | `TestIntegrationHandoff` | 2 | AC-5.23, AC-5.24 |
| Facade (system.py) | `TestWorkflowSchedulerFacade` | 12 | Extended API coverage |
| DTOs | `TestDTOs` | 7 | Enum & serialization roundtrips |
| Output Mapping | `TestOutputMapping` | 8 | `$.output`, nested paths, templates |
| Complex Workflows | `TestComplexWorkflows` | 7 | Multi-step, diamond, edge cases |
| **Total** | | **74** | |

---

## 2. Prerequisites

```bash
# Activate virtual environment
venv\Scripts\activate          # Windows
source venv/bin/activate       # Linux/macOS

# Install test dependencies (if not already)
pip install pytest pytest-asyncio jinja2 pyflakes flake8
```

> **Note**: `croniter` is an optional dependency for cron expression parsing. The
> scheduler engine handles its absence gracefully via try/except. Tests that
> exercise cron matching use the interval-based path or mock the import.

---

## 3. Running the Tests

### Full Suite

```bash
python -m pytest tests/test_phase5.py -v --tb=short
```

### By Test Class

```bash
# DAG correctness only
python -m pytest tests/test_phase5.py::TestDAGCorrectness -v

# Step execution (all step types)
python -m pytest tests/test_phase5.py::TestStepExecution -v

# State management (serialization/recovery)
python -m pytest tests/test_phase5.py::TestStateManagement -v

# Error handling strategies
python -m pytest tests/test_phase5.py::TestErrorHandling -v

# Scheduler triggers
python -m pytest tests/test_phase5.py::TestScheduler -v

# Execution tracking & audit trail
python -m pytest tests/test_phase5.py::TestExecutionTracking -v

# Integration handoff (Phase 2/3/4)
python -m pytest tests/test_phase5.py::TestIntegrationHandoff -v

# Public facade (WorkflowScheduler)
python -m pytest tests/test_phase5.py::TestWorkflowSchedulerFacade -v

# DTOs & serialization
python -m pytest tests/test_phase5.py::TestDTOs -v

# Output mapping & template resolution
python -m pytest tests/test_phase5.py::TestOutputMapping -v

# Complex multi-step scenarios
python -m pytest tests/test_phase5.py::TestComplexWorkflows -v
```

### Single Test

```bash
# Diamond dependency ordering
python -m pytest tests/test_phase5.py::TestDAGCorrectness::test_ac5_1_diamond_dependency_ordering -v

# Human gate approval flow
python -m pytest tests/test_phase5.py::TestStepExecution::test_ac5_8_human_gate_approval -v

# Retry with exponential backoff
python -m pytest tests/test_phase5.py::TestErrorHandling::test_ac5_16_retry_strategy -v
```

### With Coverage (if pytest-cov installed)

```bash
python -m pytest tests/test_phase5.py -v \
  --cov=model_harness.workflow \
  --cov-report=term-missing
```

---

## 4. Syntax & Import Validation

```bash
# Flake8 (style + complexity)
flake8 model_harness/workflow --max-line-length=120
flake8 tests/test_phase5.py --max-line-length=120

# Pyflakes (logic errors, unused imports)
pyflakes model_harness/workflow
pyflakes tests/test_phase5.py
```

---

## 5. Test-to-AC Mapping

### DAG Correctness

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_1_diamond_dependency_ordering` | AC-5.1 | A→B, A→C, B→D, C→D: D waits for both B and C; correct level grouping |
| `test_ac5_2_circular_dependency_rejected` | AC-5.2 | A→B→C→A cycle rejected with clear `DAGError` |
| `test_ac5_3_large_dag_performance` | AC-5.3 | 50-step complex DAG sorts in < 10ms |
| `test_missing_dependency_raises` | — | Step referencing non-existent dep raises `DAGError[MISSING_DEPENDENCY]` |
| `test_dag_validate_combines_build_and_sort` | — | `DAGBuilder.validate()` convenience method works |
| `test_empty_workflow_dag` | — | Empty steps list produces empty DAG and empty levels |
| `test_independent_steps_same_level` | — | Steps with no dependencies are all in level 0 |

### Step Execution

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_4_agent_step` | AC-5.4 | AGENT step invokes agent with Jinja2-rendered goal_template; result stored in `ctx.step_results` |
| `test_ac5_5_tool_step` | AC-5.5 | TOOL step invokes tool with resolved args; result stored correctly |
| `test_ac5_6_condition_true_branch` | AC-5.6 | CONDITION with score=0.9 > 0.8 → `condition_result=True` |
| `test_ac5_6_condition_false_branch` | AC-5.6 | CONDITION with score=0.5 > 0.8 → `condition_result=False` |
| `test_ac5_7_parallel_branches_concurrent` | AC-5.7 | PARALLEL with 3 branches: all execute concurrently; total time ≈ max(branch_times) < sum |
| `test_ac5_8_human_gate_approval` | AC-5.8 | HUMAN_GATE pauses, resumes on approval; status="approved" |
| `test_ac5_8_human_gate_rejection` | AC-5.8 | HUMAN_GATE resumes on rejection; status="rejected" |
| `test_ac5_9_transform_step` | AC-5.9 | TRANSFORM executes Python expression in sandboxed context |
| `test_ac5_10_sleep_step` | AC-5.10 | SLEEP pauses for sleep_seconds ±100ms tolerance |
| `test_tool_step_without_tool_system_raises` | — | TOOL step without tool_system → workflow FAILED with descriptive error |
| `test_agent_step_without_agent_framework_raises` | — | AGENT step without agent_framework → workflow FAILED |

### State Management

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_11_serialization_roundtrip` | AC-5.11 | Context serialized → deserialized: all variables, step_results, step_statuses preserved |
| `test_ac5_12_crash_recovery` | AC-5.12 | Deserialized context preserves completion state and step statuses for recovery |
| `test_ac5_13_corrupted_snapshot_handling` | AC-5.13 | Corrupted JSON raises exception (not silent corruption) |
| `test_context_to_dict_from_dict_roundtrip` | — | `to_dict()` → `from_dict()` roundtrip preserves all fields |

### Error Handling

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_14_fail_strategy` | AC-5.14 | `error_handling="fail"`: step fails → workflow stops immediately, status=FAILED |
| `test_ac5_15_continue_strategy` | AC-5.15 | `error_handling="continue"`: step fails → error logged, workflow continues |
| `test_ac5_16_retry_strategy` | AC-5.16 | `max_retries=2`: retries with exponential backoff; succeeds on 3rd attempt (3 total) |
| `test_retry_exhaustion_fails` | — | When retries exhausted, step is marked failed |

### Scheduler

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_17_cron_trigger_evaluation` | AC-5.17 | `_should_run()` returns True/False correctly for interval-based triggers |
| `test_ac5_18_event_trigger` | AC-5.18 | Event trigger: `handle_event()` triggers matching workflows within test scope |
| `test_ac5_19_webhook_trigger` | AC-5.19 | Webhook POST triggers execution, returns context; unknown path returns None |
| `test_ac5_20_concurrency_limit` | AC-5.20 | `max_concurrency` is tracked; all independent steps complete |
| `test_schedule_persistence_roundtrip` | — | Schedule persisted to JSON and loaded by new engine instance |
| `test_schedule_removal` | — | Removing schedule deletes from memory and disk |
| `test_schedule_removal_nonexistent` | — | Removing non-existent schedule returns False |

### Execution Tracking

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_21_step_timings` | AC-5.21 | `started_at`, `completed_at`, per-step durations recorded |
| `test_ac5_22_get_execution_full_context` | AC-5.22 | `get_execution()` returns full context with all step results |
| `test_list_executions` | — | `list_executions()` returns all execution IDs |

### Integration Handoff

| Test Method | AC | What It Validates |
|-------------|-----|-------------------|
| `test_ac5_23_agent_tool_integration` | AC-5.23 | Workflow uses injected agent_framework (Phase 3) and tool_system (Phase 2) |
| `test_ac5_24_memory_integration` | AC-5.24 | Cross-step context sharing stores results in memory_manager with session_id scoping |

### Facade Tests

| Test Method | What It Validates |
|-------------|-------------------|
| `test_facade_execute` | `WorkflowScheduler.execute()` runs workflow, returns dict |
| `test_facade_schedule_workflow` | `WorkflowScheduler.schedule()` creates cron schedule |
| `test_facade_cancel_schedule` | `WorkflowScheduler.cancel()` removes schedule |
| `test_facade_validate_workflow` | `WorkflowScheduler.validate_workflow()` checks DAG structure |
| `test_facade_validate_workflow_cycle` | `validate_workflow()` raises `DAGError` on cycle |
| `test_facade_pause_resume` | `pause_workflow()` / `resume_workflow()` delegate to executor |
| `test_facade_get_execution` | `get_execution()` returns full context |
| `test_facade_get_step_timings` | `get_step_timings()` returns timing data |
| `test_facade_handle_webhook` | `handle_webhook()` triggers execution via webhook route |
| `test_facade_handle_event` | `handle_event()` triggers matching workflows |
| `test_facade_serialize_deserialize` | Context serialization/deserialization roundtrip |
| `test_facade_coerce_workflow_from_dict` | `_coerce_workflow()` accepts dict input |
| `test_facade_add_interval_schedule` | `add_interval_schedule()` creates interval schedule |

### DTO Tests

| Test Method | What It Validates |
|-------------|-------------------|
| `test_wf_step_type_enum_values` | All 8 `WFStepType` values correct |
| `test_wf_step_from_string_type` | `WFStep` accepts string type → enum conversion |
| `test_workflow_status_enum_values` | All 5 `WorkflowStatus` values correct |
| `test_trigger_type_enum_values` | All 4 `TriggerType` values correct |
| `test_wf_step_to_dict_from_dict` | `WFStep` serialization roundtrip |
| `test_workflow_definition_to_dict_from_dict` | `WorkflowDefinition5` serialization roundtrip |
| `test_schedule_to_dict` | `Schedule` serialization to dict |
| `test_schedule_from_string_trigger_type` | `Schedule` accepts string trigger_type |

### Output Mapping & Templates

| Test Method | What It Validates |
|-------------|-------------------|
| `test_output_mapping_dot_path` | `$.output` extracts result["output"] |
| `test_output_mapping_nested_path` | `$.output.nested.deep` extracts nested values |
| `test_output_mapping_literal_value` | Non-`$` literal sets as-is |
| `test_template_resolution_jinja2` | Jinja2 `{{ name }}` resolves correctly |
| `test_template_resolution_no_template` | Empty template returns empty string |
| `test_safe_eval_numeric` | `_safe_eval` evaluates numeric strings |
| `test_safe_eval_boolean` | `_safe_eval` evaluates "True"/"False" |
| `test_safe_eval_expression` | `_safe_eval` evaluates expressions with safe builtins |

### Complex Workflows

| Test Method | What It Validates |
|-------------|-------------------|
| `test_multi_step_sequential_pipeline` | A→B→C→D sequential: all complete, output mapped |
| `test_diamond_with_agent_and_tool` | Diamond pattern mixing agents + tools + transform merge |
| `test_empty_workflow` | Empty workflow completes immediately |
| `test_workflow_with_initial_variables` | Initial variables available to all steps |
| `test_workflow_triggered_by` | `triggered_by` recorded in context |
| `test_get_pending_approvals_empty` | No gates → empty dict |
| `test_unknown_step_type_fails_gracefully` | Unknown step type → workflow FAILED (no crash) |

---

## 6. Mock Architecture

The test suite uses lightweight mock objects that satisfy the Protocol interfaces
from Phase 0 (`interfaces.py`). No real model API calls, tool executions, or
memory storage are performed.

| Mock | Implements | Role |
|------|-----------|------|
| `MockAgentFramework` | `IAgentFramework` (subset) | Returns canned agent results; tracks created agents |
| `MockAgent` | — | Minimal agent with `agent_type` and `state.steps` |
| `MockToolSystem` | `IToolSystem` (subset) | Returns configurable per-tool responses; tracks calls |
| `MockToolResult` | — | Tool result wrapper with `output`, `success`, `error` |
| `MockMemoryManager` | `IMemorySystems` (subset) | Stores `remember()` calls; returns empty `recall()` |
| `FailingToolSystem` | `MockToolSystem` | Always returns failed result |
| `ExceptionToolSystem` | `MockToolSystem` | Always raises `RuntimeError` |
| `RetryFailingToolSystem` | `MockToolSystem` | Fails N times then succeeds |

---

## 7. Helper Functions

| Helper | Purpose |
|--------|---------|
| `make_step(sid, step_type, depends_on, **kwargs)` | Build a `WFStep` with sensible defaults |
| `make_workflow(wf_id, steps, error_handling, **kwargs)` | Build a `WorkflowDefinition5` with defaults |

---

## 8. Architecture Validation: Monolith + MCP Satellites

> **Per `MCP-Arc.md` (Locked Architecture Decision)**:
> Phases 0–5 and 8 are in-process monolithic core. Phases 6 (Skills) and 7 (Domains)
> are MCP satellite servers.

### Checklist — No Contradiction with Locked Architecture

| Requirement | Status | Evidence |
|-------------|--------|----------|
| Phase 5 is in-process monolith | ✅ Pass | `WorkflowExecutor`, `WorkflowSchedulerEngine`, and `WorkflowScheduler` are pure Python classes with no network/IPC boundaries. All calls are in-process function invocations. |
| H5 depends on H3 (Agent) and H4 (Memory) | ✅ Pass | `WorkflowExecutor.__init__()` accepts `agent_framework` (Phase 3) and `memory_manager` (Phase 4) via DI. Test `test_ac5_23_agent_tool_integration` and `test_ac5_24_memory_integration` confirm these are injected Protocol interfaces, not MCP calls. |
| H5 shares state with H3/H4 | ✅ Pass | Agent step results flow into `WorkflowContext.variables` in-process. Memory is called via `await self.memory_manager.remember(...)` — a direct async call, not a JSON-over-network MCP call. |
| H5 does NOT use MCP for internal communication | ✅ Pass | Zero imports of `MCPConnection`, `mcp`, or `MCPServer` anywhere in `model_harness/workflow/`. The workflow module is entirely self-contained within the core monolith. |
| H2 (Tool System) acts as MCP client, not H5 | ✅ Pass | Workflow `TOOL` steps delegate to `self.tool_system.execute_tool()` — the Phase 2 interface. H5 never connects to MCP servers directly. MCP satellite tool discovery is H2's responsibility. |
| DI-based plug-and-play | ✅ Pass | `WorkflowExecutor` accepts all dependencies via constructor injection. `WorkflowScheduler` implements `IWorkflowScheduler` Protocol and plugs into `harness.use(scheduler)`. All cross-phase references use Protocol interfaces from `interfaces.py`. |
| No serialization of internal state across network | ✅ Pass | `WorkflowContext` serialization (`to_dict()`/`serialize()`) is for crash recovery (local disk), not network transport between services. |
| Human gate polling is in-process | ✅ Pass | The human-gate poll loop uses `asyncio.sleep(0.5)` and checks `self._pending_approvals` dict — no external service calls. Approval comes via `approve_step()` method on the executor. |

### Conclusion

**Zero contradictions detected.** The Phase 5 implementation fully conforms to the
locked "Single-Core + MCP Satellites" architecture:

- **Core stays in-process**: All workflow execution, state management, scheduling,
  and human-gate polling operate via in-process async function calls.
- **Cross-phase integration via DI**: Agent Framework (H3), Tool System (H2), and
  Memory Systems (H4) are injected as Protocol interfaces — not MCP services.
- **MCP is reserved for H6/H7**: The workflow module contains no MCP client or
  server code. MCP satellite tool discovery (H2 responsibility) remains outside
  Phase 5 scope.

---

## 9. Known Limitations

| Item | Status | Notes |
|------|--------|-------|
| `croniter` dependency | Optional | Scheduler falls back to interval-based evaluation if `croniter` is not installed. Cron AC-5.17 tested via interval path. |
| Human-gate timeout | 1 hour default | Tests override poll_interval to 0.5s for fast approval; production uses 5s |
| Sub-workflow step (SUB_WORKFLOW) | Minimal | Requires `harness` reference with `workflow_scheduler.get_workflow()`; no dedicated AC test |
| WorkflowContext deserialization into new executor | Partial | AC-5.12 tests context preservation; resume-from-deserialized-state is tested at data level, not re-execution |
| YAML workflow parser | Not implemented | `_yaml_to_workflow()` exists in PRD but implementation uses dict-based `from_dict()` parsing; YAML loading deferred to Phase 6+ integration |
| Max concurrency enforcement (semaphore) | Tracked, not enforced | `max_concurrency` is stored and tested at the data level; `asyncio.Semaphore` enforcement within a level is a future enhancement |

---

*End of Phase 5 Test Guide. See `Phase-5-Test-Result.md` for the latest run results.*
