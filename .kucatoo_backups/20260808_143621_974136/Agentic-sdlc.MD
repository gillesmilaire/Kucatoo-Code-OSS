# Agentic SDLC — Improvement Plan for Kucatoo Refactored

*Written 2026-07-24. Source: full codebase review of `F:\dev\Kucatoo\Refactored` plus the
Agentic SDLC curriculum at `d:/hermes-sites/AI-Curricullum/` (modules referenced as M1–M13).*

## Context & framing

Kucatoo Refactored is a Flask web console plus a reusable async agent harness
(`model_harness/`, ~32.6k LOC, 14 packages): provider mesh, tools, agents (ReAct,
Reflective, Planning), tiered memory, workflow DAG + scheduler, skills, domains/RAG,
user profiles, runtime validation, guards, LSP integration. 1013 collected tests.

Mapped against the Agentic SDLC curriculum:

- **Already present** — agent roles in embryo (ReAct/Reflective/Planning, M1.2), four
  permission modes as HITL checkpoints (M1.3), tool calling + sandboxed executor (M2.3),
  guard pipeline / circuit breaker / denylist (M2.6, M10), workflow DAG with approval
  gates (M2.5), runtime validation fix-loop (M6/M7 analogue).
- **Missing layer** — pipeline continuity (context compaction, cross-session memory),
  role-based multi-agent orchestration (planner/coder/reviewer/tester teams, M8), agent
  evaluation as a discipline (M12), and real semantic memory.

This plan is organized in priority tiers. Each item cites its source
(`Current-State-App.md`, `Plan-Context-And-Server-Controls.md`, `MCP-Arc.md`) or a
file:line anchor so it is directly executable.

---

## Tier 1 — Ready to run (approved designs exist)

1. **Context compaction in agent loops** — implement Phase D of
   `Plan-Context-And-Server-Controls.md`. Today agent message lists grow unboundedly
   until the hard budget stop (`agents/base.py` `_check_budget`); there is no
   `agents/compaction.py`. Add token-aware compaction: summarize older turns, preserve
   the system prompt + recent window + pending tool results, log compaction events.
2. **Prompt-cache observability** — implement Phase C of the same plan. Zero
   `cached_tokens` references exist today. Surface cache hit/miss in
   `mesh/cost_tracker.py` and the status dashboard so prompt-structure changes are
   measurable (ties to curriculum M8.6 cost management).
3. **Wire memory into agent loops** — `memory/` (STM/MTM/LTM, `summarize_context`) is
   built but agents never consult it. Read relevant LTM/MTM episodes at planning time
   and write outcomes back on success *and* failure — the episodic-memory pattern from
   curriculum topic 2.4. Also close the `MemoryStore` ABC gap (missing consumed
   methods, per `Current-State-App.md`).
   ✅ *Implemented 2026-07-24: agents recall relevant memories at run start
   (bounded block injected into the system context in `BaseAgent._think`, with a
   "recalled N memories" step notice) and persist a deterministic outcome episode on
   success and failure (fail-open) via `harness.memory_systems`; gated by
   `memory_recall_enabled` / `memory_write_enabled` / `memory_recall_top_k` in
   `AgentConfig`. The `MemoryStore` ABC gap remains open.*

## Tier 2 — High leverage

4. **Real embeddings by default** — `sentence-transformers` is not in
   `requirements.txt`, so semantic search silently degrades to the hash-based
   pseudo-embedder (`memory/embeddings.py`, self-described "NOT a quality embedding")
   and substring/`LIKE` fallbacks. Add it as an optional extra (or use a provider
   embedding endpoint through the mesh) and fail loudly when no real embedder is
   configured.
5. **ChromaDB-backed LTM** — ChromaDB is already a dependency but unused (P2 deferred).
   Replace the in-memory JSON-lines LTM (O(n) cosine per query, O(n²) `consolidate()`)
   and the MTM load-all-then-score-in-Python path (no LIMIT pre-filter).
6. **Web-layer auth + safe bind default** — no authentication anywhere and `HOST`
   defaults to `0.0.0.0` (`run_webapp.py:50`), exposing `/api/query`,
   `/api/tools/execute`, and `/api/server/stop` (which calls `os._exit(0)`,
   `web/routes.py:851-870`). Default `HOST` to `127.0.0.1`; add token auth on `/api/*`;
   make webhook HMAC mandatory for new schedules (currently opt-in,
   `workflow/scheduler.py:252-253`).
7. **Finish deferred subsystem items** (from `Current-State-App.md`):
   - Seed the built-in domains so domain RAG returns results instead of nothing.
   - Implement `WFStepType.SKILL` (currently raises `NotImplementedError`).
   - Enforce `ToolExecutor.max_memory_mb` (configured, never applied).
   - Replace the 4 static preference "learning" heuristics with real updates, or
     honestly rename the feature; fix CONDITIONAL skill composition silently degrading
     to sequential; make `Harness.initialize()` actually initialize; fix KB `refresh()`
     skipping directories.

## Tier 3 — Strategic / Agentic SDLC alignment

8. **MCP client implementation** — `MCP-Arc.md` locks an in-process-core + MCP-satellite
   architecture, but `tools/system.py:143-156` `connect_mcp_server` is a logging no-op
   (similar stubs in `skills/system.py:115-141`, `domains/system.py:15-26`). Implement
   a real MCP client to unlock the satellite architecture (curriculum M10.6 portability
   layer).
   **Done (2026-07-24):** MCP client implemented in `model_harness/mcp/` (stdio transport,
   registry bridge, skills/domains seams, config + offline tests).
9. **Role-based multi-agent orchestration** — build planner/coder/reviewer/tester team
   presets on top of the existing `agents/` + `workflow/` DAG with approval-gate steps
   as HITL checkpoints (curriculum M1.2, M8.1–8.3). The orchestrator should be thin:
   decompose → dispatch → gate → integrate, with retry/escalation policy.
   (2026-07-24: implemented — team presets live in `model_harness/teams/`.)
10. **Agent evaluation harness** — golden-task suites for the harness's own agents,
    trajectory evaluation (tool-call sequence grading, loop/thrash detection), and an
    LLM-as-judge gate runnable in CI before prompt/strategy changes (curriculum M12).
   (2026-07-24: implemented as `model_harness/evals/` — golden datasets, runner,
   trajectory grading, rubric judge, reports, `run_evals.py` CLI; offline demo via
   `run_evals.py --demo`, tests in `tests/test_evals.py`.)

## Tier 4 — Hygiene & engineering

11. **Repo cleanup** — remove scratch artifacts from root: `_debug_*.py`, `_fix_*.py`,
    `fix_docstring.py`, `test-1.py`, `test1.py`, `custard-pie-1.txt` (a pie recipe),
    `debug*.txt`, `analysis_report.txt`, `test_output.txt`, `requirements - Copy.txt`,
    legacy empty `prompts/ responses/ schedules/` dirs, and `.file_state_tracker.json`
    (foreign tooling state referencing another project). Commit the pending work
    (`server_manager.py`, `model_harness/skilldag/`, `tests/test_skilldag.py`, ~18
    modified files). Update the README test count (939 → 1013).
12. **Split god files** — `web/routes.py` (1345 LOC) into blueprints per domain;
    `workflow/executor.py` (993); `domains/knowledge_base.py` (891);
    `user_profiles/system.py` (778).
13. **Test-suite speed & CI** — full run exceeds 5 minutes (sleep-heavy). Mark
    slow/integration tests, add coverage config, and add a CI workflow so the eval
    gate (item 10) and regression suite run automatically. Reduce scheduler idle wake
    (1s tick regardless of schedules) and UI polling churn if profiling shows it matters.

---

## Execution notes

- Tiers are ordered by leverage-per-risk: Tier 1 items have approved designs and
  acceptance criteria already; Tier 4 item 11 (repo cleanup) is risk-free and can be
  done any time.
- Do not start Tier 3 item 9 (multi-agent teams) before Tier 1 items 1 and 3 — team
  orchestration without compaction and memory will hit the same context-exhaustion
  failure modes the curriculum warns about (topic 2.8).
