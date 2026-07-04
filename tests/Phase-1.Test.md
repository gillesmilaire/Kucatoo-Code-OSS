# Phase 1: Provider Mesh & Routing — Test Guide

> **Module**: `model_harness` — `ProviderMesh`, routing strategies, health, cost tracking  
> **Test file**: `tests/test_phase1.py`  
> **AC coverage**: 23 acceptance criteria (AC-1.1–AC-1.23) from [`guidance-library/Model-Harness_1-PROVIDER-MESH.md`](../guidance-library/Model-Harness_1-PROVIDER-MESH.md)  
> **Strategy**: Mock adapters — no real API calls, no API keys needed

---

## Quick Start

```bash
# From the project root:
cd "F:\customers\gilles_milaire_b65c4b16\Plans v1_V1.02_619b80ac-570b-4991-8809-1b47d5f68082"

# Run all Phase 1 tests (requires pytest + pytest-asyncio)
pytest tests/test_phase1.py -v --tb=short

# Run a single acceptance criterion
pytest tests/test_phase1.py::test_ac_1_1_first_available_priority -v

# Run all cost-tracking tests
pytest tests/test_phase1.py -v -k "cost"

# Run all strategy tests
pytest tests/test_phase1.py -v -k "strategy"
```

---

## Prerequisites

| Dependency | Install |
|------------|---------|
| Python 3.11+ | — |
| `pytest` | `pip install pytest` |
| `pytest-asyncio` | `pip install pytest-asyncio` |
| `model_harness` package | Must be importable from project root |

The tests use **mock adapters** (`MockAdapter` / `MockHarness`) — no real API keys, no network calls. All strategy, fallback, cost, and health logic is exercised in isolation.

---

## Test Architecture

### Helpers (lines 70–168)

| Helper | Purpose |
|--------|---------|
| `MockHarness` | In-memory registry of `ProviderConfig` objects |
| `MockAdapter` | Fake adapter that yields `chunks` or raises `ConnectionError` if `should_fail=True` |
| `make_mesh(configs, config, adapter_map)` | Factory — creates a `ProviderMesh` wired with mock adapters; uses fast retry config (`max_retries=2, delay=1ms`) |
| `fast_mesh_config(**overrides)` | MeshConfig tuned for test speed |
| `make_config(model_id, *, cost_in, cost_out, ...)` | One-liner to create custom `ProviderConfig` for test scenarios |

### Control flow under test

```
query(prompt, strategy) → Mesh → strategy.select() → fallback chain → adapter.stream_completion()
                                     ↑                                 ↑
                              Mock in isolation              Mock adapter (succeed / fail)
```

---

## Acceptance Criteria & Test Cases

### AC-1.1 — First Available Strategy (lines 199–236)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_1_first_available_priority` | Strategy routes to the highest-priority healthy model | `decision.selected_model == "A"`, `"B"` in alternatives |
| `test_ac_1_1_first_available_skips_down` | When model A fails, fallback routes to B | Response contains `"B response"` |

### AC-1.2 — Least Cost Strategy (lines 239–272)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_2_least_cost_picks_cheapest` | Picks model with lowest `cost_per_1k_input + cost_per_1k_output` | Routes to `"cheap"` ($0.001) over `"expensive"` ($0.010) |
| `test_ac_1_2_least_cost_respects_capability` | Filters out models missing required capabilities before cost sort | Routes to `"expensive_tools"` even though `"cheap_no_tools"` is cheaper |

### AC-1.3 — Least Latency Strategy (lines 275–310)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_3_least_latency_routes_to_fastest` | Uses P50 latency from recorded observations | Routes to model A (200ms) over B (800ms), `estimated_latency_ms < 300` |
| `test_ac_1_3_least_latency_default_for_unknown` | Unknown models get default 1000ms | `estimated_latency_ms == 1000.0` |

### AC-1.4 — Round Robin Strategy (lines 313–339)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_4_round_robin_distribution` | 1000 requests across 4 models → each gets ~250 ±15% | Deviation < 15% per model |

### AC-1.5 — Weighted Strategy (lines 341–369)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_5_weighted_distribution` | Weights [A:70, B:20, C:10] → 10000 requests match ±10% | A ~7000, B ~2000, C ~1000 |

### AC-1.6 — A/B Test Strategy (lines 373–401)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_6_ab_test_50_50_split` | 50/50 split across 1000 requests | Each variant within 6% of 500 |

### AC-1.7 — Capability Match Strategy (lines 404–470)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_7_capability_match_tools_filter` | `requires_tools=True` excludes non-tool models | Only `"with_tools"` in candidates |
| `test_ac_1_7_capability_match_context_filter` | 128K-token query excludes 32K-context models | Only `"large_ctx"` in candidates |
| `test_ac_1_7_capability_match_vision_filter` | `requires_vision=True` excludes text-only models | Only `"vision_capable"` selected |
| `test_ac_1_7_capability_match_with_routing_rules` | Routing rules route `complexity=complex` → pro model | `selected_model == "pro_model"` |

### AC-1.8 — Fallback on Provider Failure (lines 473–513)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_8_fallback_on_failure` | Provider A fails → fallback chain to B | Response contains `"B succeeded"` |
| `test_ac_1_8_fallback_records_correct_model` | After fallback, the successful model is tracked | `mesh._last_successful_model == "B"` |

### AC-1.9 — All Providers Exhausted (lines 516–539)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_9_all_providers_exhausted` | 3 providers all fail → `AllProvidersExhaustedError` | `exc.code == "ALL_PROVIDERS_EXHAUSTED"`, `models_tried == 3` |

### AC-1.10 — Exponential Backoff Retry (lines 542–568)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_10_exponential_backoff` | Model A retried 3× with backoff before fallback to B | `fail_adapter.call_count == 3`, `elapsed >= 0.03s`, B succeeds |

### AC-1.11 — Circuit Breaker (lines 572–647)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_11_circuit_breaker_opens` | 5 failures → circuit OPEN, requests blocked | `state == OPEN`, `allow_request() == False` |
| `test_ac_1_11_circuit_breaker_recovery` | After timeout → HALF_OPEN → successes → CLOSED | Full state transition cycle |
| `test_ac_1_11_circuit_breaker_blocks_unhealthy` | Unhealthy model excluded from routing | `decision.selected_model == "B"` |

### AC-1.12 — Cost Tracking Accuracy (lines 651–683)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_12_cost_tracker_accuracy` | 1000 input + 500 output tokens → correct USD cost | `cost ≈ $0.01` (within 1%) |
| `test_ac_1_12_cost_tracker_multiple_models` | Multiple models accumulate independently | `by_model["A"]` and `by_model["B"]` both present |

### AC-1.13 — Cost Debug Logging (lines 687–709)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_13_cost_debug_logging` | `CostTracker.record_usage()` logs at DEBUG level | Log message contains `model_id`, `prompt_tokens`, `completion_tokens` |

### AC-1.14 — Session Cost Queryable (lines 713–760)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_14_session_cost` | `get_session_cost("sess_123")` aggregates across models | Sum matches expected cost |
| `test_ac_1_14_session_cost_speed` | 100 records → `get_session_cost` completes < 10ms | `elapsed_ms < 10` |
| `test_ac_1_14_session_cost_unknown_session` | Unknown session → returns 0.0 | `== 0.0` |

### AC-1.15 — QueryProfile Tool Detection (lines 764–799)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_15_tool_detection_keyword` | `"call the weather API"` → `requires_tools=True` | Detected from keywords |
| `test_ac_1_15_tool_detection_explicit` | Explicit `tools=[...]` kwarg → `requires_tools=True` | Explicit flag honored |
| `test_ac_1_15_no_tool_detection` | `"What is the capital of France?"` → `False` | No false positives |
| `test_ac_1_15_tool_detection_variants` | Various tool phrases all detected | 4 phrases → all `True` |

### AC-1.16 — QueryProfile Complexity Classification (lines 802–834)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_16_complexity_simple` | `"hello"` → simple | `complexity == "simple"` |
| `test_ac_1_16_complexity_medium` | `"explain quantum computing"` → medium | `complexity == "medium"` |
| `test_ac_1_16_complexity_complex` | `"design a distributed system..."` → complex | `complexity == "complex"` |
| `test_ac_1_16_complexity_long_prompt` | >4000-token prompt → complex | `complexity == "complex"` |

### AC-1.17 — Token Estimation Accuracy (lines 839–860)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_17_token_estimation` | `estimated_tokens` matches `len(prompt) // 4` | Exact match for 4 prompt sizes |

### AC-1.18 — Backward Compatibility (lines 864–894)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_18_direct_model_query` | `mesh.query(..., model_id="X")` bypasses strategy | Response from the named model |
| `test_ac_1_18_no_mesh_strategy_preserved` | Explicit `model_id` overrides default strategy | Uses specified model, not cheapest |

### AC-1.19 — Provider Configs Load Correctly (lines 898–941)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_19_provider_configs_load` | `DEFAULT_PROVIDERS` contains 5+ models | `kimi-k2.7-code`, `deepseek-v4-pro`, etc. all present |
| `test_ac_1_19_config_fields_complete` | Every config has required fields | `api_base` starts with `https://`, costs > 0, context ≥ 32K |
| `test_ac_1_19_configs_in_registry` | Configs load into harness registry | All 5 models accessible by `model_id` |

### AC-1.20 — Routing Decision Overhead < 5ms (lines 945–970)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_20_routing_overhead` | 100 `select()` calls → average < 5ms | `avg_ms < 5`, `max_ms < 10` |

### AC-1.21 — ProviderMesh Overhead ≤ 10ms (lines 976–1002)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_21_mesh_overhead` | Mesh routing overhead ≤ 10ms vs direct call | `avg_overhead < 10ms` |

### AC-1.22 — RoutingDecision Fields (lines 1007–1068)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_22_routing_decision_fields` | `RoutingDecision` has all fields Phase 2 needs | `selected_model`, `strategy_used`, `alternatives`, `reason`, `estimated_cost`, `estimated_latency_ms` |
| `test_ac_1_22_decision_logged_in_mesh` | Decisions logged via `mesh.get_routing_decisions()` | ≥ 1 decision, correct model |
| `test_ac_1_22_decision_serializable` | `to_dict()` → JSON round-trips | Parsed JSON matches original |

### AC-1.23 — Health Status Queryable (lines 1072–1128)

| Test | What it checks | Expected result |
|------|---------------|----------------|
| `test_ac_1_23_health_status_all_healthy` | `mesh.health()` returns all models healthy | `"healthy"` for each |
| `test_ac_1_23_health_status_degraded` | HALF_OPEN → `"degraded"`, OPEN → `"down"` | Correct status mapping |
| `test_ac_1_23_health_check_individual` | Per-model `health_check()` returns bool | `True` (healthy) / `False` (unhealthy) |

---

## Integration Tests (lines 1135–1253)

| Test | What it checks |
|------|---------------|
| `test_integration_mesh_query_complete` | Full `query_complete()` → `QueryResponse` with tokens, cost, time |
| `test_integration_mesh_session_tracking` | 3 queries → 3 cost records, session cost > 0 |
| `test_integration_fallback_chain_order` | 3-model chain: primary→secondary→tertiary fallback |
| `test_integration_unknown_strategy_raises` | `"nonexistent"` strategy → `ValueError` |
| `test_integration_empty_registry_raises` | 0 models → `ValueError("No candidate")` |
| `test_integration_mesh_config_from_dict` | `MeshConfig.from_dict()` parses YAML-like config |
| `test_integration_query_profile_to_dict` | `QueryProfile.to_dict()` serializes correctly |

---

## Helper & Budget Tests (lines 1257–1343)

| Test | What it checks |
|------|---------------|
| `test_filter_capable_excludes_by_context` | `filter_capable` drops 8K-context model for 10K-token query |
| `test_filter_capable_excludes_by_tools` | `filter_capable` drops non-tool model when tools required |
| `test_estimate_cost_calculation` | `estimate_cost` = `input_cost + output_cost` |
| `test_budget_within_limit` | `within_budget("model_a")` returns True under limit |
| `test_budget_exceeded` | `within_budget("model_a")` returns False over limit |
| `test_monthly_cap` | `within_monthly_cap()` returns False when aggregate spend exceeds cap |
| `test_mesh_close` | `mesh.close()` clears adapters, stops health checker |

---

## Expected Results (Full Suite)

```
============================= test session starts =============================
tests/test_phase1.py .................................................. [100%]
====================== 47 passed, 5 warnings in ~8s ===========================
```

All 47 tests should pass with no failures. Warnings are expected (asyncio deprecation notices from test infrastructure).

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| `ModuleNotFoundError: model_harness` | Not in PYTHONPATH | `export PYTHONPATH="F:\...\Plans v1_V1.02_...:${PYTHONPATH}"` or run from project root |
| `pytest: command not found` | pytest not installed | `pip install pytest pytest-asyncio` |
| `asyncio` / event loop errors | Missing pytest-asyncio | `pip install pytest-asyncio` |
| `AssertionError: ... deviation > 15%` (round-robin) | Statistical fluke | Re-run; if persistent, check `RoundRobinStrategy` counter logic |
| `AssertionError` on cost calculations | Provider config costs don't match expected | Verify `PROVIDER_BASE_URLS` and cost fields in `config.py` match expectations |
| Test takes > 30s | Real adapter being used instead of mock | Ensure `make_mesh()` is patching `_get_adapter` |

---

## What Phase 1 Does Not Test

- **Real API calls** — all adapters are mocked
- **Streaming correctness** — mocks yield strings, not SSE events (Phase 2 scope)
- **Multi-modal / vision routing** — capability filter tested, but no real image inputs
- **Concurrent access** — tests are sequential; thread-safety of the mesh is untested
- **Persistence** — cost tracker is in-memory only; no DB round-trips
