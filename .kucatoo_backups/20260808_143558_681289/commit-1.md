# Commit Plan — Agentic SDLC Implementation (2026-07-24)

Groups the working tree into logical commits, executed one at a time.
Status legend: ⬜ pending · ✅ committed · ⏸️ deferred (not code work — tracked here so nothing is lost)

Repo hygiene notes:
- 157 `__pycache__` files and 31 `data/`/`logs/` files are tracked despite `.gitignore` — untracked in commit 01.
- `Refactored.zip` (34 MB, also duplicated in `backups/`) is an archive, not source — excluded via `.gitignore`, not committed.
- Scratch files deleted in this session were moved to `backups/scratch-cleanup-2026-07-24/`; `backups/` is gitignored.
- Some files carry changes from more than one feature (noted in commit bodies); hunk-level splitting was rejected as too fragile.

## Commits

| # | Commit | Files (main) | Status |
|---|--------|--------------|--------|
| 01 | chore(repo): untrack caches/runtime state, ignore archives, remove scratch files | `.gitignore`, cached `__pycache__`/`data/`/`logs/`, scratch deletions | ✅ abd9c50 |
| 02 | docs: add plan and review documents | `Plan-1.md`, `Plan-1k.md`, `Plan-Context-And-Server-Controls.md`, `SkillDAG-Refactored-Integration-Report.md`, `Agentic-sdlc.MD`, `commit-1.md` | ✅ 3c9128d |
| 03 | feat(agents): write-no-test permission mode (Phase A) | `agents/modes.py`, `tests/test_modes.py` | ✅ 97a526f |
| 04 | feat(server): supervisor process + server controls (Phase B) | `server_manager.py`, `tests/test_server_manager.py` | ✅ edaf560 |
| 05 | feat(skilldag): SkillDAG sidecar integration | `model_harness/skilldag/`, `tests/test_skilldag.py` | ✅ d9fd230 |
| 06 | feat(mesh): prompt-cache observability | `mesh/{adapter,dtos,cost_tracker,mesh}.py`, `core/config.py`*, `tests/test_provider_parity.py` | ✅ 56e0f22 |
| 07 | feat(agents): context compaction + episodic memory wiring | `agents/{compaction,base,dtos,react,reflective,planning,registry,framework}.py`, `tests/test_compaction.py`, `tests/test_agent_memory.py` | ✅ 198353d |
| 08 | feat(memory): embeddings default + ChromaDB LTM + MTM prefilter | `memory/*`, `factory.py`*, `requirements.txt`, `tests/test_memory_embeddings_chroma.py`, `tests/test_phase4.py` | ✅ a389cf7 |
| 09 | feat(web): token auth, routes blueprint split, localhost default | `web/*`, `run_webapp.py`, `templates/`, `static/`, `.env.example`*, `tools/ported/imagegen.py`*, `tests/test_api_auth.py`, `tests/test_routes_structure.py`, `tests/test_multimodal.py`* | ✅ a681517 |
| 10 | fix(subsystems): deferred audit remediation (SKILL steps, memory cap, conditional skills, harness init, KB refresh, domain seeding, preference auto-learn, executor split) | `workflow/*`, `skills/{dtos,executor}.py`, `tools/executor.py`, `domains/{catalog,knowledge_base}.py`, `user_profiles/*`, `core/harness.py`, `tests/test_phase{0,2,5,6,7,8}.py` | ✅ 8ecc15f |
| 11 | feat(mcp): MCP client + tool/skill/domain bridges | `mcp/`, `tools/system.py`, `skills/system.py`, `domains/system.py`*, `tests/fake_mcp_server.py`, `tests/test_mcp.py`, `MCP-Arc.md` | ✅ 96c87c3 |
| 12 | feat(teams): role-based multi-agent team presets | `model_harness/teams/`, `tests/test_teams.py` | ✅ a9bff30 |
| 13 | feat(evals): agent evaluation harness + CLI | `model_harness/evals/`, `run_evals.py`, `tests/test_evals.py` | ✅ 309d411 |
| 14 | test+ci: SkillDAG test isolation, slow markers, coverage, CI | `tests/conftest.py`, `pytest.ini`, `.coveragerc`, `.github/workflows/ci.yml`, `tests/test_runtime_validator.py`, `README.md`* | ✅ 72ede88 |
| 14b | feat(server): start scripts delegate to supervisor (Phase B follow-up) | `start.bat`, `start.sh` | ✅ ceab84e |
| 15 | docs: finalize statuses (Current-State-App resolutions, README count, commit-1.md) | `Current-State-App.md`, `README.md`, `commit-1.md` | ✅ (this commit) |

\* file also carries changes belonging to a neighboring commit (documented in the commit body).

## Deferred work register (from plan docs + implementation reports)

| # | Item | Source | Status |
|---|------|--------|--------|
| D1 | Explicit Kimi/Moonshot context-cache API (create/reuse cache id via extra_body) | Plan-Context Phase C item 4 | ⏸️ deferred |
| D2 | `stream_options={"include_usage": True}` opt-in so streams report real cache counters | cache impl. report | ⏸️ deferred |
| D3 | Price cache hits at discounted rate in cost calc (observed, not priced today) | cache impl. report | ⏸️ deferred |
| D4 | MCP SSE/HTTP transport (client/bridge accept any transport-shaped object) | MCP impl. report | ⏸️ deferred |
| D5 | MCP auto-reconnect / circuit breaker for dead servers | MCP impl. report | ⏸️ deferred |
| D6 | MCP `prompts/*` surface + server-initiated notifications | MCP impl. report | ⏸️ deferred |
| D7 | MCP satellite servers themselves (`mcp_skills/`, `mcp_domains/` per MCP-Arc roadmap) | MCP-Arc.md | ⏸️ deferred |
| D8 | `DomainKit` public `close_mcp_clients()` (clients close via private attr today) | MCP impl. report | ⏸️ deferred |
| D9 | Wire teams into web UI (SSE gate callbacks, factory `harness.use`, report persistence) | teams impl. report | ⏸️ deferred |
| D10 | Wire evals into harness (`IEvalHarness` Protocol, factory flag, judge on cheapest provider) | evals impl. report | ⏸️ deferred |
| D11 | Eval gate in CI with a real (non-demo) suite | evals impl. report | ⏸️ deferred |
| D12 | Web route + SSE progress for suite runs | evals impl. report | ⏸️ deferred |
| D13 | Real preference-learning model (heuristics accepted + documented for now) | Current-State-App M6 | ⏸️ deferred |
| D14 | `domain_skills` for devops/database/frontend (no matching built-in skill IDs exist) | audit impl. report | ⏸️ deferred |
| D15 | MTM persistent SQLite connection (speeds up AC-mandated bulk-write test) | test-speed report | ⏸️ deferred |
| D16 | Chroma ANN similarity floor (product decision, not a bug) | memory impl. report | ⏸️ deferred |
| D17 | `MANAGER_TOKEN` loaded from `.env` (server_manager is stdlib-only by design) | auth impl. report | ⏸️ deferred |
| D18 | Webhook HMAC mandatory for new schedules (breaking change; opt-in today) | Agentic-sdlc Tier 2 | ⏸️ deferred |
| D19 | `execute_python` restricted-`exec` sandbox (documented non-boundary; curriculum 4.8 pattern) | App-Review / audit | ⏸️ deferred |
| D20 | `file_organizer` composite skill is an empty skeleton | Current-State-App M7 | ⏸️ deferred |
| D21 | Minor dead-code cleanup (8 items: circular-dependency check, unused DTO fields, etc.) | Current-State-App ⚪ table | ⏸️ deferred |
| D22 | Git history cleanup (dozens of AUTO_SNAPSHOT commits; one real commit base) | repo review | ⏸️ deferred |
| D23 | `requirements - Copy.txt` etc. archived in backups/ — delete archive after settling period | this session | ⏸️ deferred |
