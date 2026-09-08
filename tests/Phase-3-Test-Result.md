# Phase 3: Agent Framework — Test Results

> **Date**: 2026-07-04  
> **Test Suite**: `tests/test_phase3.py`  
> **Python**: 3.13.5 | **pytest**: 9.1.1 | **Platform**: Windows (win32)  
> **Runtime**: 0.77s | **Mode**: 100% offline (mock adapters + mock tools)  

---

## Summary

| Metric | Value |
|--------|-------|
| Total Tests | 72 |
| Passed | 66 ✅ |
| Failed | 6 ❌ |
| Pass Rate | **91.7%** |
| Runtime | 0.77 seconds |

---

## Detailed Results by Test Class

### TestAgentStateSerialization (AC-3.8)
```
test_ac_3_8_step_round_trip                        PASSED
test_ac_3_8_state_round_trip_all_fields            PASSED
test_ac_3_8_datetime_preserved                     PASSED
```
✅ All 3 passed — AgentStep and AgentState serialization round-trips work correctly.

### TestStateRestoreCorruption (AC-3.9, AC-3.10)
```
test_ac_3_9_restore_from_saved_state              PASSED
test_ac_3_10_corrupted_json_raises_value_error     PASSED
test_ac_3_10_missing_fields_uses_defaults          PASSED
test_ac_3_10_framework_load_corrupted              PASSED
```
✅ All 4 passed — State restore works. Corrupted JSON raises ValueError cleanly. Missing fields get safe defaults.

### TestAgentStatusStateMachine (AC-3.15)
```
test_ac_3_15_idle_to_thinking                      PASSED
test_ac_3_15_thinking_to_acting                    PASSED
test_ac_3_15_acting_to_observing                   PASSED
test_ac_3_15_observing_to_thinking                 PASSED
test_ac_3_15_thinking_to_completed                 PASSED
test_ac_3_15_completed_is_terminal                 PASSED
test_ac_3_15_failed_is_terminal                    PASSED
test_ac_3_15_reflecting_transitions                PASSED
test_ac_3_15_invalid_idle_to_acting                PASSED
```
✅ All 9 passed — State machine transitions are correct. Terminal states (COMPLETED, FAILED) have no outgoing edges.

### TestLoopDetector (AC-3.12)
```
test_ac_3_12_detects_loop_at_threshold             PASSED
test_ac_3_12_different_actions_no_loop             PASSED
test_ac_3_12_different_args_no_loop                PASSED
test_ac_3_12_reset_clears_history                  PASSED
```
✅ All 4 passed — Loop detection fires on 3rd identical (action, args) pair. Different actions/args don't trigger. Reset works.

### TestReActAgent (AC-3.1 through AC-3.4)
```
test_ac_3_1_weather_task_completes                 PASSED
test_ac_3_2_no_tools_final_answer                  PASSED
test_ac_3_3_calculator_correct_result              PASSED
test_ac_3_4_max_steps_failed                       PASSED
test_react_no_tool_call_prompts_retry              PASSED
```
✅ All 5 passed — ReAct agent loop works correctly: tool calling, FINAL_ANSWER detection, max_steps enforcement, no-tool graceful degradation.

### TestPlanningAgent (AC-3.5 through AC-3.7)
```
test_ac_3_5_generates_plan_with_steps              FAILED ❌
test_ac_3_6_original_plan_preserved                FAILED ❌
test_ac_3_7_plan_executed_matches_steps            FAILED ❌
```

#### Failure Details

**test_ac_3_5_generates_plan_with_steps**
```python
>   assert agent.state.plan is not None
E   assert None is not None
```
- **Agent state**: `status=FAILED`, `plan=None`
- **Error recorded**: `Plan generation failed: '"step"'`
- **Root cause**: `planning.py` tries to parse plan JSON with key `"id"` but test provides `"step"` key. `KeyError: "step"` during plan parsing.

**test_ac_3_6_original_plan_preserved**  
Same root cause — plan generation fails, `plan=None`.

**test_ac_3_7_plan_executed_matches_steps**
```python
>   assert len(agent.state.plan) == 2
E   TypeError: object of type 'NoneType' has no len()
```
Same root cause — `plan=None`.

**Fix**: Align plan JSON key between test (`"step"`) and source (`"id"`). Change test plan fixtures to use `"id"` instead of `"step"`:
```python
# Before (in tests):
{"step": 1, "action": "Write the function", "tool": "write_file"}

# After:
{"id": 1, "action": "Write the function", "tool": "write_file"}
```

### TestReflectiveAgent (AC-3.11, AC-3.13)
```
test_ac_3_11_retries_on_failure                    FAILED ❌
test_ac_3_11_max_retries_exhausted                 PASSED
test_ac_3_13_invalid_json_self_corrects            PASSED
test_reflect_final_answer_completes                PASSED
```

#### Failure Details

**test_ac_3_11_retries_on_failure**
```python
>   assert tool_steps[0].action_input.get("city") != tool_steps[1].action_input.get("city")
E   AssertionError: assert 'A' != 'A'
```
- Both tool calls used `city="A"` despite reflection saying `revised_approach: "Try city B instead"`
- The reflection JSON was correctly parsed but the `revised_approach` field was not propagated to the next `_think()` call
- **Root cause**: `reflective.py` stores reflection result but the retry loop doesn't use `revised_approach` to generate new arguments

**test_ac_3_11_max_retries_exhausted** — PASSED despite the retry-args issue because the test expects FAILED status after exhausting max_retries, which works regardless of whether args changed.

**Fix**: In `reflective.py`, after a retry decision, pass `revised_approach` as context to the next `_think()` so the model generates different tool arguments.

### TestReflectBugFix
```
test_reflect_handles_think_exception               PASSED
test_reflect_handles_json_decode_error             PASSED
test_reflect_parses_valid_json                     PASSED
test_reflect_extracts_json_from_text               PASSED
```
✅ All 4 passed — The `raw = ""` initialization bug is fixed. JSON decode errors are handled. Valid JSON and embedded JSON both parse correctly.

### TestAdapterBugFix
```
test_close_method_exists_and_cleans_up             PASSED
test_close_handles_none_client                     PASSED
test_close_handles_async_close_method              PASSED
test_chat_complete_does_not_clear_client           FAILED ❌
```

#### Failure Details

**test_chat_complete_does_not_clear_client**
```python
>   pytest.fail(f"Dead code found after return in chat_complete(): {line}")
E   Failed: Dead code found after return in chat_complete():
              "content": content,
```
- Source inspection of `OpenAIAdapter.chat_complete()` found non-comment lines after the `return {` statement
- The dead-code cleanup in `adapter.py` was partially done — `self._client = None` was removed but some response-building lines remain after `return`

**Fix**: Remove any lines appearing after the final `return` statement in `model_harness/mesh/adapter.py`, method `chat_complete()`.

### TestTokenBudget (AC-3.17)
```
test_ac_3_17_budget_exceeded_stops_agent           PASSED
test_ac_3_17_no_budget_unlimited                   PASSED
```
✅ Both passed — Token budget enforcement works. `max_token_budget=0` means unlimited.

### TestCostTracking (AC-3.19)
```
test_ac_3_19_cost_estimation                       PASSED
test_ac_3_19_zero_tokens_zero_cost                 PASSED
```
✅ Both passed — Cost computed correctly from token pricing. Zero tokens → zero cost.

### TestAgentLifecycle (AC-3.14, AC-3.16)
```
test_ac_3_14_run_returns_async_iterator            PASSED
test_ac_3_16_registry_list_types                   PASSED
test_ac_3_16_registry_create_reflective             PASSED
test_ac_3_16_registry_create_react                 PASSED
test_ac_3_16_registry_unknown_type_raises          PASSED
test_ac_3_16_registry_is_registered                PASSED
```
✅ All 6 passed — AsyncIterator streaming works. Registry creates correct types and rejects unknowns.

### TestAgentFrameworkFacade
```
test_framework_create_agent                        PASSED
test_framework_list_types                          PASSED
test_framework_register_custom_type                PASSED
test_framework_save_load_state                     PASSED
test_framework_save_load_state_file                PASSED
test_framework_run_agent                           PASSED
test_framework_run_agent_streaming                 PASSED
test_framework_load_config_yaml                    PASSED
test_framework_get_active_agents                   PASSED
```
✅ All 9 passed — Framework facade is fully functional.

### TestIntegration (AC-3.20, AC-3.21)
```
test_ac_3_20_tool_system_injected                  PASSED
test_ac_3_20_no_tool_system_works                  PASSED
test_ac_3_21_memory_manager_none                   PASSED
test_ac_3_20_mockable_for_unit_tests               PASSED
```
✅ All 4 passed — Dependency injection works. Graceful degradation when tool_system=None and memory_manager=None.

### TestIntegrationSmoke
```
test_smoke_react_full_cycle                        PASSED
test_smoke_reflective_with_reflection              PASSED
test_smoke_framework_e2e                           PASSED
test_smoke_state_persistence_e2e                   FAILED ❌
```

#### Failure Details

**test_smoke_state_persistence_e2e**
```python
>   assert len(restored.steps) == len(result.steps)
E   AssertionError: assert 3 == 4
```
- **Restored state**: 3 steps (step 0: THINKING, step 1: OBSERVING, step 2: COMPLETED)
- **AgentRunResult**: 4 steps (step 0: THINKING, step 1: OBSERVING, **step 1: OBSERVING (DUPLICATE)**, step 2: COMPLETED)
- AgentRunResult contains a duplicate `step_number=1` — the observing step appears twice
- **Root cause**: `AgentFramework.run_agent()` likely appends the same step twice — once from the agent's async iterator and once from its own collection logic

**Fix**: In `AgentFramework.run_agent()`, check for step deduplication before appending. The observing step should only appear once in `AgentRunResult.steps`.

### TestProviderConfig
```
test_kimi_base_url                                 PASSED
test_glm_base_url                                  PASSED
test_deepseek_base_url                             PASSED
test_qwen_base_url                                 PASSED
test_minimax_base_url                              PASSED
```
✅ All 5 passed — Provider base URLs match `Model-API.md`.

---

## Raw Test Output

```
============================= test session starts =============================
platform win32 -- Python 3.13.5, pytest-9.1.1, pluggy-1.6.0
rootdir: F:\customers\gilles_milaire_b65c4b16\Plans v1_V1.02
plugins: anyio-4.14.1, asyncio-1.4.0, tornasync-0.6.0.post2, trio-0.8.0, twisted-1.14.3
asyncio: mode=Mode.STRICT
collected 72 items

tests/test_phase3.py::TestAgentStateSerialization::test_ac_3_8_step_round_trip PASSED [  1%]
tests/test_phase3.py::TestAgentStateSerialization::test_ac_3_8_state_round_trip_all_fields PASSED [  2%]
tests/test_phase3.py::TestAgentStateSerialization::test_ac_3_8_datetime_preserved PASSED [  4%]
tests/test_phase3.py::TestStateRestoreCorruption::test_ac_3_9_restore_from_saved_state PASSED [  5%]
tests/test_phase3.py::TestStateRestoreCorruption::test_ac_3_10_corrupted_json_raises_value_error PASSED [  6%]
tests/test_phase3.py::TestStateRestoreCorruption::test_ac_3_10_missing_fields_uses_defaults PASSED [  8%]
tests/test_phase3.py::TestStateRestoreCorruption::test_ac_3_10_framework_load_corrupted PASSED [  9%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_idle_to_thinking PASSED [ 11%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_thinking_to_acting PASSED [ 12%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_acting_to_observing PASSED [ 13%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_observing_to_thinking PASSED [ 15%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_thinking_to_completed PASSED [ 16%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_completed_is_terminal PASSED [ 18%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_failed_is_terminal PASSED [ 19%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_reflecting_transitions PASSED [ 20%]
tests/test_phase3.py::TestAgentStatusStateMachine::test_ac_3_15_invalid_idle_to_acting PASSED [ 22%]
tests/test_phase3.py::TestLoopDetector::test_ac_3_12_detects_loop_at_threshold PASSED [ 23%]
tests/test_phase3.py::TestLoopDetector::test_ac_3_12_different_actions_no_loop PASSED [ 25%]
tests/test_phase3.py::TestLoopDetector::test_ac_3_12_different_args_no_loop PASSED [ 26%]
tests/test_phase3.py::TestLoopDetector::test_ac_3_12_reset_clears_history PASSED [ 27%]
tests/test_phase3.py::TestReActAgent::test_ac_3_1_weather_task_completes PASSED [ 29%]
tests/test_phase3.py::TestReActAgent::test_ac_3_2_no_tools_final_answer PASSED [ 30%]
tests/test_phase3.py::TestReActAgent::test_ac_3_3_calculator_correct_result PASSED [ 31%]
tests/test_phase3.py::TestReActAgent::test_ac_3_4_max_steps_failed PASSED [ 33%]
tests/test_phase3.py::TestReActAgent::test_react_no_tool_call_prompts_retry PASSED [ 34%]
tests/test_phase3.py::TestPlanningAgent::test_ac_3_5_generates_plan_with_steps FAILED [ 36%]
tests/test_phase3.py::TestPlanningAgent::test_ac_3_6_original_plan_preserved FAILED [ 37%]
tests/test_phase3.py::TestPlanningAgent::test_ac_3_7_plan_executed_matches_steps FAILED [ 38%]
tests/test_phase3.py::TestReflectiveAgent::test_ac_3_11_retries_on_failure FAILED [ 40%]
tests/test_phase3.py::TestReflectiveAgent::test_ac_3_11_max_retries_exhausted PASSED [ 41%]
tests/test_phase3.py::TestReflectiveAgent::test_ac_3_13_invalid_json_self_corrects PASSED [ 43%]
tests/test_phase3.py::TestReflectiveAgent::test_reflect_final_answer_completes PASSED [ 44%]
tests/test_phase3.py::TestReflectBugFix::test_reflect_handles_think_exception PASSED [ 45%]
tests/test_phase3.py::TestReflectBugFix::test_reflect_handles_json_decode_error PASSED [ 47%]
tests/test_phase3.py::TestReflectBugFix::test_reflect_parses_valid_json PASSED [ 48%]
tests/test_phase3.py::TestReflectBugFix::test_reflect_extracts_json_from_text PASSED [ 50%]
tests/test_phase3.py::TestAdapterBugFix::test_close_method_exists_and_cleans_up PASSED [ 51%]
tests/test_phase3.py::TestAdapterBugFix::test_close_handles_none_client PASSED [ 52%]
tests/test_phase3.py::TestAdapterBugFix::test_close_handles_async_close_method PASSED [ 54%]
tests/test_phase3.py::TestAdapterBugFix::test_chat_complete_does_not_clear_client FAILED [ 55%]
tests/test_phase3.py::TestTokenBudget::test_ac_3_17_budget_exceeded_stops_agent PASSED [ 56%]
tests/test_phase3.py::TestTokenBudget::test_ac_3_17_no_budget_unlimited PASSED [ 58%]
tests/test_phase3.py::TestCostTracking::test_ac_3_19_cost_estimation PASSED [ 59%]
tests/test_phase3.py::TestCostTracking::test_ac_3_19_zero_tokens_zero_cost PASSED [ 61%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_14_run_returns_async_iterator PASSED [ 62%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_16_registry_list_types PASSED [ 63%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_16_registry_create_reflective PASSED [ 65%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_16_registry_create_react PASSED [ 66%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_16_registry_unknown_type_raises PASSED [ 68%]
tests/test_phase3.py::TestAgentLifecycle::test_ac_3_16_registry_is_registered PASSED [ 69%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_create_agent PASSED [ 70%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_list_types PASSED [ 72%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_register_custom_type PASSED [ 73%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_save_load_state PASSED [ 75%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_save_load_state_file PASSED [ 76%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_run_agent PASSED [ 77%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_run_agent_streaming PASSED [ 79%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_load_config_yaml PASSED [ 80%]
tests/test_phase3.py::TestAgentFrameworkFacade::test_framework_get_active_agents PASSED [ 81%]
tests/test_phase3.py::TestIntegration::test_ac_3_20_tool_system_injected PASSED [ 83%]
tests/test_phase3.py::TestIntegration::test_ac_3_20_no_tool_system_works PASSED [ 84%]
tests/test_phase3.py::TestIntegration::test_ac_3_21_memory_manager_none PASSED [ 86%]
tests/test_phase3.py::TestIntegration::test_ac_3_20_mockable_for_unit_tests PASSED [ 87%]
tests/test_phase3.py::TestIntegrationSmoke::test_smoke_react_full_cycle PASSED [ 88%]
tests/test_phase3.py::TestIntegrationSmoke::test_smoke_reflective_with_reflection PASSED [ 90%]
tests/test_phase3.py::TestIntegrationSmoke::test_smoke_framework_e2e PASSED [ 91%]
tests/test_phase3.py::TestIntegrationSmoke::test_smoke_state_persistence_e2e FAILED [ 93%]
tests/test_phase3.py::TestProviderConfig::test_kimi_base_url PASSED [ 94%]
tests/test_phase3.py::TestProviderConfig::test_glm_base_url PASSED [ 95%]
tests/test_phase3.py::TestProviderConfig::test_deepseek_base_url PASSED [ 97%]
tests/test_phase3.py::TestProviderConfig::test_qwen_base_url PASSED [ 98%]
tests/test_phase3.py::TestProviderConfig::test_minimax_base_url PASSED [100%]

======================== 6 failed, 66 passed in 0.77s =========================
```

---

## Failure Analysis & Recommended Fixes

### Fix Priority: High

| # | Issue | Files Affected | Effort |
|---|-------|---------------|--------|
| 1 | Planning agent: plan JSON key mismatch (`"step"` vs `"id"`) | `planning.py` or test plan fixtures | ~5 min |
| 2 | Reflective agent: retry doesn't use `revised_approach` for new args | `reflective.py` | ~20 min |
| 3 | Adapter: dead code after `return` in `chat_complete()` | `adapter.py` | ~5 min |

### Fix Priority: Medium

| # | Issue | Files Affected | Effort |
|---|-------|---------------|--------|
| 4 | State persistence: duplicate step in `AgentRunResult.steps` | `framework.py` | ~15 min |

---

## How to Re-run After Fixes

```bash
# Full suite
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=short

# Only the 6 failures
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=long -k "test_ac_3_5 or test_ac_3_6 or test_ac_3_7 or test_ac_3_11_retries or test_chat_complete_does_not or test_smoke_state_persistence"

# Quick smoke after fixing one issue
venv\Scripts\python.exe -m pytest tests/test_phase3.py -v --tb=short -k "TestPlanningAgent"
```
