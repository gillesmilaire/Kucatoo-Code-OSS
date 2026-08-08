# Contributing

Thanks for helping improve Kucatoo. This file covers the development
workflow; the README covers what the project is.

## Dev setup

```bash
python -m venv venv
venv/Scripts/activate          # Windows Git Bash; venv\bin\activate.bat in cmd
pip install -r requirements.txt
cp .env.example .env           # only needed for live-API smoke tests
```

## Running tests

```bash
venv/Scripts/python.exe -m pytest tests/ -q        # full suite
venv/Scripts/python.exe -m pytest tests/test_phase3.py -v   # one file
```

The suite must be green before you open a PR. It runs fully offline — no API
keys, no network. Tests use fakes/stubs for provider calls and a scripted
fake LSP server (`tests/fake_lsp_server.py`) for LSP coverage; the single
real-`pylsp` test skips when the binary is absent. Keep it that way: never
add a test that needs a live API key or network access.

## Code style

Match the surrounding code — there is no separate formatter config.

- Type hints on all public functions and dataclasses.
- Docstrings on modules, classes, and public functions (Google-ish style,
  matching the existing files).
- Stdlib first: do not add a dependency without discussing it in the PR.
  (The LSP client and the DashScope image tools are stdlib-only examples.)
- Keep edits scoped; no opportunistic reformatting of untouched code.

## Adding a tool

Tools are plain synchronous functions registered into a `ToolRegistry`
(the executor runs them in a thread pool). Look at
`model_harness/tools/ported/search.py` for the pattern:

- Register with `@registry.register(...)` inside a `register_*_tools()`
  function, and wire that into `register_ported_tools()`
  (`model_harness/tools/ported/__init__.py`).
- **Flags discipline** (enforced by `tests/test_ported_tools.py`):
  - `read_only=True` only for pure queries (no filesystem/process/network
    mutations).
  - `requires_confirmation=True` for anything that writes files, runs
    commands, or costs money (e.g. image generation).
- Resolve every user-supplied path through
  `model_harness.tools.ported.common.resolve_path` — this is the workspace
  sandbox; never bypass it.
- Return plain strings: results for success, `"Error: ..."` on failure.
  Tool functions don't raise for expected failures.
- Add the tool to `EXPECTED_FLAGS` in `tests/test_ported_tools.py` and add
  tests with mocked externals.

## Adding a provider preset

Presets are `ProviderConfig` instances in `model_harness/core/config.py`:

- Set capability flags accurately (`supports_vision`,
  `supports_reasoning_effort` + allowed values, `supports_thinking_toggle`)
  — the adapter validates requests against them before any API call.
- Provider quirks go in config, not the adapter: `api_key_env_fallback`,
  pinned `top_p`, static `extra_body`, `extra_headers` (use `"$ENV_VAR"`
  indirection for secrets — never a literal key).
- Add a test in `tests/test_multimodal.py` (or `test_provider_parity.py`)
  covering the preset values and passthrough.

## PR expectations

- One concern per PR; describe what and why in a few sentences.
- Full test suite green (`939 passed` at time of writing — keep the count
  moving up, never down).
- No secrets, no real API keys, no credentials in code, tests, or docs —
  `.env` is gitignored and must stay that way.
- Docs updated when you change behavior users can see (README,
  `.env.example`, docstrings).
