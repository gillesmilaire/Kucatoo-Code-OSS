# Application Code Review — Model Harness (Plans v1, V1.02)

**Reviewer:** ZCode automated review
**Date:** 2026-07-07
**Scope:** `model_harness/` package (Phases H0–H8), `tests/`, config & project files
**Method:** Full source read of all packages + `pyflakes` static analysis + `pytest` execution + targeted verification of suspicious findings.

---

## TL;DR

The codebase is **architecturally strong but has real, demonstrable defects** in several modules and in its test tooling. The design (Protocol-based DI, OpenAI-compatible provider mesh, tiered memory, DAG workflows) is coherent and well-documented. However:

- **3 of 4 agent strategies are internally inconsistent** — `PlanningAgent` cannot even be imported (references a `ModelResponse` type and a BaseAgent API that do not exist); it will fail with `AttributeError`/`ImportError` on first use.
- **The test suite appears to fail 53% of tests out of the box, but 99% of those failures are a tooling defect** (`pytest-asyncio` is not in `requirements.txt` and there is no `asyncio_mode` config). Once the plugin is installed, **603 / 611 tests pass (98.7%)** and the 8 remaining failures map to genuine code bugs.
- **Two remotely-exploitable security paths** exist: an unauthenticated webhook endpoint feeds an `eval()`-based expression evaluator, and a private TLS key is committed to git.
- Several latent bugs (missing `Optional` import, infinite recursion in composite skills, a dead health-check loop) are present but not yet caught because the affected tests can't run.

**Recommendation:** Block release until the Critical and High findings below are fixed and the full test suite runs green with `pytest-asyncio` declared as a dependency.

---

## 1. What Was Reviewed

| Area | Files | Outcome |
|------|-------|---------|
| `core/` (config, harness, interfaces) | 3 | Solid. Clean Protocol-based DI, good DTO design. |
| `mesh/` (provider routing, health, cost, strategies) | 7 | Good design; one import bug + dead health-check loop. |
| `tools/` (registry, executor, schema_gen, builtin) | 8 | Strong; sandbox is weak by design (documented). |
| `agents/` (base, react, reflective, planner, framework) | 9 | **Inconsistent.** react/reflective work; planner is broken; framework doesn't match its Protocol. |
| `memory/` (stm, mtm, ltm, embeddings, manager) | 10 | Functional; async-over-blocking-SQLite and connection-leak issues. |
| `workflow/` (dag, executor, scheduler, system) | 5 | **Multiple high-severity issues:** unsafe eval, unauthenticated webhooks, path traversal. |
| `skills/`, `domains/`, `user_profiles/` | ~14 | Mostly fine; composite-skill infinite recursion; KB refresh bug. |
| `tests/` (phase0–phase8) | 9 files, 611 tests | 603 pass once tooling is fixed; 8 real failures. |
| Project files (`.env`, `.gitignore`, `requirements.txt`, `certs/`, `factory.py`) | — | Secrets + missing test deps + stub factories. |

Static analysis: `pyflakes` across `model_harness/` — **37 findings** (see §6), including one genuinely-undefined name and several duplicate/dead imports.

---

## 2. Severity Summary

| Severity | Count | Meaning |
|----------|-------|---------|
| 🔴 Critical | 4 | Exploitable security flaws or modules that cannot run at all |
| 🟠 High | 9 | Correctness/data-loss bugs, broken core features, test-tooling gap |
| 🟡 Medium | 11 | Latent bugs, resource leaks, partial-feature gaps |
| 🟢 Low | 10+ | Style, dead code, documentation, minor hygiene |

---

## 3. Critical Findings

### C1. Remote code execution via `eval()` in workflow conditions
**`model_harness/workflow/executor.py:602-626`** — `_safe_eval()`

```python
def _safe_eval(self, expr, context):
    ...
    safe_builtins = {"len": len, "str": str, ...}
    return eval(expr, {"__builtins__": safe_builtins}, context)  # noqa: S307
```

Restricting `__builtins__` does **not** make `eval` safe. Classic escapes such as `''.__class__.__mro__[1].__subclasses__()` bypass this trivially. The `# noqa: S307` suppresses the Bandit warning rather than fixing the vulnerability. Expression strings originate from `WorkflowStep.condition`, which can be supplied via untrusted dicts and, per **H1** below, fired through an unauthenticated webhook — making this a concrete RCE chain.

**Fix:** Replace with a non-`eval` evaluator (e.g., `ast.literal_eval` for literals + an allow-listed AST walker for comparisons, or a boolean-only mini-parser). If arbitrary expressions are truly required, run them in a separate subprocess with resource limits and no file/network access.

---

### C2. Unauthenticated webhooks trigger arbitrary workflows + feed the eval
**`model_harness/workflow/scheduler.py:287-314`** — `handle_webhook()`

No signature, secret, or token check. Any caller who can reach the endpoint can fire any workflow, and the payload is merged into `workflow.initial_vars` (line 303), which then flows into template rendering and the `eval()` in C1. Combined with C1 this is a remotely-reachable RCE primitive.

**Fix:** Require HMAC signature verification (shared secret per workflow), reject unrecognised payload keys, and never merge raw external input directly into execution variables.

---

### C3. `PlanningAgent` cannot be imported or executed
**`model_harness/agents/planner.py:18, 60, 63-64, 80-85, 130-144`**

Two independent defects, either of which is fatal:

1. **Import error:** `from model_harness.agents.dtos import ... ModelResponse` (line 18) — `ModelResponse` does not exist in `dtos.py` (verified). Importing `planner` raises `ImportError`, which also breaks `registry.create_default_registry()` if it eagerly imports the planner.
2. **Non-existent API:** Even after fixing the import, the body references `self._begin_state()`, `self._format_tool_descriptions()`, `self.budget`, `self.tools`, `self.executor`, `self.memory_manager`, `self.cost_per_1k_input`, `self._finalize_state()`, treats `_think()`'s return as a `ModelResponse` with `.content`/`.prompt_tokens`, and assigns to `self.system_prompt` (a read-only `@property`). None of these exist on `BaseAgent`. It appears to target an earlier/different internal API than the one `react.py` and `reflective.py` were written against.

The three `TestPlanningAgent` failures (`test_ac_3_5/3_6/3_7`, all `assert None is not None`) confirm plan generation returns nothing.

**Fix:** Rewrite `planner.py` against the current `BaseAgent` API (use `_init_state`, the dict returned by `_think`, and construct `ReActAgent` with the same constructor `react.py` uses), and remove the phantom `ModelResponse` import.

---

### C4. Private TLS key committed to git
**`certs/key.pem`** (tracked: `git ls-files certs/` returns both `cert.pem` and `key.pem`)

`certs/key.pem` begins with `-----BEGIN RSA PRIVATE KEY-----` and is tracked in version control (138 commits in history). The `.env` file is correctly gitignored and *not* tracked, so the API keys there are safe — but the TLS private key is exposed.

**Fix:** Remove the file from history (`git filter-repo` or BFG), rotate the certificate/key pair, add `certs/*.pem` (or `certs/key.pem`) to `.gitignore`, and distribute secrets out-of-band. Also verify the 6 API keys in `.env` have not leaked through any other channel (they are not in git, which is good).

---

## 4. High Findings

### H1. Missing test dependency — suite reports 53% failure, actually 1.3%
**`requirements.txt`** omits both `pytest` and `pytest-asyncio`; there is no `pytest.ini` / `pyproject.toml` / `conftest.py` setting `asyncio_mode`.

Of 611 tests, **305** are decorated `@pytest.mark.asyncio`. Without the plugin, pytest reports *"async def functions are not natively supported"* and the headline result is **318 failed / 293 passed**. Installing `pytest-asyncio` and running with `-o asyncio_mode=auto` yields **603 passed / 8 failed**. The apparent quality of the project is therefore being massively understated by a missing one-line dependency.

**Fix:** Add to `requirements.txt` (or a `requirements-dev.txt`):
```
pytest>=8.0
pytest-asyncio>=0.23
```
and add a `pytest.ini` or `[tool.pytest.ini_options]` block with `asyncio_mode = auto`. Without this, `pytest` "passes" in CI only if the plugin happens to be in the base image.

---

### H2. Composite-skill execution recurses infinitely
**`model_harness/skills/executor.py:409-414`** — the `else` ("conditional") branch:

```python
else:
    # Conditional (future: branch on runtime condition)
    return await self._execute_composite_skill(skill, params, depth)  # same args!
```

The `max_depth` guard lives in `execute()` (line 176) and is never re-entered on this path, so this is unbounded recursion → `RecursionError`. The two failing skill tests (`test_ac6_5_tool_skill_execution`, `test_ac6_6_agent_skill_execution`, both `TypeError: object of type 'NoneType' has no len()`) trace back here.

**Fix:** Either raise `NotImplementedError("conditional composition not yet supported")` or implement a real branch; do not recurse with identical arguments.

---

### H3. Background health checker is never started
**`model_harness/mesh/health.py:219` (`HealthChecker.start`) is never called.**

A grep for `health_checker.start` / `.start()` across `mesh.py`, `harness.py`, and `factory.py` returns nothing. The `HealthChecker` is constructed and `configure()`d in `ProviderMesh.__init__`, and `_run_loop` exists, but nothing ever schedules it. The documented AC-1.23 ("proactive health pings every 60s") is therefore dead code — health state only changes reactively, via `record_success`/`record_failure` on real requests.

**Fix:** Start the loop in `ProviderMesh.__init__` (or in an explicit `async def start()` called by the harness during `initialize()`), and ensure `close()` stops it.

---

### H4. Jinja-escaping breaks normal template rendering
**`model_harness/skills/executor.py:66-74`** — the escape routine neutralises `{{`/`}}` but its application leaves literals un-rendered in the common case.

`test_ac6_17_normal_template_rendering` fails with `assert '{{ filepath }}' == '/app/main.py'` and `assert 'Alice' in 'Hello {{ name }}, you are {{ age }}'` — i.e., ordinary variable substitution stops working. Additionally the escape only covers `{{ }}`, not statement (`{% %}`) or comment (`{# #}`) tags (finding M5 below). The intended invariant (AC-6.17: parameters can't inject template logic) is not met *and* the happy path is broken.

**Fix:** Re-implement safely — render with a `SandboxedEnvironment`, pass parameters as context variables rather than string-substituting them into the template, and test both the injection case and the normal case.

---

### H5. `AgentFramework` does not satisfy `IAgentFramework`
**`model_harness/core/interfaces.py:333`** declares `IAgentFramework.run(prompt, *, ...) -> QueryResponse`. **`model_harness/agents/framework.py`** has no `run()` method — its public API is `run_agent(agent, goal)` and `run_agent_streaming(agent, goal)`.

Because `AgentFramework` is plugged in via `harness.use(framework)`, and `ModelHarness.query(use_agent=True)` calls `self.agent_framework.run(...)`, **the agent path through `ModelHarness.query()` will raise `AttributeError`**. The framework works only if callers bypass the harness and call `run_agent` directly. (`runtime_checkable` Protocols only check method *presence*, and `run` is absent.)

**Fix:** Add `async def run(self, prompt, *, model_id=None, tools=None, max_steps=15, **kwargs) -> QueryResponse` that creates a default agent, runs it, and maps `AgentRunResult` → `QueryResponse`.

---

### H6. MTM does blocking SQLite I/O inside `async def` and leaks connections
**`model_harness/memory/mtm.py`** — every method (`write`, `read`, `search`, `update`, `delete`, `clear`, `count`) opens a `sqlite3` connection and runs synchronous `execute`/`fetchall` directly on the event loop, with no `try/finally` or context manager. A slow/locked DB stalls all coroutines, and any exception leaks the connection.

**Fix:** Wrap calls in `await asyncio.to_thread(...)` (or use `aiosqlite`), and use `contextlib.closing()`/`with` for connections. Add `PRAGMA journal_mode=WAL` and a busy timeout for robustness.

---

### H7. Path traversal in schedule persistence
**`model_harness/workflow/scheduler.py:124, 351-357`** — schedule file paths are built as `Path("schedules") / f"{schedule_id}.json"` with no sanitisation. `schedule_id` is caller-controllable; `../` segments escape the directory, enabling arbitrary file write/delete.

**Fix:** Validate `schedule_id` against `^[A-Za-z0-9_-]+$` before any filesystem use, or `Path(schedule_id).name` it.

---

### H8. `MemoryManager.status()` returns a coroutine despite a sync signature
**`model_harness/memory/manager.py:456-461`** — `def status(self) -> dict: return self.stats()` where `stats()` is `async def`. A caller using `manager.status()` as the `-> dict` annotation promises receives a `<coroutine>` object. (Currently latent because `system.py` happens to call `stats()` directly.)

**Fix:** Make `status` `async`, or have it call a non-async internals method.

---

### H9. `resume_workflow` does not actually resume execution
**`model_harness/workflow/executor.py:669-678` vs `:106-111`** — on pause, `execute()` breaks out of the level loop and returns. `resume_workflow` only flips `ctx.status` back to `RUNNING`; nothing re-enters the loop, so a paused-and-resumed workflow never makes further progress.

**Fix:** `resume_workflow` must re-invoke the execution loop from the last incomplete level (or merge pause into the loop with an `asyncio.Event` rather than returning).

---

## 5. Medium Findings

| # | Location | Issue |
|---|----------|-------|
| M1 | `mesh/cost_tracker.py:49,50,92,109` | **`Optional` used but never imported.** Latent at runtime (annotations are strings under `from __future__ import annotations`), but raises `NameError` whenever `get_type_hints()` is called on these methods — verified. Also `datetime` imported twice (lines 16 & 18). |
| M2 | `memory/manager.py:384-394` | `record_access` is a read-modify-write race on `access_count`; two concurrent calls lose an increment. Use an atomic `UPDATE ... SET access_count = access_count + 1`. |
| M3 | `memory/mtm.py:235-256` | `update()` does not re-embed when `content` changes → stale vectors returned by semantic search. |
| M4 | `memory/mtm.py:183-201` | Semantic search loads every matching row into memory and scores in Python (O(n) per query); no `LIMIT` before scoring. |
| M5 | `skills/executor.py:66-74` | Jinja escape covers only `{{ }}`; `{% %}` and `{# #}` still inject (incomplete vs. AC-6.17). |
| M6 | `workflow/executor.py:599-600` | `_resolve_template` swallows all non-`ImportError` exceptions and returns the raw template, masking real failures as literal output. |
| M7 | `workflow/scheduler.py:164-166` | `asyncio.create_task(...)` result is never stored → task can be garbage-collected before completion and exceptions are silently dropped. Keep a strong reference + add a done-callback. |
| M8 | `workflow/executor.py:62-64, 93-94` | `_running_workflows`, `_step_timings`, `_pending_approvals` are never pruned → unbounded growth in a long-running scheduler. |
| M9 | `domains/knowledge_base.py:562-612` | `refresh()` re-ingests changed files but never writes the new mtime back to `meta.json` → same files re-ingested on every refresh. Also `_recursive_split` duplicates content (buffer not cleared) and skips the documented overlap. |
| M10 | `memory/memory_agent.py:152-153` | `__getattr__` delegates to `self.agent` with no guard — infinite recursion if `agent` is unset (copy/pickle/repr-before-init). Guard `if name == "agent": raise AttributeError`. |
| M11 | `workflow/dag.py:49,64` | Duplicate step IDs are silently deduped/overwritten; no validation error. Two colliding IDs produce a corrupted graph. |

---

## 6. Low / Hygiene Findings

**Static-analysis (`pyflakes`) summary — 37 findings**, all in `model_harness/`:
- **1 genuinely undefined name:** `Optional` in `mesh/cost_tracker.py` (M1 above).
- **2 duplicate imports:** `datetime` in `mesh/cost_tracker.py` and `workflow/dtos.py`.
- **~30 unused imports / unused locals**, e.g. `core/harness.py` imports `asyncio`, `QueryRequest`, `Message`, `MessageRole`, `DEFAULT_PROVIDERS` but never uses them; `agents/base.py` imports `time`, `AgentConfig` unused; many agent files import `AgentState`/`AgentRunResult`/`Optional` unused.
- `agents/react.py:104` — `total_start` assigned, never used (looks like dead code intended for elapsed-time tracking).
- `mesh/health.py:116` — `old = self.state` assigned, never used.

**Other low findings:**
- `core/factory.py` — `create_agent_harness`, `create_full_harness` are stubs that ignore `use_memory`/`use_workflows`/`use_agent` and return the minimal harness. Docstrings admit this ("Phase 0 placeholder"), but the modules they claim to wire now exist — the factories are misleading.
- `domains/detector.py:250` — double-space typo (`or  norm_b`).
- `workflow/system.py:286` — dead assignment `schedule = Schedule`, overwritten on next line.
- `memory/embeddings.py` — uses deprecated `asyncio.get_event_loop()` (use `get_running_loop()`); empty-text embedding returns a `_fallback_dim`-sized zero vector before the first real embed, causing dimension mismatch (384 vs. e.g. 1536) downstream.
- `tools/builtin.py:275-289` — `execute_python` sandbox uses `exec` with restricted builtins; same class of escape as C1. It is `requires_confirmation`-gated and documented as restricted, but should not be advertised as a security boundary. The `SANDBOX_ESCAPE_VECTORS` list in the same file acknowledges this.
- `agents/reflective.py` — `test_ac_3_11_retries_on_failure` fails (`assert 'A' != 'A'`): self-correction does not change the action arguments on retry, contradicting AC-3.11.
- `analysis_report.txt`, `debug2.txt`, `debug_lines.txt`, `test_output.txt`, `_debug_*.py`, `_fix_*.py`, `fix_docstring.py`, `test-1.py`, `test1.py` — scratch/debug files left in the project root; should be removed or moved to a `scripts/` dir.
- `tests/test_phase3.py:1355` — `assert 'chat_complete must have a return statement'` is a test that greps the *source* for a `return`; brittle and coupled to formatting rather than behaviour.

---

## 7. Test Results (as measured during this review)

Two runs, same code, different tooling:

| Configuration | Result | Notes |
|---|---|---|
| `pytest tests/` **as the project ships** (no `pytest-asyncio`) | **318 failed, 293 passed** | 305 async tests error with "async def functions are not natively supported" |
| `pytest tests/ -o asyncio_mode=auto` (plugin installed) | **8 failed, 603 passed** | Reflects the true code quality |

The 8 genuine failures, with root cause mapped to findings:

| Test | Failure | Finding |
|---|---|---|
| `test_phase3::TestPlanningAgent::test_ac_3_5_generates_plan_with_steps` | `assert None is not None` | **C3** (planner unimportable) |
| `test_phase3::TestPlanningAgent::test_ac_3_6_original_plan_preserved` | `assert None is not None` | **C3** |
| `test_phase3::TestPlanningAgent::test_ac_3_7_plan_executed_matches_steps` | `assert None is not None` | **C3** |
| `test_phase3::TestReflectiveAgent::test_ac_3_11_retries_on_failure` | `assert 'A' != 'A'` | §6 (reflective self-correction) |
| `test_phase3::TestAdapterBugFix::test_chat_complete_does_not_clear_client` | `chat_complete must have a return statement` | brittle source-grep test (the underlying bugfix in `adapter.py` is correct; the test is wrong) |
| `test_phase6::TestSkillTypes::test_ac6_5_tool_skill_execution` | `len(None)` | **H2** (composite recursion) |
| `test_phase6::TestSkillTypes::test_ac6_6_agent_skill_execution` | `len(None)` | **H2** |
| `test_phase6::TestSecurity::test_ac6_17_normal_template_rendering` | `{{ filepath }}` not rendered | **H4** |

---

## 8. Architectural Observations (non-blocking)

1. **The MCP hybrid decision (`MCP-Arc.md`) is sound** and well-argued. Keeping H0–H5 + H8 in-process while exposing H6/H7 as MCP satellites is the right latency/state tradeoff. The risk register is realistic.
2. **Protocol-based DI (`ModelHarness.use/remove`)** is genuinely plug-and-play and the `_PROTOCOL_MAP` + duck-typing fallback is elegant. The only gap is that runtime `Protocol` checks validate shape, not behaviour — `AgentFramework` passes `isinstance(x, IAgentFramework)` yet lacks the required `run()` method (H5). Consider adding a one-line smoke test per interface in CI.
3. **Provider mesh strategies, circuit breaker, and cost tracker** are well-factored and AC-traceable. Token estimation (`len//4`) is rough but documented as such (AC-1.17 claims ±30% of tiktoken — worth validating).
4. **In-memory LTM with JSON-line persistence** is fine for a prototype but the `consolidate()` O(n²) pairwise similarity loop and the "Phase 6 vector-DB" stubs should be flagged before any scale test.

---

## 9. Prioritised Action List

**Must fix before release (Critical/High):**
1. C1 + C2 + H7 + M5 — eliminate `eval()` in workflows, authenticate webhooks, sanitise schedule IDs, fix Jinja escaping. These together form a remote code-execution chain.
2. C3 — repair or disable `PlanningAgent`; the broken import can poison the agent registry.
3. C4 — purge `certs/key.pem` from git history and rotate.
4. H1 — declare `pytest`/`pytest-asyncio` as dev dependencies and set `asyncio_mode = auto`; otherwise CI is misleading.
5. H2 — fix composite-skill infinite recursion.
6. H3 — start the health-check loop.
7. H5 — add `AgentFramework.run()` to satisfy the Protocol and the harness query path.
8. H4 — restore normal template rendering while keeping the injection guard.
9. H6, H8, H9 — blocking-SQLite/leak, async `status`, resume workflow.

**Should fix soon (Medium):**
10. M1 — add `from typing import Optional` to `cost_tracker.py` and dedupe `datetime`.
11. M2/M3/M4 — MTM concurrency and embedding staleness.
12. M7/M8 — leaked background tasks and unbounded scheduler dicts.
13. M9 — KB refresh mtime bug.
14. M10/M11 — `__getattr__` guard and duplicate-step-ID validation.

**Nice to have (Low):** clean up unused imports (pyflakes), remove scratch files, de-stub the factories, replace deprecated `get_event_loop`, fix typos.

---

## 10. Verdict

The project demonstrates strong architecture and disciplined, AC-traceable implementation across most phases. The defects above are concentrated in **three places**: (a) a workflow subsystem with a real security exposure, (b) an agent layer where one of four strategies was written against an outdated internal API, and (c) test tooling that makes the suite look far worse than it is. None of these are indicative of systemic carelessness — fixing them is mostly mechanical — but (a) and the planner import failure should block any deployment until resolved.
