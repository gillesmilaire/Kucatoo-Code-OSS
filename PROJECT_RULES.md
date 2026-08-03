# Kucatoo-Code — Project Rules

## Provider Mesh & Models
- Routing is strategy-based (first_available, round_robin, least_cost, etc.), NOT prefix-based. See `model_harness/mesh/mesh.py`. Default model: `kimi-for-coding`. Default agent: `reflective`.
- All providers use INTERNATIONAL endpoints (api.kimi.com, api.deepseek.com, dashscope-intl.aliyuncs.com). Keys from .cn portals will NOT authenticate.
- API key fallback: Kimi checks `KIMI_API_KEY` then `MOONSHOT_API_KEY`; GLM checks `GLM_API_KEY` then `ZAI_API_KEY`. MiniMax requires BOTH `MINIMAX_API_KEY` and `MINIMAX_GROUP_ID`.
- Kimi temperature is locked to thinking state: thinking enabled → `temperature=1.0`, disabled → `temperature=0.6`. Per-call overrides are ignored (`lock_temperature=True`). K3 models use `reasoning_effort` instead.

## Agent Framework
- Three agent types: `react`, `planner`, `reflective`. All inherit `BaseAgent`. System prompt assembled in `BaseAgent._think()` — the single injection point for context blocks.
- ReAct terminates on no-tool-call responses AND on `FINAL_ANSWER:` prefix. A file-action guard blocks premature termination: if the goal requires creating a file and no write tool has succeeded, the agent forces the model to call the write tool.
- Four modes enforce tool policies: `explore` (read-only), `plan` (read-only + ask_user), `write_test` (full), `write_no_test` (full, skip tests). Unrecognized mode strings fall back to `EXPLORE`.
- Exact-repeat tool calls return a cached observation (truncated 500 chars), not re-execution. Loop detection fires after 3 repetitions.
- Domain adaptation and user profiles are implemented but NOT wired into the prompt pipeline. Do not assume they are active.

## Tools
- 5 builtin tools + ~46 ported tools. All ported tools must resolve paths through `model_harness.tools.ported.common.resolve_path` — never bypass the workspace sandbox.
- Tool flags are enforced by tests: new tools must be added to `EXPECTED_FLAGS` in `tests/test_ported_tools.py`. `read_only=True` only for pure queries; `requires_confirmation=True` for writes/commands/cost.
- `execute_python` runs in a restricted sandbox (`SAFE_BUILTINS`) — no imports, no file I/O, no network.
- `web_search` requires `TAVILY_API_KEY`. Image generation requires `DASHSCOPE_API_KEY`.

## Testing
- 1292 tests, fully offline — no API keys, no network. Never add a test that needs live API access.
- Run: `venv\Scripts\python.exe -m pytest tests/ -q`. `asyncio_mode = auto` (no decorator needed). Slow tests: `-m "not slow"`.
- `conftest.py` force-disables SkillDAG for all tests. Without this, every agent run pays a 2-5s HTTP timeout against localhost:8000.

## Configuration
- All config via `.env` (gitignored). `.env.example` documents every variable.
- `WORKSPACE_DIR` is a SIBLING of `DATA_DIR`, not nested inside it. Workspace holds user files; DATA_DIR holds internal state (memory DBs, schedules).
- SkillDAG is env-gated (`SKILLDAG_ENABLED`) and currently disabled. Client errors log at DEBUG only — invisible at INFO. Embedding cold-start takes 20-30s, exceeding the 5s timeout.