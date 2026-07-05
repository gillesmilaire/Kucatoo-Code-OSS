# Phase 3: Agent Framework — Manual Test Guide

> **Test Suite**: `tests/test_phase3.py`  
> **Total Tests**: 72  
> **AC Coverage**: AC-3.1 through AC-3.21 + Bug Fix Verification + Provider Config  
> **Mock-Mode**: 100% offline — no API keys or network access required  

---

## 1. Quick Start — Run Commands

### Prerequisites

```bash
# Ensure virtual environment exists and dependencies are installed
venv\Scripts\python.exe -m pip install -r requirements.txt
```

If no `venv` exists yet:

```bash
python -m venv venv
venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Run the Full Test Suite

```bash
# From project root
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=short
```

### Run Specific Acceptance Criteria

```bash
# ReAct agent tests (AC-3.1 through AC-3.4)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestReActAgent" -v

# Planning agent tests (AC-3.5 through AC-3.7)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestPlanningAgent" -v

# Reflective agent tests (AC-3.11 through AC-3.13)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestReflectiveAgent" -v

# State serialization (AC-3.8 through AC-3.10)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestAgentStateSerialization or TestStateRestore" -v

# Status state machine (AC-3.15)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestAgentStatusStateMachine" -v

# Loop detection (AC-3.12)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestLoopDetector" -v

# Bug fix verification only
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "BugFix" -v

# Token budget + cost tracking (AC-3.17, AC-3.19)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestTokenBudget or TestCostTracking" -v

# Agent lifecycle + registry (AC-3.14, AC-3.16)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestAgentLifecycle" -v

# Framework facade
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestAgentFrameworkFacade" -v

# Integration + DI (AC-3.20, AC-3.21)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestIntegration" -v

# Smoke tests
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestIntegrationSmoke" -v

# Provider config validation
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "TestProviderConfig" -v
```

### Run with Extra Verbosity / Debug

```bash
# Show local variables on failure
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=long

# Stop on first failure
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=short -x

# Only the 6 known failures (for targeted debugging)
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=long -k "test_ac_3_5 or test_ac_3_6 or test_ac_3_7 or test_ac_3_11_retries or test_chat_complete_does_not or test_smoke_state_persistence"
```

---

## 2. Acceptance Criteria Coverage Map

### Legend
| Symbol | Meaning |
|--------|---------|
| ✅ | PASSING |
| ❌ | FAILING — needs fix |
| — | Not yet implemented |

### AC-3.1 through AC-3.4: ReAct Agent

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.1 | `test_ac_3_1_weather_task_completes` | ✅ | Agent calls `get_weather` → observes → COMPLETED, ≤3 reasoning steps |
| AC-3.2 | `test_ac_3_2_no_tools_final_answer` | ✅ | No tools available → FINAL_ANSWER, no hallucinated tool calls |
| AC-3.3 | `test_ac_3_3_calculator_correct_result` | ✅ | Calculator call → correct result (45) in observation |
| AC-3.4 | `test_ac_3_4_max_steps_failed` | ✅ | max_steps=3 without FINAL_ANSWER → FAILED |
| — | `test_react_no_tool_call_prompts_retry` | ✅ | When model doesn't call tools, agent prompts it to |

### AC-3.5 through AC-3.7: Planning Agent

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.5 | `test_ac_3_5_generates_plan_with_steps` | ❌ | Planner generates plan with ≥3 sub-tasks |
| AC-3.6 | `test_ac_3_6_original_plan_preserved` | ❌ | Original plan preserved in state.plan even on failure |
| AC-3.7 | `test_ac_3_7_plan_executed_matches_steps` | ❌ | Plan steps match execution trace |

> **Root cause for all 3 planning failures**: `planning.py` parses plan JSON using key `"id"` but the test provides plans with key `"step"`. Error: `Plan generation failed: '"step"'`. Fix: align key name in either the test or the source.

### AC-3.8 through AC-3.10: State Persistence

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.8 | `test_ac_3_8_step_round_trip` | ✅ | AgentStep to_dict/from_dict preserves all fields |
| AC-3.8 | `test_ac_3_8_state_round_trip_all_fields` | ✅ | Full AgentState round-trip with all fields populated |
| AC-3.8 | `test_ac_3_8_datetime_preserved` | ✅ | Datetime fields survive round-trip |
| AC-3.9 | `test_ac_3_9_restore_from_saved_state` | ✅ | Agent state restored from serialized JSON |
| AC-3.10 | `test_ac_3_10_corrupted_json_raises_value_error` | ✅ | Corrupted JSON → ValueError, no crash |
| AC-3.10 | `test_ac_3_10_missing_fields_uses_defaults` | ✅ | Missing fields use safe defaults |
| AC-3.10 | `test_ac_3_10_framework_load_corrupted` | ✅ | Framework.load_state_from_file raises on corruption |

### AC-3.11 through AC-3.13: Reflective Agent

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.11 | `test_ac_3_11_retries_on_failure` | ❌ | Tool error → agent retries with different args |
| AC-3.11 | `test_ac_3_11_max_retries_exhausted` | ✅ | max_retries exceeded → FAILED |
| AC-3.13 | `test_ac_3_13_invalid_json_self_corrects` | ✅ | Invalid JSON for tool call → self-corrects, no crash |
| — | `test_reflect_final_answer_completes` | ✅ | Reflection + FINAL_ANSWER → COMPLETED |

> **Root cause for `test_ac_3_11_retries_on_failure`**: The reflective agent re-uses the original `action_input` (city="A") on retry instead of using the revised approach (city="B"). The reflection JSON says "Try city B instead" but the agent loop picks up `action_input` from the original tool call, not from `revised_approach`.

### AC-3.12: Loop Detection

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.12 | `test_ac_3_12_detects_loop_at_threshold` | ✅ | Same action+input ×3 → loop detected |
| AC-3.12 | `test_ac_3_12_different_actions_no_loop` | ✅ | Different actions don't trigger loop |
| AC-3.12 | `test_ac_3_12_different_args_no_loop` | ✅ | Same action, different args → no loop |
| AC-3.12 | `test_ac_3_12_reset_clears_history` | ✅ | Reset clears history |

### AC-3.14: AsyncIterator Streaming

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.14 | `test_ac_3_14_run_returns_async_iterator` | ✅ | run() yields AsyncIterator[AgentStep], steps incremental |

### AC-3.15: Agent Status State Machine

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.15 | `test_ac_3_15_idle_to_thinking` | ✅ | IDLE → THINKING valid |
| AC-3.15 | `test_ac_3_15_thinking_to_acting` | ✅ | THINKING → ACTING valid |
| AC-3.15 | `test_ac_3_15_acting_to_observing` | ✅ | ACTING → OBSERVING valid |
| AC-3.15 | `test_ac_3_15_observing_to_thinking` | ✅ | OBSERVING → THINKING valid |
| AC-3.15 | `test_ac_3_15_thinking_to_completed` | ✅ | THINKING → COMPLETED valid |
| AC-3.15 | `test_ac_3_15_completed_is_terminal` | ✅ | COMPLETED is terminal (no outgoing transitions) |
| AC-3.15 | `test_ac_3_15_failed_is_terminal` | ✅ | FAILED is terminal |
| AC-3.15 | `test_ac_3_15_reflecting_transitions` | ✅ | REFLECTING → THINKING/ACTING/COMPLETED/FAILED |
| AC-3.15 | `test_ac_3_15_invalid_idle_to_acting` | ✅ | IDLE → ACTING invalid |

### AC-3.16: Agent Registry

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.16 | `test_ac_3_16_registry_list_types` | ✅ | list_types returns react, planner, reflective |
| AC-3.16 | `test_ac_3_16_registry_create_reflective` | ✅ | Registry creates ReflectiveAgent |
| AC-3.16 | `test_ac_3_16_registry_create_react` | ✅ | Registry creates ReActAgent |
| AC-3.16 | `test_ac_3_16_registry_unknown_type_raises` | ✅ | Unknown type → KeyError |
| AC-3.16 | `test_ac_3_16_registry_is_registered` | ✅ | is_registered correct |

### AC-3.17: Token Budget & AC-3.19: Cost Tracking

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.17 | `test_ac_3_17_budget_exceeded_stops_agent` | ✅ | max_token_budget exceeded → FAILED, budget_exceeded=True |
| AC-3.17 | `test_ac_3_17_no_budget_unlimited` | ✅ | max_token_budget=0 → unlimited |
| AC-3.19 | `test_ac_3_19_cost_estimation` | ✅ | Cost correctly computed from tokens × pricing |
| AC-3.19 | `test_ac_3_19_zero_tokens_zero_cost` | ✅ | Zero tokens → zero cost |

### AC-3.20 & AC-3.21: Integration / DI

| AC ID | Test Method | Status | What It Validates |
|-------|------------|--------|-------------------|
| AC-3.20 | `test_ac_3_20_tool_system_injected` | ✅ | ToolSystem injectable via constructor |
| AC-3.20 | `test_ac_3_20_no_tool_system_works` | ✅ | Agent works without tool_system (graceful) |
| AC-3.20 | `test_ac_3_20_mockable_for_unit_tests` | ✅ | All deps mockable → DI works |
| AC-3.21 | `test_ac_3_21_memory_manager_none` | ✅ | memory_manager=None → graceful degradation |

### Bug Fix Verification

| Bug | Test Method | Status | What It Validates |
|-----|------------|--------|-------------------|
| reflective.py `raw` scope | `test_reflect_handles_think_exception` | ✅ | `_reflect` doesn't crash on `_think()` exception |
| reflective.py JSON parse | `test_reflect_handles_json_decode_error` | ✅ | Non-JSON reflection → fallback |
| reflective.py valid JSON | `test_reflect_parses_valid_json` | ✅ | Valid JSON parsed correctly |
| reflective.py embedded JSON | `test_reflect_extracts_json_from_text` | ✅ | JSON extracted from prose |
| adapter.py close() | `test_close_method_exists_and_cleans_up` | ✅ | close() sets _client=None |
| adapter.py close() | `test_close_handles_none_client` | ✅ | close() safe when _client already None |
| adapter.py close() | `test_close_handles_async_close_method` | ✅ | close() awaits async close |
| adapter.py dead code | `test_chat_complete_does_not_clear_client` | ❌ | No dead code after `return` in chat_complete() |

> **Root cause for `test_chat_complete_does_not_clear_client`**: Source inspection finds non-comment code after `return {` in `OpenAIAdapter.chat_complete()`. The dead-code cleanup was partially done — need to verify the actual source file.

### Framework Facade & Smoke Tests

| Test Method | Status | What It Validates |
|------------|--------|-------------------|
| `test_framework_create_agent` | ✅ | create_agent() returns correct type |
| `test_framework_list_types` | ✅ | list_agent_types() returns registered types |
| `test_framework_register_custom_type` | ✅ | Custom agent types can be registered |
| `test_framework_save_load_state` | ✅ | save_state/load_state round-trip |
| `test_framework_save_load_state_file` | ✅ | File-based save/load |
| `test_framework_run_agent` | ✅ | run_agent() → AgentRunResult |
| `test_framework_run_agent_streaming` | ✅ | run_agent_streaming() yields steps |
| `test_framework_load_config_yaml` | ✅ | YAML config parsing |
| `test_framework_get_active_agents` | ✅ | get_active_agents() returns dict |
| `test_smoke_react_full_cycle` | ✅ | Full ReAct: THINK→ACT→OBSERVE→COMPLETED |
| `test_smoke_reflective_with_reflection` | ✅ | Reflective with [Reflection:] annotation |
| `test_smoke_framework_e2e` | ✅ | Framework creates, runs, returns result |
| `test_smoke_state_persistence_e2e` | ❌ | Save state → restore → steps match |

> **Root cause for `test_smoke_state_persistence_e2e`**: `AgentRunResult.steps` contains 4 steps (with duplicate step_number=1) but `AgentState.steps` has 3 after restoration. The `AgentRunResult` duplicates the observing step. This is likely a bug in how `AgentFramework.run_agent()` collects steps — it may append both the interim yield and the final step.

### Provider Configuration

| Test Method | Status | What It Validates |
|------------|--------|-------------------|
| `test_kimi_base_url` | ✅ | Kimi → `https://api.moonshot.ai/v1` |
| `test_glm_base_url` | ✅ | GLM → `https://api.z.ai/api/coding/paas/v4` |
| `test_deepseek_base_url` | ✅ | DeepSeek → `https://api.deepseek.com` |
| `test_qwen_base_url` | ✅ | Qwen → `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| `test_minimax_base_url` | ✅ | MiniMax → `https://api.minimax.io/v1` |

---

## 3. How Mock-Mode Works

All 72 tests run **completely offline** using mock infrastructure defined at the top of `test_phase3.py`:

| Mock Class | Replaces | Purpose |
|-----------|----------|---------|
| `MockChatAdapter` | `OpenAIAdapter.chat_complete()` | Returns pre-programmed responses sequentially |
| `MockToolSystem` | `ToolSystem` | Registers mock tools with controllable behavior |
| `MockHarness` | `ModelHarness` | Provides config + registry + adapter lookup |
| `MockToolResult` | `ToolExecutionResult` | Simulates tool execution outcomes |

### How `MockChatAdapter` Works

```python
adapter = MockChatAdapter([
    # Response 1: Think + tool call
    _make_response(
        content="I need to check the weather in Paris.",
        tool_calls=[_make_tool_call("get_weather", {"city": "Paris"})],
    ),
    # Response 2: Final answer
    _make_response(content="FINAL_ANSWER: The weather is 22°C and sunny."),
])
mock_harness.set_adapter("test-model", adapter)
```

Each call to `chat_complete()` consumes the next response from the list. This lets tests precisely control the model's behavior without any API calls.

### Helper Functions

```python
# Build an OpenAI-format tool call
_make_tool_call(name="calculator", arguments={"expression": "7*8"}, call_id="call_1")

# Build a full chat response with optional content, tool_calls, token counts
_make_response(content="FINAL_ANSWER: done", tool_calls=[], prompt_tokens=50, completion_tokens=30)

# Run an async agent and collect all steps synchronously
steps = _collect_steps(lambda: agent.run("What is the weather?"))
```

---

## 4. Manual Testing Recipes

### Recipe 1: Create and Run a ReAct Agent (Offline)

```python
import asyncio
from tests.test_phase3 import MockHarness, MockToolSystem, MockChatAdapter, _make_response, _make_tool_call
from model_harness.agents.react import ReActAgent

# Set up mocks
harness = MockHarness(model_id="test-model")
harness.register_model("test-model")

ts = MockToolSystem()
ts.add_tool(
    name="calculator",
    func=lambda expression: eval(expression),
    description="Evaluate a math expression",
)

adapter = MockChatAdapter([
    _make_response(
        content="Let me calculate 5+3",
        tool_calls=[_make_tool_call("calculator", {"expression": "5+3"})],
    ),
    _make_response(content="FINAL_ANSWER: 5 + 3 = 8"),
])
harness.set_adapter("test-model", adapter)

# Create agent
agent = ReActAgent(harness, tool_system=ts, model_id="test-model", max_steps=5)

# Run
async def main():
    async for step in agent.run("What is 5+3?"):
        print(f"Step {step.step_number}: {step.status.value} - {step.thought or step.action}")

asyncio.run(main())
```

### Recipe 2: Test State Serialization Round-Trip

```python
from model_harness.agents.dtos import AgentState, AgentStep, AgentStatus

# Create state
state = AgentState(
    goal="Test goal",
    agent_type="react",
    steps=[
        AgentStep(step_number=1, thought="Step 1", status=AgentStatus.THINKING),
        AgentStep(step_number=2, action="tool_a", status=AgentStatus.COMPLETED),
    ],
    plan=["Do A", "Do B"],
    context={"key": "value"},
)

# Serialize
json_str = state.to_json()
print(f"Serialized: {len(json_str)} chars")

# Deserialize
restored = AgentState.from_json(json_str)
assert restored.goal == "Test goal"
assert len(restored.steps) == 2
assert restored.steps[0].thought == "Step 1"
print("Round-trip OK!")
```

### Recipe 3: Test Agent Status State Machine

```python
from model_harness.agents.dtos import AgentStatus

# Valid transitions
assert AgentStatus.is_valid_transition(AgentStatus.IDLE, AgentStatus.THINKING)
assert AgentStatus.is_valid_transition(AgentStatus.THINKING, AgentStatus.COMPLETED)

# Invalid transitions
assert not AgentStatus.is_valid_transition(AgentStatus.IDLE, AgentStatus.ACTING)
assert not AgentStatus.is_valid_transition(AgentStatus.COMPLETED, AgentStatus.THINKING)

# Terminal states
for target in AgentStatus:
    assert not AgentStatus.is_valid_transition(AgentStatus.COMPLETED, target)
    assert not AgentStatus.is_valid_transition(AgentStatus.FAILED, target)
```

### Recipe 4: Loop Detection

```python
from model_harness.agents.dtos import LoopDetector

detector = LoopDetector(threshold=3)

# Same action + same args three times → loop!
detector.observe("read_file", {"path": "/a.txt"})  # False
detector.observe("read_file", {"path": "/a.txt"})  # False
detector.observe("read_file", {"path": "/a.txt"})  # True — LOOP!

detector.reset()  # Clear history
detector.observe("read_file", {"path": "/a.txt"})  # False — fresh start
```

---

## 5. Known Issues & Debugging Guide

### Issue 1: Planning Agent Plan Parsing (3 failures)

**Symptom**: `Plan generation failed: '"step"'`

**Root Cause**: `planning.py` expects plan JSON with key `"id"` but tests provide `"step"`.

**Affected Tests**:
- `test_ac_3_5_generates_plan_with_steps`
- `test_ac_3_6_original_plan_preserved`
- `test_ac_3_7_plan_executed_matches_steps`

**Debug Commands**:
```bash
# Run with long traceback to see full parsing error
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "test_ac_3_5" -v --tb=long

# Quick Python debug
venv\Scripts\python.exe -c "
import json
plan = json.dumps([{'step': 1, 'action': 'Test'}])
print(repr(plan))
# Check what planning.py expects — look for 'id' vs 'step' key
"
```

**Fix Direction**: Either:
- (a) Update test plan JSON keys from `"step"` → `"id"` to match `planning.py`, OR
- (b) Update `planning.py` parser to accept `"step"` as an alias for `"id"`

### Issue 2: Reflective Agent Retry with Same Args

**Symptom**: `assert 'A' != 'A'` — both tool calls use city="A" instead of trying city="B"

**Root Cause**: The reflective agent re-uses `action_input` from the original tool call. The reflection JSON says "Try city B instead" in `revised_approach`, but the agent loop doesn't extract the new arguments from `revised_approach`.

**Affected Test**: `test_ac_3_11_retries_on_failure`

**Debug Commands**:
```bash
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "test_ac_3_11_retries" -v --tb=long
```

**Fix Direction**: In `reflective.py`, after reflection returns `revised_approach`, parse it to extract new tool arguments, or pass it to the next `_think()` call as context so the model generates new args.

### Issue 3: Adapter Dead Code

**Symptom**: `Dead code found after return in chat_complete()`

**Root Cause**: The `inspect.getsource()` check finds non-comment, non-empty lines after the `return {` statement in `OpenAIAdapter.chat_complete()`.

**Affected Test**: `test_chat_complete_does_not_clear_client`

**Debug Commands**:
```bash
# Inspect the actual source
venv\Scripts\python.exe -c "
import inspect
from model_harness.mesh.adapter import OpenAIAdapter
print(inspect.getsource(OpenAIAdapter.chat_complete))
"
```

**Fix Direction**: Remove any code appearing after the final `return` statement in `model_harness/mesh/adapter.py` `chat_complete()` method.

### Issue 4: State Persistence Step Count Mismatch

**Symptom**: `assert 3 == 4` — restored state has 3 steps but AgentRunResult has 4

**Root Cause**: `AgentRunResult.steps` contains a duplicate `step_number=1` (observing step appears twice). `AgentState.steps` only has 3 unique steps. This happens during `AgentFramework.run_agent()` which may double-yield the observing step.

**Affected Test**: `test_smoke_state_persistence_e2e`

**Debug Commands**:
```bash
venv\Scripts\python.exe -m pytest tests/test_phase3.py -k "test_smoke_state_persistence" -v --tb=long
```

**Fix Direction**: Check `AgentFramework.run_agent()` — it may be appending a step that was already collected from the agent's `run()` iterator. The observing step may be yielded twice: once from the agent loop and once from the framework wrapper.

---

## 6. Architecture Under Test

```
┌─────────────────────────────────────────────┐
│              AgentFramework                  │
│  create_agent()  run_agent()  save/load     │
├─────────────────────────────────────────────┤
│  AgentRegistry                               │
│  create()  list_types()  is_registered()     │
├──────────┬──────────┬───────────────────────┤
│ ReAct    │ Planning │ Reflective            │
│ Agent    │ Agent    │ Agent                 │
│          │          │  _reflect() loop      │
├──────────┴──────────┴───────────────────────┤
│              BaseAgent                       │
│  run()  _think()  _act()  _observe()        │
│  serialize_state()  _check_budget()         │
├─────────────────────────────────────────────┤
│              DTOs                            │
│  AgentState  AgentStep  AgentRunResult      │
│  AgentStatus  LoopDetector                  │
└─────────────────────────────────────────────┘
        │                │
   ┌────▼────┐    ┌──────▼──────┐
   │ Mock    │    │ MockTool    │
   │ Adapter │    │ System      │
   └─────────┘    └─────────────┘
```

---

## 7. Test Statistics Summary

| Category | Count | Pass | Fail | Pass Rate |
|----------|-------|------|------|-----------|
| State Serialization (AC-3.8–3.10) | 7 | 7 | 0 | 100% |
| Status State Machine (AC-3.15) | 9 | 9 | 0 | 100% |
| Loop Detection (AC-3.12) | 4 | 4 | 0 | 100% |
| ReAct Agent (AC-3.1–3.4) | 5 | 5 | 0 | 100% |
| Planning Agent (AC-3.5–3.7) | 3 | 0 | 3 | 0% |
| Reflective Agent (AC-3.11–3.13) | 4 | 3 | 1 | 75% |
| Bug Fix Verification | 8 | 7 | 1 | 87.5% |
| Token Budget + Cost (AC-3.17, 3.19) | 4 | 4 | 0 | 100% |
| Agent Lifecycle + Registry (AC-3.14, 3.16) | 6 | 6 | 0 | 100% |
| Framework Facade | 9 | 9 | 0 | 100% |
| Integration / DI (AC-3.20, 3.21) | 4 | 4 | 0 | 100% |
| Integration Smoke | 4 | 3 | 1 | 75% |
| Provider Config | 5 | 5 | 0 | 100% |
| **TOTAL** | **72** | **66** | **6** | **91.7%** |
