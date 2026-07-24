# Model Harness — Current State & Remaining Work Report

**Date:** 2026-07-08 (updated 2026-07-24: M3/M4/M5 + P2 resolved)
**Scope:** `model_harness/` package (all 8 subsystems + core)
**Method:** Full source audit of every `.py` file across `core/`, `mesh/`, `tools/`, `agents/`, `memory/`, `workflow/`, `skills/`, `domains/`, `user_profiles/`. Findings verified directly against source by reading the cited lines.
**Test status at time of report:** **611 tests passing, 0 failing.**

---

## Status legend

- ✅ **Resolved** — was unfinished; now fixed and verified (regression-green).
- ⏸️ **Deferred** — intentionally postponed (Phase 6/7 scope, or pending an external decision).
- 🔴 **Open** — still unfinished; see detail.

---

## TL;DR

The codebase is **architecturally complete and operational** — all 8 subsystems are wired, the test suite passes, and the web app drives every capability (7 models stream, agents reason and use tools, memory recalls, skills run, domains detect). An audit found one real bug and a set of stubs/mocks/partials; **the headline items have now been resolved**:

- ✅ The workflow scheduler's background loop bug is fixed — **cron/interval/webhook triggers are now live**.
- ✅ Token accounting is real (**tiktoken**) instead of a chars-per-4 guess; agent token stats are populated.
- ✅ The `web_search` tool is a real **Tavily** integration (no longer canned text).
- ✅ The health-check bug is fixed (pings were all false failures) and the quota-burning idle ping loop is now opt-in; health tracks reactively from real queries.
- ✅ Dead-code items cleaned up.
- ⏸️ `WFStepType.SKILL` is guarded with a clear error and **deferred** pending a SkillDAG MCP server decision.
- ⏸️ Phase 6/7 capability (MCP client, preference-learning model, domain seeding) remains future work. **Vector-DB LTM is done (2026-07-24, P2).**

The remaining open items are mock/heuristic stand-ins and partial implementations that don't block the app's core function — they're the distance between "working" and "production-complete."

---

## ✅ Resolved in this pass

### B1 — Workflow scheduler `start()` loop is fixed
**`workflow/scheduler.py:191-210`**

Previously the trigger-evaluation block was dedented out of the `for schedule` loop, leaving `schedule` unbound (`NameError`) when no schedules existed and evaluating only one schedule per tick. **Fixed:** re-indented so the `enabled` filter and the trigger both run inside the loop. The web runtime now starts the scheduler (`start_scheduler=True`), so **cron, interval, and webhook triggers are active.**

### B1+ — `WFStepType.SKILL` guarded
**`workflow/executor.py:349-362`**

The SKILL step type is declared but has no handler. Previously it raised a confusing `ValueError: Unknown step type: skill`. **Fixed:** now raises a clear `NotImplementedError` explaining SKILL steps aren't implemented and pointing to AGENT/TOOL steps as alternatives. Full implementation (P1) is **deferred** pending a SkillDAG MCP server decision.

> **Update (2026-07-24): P1 resolved.** SKILL steps now execute through the skills subsystem — see P1 below.

### M1/M2 — Real token accounting
**`memory/dtos.py:164-200`** (central `estimate_tokens`), plus call sites in `mesh/mesh.py`, `agents/base.py`, `agents/framework.py`.

Previously every token count was a `len(text)//4` heuristic (±30%). **Fixed:** `estimate_tokens()` now uses **tiktoken (cl100k_base)** with a graceful chars/4 fallback when tiktoken isn't installed. Because the function is the single choke point used by STM, LTM, and the mesh, all subsystem token counts upgraded automatically. The agent path's `QueryResponse` no longer hardcodes `prompt: 0, completion: 0` — it decomposes the real total and flags `estimated=True` when it had to estimate. `tiktoken` added to `requirements.txt`.

### S1 — Real `web_search` tool
**`tools/builtin.py:243-305`**

Previously returned canned text ("Implementation pending Phase 7"). **Fixed:** now calls the **Tavily Search API** and returns formatted results (title, URL, content snippet) per query. Verified live. Requires `TAVILY_API_KEY` (now present in this project's `.env`); degrades to a clear "unavailable" message if the key is absent.

### B2 — Health-check loop bug + quota burn
**`mesh/health.py:249-266`** (`_ping`), **`mesh/mesh.py:210-226`** (`start_health_checks`), **`mesh/dtos.py`** (`MeshConfig`).

Two compounding issues:
1. **`_ping` awaited an async generator** (`_raw_query` is an async generator, not a coroutine), so *every* ping recorded a spurious failure regardless of provider state — circuit breakers climbed to hundreds of bogus failures and the Status tab falsely showed all models "down."
2. **The background loop pinged all 7 models every 60s by default** — ~10K API calls/day of "respond ok" prompts burning quota while idle, plus a WARNING log per failure per minute.

**Fixed:**
- `_ping` now **iterates** the async generator (`async for`) instead of awaiting it, so pings reflect real provider reachability.
- Proactive health checks are now **opt-in** via `MeshConfig.enable_proactive_health_checks` (default `False`). Both start paths (`start_health_checks()` and the lazy start on first query) respect the flag. The circuit breaker still tracks health **reactively** from real query traffic (`record_success`/`record_failure` fire on every actual request), so health state stays accurate without idle pings. Set the flag True only for proactive reachability checks (e.g. cold-start detection).

Verified: loop does not start by default (`_running: False`), and a real query correctly records reactive health (`state: closed`, `failure_count: 0`).

### ⚪ Dead-code cleanup
- **`workflow/system.py`** — removed the orphan `schedule = Schedule` assignment (was immediately overwritten).
- **`mesh/mesh.py`** — removed literal Python code that was stranded inside the `query()` docstring.
- **`memory/ltm.py`** — filled in the empty `Persistence:` docstring header with an accurate description of the JSON-lines-per-item storage.

---

## ✅ Resolved 2026-07-24 (M3/M4/M5 embeddings, P2 vector-DB LTM)

### M3/M5 — Real embeddings default + fail-loud degradation
**`memory/embeddings.py`**, **`core/config.py`**, **`factory.py`**, **`memory/manager.py`**

- The local sentence-transformers engine is now registered **only when the package is importable** (cheap `find_spec` gate, no torch import), so the fallback chain reflects reality. `sentence-transformers` stays an **optional extra** (documented in `requirements.txt`) — it is not installed in the venv and pulls ~2 GB of torch, so the pragmatic default is the **remote OpenAI-compatible embeddings endpoint**, now configurable via new `HarnessConfig.embedding_model` / `embedding_base_url` / `embedding_api_key_env` fields (YAML + `to_dict` supported) and wired in `factory._wire_memory`.
- **Fail loudly:** `EmbeddingProvider.degraded` (True when the hash-based `FallbackEmbeddingEngine` would serve) logs a clear WARNING at provider init, and `MemoryManager.stats()` now surfaces `embedding_degraded`, `embedding_provider`, and `ltm_vector_backend`. The factory also warns when memory starts in degraded mode. Domain detection inherits the fix automatically — the factory already injects the shared embedder into the DomainKit.

### M4 — Zero-vector pollution removed
**`memory/ltm.py`**

Items whose embedding fails (or which have no embedder) are now stored **without a vector** (`embedding=None`) instead of `[0.0] * dim`. They remain readable and keyword-searchable but are excluded from vector search and from both the in-memory and Chroma indices — no more zero-vector rows polluting similarity results.

### P2 — ChromaDB-backed LTM
**`memory/ltm.py`**, **`memory/mtm.py`**

- LTM now maintains a **ChromaDB persistent collection** (`<storage_path>/chroma`, cosine space) as a derived vector **index** when chromadb is importable (installed: 1.5.9) and an embedder is configured. Semantic search goes through Chroma ANN (`collection.query` with `where` metadata filters) instead of the O(n) Python cosine scan; `consolidate()` uses one nearest-neighbour query per item instead of the O(n²) pairwise scan.
- **Durability choice:** the per-item JSON files remain the canonical store (they hold full content + metadata); Chroma holds only vectors + filter metadata and re-syncs from JSON on startup. Falls back silently to the in-memory index when chromadb is missing or `use_vector_db=False`; the index is not opened without an embedder (no vectors to index — also avoids holding Windows file locks in embedder-less tests). `LTMStore.close()` releases the Chroma client.
- **MTM stays SQLite** but its semantic search now pre-filters in SQL: `embedding IS NOT NULL` + `ORDER BY timestamp DESC LIMIT semantic_candidate_limit` (new constructor arg, default 500), so it no longer loads all matching rows into Python.
- Tests: `tests/test_memory_embeddings_chroma.py` (22 tests — degraded flag/warning, zero-vector exclusion, chroma-absent fallback via import failure, Chroma-backed search/consolidate/resync guarded by `pytest.importorskip`, MTM candidate limit). Memory test subset: 46 passed.

---

## 🔴 Still open (mock / heuristic stand-ins)

These are intentional approximations, not bugs. They work but aren't model-accurate.

### ~~M3. `FallbackEmbeddingEngine` = hash-based pseudo-embeddings~~ ✅ Resolved 2026-07-24
**`memory/embeddings.py:165-201`** — the always-registered last-resort embedder builds vectors from `hashlib.md5`/`sha256` of words. Its own docstring: *"This is NOT a quality embedding."* Active whenever neither the local (sentence-transformers) nor remote (OpenAI) embedder is available. → See "Resolved 2026-07-24": local engine gated on importability, remote endpoint configurable, degradation now logged + exposed via stats.

### ~~M4. Zero-vector embeddings when no embedder configured~~ ✅ Resolved 2026-07-24
**`memory/ltm.py:127, 129`** — items stored with `[0.0] * dim` when embedding fails or no embedder is set. → Fixed: items are stored without a vector and excluded from vector search.

### ~~M5. Memory/domain semantic search degrades to keyword matching~~ ✅ Resolved 2026-07-24
- **`memory/ltm.py:189`** — LTM search falls back to substring match. → Now logged + flagged (`embedding_degraded` in stats); Chroma ANN search when an embedder is available.
- **`memory/mtm.py:192, 246`** — MTM search falls back to SQL `LIKE`. → Semantic path now SQL-pre-filters candidates (`LIMIT` + `embedding IS NOT NULL`).
- **`domains/detector.py:118-128, 196-228`** — domain detection is pure keyword-substring matching unless an embedder is injected (default: none injected → keyword-only). → The factory already injects the shared embedder into the DomainKit; degraded mode is now loud (WARNING + stats flag).

### M6. Preference "learning" is hand-written heuristics
**`user_profiles/preference_learner.py`** — no learned model; four static rules: response style by char-length cutoffs, temperature from hardcoded model-name sets, confidence as a fixed linear formula. `learn_preferences` is sync and **never auto-triggered** after `record_interaction`.

> **Resolved (2026-07-24).** (a) `record_interaction` now auto-triggers `learn_preferences` every `min_evidence`-th interaction (sync, cheap, failure-tolerant; explicit preferences never overridden). (b) The heuristic nature is now explicit in the module/class docstrings and in `UserProfiles.learn_preferences` — formally accepted as a documented approximation rather than replaced with an ML model. Tests: `TestAutoPreferenceLearning` in `tests/test_phase8.py`.

### M7. `file_organizer` skill is an empty skeleton
**`skills/catalog.py:255-283`** — the only built-in COMPOSITE skill has `sub_skills=[]` with the comment *"Empty sub_skills for testing — real workflow would list files, categorize, move."*

### M8. Built-in domains ship with no indexed knowledge
**`domains/knowledge_base.py:340-357`**, **`domains/system.py:243-268`** — KnowledgeBases are created empty and lazy. None of the 5 built-in domains seed any documents; RAG returns nothing until a user manually ingests files. Three of five domains (`devops`, `database`, `frontend`) also have `domain_skills=[]`.

> **Resolved (2026-07-24).** `domains/catalog.py` now ships `BUILTIN_DOMAIN_SEEDS` — one concise embedded reference doc per built-in domain (core concepts/commands/checklists). `DomainKit(seed_builtin_knowledge=True)` seeds each built-in KB on first creation when it's empty, via the new sync `KnowledgeBase.seed_documents()` (no embeddings; keyword retrieval works out of the box). Idempotent across restarts (seeding no-ops on a non-empty KB) and **off by default** to preserve prior empty-KB behavior. The empty `domain_skills=[]` on devops/database/frontend is unchanged (no matching built-in skills exist to reference). Tests: `TestBuiltinSeeding` in `tests/test_phase7.py`.

---

## ⏸️ Deferred (Phase 6/7 scope)

### ~~P1. `WFStepType.SKILL` full implementation~~ ✅ Resolved 2026-07-24
**`workflow/dtos.py:39`** (enum), **`executor.py:349-362`** (guarded), **`dtos.py:144-204`** (`skill_id`/`skill_params` fields declared but not serialized in `to_dict`/`from_dict`). → SKILL steps now execute via the Phase 6 skills subsystem: `WorkflowExecutor` gained an optional `skill_library` dependency (falling back to `harness.skill_library`, so the web runtime works unchanged) and a `_execute_skill_step` handler that Jinja2-renders `skill_params` against workflow variables and forwards the variables as skill context — same shape as the TOOL step handler. `WorkflowScheduler` passes `skill_library` through. The `skill_id`/`skill_params` serialization gap is fixed. Tests: `TestSkillSteps` in `tests/test_phase5.py`.

### ~~P2. LTM vector-DB backend~~ ✅ Resolved 2026-07-24
**`memory/ltm.py:7-15, 279, 290-291`** — in-memory + JSON-lines persistence; "Consolidation stub for future vector-DB migration." ChromaDB is already a dependency; the integration is the unbuilt part. → See "Resolved 2026-07-24": ChromaDB ANN index for search + consolidation, JSON files kept as canonical durability format, in-memory fallback when chromadb is absent.

### ~~P3. CONDITIONAL skill composition~~ ✅ Resolved 2026-07-24
**`skills/executor.py:426-454`** — `CompositionLogic.CONDITIONAL` is declared but the branch logs a warning and silently degrades to sequential. → `SkillDefinition` gained a serialized `condition` field; CONDITIONAL composition now evaluates it before each sub-skill (falsy → skipped and recorded in `sub_results`, truthy → runs with sequential output chaining). Conditions can reference `previous_output`/`input`, so they can stop a chain mid-way. Evaluation uses a new AST allow-list evaluator (`_eval_condition`, same pattern as the workflow executor's `_safe_eval` — no `eval()`), failing closed on unknown names or disallowed constructs. No condition declared → warns and runs sequentially as before. Tests: `TestConditionalComposition` in `tests/test_phase6.py`.

### ~~P4. `KnowledgeBase.refresh` doesn't handle directories~~ ✅ Resolved 2026-07-24
**`domains/knowledge_base.py:561-635`** — only processes `path.is_file()` entries; directory `source_paths` are silently skipped. → `refresh()` now expands directory entries recursively (`**/*`), filtered to `DocumentIngester.SUPPORTED_EXTENSIONS`, applying the same mtime-based incremental re-indexing per file. Tests: `TestRefreshDirectories` in `tests/test_phase7.py`.

### ~~P5. `ToolExecutor.max_memory_mb` never enforced~~ ✅ Resolved 2026-07-24
**`tools/executor.py:31-33, 41`** — stored but never read. Sandboxed execution has timeouts + rate-limits but no memory cap. → Enforced best-effort via stdlib `tracemalloc` (dependency-free, works on Windows where rlimits don't exist): peak Python allocation during each tool call is measured and the result fails with a clear "exceeded memory cap" error when over the limit. Documented caveats: tracemalloc is process-wide (concurrent threads are attributed to the running call) and native allocations are untracked; `max_memory_mb=0` disables the watch. Tests: `TestMemoryCap` in `tests/test_phase2.py`.

### ~~P6. `MemoryStore` ABC is missing consumed methods~~ ✅ Resolved 2026-07-24
**`memory/store_base.py`** declares only `write/read/search/update/delete/clear`, but `MemoryManager` consumes `count`/`size`/`get_context_window`. `stats()` silently returns `-1` for stores lacking these; `summarize_context` raises `AttributeError` if a non-STM store is passed as `stm`. → `MemoryStore` now declares `size`, `token_count`, `count` (properties returning `-1`) and `get_context_window()` (async, returns `""`) as non-abstract safe defaults. STM/MTM/LTM already override them with the same signatures; custom stores degrade gracefully instead of raising. Tests: `TestMemoryStoreDefaults` in `tests/test_phase4.py`.

### ~~P7. `Harness.initialize()` doesn't initialize modules~~ ✅ Resolved 2026-07-24
**`core/harness.py:92-96`** — only flips a flag; modules are left for lazy/manual init (the web runtime handles this). → `initialize()` now invokes the `initialize()` hook (sync or async) of every plugged-in module — e.g. `MemorySystems.initialize()`. Modules without a hook are skipped (lazy init keeps working), a failing hook is logged and skipped rather than aborting startup, and the call remains idempotent (hooks run once). Background loops (`start_scheduler` etc.) are deliberately not auto-started. Tests: `test_harness_initialize_*` in `tests/test_phase0.py`.

### S2/S3. MCP integration
- **`tools/system.py:143-156`** — `connect_mcp_server` is a logging no-op.
- **`skills/system.py:115-141`** — `install_skill` has no MCP wiring.
- **`domains/system.py:15-26`** — MCP Resource Server deployment documented but not implemented.

---

## ⚪ Remaining minor dead code (low-risk cleanup)

| Location | Item |
|---|---|
| `skills/registry.py:419-429` | `check_circular_dependency()` — zero callers |
| `skills/dtos.py:209` | `SkillDefinition.memory_importance_threshold` — set/serialized, never read |
| `skills/dtos.py:92-100` | `SkillTimeoutError` — defined/exported, never raised |
| `domains/dtos.py:119` | `DomainDefinition.ltm_importance_boost` — declared, never applied |
| `domains/prompt_library.py:265-292` | `build_rag_context()` — zero callers; orphaned `# Sanitize user query` comment |
| `domains/dtos.py:185-221` | `DomainConfig` DTO — not on the live domain-registration path |
| `tools/builtin.py` | `execute_python(..., timeout_sec=15)` parameter — dead within the function |
| `user_profiles/system.py:519` | Reaches into private `interaction_history._history` (no public accessor) |

---

## Files audited as CLEAN (no unfinished-work markers)

- `core/config.py`, `core/interfaces.py` (Protocol `...` bodies are correct by design)
- `mesh/adapter.py`, `mesh/health.py`, `mesh/cost_tracker.py`, `mesh/strategies.py`, `mesh/dtos.py`
- `tools/registry.py`, `tools/schema_gen.py`, `tools/versioning.py`, `tools/handler.py`, `tools/dtos.py`
- `agents/registry.py`, `agents/reflective.py`, `agents/dtos.py`
- `memory/system.py`, `memory/stm.py`, `memory/mtm.py`
- `workflow/dag.py`
- `domains/registry.py`, `domains/config_loader.py`
- `user_profiles/interaction_history.py`, `user_profiles/profile_store.py`, `user_profiles/dtos.py`

---

## Recommended next priority (open items)

For taking this from "working" to "production-complete," in order of impact:

1. ~~**M3/M4/M5 (embeddings)**~~ — ✅ Resolved 2026-07-24 (see "Resolved 2026-07-24").
2. ~~**P2 (LTM vector-DB)**~~ — ✅ Resolved 2026-07-24 (ChromaDB index; see "Resolved 2026-07-24").
3. ~~**M6 (preference learning)**~~ — ✅ Resolved 2026-07-24: formally accepted as documented heuristics (not an ML model) and auto-triggered after `record_interaction`.
4. ~~**M8 (domain knowledge seeding)**~~ — ✅ Resolved 2026-07-24: `BUILTIN_DOMAIN_SEEDS` + `DomainKit(seed_builtin_knowledge=True)`.
5. ~~**P1 (SKILL step type)**~~ — ✅ Resolved 2026-07-24: SKILL steps route through the Phase 6 SkillLibrary (independent of the SkillDAG MCP server decision).
6. **MCP integration (S2/S3)** — wire the MCP client for remote tool/skill/domain discovery.

The remaining dead-code items (⚪) are low-risk; clean up whenever the relevant file is touched.

---

## What works today (context for the gaps above)

So the open items are seen in proportion — these are verified working through the web app:
- **7 models** stream (Kimi ×2, GLM, DeepSeek ×2, Qwen, MiniMax) with real provider calls.
- **Agent mode** (react/planner/reflective) reasons over multiple steps, calls tools, and completes multi-file tasks in one run.
- **Tools** (read_file/write_file/list_files/execute_python/**web_search**) execute for real; write_file auto-confirms in the web flow.
- **Memory** remember/recall round-trips persist (SQLite MTM).
- **Skills** (code_review/summarizer/translator/etc.) run via real agent calls.
- **Domain detection** returns results (keyword-based; see M5).
- **Scheduled workflows** — cron/interval/webhook triggers now active (B1 fixed).
- **Token/cost stats** are real (tiktoken; M1/M2 fixed).
- **Health/circuit-breaker state** is accurate — tracked reactively from real queries; no more idle quota burn or false "all down" warnings (B2 fixed).
- **611 tests pass.**
