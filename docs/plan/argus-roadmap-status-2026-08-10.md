# Argus Roadmap — Implementation Status

**Date:** 2026-08-10
**Source analysis:** `docs/explore/Argus A General-Purpose Agentic Runtime-2608.05144v1-summary-v3.md` (roadmap table in §3.12)
**Test suite at time of writing:** 1876 passed, 1 skipped.

This doc tracks what from the Argus-paper recommendations has been implemented in
Kucatoo-Code, what remains, and the operational notes needed to pick the work up
after a break.

---

## Done

### P0 — quick wins (correctness & trust)
- **3.10 Reconciliation checks** — derived state vs canonical sources enforced by tests
  (`tests/test_wiki_reconciliation.py`; wiki `AUTO:` tables regenerated via
  `venv/Scripts/python.exe scripts/wiki_tables.py` — required after adding routes).
- **3.2 BLOCKED terminal state** — agents can decline to claim completion with an
  explicit evidence boundary (`model_harness/agents/react.py`, `reflective.py`,
  `_BLOCKED_RE`/`_extract_blocked` in `base.py`; `tests/test_blocked_state.py`).
- **3.7 Scope/exclusions in final answers** — Verified:/Not verified: close-out
  convention in the ReAct/Reflective system prompts.

### P1 — core mechanism
- **3.1 Mission contract** — every run builds a deterministic `MissionContract`
  (intent / objective / constraints / verification criteria / open questions) from
  goal + mode policy (`agents/dtos.py`, `base.py:_init_state`); injected into the
  system prompt as `=== Mission contract ===`; persisted in run state → traces.
- **3.4 Verification-gated admission** — memory items and skills carry an
  `admission` status (`committed` default; backward compatible). Candidates are
  invisible to recall/search/execute until committed. New routes:
  `GET /api/memory/candidates`, `POST /api/memory/commit`, `POST /api/skills/commit`.
  Agent episode memories are committed only when backed by tool evidence, else
  candidate (`base.py:_finalize_run_memory`). Tests: `tests/test_admission_gate.py`.
- **3.2 Verification guard (WRITE_TEST)** — a run that wrote files but never ran a
  verifier tool (`run_tests`, `run_python_script`, `validate_python_syntax`,
  `validate_code_quality`, `validate_runtime`) gets its FINAL_ANSWER rejected
  (2 nudges, then accept; `BLOCKED:` offered as the honest escape).
  Tests: `tests/test_verification_guard.py`.
- **3.2 Post-run independent review pass** — after a self-claimed completion, a
  fresh single-call reviewer (cheapest chat model or pinned) sees only the typed
  trace summary (never chain-of-thought) and returns `done | continue | blocked`
  with issues + next action. `model_harness/agents/review.py`; verdict lands in
  trace (`state.context.review`, `review_source: independent|self`), workspace
  stats, a `review` SSE event, and a colored badge in the Response header.
  **Fail-open**: a broken review can never fail a run. Tests: `tests/test_review_pass.py`.
  - **OFF by default.** Enable in `.env`:
    ```
    REVIEW_PASS_ENABLED=true
    # REVIEW_MODEL_ID=deepseek-v4-flash   # optional; default = cheapest chat model
    ```
  - "continue" verdicts are observational only (no auto-resume yet).

### P2 (pulled forward)
- **3.6 Dead-end log** — failed/blocked/max-steps runs append to
  `<workspace>/.kucatoo_deadends.jsonl` (cap 200, fail-open, never writes when the
  workspace root is only the cwd fallback). At run start, up to 3 keyword-matched
  dead ends are injected once per run (`=== Known dead ends ===`);
  `dead_ends_cited` / `dead_end_recorded` in the trace.
  `model_harness/agents/deadends.py`; tests: `tests/test_mission_deadends.py`.

---

## Remaining

### P2 — compounding
- **3.5 Campaign state + event tape** — per-workspace `CHECKPOINT.md`-style durable
  file (standing intent, current objective, constraints, verification criteria,
  open questions, evidence refs, next step), written at mission boundaries and read
  at startup so long work survives restarts. The append-only trace stays separate.
  *Most architecturally intrusive remaining item.*
- **3.9 Reuse deltas & retirement** — track per task-family tokens/time before vs
  after a skill/memory admission; auto-retire entries showing negative transfer
  over N matched tasks (observational, not causal — document as such). Makes the
  admission gate self-cleaning.

### P3 — scale
- **3.3 Adaptive review routing** — per-mission risk score (write tools used,
  confirmation-class tools, cost, tests skipped, files outside allowed dirs) →
  mandatory independent review above threshold, recorded self-review below.
  Drives the review pass built in P1.
- **3.8 Efficiency attribution** — tag step tokens (reasoning/action/verification/
  overhead), per-task density report on the cost dashboard, feed attribution into
  the mesh `least_cost` strategy.
- **3.11 Orchestrator as long-horizon executor** — promote `teams/` planner→coder→
  reviewer→tester to the default for long goals; treat `validation/` probes as
  external verifier evidence in the completion gate.

**Suggested order when resuming:** 3.5 campaign state → 3.9 reuse deltas → P3.
Alternatively: run the current build for a few days with `REVIEW_PASS_ENABLED=true`
and watch the admission-gate candidates queue before building more.

---

## Operational notes (not Argus, but part of the same sessions)

- **Token-plan quota**: `qwen3.7/3.8-max` still route via the Bailian Coding Plan
  endpoint (`BAILIAN_CODING_PLAN_API_KEY`); weekly quota resets **08-11 10:36 UTC**.
  `glm-5.2` (now z.ai + `GLM_API_KEY`) and `deepseek-v4-pro` (now api.deepseek.com +
  `DEEPSEEK_API_KEY`) were moved off the plan on 2026-08-10 — both verified live.
- **Possible future mesh feature**: automatic per-model failover — try token-plan
  first, on `insufficient_quota` retry the provider's native endpoint (plan-first
  economics with backup). Not implemented.
- **MiniMax Realtime STS** (persona voices mapped to MiniMax realtime voices,
  mirroring `model_harness/web/voice_ws_server.py`) is deferred until the Qwen
  quota reset — there is a one-shot reminder scheduled for 2026-08-11 09:03 local.
- **Server ops**: restart via `curl -s -X POST http://127.0.0.1:5001/server/restart`;
  template edits need a restart (Jinja cached, debug=False); CSS/JS are
  mtime-busted (hard refresh only). Tests:
  `venv/Scripts/python.exe -m pytest tests/ -q`; `node --check static/js/app.js`.
- **Known flake**: `tests/test_memory_embeddings_chroma.py::TestMinSimilarityCutoff`
  occasionally fails under full-suite load; passes in isolation.
- **Test hygiene**: `tests/conftest.py` has an autouse fixture restoring the pinned
  workspace root after every test (prevents cross-test pollution; deliberately
  named `_conftest_restore_workspace_root` to avoid shadowing by test modules).
