# SkillDAG → Refactored Integration Report

**Date:** 2026-07-19
**Scope:** Integrate the SkillDAG sidecar into the `Refactored` app (core parity with KucatooV3's runtime integration).

---

## 1. What was delivered

The `Refactored` app now has the same runtime SkillDAG capability KucatooV3 uses:

- **READ path (prompt enrichment)** — before an LLM call, the SkillDAG server (`http://localhost:8000`) is searched and matching skills, typed-edge neighbors, and conflicts are injected into the system prompt.
- **WRITE path (skill mining)** — after each completed query, the (query, response) pair is sent to `/mine-skills`, fire-and-forget.
- **Fail-open everywhere** — a SkillDAG outage, timeout, or misconfiguration never breaks a query.
- **Dormant by default** — inert unless `SKILLDAG_ENABLED=true`.

### Out of scope (agreed)

- `WFStepType.SKILL` workflow step remains guarded (`NotImplementedError`).
- No MCP transport, no admin panel, no persona auto-selection, no vendored server.

## 2. New code

| File | Purpose |
|---|---|
| `Refactored/model_harness/skilldag/__init__.py` | Package exports |
| `Refactored/model_harness/skilldag/config.py` | `SkillDagConfig` — env-driven, frozen, never raises; all gates default off/dormant |
| `Refactored/model_harness/skilldag/client.py` | `SkillDagClient` — stdlib `urllib`, fail-open `{"ok","status","data","error"}` envelope; injectable transport |
| `Refactored/model_harness/skilldag/integration.py` | `enrich_with_skilldag()`, `mine_skills_after_query()`, `schedule_mining()` |
| `Refactored/tests/test_skilldag.py` | 32 offline tests (fake transport, no network) |

### Hooks (3 small edits)

- `Refactored/model_harness/agents/base.py` — `_think()` appends the enrichment block when the system message is built (once per agent run).
- `Refactored/model_harness/web/routes.py` — `_direct_stream_async` passes the block as `system_prompt` (flows through mesh kwargs to the adapter; no mesh changes); `schedule_mining()` fires at the `done` event in both direct and agent streaming paths, using the original unenriched prompt.

### Docs

- `Refactored/.env.example` — documented `SKILLDAG_*` block.
- `Refactored/README.md` — "SkillDAG integration (optional)" section.

## 3. Configuration

| Env var | Default | Purpose |
|---|---|---|
| `SKILLDAG_ENABLED` | `false` | Master switch |
| `SKILLDAG_URL` | `http://localhost:8000` | Sidecar base URL |
| `SKILLDAG_READ_GRAPH` | `default` | Graph searched for enrichment |
| `SKILLDAG_WRITE_GRAPH` | `default` | Graph mined skills are written to |
| `SKILLDAG_TIMEOUT` | `5` | Search/health timeout (s) |
| `SKILLDAG_ENRICH_ENABLED` | `true` | Read-path gate |
| `SKILLDAG_MINE_ENABLED` | `true` | Write-path gate |

Single config surface (V3's accidental env+DB split was not carried over).

## 4. Notable decisions

- **GET for search** — V3's root `skilldag_client.py` POSTs to `/search`, but the server only exposes GET; V3's enrichment silently degrades because of this. The new client uses GET (verified against `SkillDAG/skilldag_server/api/v1/router.py:84`).
- **Stdlib-only transport** — matches Refactored's "stdlib first" convention (same pattern as the Tavily `web_search` tool); no new dependencies.
- **Mining timeout 60s** — `/mine-skills` invokes an LLM server-side; search uses `SKILLDAG_TIMEOUT`.

## 5. Verification

- New suite: **32/32 passed** (`tests/test_skilldag.py`), fully offline.
- Full suite: **989 passed, 1 skipped** — no regressions.
- Live smoke (2026-07-19): server healthy, `default` graph at 862 nodes / 579 edges; live enrichment returned real skill context for a test query ("debug a 500 error" → `debug_http_500_errors`, `debug_python_scope_flow`, …).
- `SKILLDAG_ENABLED=true` was added to `Refactored/.env` (the missing activation step).

## 6. Operational notes

- **Restart required** after `.env` changes — config is loaded at app startup.
- **Mining needs a server-side LLM key** (`MOONSHOT_API_KEY` or `DEEPSEEK_API_KEY` in the SkillDAG server's environment). Without it, enrichment keeps working and mining silently no-ops (server 502 → client ignores).
- **Cold-start latency** — the server's first search after boot can exceed 5s (embedding warm-up) and may time out once; harmless, self-resolves. Raise `SKILLDAG_TIMEOUT` if undesirable.
- Suggested ops rhythm (from the SkillDAG docs): periodic `cold-start` on the `default` graph to discover edges between mined skills; promote stable skills to `personas`.
