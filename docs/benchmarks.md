# Benchmarks — harness capacity tracking

Adopted from the deepseek-harness review (§3.4 of
`docs/plan/harness-architecture-opportunities-2026-08-15.md`): capacity
is a tracked number, not a surprise. Record a row after any change that
could affect loop capacity (agent-loop refactors, prompt-section
changes, runtime/loop restructuring).

## How to run

```
venv/Scripts/python.exe -m pytest tests/test_stress_concurrency.py -m stress -s
```

(The tier is deselected by default via `pytest.ini` `addopts`; CI runs
the default suite.)

## asyncio loop capacity — concurrent agent runs

Setup: fake adapters (no network), real ReAct loop, real prompt-section
pipeline, N concurrent runs on one loop. `wall` = total seconds for all
N runs; `avg/max run` = per-run latency.

| Date | Machine | N=1 wall | N=4 wall | N=8 wall | N=16 wall (avg/max run) | Notes |
|---|---|---|---|---|---|---|
| 2026-08-15 | dev PC (Windows, venv 3.13) | 0.41s | 0.28s | 0.64s | 1.30s (0.70/1.30) | Baseline after §2.2 Phase 1 + prompt-section pipeline |
| 2026-08-15 | dev PC (Windows, venv 3.13) | 0.39s | 0.28s | 0.51s | 1.07s (0.57/1.07) | After tool-schema caching (version-keyed registry caches): N=16 wall -18% - the predicted CPU lever |

### Findings (baseline)

- **Warm single-run cost ≈ 0.07s**, dominated by CPU-bound per-run
  setup: tool-schema enumeration (~50 tools), env recon, system-prompt
  assembly. The N=1 row (0.41s) additionally pays one-time caches
  (PROJECT_RULES load, tool descriptions).
- **Scaling is ~linear** (N=16 wall 1.30s ≈ 16 × 0.08s): the CPU-bound
  setup serializes on the loop via the GIL, but there is no collapse,
  deadlock, or lock convoy.
- The stress tier's gate asserts wall(N) < 2.5 × N × baseline — it
  fails only on superlinear degradation.
- **Implication for re-architecture decisions**: the single-loop ceiling
  under this workload is CPU (prompt/tool-schema setup), not I/O
  multiplexing — a loop pool would not help until per-run setup is
  cheaper (e.g. caching tool schemas per (registry, mode) instead of
  rebuilding per run). Measure again after any such change.
