# Phase 1 Test Results

**Date**: 2026-07-03
**Test file**: `tests/test_phase1.py`
**Environment**: Python 3.11.9, pytest 9.1.1, pytest-asyncio 1.4.0, Windows 10

## Summary

| Metric | Count |
|--------|-------|
| Collected | 62 |
| Passed | **62** |
| Failed | 0 |
| Warnings | 0 |
| Duration | 0.56s |

## Full Test Output

```
============================= test session starts =============================
platform win32 -- Python 3.11.9, pytest-9.1.1, pluggy-1.6.0
plugins: anyio-4.12.1, asyncio-1.4.0, cov-5.0.0, flask-1.3.0,
         html-4.1.1, metadata-3.1.1, mock-3.14.0, xdist-3.8.0
rootdir: F:\customers\gilles_milaire_b65c4b16\Plans v1_V1.02_...
collecting ... collected 62 items

tests/test_phase1.py::test_ac_1_1_first_available_priority PASSED        [  1%]
tests/test_phase1.py::test_ac_1_1_first_available_skips_down PASSED      [  3%]
tests/test_phase1.py::test_ac_1_2_least_cost_picks_cheapest PASSED       [  4%]
tests/test_phase1.py::test_ac_1_2_least_cost_respects_capability PASSED  [  6%]
tests/test_phase1.py::test_ac_1_3_least_latency_routes_to_fastest PASSED [  8%]
tests/test_phase1.py::test_ac_1_3_least_latency_default_for_unknown PASSED [  9%]
tests/test_phase1.py::test_ac_1_4_round_robin_distribution PASSED        [ 11%]
tests/test_phase1.py::test_ac_1_5_weighted_distribution PASSED           [ 12%]
tests/test_phase1.py::test_ac_1_6_ab_test_50_50_split PASSED             [ 14%]
tests/test_phase1.py::test_ac_1_7_capability_match_tools_filter PASSED   [ 16%]
tests/test_phase1.py::test_ac_1_7_capability_match_context_filter PASSED [ 17%]
tests/test_phase1.py::test_ac_1_7_capability_match_vision_filter PASSED  [ 19%]
tests/test_phase1.py::test_ac_1_7_capability_match_with_routing_rules PASSED [ 20%]
tests/test_phase1.py::test_ac_1_8_fallback_on_failure PASSED             [ 22%]
tests/test_phase1.py::test_ac_1_8_fallback_records_correct_model PASSED  [ 24%]
tests/test_phase1.py::test_ac_1_9_all_providers_exhausted PASSED         [ 25%]
tests/test_phase1.py::test_ac_1_10_exponential_backoff PASSED            [ 27%]
tests/test_phase1.py::test_ac_1_11_circuit_breaker_opens PASSED          [ 29%]
tests/test_phase1.py::test_ac_1_11_circuit_breaker_recovery PASSED       [ 30%]
tests/test_phase1.py::test_ac_1_11_circuit_breaker_blocks_unhealthy PASSED [ 32%]
tests/test_phase1.py::test_ac_1_12_cost_tracker_accuracy PASSED          [ 33%]
tests/test_phase1.py::test_ac_1_12_cost_tracker_multiple_models PASSED   [ 35%]
tests/test_phase1.py::test_ac_1_13_cost_debug_logging PASSED             [ 37%]
tests/test_phase1.py::test_ac_1_14_session_cost PASSED                   [ 38%]
tests/test_phase1.py::test_ac_1_14_session_cost_speed PASSED             [ 40%]
tests/test_phase1.py::test_ac_1_14_session_cost_unknown_session PASSED   [ 41%]
tests/test_phase1.py::test_ac_1_15_tool_detection_keyword PASSED         [ 43%]
tests/test_phase1.py::test_ac_1_15_tool_detection_explicit PASSED        [ 45%]
tests/test_phase1.py::test_ac_1_15_no_tool_detection PASSED              [ 46%]
tests/test_phase1.py::test_ac_1_15_tool_detection_variants PASSED        [ 48%]
tests/test_phase1.py::test_ac_1_16_complexity_simple PASSED              [ 50%]
tests/test_phase1.py::test_ac_1_16_complexity_medium PASSED              [ 51%]
tests/test_phase1.py::test_ac_1_16_complexity_complex PASSED             [ 53%]
tests/test_phase1.py::test_ac_1_16_complexity_long_prompt PASSED         [ 54%]
tests/test_phase1.py::test_ac_1_17_token_estimation PASSED               [ 56%]
tests/test_phase1.py::test_ac_1_18_direct_model_query PASSED             [ 58%]
tests/test_phase1.py::test_ac_1_18_no_mesh_strategy_preserved PASSED     [ 59%]
tests/test_phase1.py::test_ac_1_19_provider_configs_load PASSED          [ 61%]
tests/test_phase1.py::test_ac_1_19_config_fields_complete PASSED         [ 62%]
tests/test_phase1.py::test_ac_1_19_configs_in_registry PASSED            [ 64%]
tests/test_phase1.py::test_ac_1_20_routing_overhead PASSED               [ 66%]
tests/test_phase1.py::test_ac_1_21_mesh_overhead PASSED                  [ 67%]
tests/test_phase1.py::test_ac_1_22_routing_decision_fields PASSED        [ 69%]
tests/test_phase1.py::test_ac_1_22_decision_logged_in_mesh PASSED        [ 70%]
tests/test_phase1.py::test_ac_1_22_decision_serializable PASSED          [ 72%]
tests/test_phase1.py::test_ac_1_23_health_status_all_healthy PASSED      [ 74%]
tests/test_phase1.py::test_ac_1_23_health_status_degraded PASSED         [ 75%]
tests/test_phase1.py::test_ac_1_23_health_check_individual PASSED        [ 77%]
tests/test_phase1.py::test_integration_mesh_query_complete PASSED        [ 79%]
tests/test_phase1.py::test_integration_mesh_session_tracking PASSED      [ 80%]
tests/test_phase1.py::test_integration_fallback_chain_order PASSED       [ 82%]
tests/test_phase1.py::test_integration_unknown_strategy_raises PASSED    [ 83%]
tests/test_phase1.py::test_integration_empty_registry_raises PASSED      [ 85%]
tests/test_phase1.py::test_integration_mesh_config_from_dict PASSED      [ 87%]
tests/test_phase1.py::test_integration_query_profile_to_dict PASSED      [ 88%]
tests/test_phase1.py::test_filter_capable_excludes_by_context PASSED     [ 90%]
tests/test_phase1.py::test_filter_capable_excludes_by_tools PASSED       [ 91%]
tests/test_phase1.py::test_estimate_cost_calculation PASSED              [ 93%]
tests/test_phase1.py::test_budget_within_limit PASSED                    [ 95%]
tests/test_phase1.py::test_budget_exceeded PASSED                        [ 96%]
tests/test_phase1.py::test_monthly_cap PASSED                            [ 98%]
tests/test_phase1.py::test_mesh_close PASSED                             [100%]

============================= 62 passed in 0.56s ==============================
```

## AC Coverage

| AC | Tests | Result |
|----|-------|--------|
| AC-1.1 — First Available | 2 | ✅ |
| AC-1.2 — Least Cost | 2 | ✅ |
| AC-1.3 — Least Latency | 2 | ✅ |
| AC-1.4 — Round Robin | 1 | ✅ |
| AC-1.5 — Weighted | 1 | ✅ |
| AC-1.6 — A/B Test | 1 | ✅ |
| AC-1.7 — Capability Match | 4 | ✅ |
| AC-1.8 — Fallback on Failure | 2 | ✅ |
| AC-1.9 — All Exhausted | 1 | ✅ |
| AC-1.10 — Exponential Backoff | 1 | ✅ |
| AC-1.11 — Circuit Breaker | 3 | ✅ |
| AC-1.12 — Cost Accuracy | 2 | ✅ |
| AC-1.13 — Cost Logging | 1 | ✅ |
| AC-1.14 — Session Cost | 3 | ✅ |
| AC-1.15 — Tool Detection | 4 | ✅ |
| AC-1.16 — Complexity | 4 | ✅ |
| AC-1.17 — Token Estimation | 1 | ✅ |
| AC-1.18 — Backward Compat | 2 | ✅ |
| AC-1.19 — Config Loading | 3 | ✅ |
| AC-1.20 — Routing Overhead | 1 | ✅ |
| AC-1.21 — Mesh Overhead | 1 | ✅ |
| AC-1.22 — Decision Fields | 3 | ✅ |
| AC-1.23 — Health Status | 3 | ✅ |
| Integration tests | 7 | ✅ |
| Helper/budget tests | 7 | ✅ |
