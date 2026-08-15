# Kucatoo-Code — Project Rules

## Project Wiki (docs/wiki/)
- Questions about Kucatoo-Code itself: read `docs/wiki/INDEX.md` first, then the one relevant topic page. Treat it as current truth — each page lists the code it describes under `sources:` in its front matter.
- When a change alters architecture, agents, tools, routes, voice, or configuration, update the affected wiki pages in the same change. If tools or routes changed, also run `venv\Scripts\python.exe scripts\wiki_tables.py` to regenerate the AUTO tables.
- Deep design rationale: `guidance-library/Model-Harness_*.md` (the wiki links there, don't duplicate it).

## Provider Mesh & Models
- Routing is strategy-based (first_available, round_robin, least_cost, etc.), NOT prefix-based. See `model_harness/mesh/mesh.py`. Default model: `kimi-for-coding`. Default agent: `reflective`.
- All providers use INTERNATIONAL endpoints (api.kimi.com, api.deepseek.com, dashscope-intl.aliyuncs.com). Keys from .cn portals will NOT authenticate.
- API key fallback: Kimi checks `KIMI_API_KEY` then `MOONSHOT_API_KEY`; GLM checks `GLM_API_KEY` then `ZAI_API_KEY`. MiniMax requires BOTH `MINIMAX_API_KEY` and `MINIMAX_GROUP_ID`.
- Kimi temperature is locked to thinking state: thinking enabled → `temperature=1.0`, disabled → `temperature=0.6`. Per-call overrides are ignored (`lock_temperature=True`). K3 models use `reasoning_effort` instead.

## Agent Framework
- Three agent types: `react`, `planner`, `reflective`. All inherit `BaseAgent`. System prompt assembled in `BaseAgent._think()` via the **prompt-section pipeline** (`agents/prompt_sections.py`): each context block (project rules, mission contract, dead-ends, memory recall, SkillDAG, skills catalog, domain context, user prefs) is a fail-open provider with its own token budget. Add context sources there — never by editing `_think()`.
- ReAct terminates on no-tool-call responses AND on `FINAL_ANSWER:` prefix. A file-action guard blocks premature termination: if the goal requires creating a file and no write tool has succeeded, the agent forces the model to call the write tool.
- Four modes enforce tool policies: `explore` (read-only), `plan` (read-only + ask_user), `write_test` (full), `write_no_test` (full, skip tests). Unrecognized mode strings fall back to `EXPLORE`.
- Exact-repeat tool calls return a cached observation (truncated 500 chars), not re-execution. Loop detection fires after 3 repetitions.
- Domain adaptation and user profiles ARE wired into the prompt pipeline (2026-08-15, via prompt-section providers): domain RAG context on confident detection, user preferences when the web layer passes `user_id`. Both fail-open; gated by `DOMAIN_CONTEXT_ENABLED` / `USER_PROFILE_CONTEXT_ENABLED`. Skills are model-visible: the `use_skill` tool + committed-skill catalog section (`SKILLS_AGENT_ENABLED`). SkillDAG sidecar is in maintenance mode (`MCP-Arc.md §10`).

## Tools
- 5 builtin tools + ~46 ported tools. All ported tools must resolve paths through `model_harness.tools.ported.common.resolve_path` — never bypass the workspace sandbox.
- Tool flags are enforced by tests: new tools must be added to `EXPECTED_FLAGS` in `tests/test_ported_tools.py`. `read_only=True` only for pure queries; `requires_confirmation=True` for writes/commands/cost.
- `execute_python` runs in a restricted sandbox (`SAFE_BUILTINS`) — no imports, no file I/O, no network.
- `web_search` requires `TAVILY_API_KEY`. Image generation requires `DASHSCOPE_API_KEY`.
- The Tools panel (console column 4) has an Examples toggle: clicking a tool name fills the runner from `<workspace>/Tools-Examples/<tool>.json` (`{"args": ..., "note": ...}`). Seeded lazily by `GET /api/tools/examples`, restored by `POST /api/tools/examples/reset` (both in `model_harness/web/routes_tool_examples.py`). Bundled examples live in `DEFAULT_EXAMPLES` there; new tools with a demo-worthy call should get an entry — `tests/test_tool_examples_api.py` enforces that example args match the tool signature.
- The Skills panel mirrors this: `dev/examples/skills/<skill-id>.json` (`"args"` holds the skill's params), `GET /api/skills/examples` + `POST /api/skills/examples/reset` in `model_harness/web/routes_skill_examples.py`, drift guard in `tests/test_skill_examples_api.py`. Seed/load logic is shared in `model_harness/web/example_store.py`. Both toggles move their runner into a side panel that hides the Response column; they are mutually exclusive (only one side panel at a time).

## Sites Tab (STAGE manager)
- The Sites console tab (`model_harness/web/routes_sites.py`) manages the Kucatoo site family: start/stop by registry port, launch logs under `<DATA_DIR>/site_logs/`, beta/prod as git worktrees of the site's `dev` repo, promote = tag dev HEAD + point prod at the tag. All routes resolve sites through the projects.json registry by name — never accept client paths. The `Kucatoo-Code` entry is self-protected (managed via the header server controls).

## Testing
- 1292 tests, fully offline — no API keys, no network. Never add a test that needs live API access.
- Run: `venv\Scripts\python.exe -m pytest tests/ -q`. `asyncio_mode = auto` (no decorator needed). Slow tests: `-m "not slow"`.
- `conftest.py` force-disables SkillDAG for all tests. Without this, every agent run pays a 2-5s HTTP timeout against localhost:8000.

## Configuration
- All config via `.env` (gitignored). `.env.example` documents every variable.
- `WORKSPACE_DIR` is a SIBLING of `DATA_DIR`, not nested inside it. Workspace holds user files; DATA_DIR holds internal state (memory DBs, schedules).
- SkillDAG is env-gated (`SKILLDAG_ENABLED`) and currently disabled. Client errors log at DEBUG only — invisible at INFO. Embedding cold-start takes 20-30s, exceeding the 5s timeout.