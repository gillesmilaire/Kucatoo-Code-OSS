# Plan: Context Caching, Context Compaction, Server Control Buttons, "Write without test" Mode

Status: APPROVED (consulted 2026-07-20) — Phases A+B done; Phase C (cache
observability) implemented 2026-07-24; Phase D (compaction) implemented
2026-07-24
Date: 2026-07-20

## Decisions (from consultation)
1. Scope: implement Phase A (new mode) + Phase B (server controls) now; C+D later.
2. Compaction strategy (Phase D, later): model summary with deterministic truncation fallback.
3. Server controls: supervisor process on port 5001 with PID file.
4. Explicit Kimi context-cache API: deferred; Phase C = observability only.

## Findings (evidence-based)

### 1. Context caching — NOT implemented
- No `cached_tokens`, `cache_control`, `context_cache`, `prompt_cache`, or `ephemeral`
  anywhere in the repo.
- All LLM calls go through `model_harness/mesh/adapter.py`; request bodies are built at
  `adapter.py:312-344` (stream), `387-410` (complete), `516-571` (chat_complete).
  The only provider extension is `extra_body` (`_build_extra_body`, `adapter.py:109-129`).
- Usage parsing reads only `prompt_tokens`/`completion_tokens`
  (`adapter.py:417-419`, `594-597`) — DeepSeek/Kimi cache-hit fields are silently ignored.
- Note: DeepSeek/Kimi do provider-side prefix caching automatically, so some savings may
  already happen implicitly — but the app neither opts in explicitly nor observes it.

### 2. Context compaction — NOT wired in (machinery exists, orphaned)
- Agent loops append to `messages` unboundedly: `model_harness/agents/react.py:258-262,
  285-299, 362-375, 396-402`; `agents/reflective.py` is identical in shape.
- "Token budgets" are a hard stop, not compaction: `BaseAgent._check_budget`
  (`agents/base.py:581-592`) fails the run when the budget is exceeded.
- Existing but unused compaction machinery in the memory module:
  - `MemoryManager.summarize_context(max_tokens)` — `memory/manager.py:232-259`
  - `STMStore` token-budget eviction + `get_context_window` — `memory/stm.py:52-75, 166-185`
  - `LTMStore._summarize` (model-based) — `memory/ltm.py:257-280`
- Agents never touch the memory system; `summarize_context` is only called from tests.
- Mesh routing skips models whose `max_context_window` is too small
  (`mesh/strategies.py:57`) — oversized prompts cause fallback, not shrinking.
- Per-model context metadata: `core/config.py` — `ModelCapabilities.max_context_window:43`,
  `ProviderConfig.max_context_window:116`.

### 3. Server lifecycle — no management infrastructure exists
- `run_webapp.py:40-57` — Flask dev server, `app.run(host, port, threaded=True, debug=False)`.
  Defaults `0.0.0.0:5000` via `HOST`/`PORT` env. No waitress/gevent.
- `start.bat` / `start.sh` — venv activate + foreground `python run_webapp.py`.
  No PID file, no detach, no stop logic.
- No shutdown/stop/restart route in `model_harness/web/routes.py`.
- Only harness-internal teardown: `HarnessRuntime.shutdown()` (`web/runtime.py:129-139`),
  registered via `atexit` (`web/app.py:144-145`).

### 4. Agent modes — three modes, button group in header
- UI: `templates/index.html:47-62` — buttons `#agentModeExplore/Plan/Write`,
  `data-agent-mode="explore|plan|write_test"`.
- JS: `static/js/app.js` — `AGENT_MODES`/`AGENT_MODE_LABELS` (239-240), `setAgentMode`
  (242-253), auto-approve visibility gated on `write_test` (269-273), mode sent in
  `/api/query` body (706, 729-732), click binding (1323-1325).
- Backend: `agents/modes.py` — `AgentMode` enum (33-38), `ModePolicy` (41-58),
  `POLICIES` (61-101), `parse_mode` + aliases (104-128). `routes.py:257-259` calls
  `parse_mode` — no route change needed for a new mode.
- Enforcement: mode gate at `tools/executor.py:79-95` distinguishes only
  read-only vs full access; prompt addendum via `agents/base.py:139-147`.

---

## Proposed work

### Phase A — "Write without test" mode (smallest, independent)

1. `model_harness/agents/modes.py`
   - Add `WRITE_NO_TEST = "write_no_test"` to `AgentMode`.
   - Add `POLICIES[WRITE_NO_TEST]`: `allowed_read_only_only=False`,
     `requires_approval_for_writes=True`, addendum: "You may create and modify files
     directly. Do NOT run tests, validators, or build commands unless the user
     explicitly asks."
   - Add aliases in `parse_mode`: `"write_no_test"`, `"writenotest"`, `"write-no-test"`.
2. `templates/index.html:47-62` — add 4th button `#agentModeWriteNoTest`
   (`data-agent-mode="write_no_test"`, label "Write (no test)"), update group title.
3. `static/js/app.js` — add to `AGENT_MODES`, `AGENT_MODE_LABELS`, element refs (90-94),
   the `forEach` lists (245, 258), click binding (1323). Show the auto-approve checkbox
   for `write_no_test` too (269-273) and send `auto_confirm` for it (729-732) —
   same risk profile as `write_test`.
4. Enforcement: prompt-driven only (same tool permissions as `write_test`).
   Optionally, if stronger enforcement is wanted later, add a `skip_tests` flag to
   `ModePolicy` and gate test/execute tools in `tools/executor.py` — NOT in this phase.
5. Tests: extend `tests/test_modes.py` (parse aliases, policy matrix asserts every enum
   member has a policy, plumbing through `/api/query`).
6. Docs: `README.md:21`, `templates/help.html` mode descriptions.

### Phase B — Server control buttons (Stop / Start / Restart)

Constraint: Start and Restart must work when the Flask server is DOWN, so they cannot
be Flask routes on :5000. Proposed design: a tiny standalone supervisor process.

1. New `server_manager.py` (project root, stdlib only — `http.server`, `subprocess`):
   - Runs a small HTTP service on port 5001 (env `MANAGER_PORT`) with CORS enabled for
     the UI origin.
   - Maintains `data/server.pid` (PID + start timestamp + port).
   - Endpoints:
     - `POST /server/start` — if not running (stale PID check), spawn detached
       `venv` python `run_webapp.py` (`subprocess.Popen` with
       `creationflags=DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP` on Windows /
       `start_new_session=True` on POSIX), write PID file.
     - `POST /server/stop` — read PID file, terminate process tree (taskkill /T on
       Windows, SIGTERM then SIGKILL on POSIX), remove PID file.
     - `POST /server/restart` — stop (if running) then start. Works from any state.
     - `GET /server/status` — running/stopped + PID + uptime, for the UI indicator.
   - Liveness check: PID alive AND `http://127.0.0.1:5000/` (or a light endpoint)
     responds; stale PID files are cleaned up automatically.
2. Stop also exposed on the main app: `POST /api/server/stop` in `web/routes.py` —
   calls `runtime.shutdown()` then `os._exit(0)` after the response flushes
   (delayed thread). This gives a clean in-process shutdown path; the manager's stop
   is the fallback.
3. `start.bat` / `start.sh` — become wrappers: start `server_manager.py` detached if
   not already running, then delegate to it to start the web server. Keeps one obvious
   entry point and makes the supervisor available whenever the user launched the app
   the documented way.
4. UI (`templates/index.html` header, `static/js/app.js`):
   - Three buttons in `header-right`: Stop, Start, Restart + a status dot polled from
     `http://127.0.0.1:5001/server/status` every ~10s.
   - Stop/Restart call the manager on :5001 as well (uniform path; works whether :5000
     is up or down). The `/api/server/stop` route is a graceful-shutdown optimization.
   - Buttons show a confirmation prompt for Stop/Restart.
5. Tests: new `tests/test_server_manager.py` — PID-file lifecycle, stale-PID cleanup,
   status endpoint, start/stop/restart against a dummy sleeper process (not the real
   Flask app; suite stays offline).

### Phase C — Context caching (observability first, opt-in explicit cache later)

1. Usage parsing (`mesh/adapter.py:417-419`, `594-597`): additionally read
   `cached_tokens` (OpenAI/Moonshot shape `prompt_tokens_details.cached_tokens`) and
   DeepSeek's `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`. Store on the
   usage object returned to callers.
2. Surface cache-hit rate in `mesh/cost_tracker.py` (cache hits usually billed lower)
   and expose via the existing usage/cost API so the UI can show it.
3. Per-provider capability flag `supports_prompt_cache` in `core/config.py`
   (`ModelCapabilities`) so UI/telemetry only shows cache stats where meaningful.
4. (Optional, later) Explicit Kimi/Moonshot context-cache API for the stable system
   prompt + tool definitions prefix: create/reuse a cache, pass its id via
   `extra_body`. Defer until Phase C1-C3 prove value from automatic caching.
5. Tests: extend `tests/test_provider_parity.py` / adapter tests with usage payloads
   containing cache fields (offline, mocked responses).

### Phase D — Context compaction in the agent loop

1. New `model_harness/agents/compaction.py`:
   - `estimate_messages_tokens(messages)` — reuse `memory/dtos.py:estimate_tokens`.
   - `maybe_compact(messages, model_max_context, threshold=0.8, keep_recent=N)`:
     when estimated tokens exceed `threshold * max_context_window`, replace the oldest
     messages (after the system prompt) with a single summary message produced by a
     cheap configured model (fallback: deterministic truncation of tool outputs if no
     model available), keeping the most recent N exchanges verbatim.
2. Wire into `BaseAgent._think` (`agents/base.py:230`) — single choke point used by
   ReAct/Reflective/Planning, so all three agents get compaction at once.
3. Config: `AgentConfig` fields `compaction_enabled` (default True),
   `compaction_threshold` (0.8), `compaction_keep_recent` (e.g. 6),
   `compaction_model_id` (default: cheapest configured chat model);
   serialized in `agents/dtos.py:276-311`.
4. Use `ModelCapabilities.max_context_window` (`core/config.py:43`) of the model
   actually in use; unknown → no compaction.
5. Emit a compaction notice into the run's step log/SSE so the UI shows
   "context compacted (X tokens → Y tokens)".
6. The existing `MemoryManager.summarize_context` stays for workflows/skills; the
   agent compactor is deliberately separate (message-list shaped, not memory-store
   shaped). Optionally reuse `LTMStore._summarize`'s prompt style.
7. Tests: new `tests/test_compaction.py` — token estimation, threshold triggering,
   summary replacement preserves system prompt + recent messages, fallback truncation
   path, budget check interaction (`_check_budget` now rarely fires before compaction).

### Suggested order
A (mode) → B (server controls) → C (caching observability) → D (compaction).
A and B are fully independent; C and D touch the LLM path and benefit from tests in
earlier phases being green.

## Open questions — RESOLVED 2026-07-20
1. ~~Scope now vs later~~ → A+B now, C+D second pass.
2. ~~Compaction strategy~~ → summary with truncation fallback (Phase D).
3. ~~Supervisor~~ → second process on port 5001 (supervisor with PID file).
4. ~~Explicit Kimi context-cache~~ → deferred.
