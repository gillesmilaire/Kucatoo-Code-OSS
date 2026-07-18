# Model Harness — Current State & Remaining Work Report

**Date:** 2026-07-08 (updated)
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
- ⏸️ Phase 6/7 capability (vector-DB LTM, MCP client, preference-learning model, domain seeding) remains future work.

The remaining open items are mock/heuristic stand-ins and partial implementations that don't block the app's core function — they're the distance between "working" and "production-complete."

---

## ✅ Resolved in this pass

### B1 — Workflow scheduler `start()` loop is fixed
**`workflow/scheduler.py:191-210`**

Previously the trigger-evaluation block was dedented out of the `for schedule` loop, leaving `schedule` unbound (`NameError`) when no schedules existed and evaluating only one schedule per tick. **Fixed:** re-indented so the `enabled` filter and the trigger both run inside the loop. The web runtime now starts the scheduler (`start_scheduler=True`), so **cron, interval, and webhook triggers are active.**

### B1+ — `WFStepType.SKILL` guarded
**`workflow/executor.py:349-362`**

The SKILL step type is declared but has no handler. Previously it raised a confusing `ValueError: Unknown step type: skill`. **Fixed:** now raises a clear `NotImplementedError` explaining SKILL steps aren't implemented and pointing to AGENT/TOOL steps as alternatives. Full implementation (P1) is **deferred** pending a SkillDAG MCP server decision.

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

## 🔴 Still open (mock / heuristic stand-ins)

These are intentional approximations, not bugs. They work but aren't model-accurate.

### M3. `FallbackEmbeddingEngine` = hash-based pseudo-embeddings
**`memory/embeddings.py:165-201`** — the always-registered last-resort embedder builds vectors from `hashlib.md5`/`sha256` of words. Its own docstring: *"This is NOT a quality embedding."* Active whenever neither the local (sentence-transformers) nor remote (OpenAI) embedder is available.

### M4. Zero-vector embeddings when no embedder configured
**`memory/ltm.py:127, 129`** — items stored with `[0.0] * dim` when embedding fails or no embedder is set. Semantic recall then degrades to keyword matching (see M5).

### M5. Memory/domain semantic search degrades to keyword matching
- **`memory/ltm.py:189`** — LTM search falls back to substring match.
- **`memory/mtm.py:192, 246`** — MTM search falls back to SQL `LIKE`.
- **`domains/detector.py:118-128, 196-228`** — domain detection is pure keyword-substring matching unless an embedder is injected (default: none injected → keyword-only).

### M6. Preference "learning" is hand-written heuristics
**`user_profiles/preference_learner.py`** — no learned model; four static rules: response style by char-length cutoffs, temperature from hardcoded model-name sets, confidence as a fixed linear formula. `learn_preferences` is sync and **never auto-triggered** after `record_interaction`.

### M7. `file_organizer` skill is an empty skeleton
**`skills/catalog.py:255-283`** — the only built-in COMPOSITE skill has `sub_skills=[]` with the comment *"Empty sub_skills for testing — real workflow would list files, categorize, move."*

### M8. Built-in domains ship with no indexed knowledge
**`domains/knowledge_base.py:340-357`**, **`domains/system.py:243-268`** — KnowledgeBases are created empty and lazy. None of the 5 built-in domains seed any documents; RAG returns nothing until a user manually ingests files. Three of five domains (`devops`, `database`, `frontend`) also have `domain_skills=[]`.

---

## ⏸️ Deferred (Phase 6/7 scope)

### P1. `WFStepType.SKILL` full implementation
**`workflow/dtos.py:39`** (enum), **`executor.py:349-362`** (guarded), **`dtos.py:144-204`** (`skill_id`/`skill_params` fields declared but not serialized in `to_dict`/`from_dict`). Currently guarded with a clear `NotImplementedError`. Full implementation is **deferred** — a SkillDAG MCP server may be repurposed to back this step type.

### P2. LTM vector-DB backend
**`memory/ltm.py:7-15, 279, 290-291`** — in-memory + JSON-lines persistence; "Consolidation stub for future vector-DB migration." ChromaDB is already a dependency; the integration is the unbuilt part.

### P3. CONDITIONAL skill composition
**`skills/executor.py:426-454`** — `CompositionLogic.CONDITIONAL` is declared but the branch logs a warning and silently degrades to sequential.

### P4. `KnowledgeBase.refresh` doesn't handle directories
**`domains/knowledge_base.py:561-635`** — only processes `path.is_file()` entries; directory `source_paths` are silently skipped.

### P5. `ToolExecutor.max_memory_mb` never enforced
**`tools/executor.py:31-33, 41`** — stored but never read. Sandboxed execution has timeouts + rate-limits but no memory cap.

### P6. `MemoryStore` ABC is missing consumed methods
**`memory/store_base.py`** declares only `write/read/search/update/delete/clear`, but `MemoryManager` consumes `count`/`size`/`get_context_window`. `stats()` silently returns `-1` for stores lacking these; `summarize_context` raises `AttributeError` if a non-STM store is passed as `stm`.

### P7. `Harness.initialize()` doesn't initialize modules
**`core/harness.py:92-96`** — only flips a flag; modules are left for lazy/manual init (the web runtime handles this).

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

1. **M3/M4/M5 (embeddings)** — make the local embedder (sentence-transformers) the default so memory/domain work semantically out of the box. Unblocks real semantic recall and domain detection.
2. **P2 (LTM vector-DB)** — migrate from JSON-lines to ChromaDB (already a dependency; integration is the unbuilt part).
3. **M6 (preference learning)** — replace heuristics with a real model, or formally accept and document the approximation.
4. **M8 (domain knowledge seeding)** — seed each built-in domain with reference docs so RAG returns something by default.
5. **P1 (SKILL step type)** — revisit once the SkillDAG MCP server decision is made.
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
