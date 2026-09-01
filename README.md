# Kucatoo

Kucatoo is an open-source AI IDE console and model harness, built China-first:
it targets the Chinese model ecosystem (Kimi, DeepSeek, GLM, Qwen, MiniMax)
through their international API endpoints, and wraps them in a Flask web app
backed by an async agent harness with tools, memory, workflows, and skills.

Licensed under MIT. Python 3.11+.

## What it does

- **Provider mesh** — one OpenAI-compatible adapter layer over five providers
  (Kimi K3/K2.7, DeepSeek V4, GLM 5.2, Qwen 3.8/3.7, MiniMax M3) with per-model
  capability configs, cost/context metadata, routing priorities, and API-key
  fallback env vars.
- **Multimodal + reasoning controls** — vision input (base64 image parts),
  `reasoning_effort` levels where the model supports them, Kimi/GLM-style
  `thinking` toggles (sent via `extra_body`), and replay of
  `reasoning_content` across tool-loop turns.
- **Agent framework** — ReAct, reflective, and planning agents with four
  permission modes (explore / plan / write-test / write-no-test),
  interactive permission gating for write tools, loop detection, retries,
  and token budgets.
- **Tools** — builtin file/web/python tools plus 46 ported tools: file
  operations, code editing (unified diff, snapshots), git operations,
  execution, validation, regex/AST search, environment detection, image
  generation/editing via DashScope, MiniMax-H3 video generation on the
  Video page, and LSP-backed
  `lsp_definition` / `lsp_references` / `lsp_diagnostics` (pylsp,
  typescript-language-server, gopls — precise upgrades over the built-in
  AST/regex fallbacks).
- **Runtime validator** — Docker build → boot → probe → fix loop that
  validates generated apps end to end.
- **Guards** — content-compliance checks on model I/O.
- **Tiered memory** — short/long-term memory stores with optional embedding
  backends.
- **Workflows, skills, domains/RAG, user profiles** — scheduled multi-step
  workflows, reusable skill packs, domain knowledge bases, and per-user
  profile/interaction tracking.
- **1292-test suite** covering all subsystems offline (no network, no
  API keys needed).

## Quickstart

```bash
python -m venv venv
venv/Scripts/activate          # Windows Git Bash; use venv\bin\activate.bat in cmd
pip install -r requirements.txt

cp .env.example .env           # fill in at least one provider key
python run_webapp.py
```

Then open http://127.0.0.1:5000.

### Server controls

`start.bat` / `start.sh` also launch a small standalone supervisor,
`server_manager.py`, on http://127.0.0.1:5001 (`MANAGER_PORT` to change).
It tracks the web server via `data/server.pid` and exposes
`GET /server/status` plus `POST /server/start|stop|restart`, so the
**Start / Stop / Restart** buttons (and the status dot) in the page
header keep working even when the Flask server on :5000 is down. The
manager owns the app port: if you started `python run_webapp.py` by
hand, status shows the dot yellow ("unmanaged"), Stop kills that
instance, and Start/Restart take over the port so the PID file stays
accurate (green = managed, red = stopped, gray = manager offline). To
run the supervisor by hand: `python server_manager.py`.

## Configuration

All configuration is via environment variables (`.env` is gitignored;
`.env.example` documents everything with placeholders). The essentials:

| Variable | Purpose |
|---|---|
| `KIMI_API_KEY` | Moonshot Kimi (fallback: `MOONSHOT_API_KEY`) |
| `DEEPSEEK_API_KEY` | DeepSeek |
| `GLM_API_KEY` | Zhipu GLM (fallback: `ZAI_API_KEY`) |
| `DASHSCOPE_API_KEY` | Alibaba Qwen + image generation/editing |
| `MINIMAX_API_KEY` + `MINIMAX_GROUP_ID` | MiniMax (both required) |
| `TAVILY_API_KEY` | Web search tool (optional) |
| `OPENAI_API_KEY` | Remote embeddings for memory (optional) |
| `DATA_DIR` / `WORKSPACE_DIR` | Where generated data / agent files live |
| `HOST` / `PORT` | Web server bind (default `127.0.0.1:5000`) |
| `KUCATOO_API_TOKEN` | Optional bearer token for all `/api/*` routes (see below) |
| `MANAGER_TOKEN` | Optional token for the :5001 server manager (env only, no .env) |
| `HARNESS_LSP_*` | LSP server command/args overrides, idle timeout |

Get provider keys from the **international** portals (kimi.com/code/console,
platform.deepseek.com, z.ai, dashscope-intl, platform.minimax.io) — the code
targets the international endpoints. Language servers are optional external
binaries; the LSP tools report a clear error when one is missing and never
auto-install.

### Authentication (optional)

The app has **no authentication by default** — the intended setup is a
local single user on `127.0.0.1`. Set `KUCATOO_API_TOKEN` in `.env` to require a
bearer token on **every `/api/*` route** (including `/api/query`,
`/api/tools/execute` and `/api/server/stop`):

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # generate one
```

Clients present it as `Authorization: Bearer <token>` or `?token=<token>`
(the query-param form covers header-less clients such as SSE
`EventSource`). The UI keeps working when auth is on: open the page as
`http://<host>:<port>/?token=<token>` once (the token is injected into the
page and persisted to browser localStorage), or type it into the token
field shown in the page header. Pages and static assets stay open; only
`/api/*` is guarded. Token comparison is constant-time
(`hmac.compare_digest`).

If you bind `HOST` to anything other than localhost **without** setting
`KUCATOO_API_TOKEN`, startup logs a prominent warning (it never hard-fails —
trusted-network use is legitimate).

The standalone server manager (`server_manager.py`, :5001) has its own
opt-in `MANAGER_TOKEN` (environment variable only — it does not read
`.env`). It binds `127.0.0.1`, so unset = open is usually fine; if you set
it, use the same value as `KUCATOO_API_TOKEN` so the header Start/Stop/Restart
buttons keep working.

Separately, webhook-triggered workflow schedules accept unauthenticated
triggers unless the schedule sets a `webhook_secret` (HMAC-SHA256); that
opt-in predates `KUCATOO_API_TOKEN` and is unchanged so existing schedules keep
working.

### SkillDAG integration (optional)

The query pipeline can be wired to an external
[SkillDAG](https://github.com/Ericbai06/SkillDAG) sidecar server
(`model_harness/skilldag/`). When enabled, each query's system prompt is
enriched with relevant skills from the graph (read path), and each finished
query/response pair is mined for new reusable skills (write path,
fire-and-forget). It is **off by default** and **fails open** — a sidecar
outage never breaks a query.

Set `SKILLDAG_ENABLED=true` and optionally `SKILLDAG_URL` (default
`http://localhost:8000`), `SKILLDAG_READ_GRAPH` / `SKILLDAG_WRITE_GRAPH`
(default `default`), `SKILLDAG_TIMEOUT`, `SKILLDAG_ENRICH_ENABLED`,
`SKILLDAG_MINE_ENABLED`. The server runs separately
(`python -m skilldag_server`) and needs its own `MOONSHOT_API_KEY` or
`DEEPSEEK_API_KEY` for the mining endpoint; without one, mining silently
no-ops while enrichment keeps working.

## Testing

```bash
venv/Scripts/python.exe -m pytest tests/ -q
```

The suite runs fully offline using fakes and a scripted fake LSP server.
One opt-in integration test runs only when `pylsp` is installed.

### Fast feedback loop

A handful of tests are genuinely slow by nature (1000-write memory bulk
test, real docker container lifecycle, server_manager subprocess/netstat
probes). They carry the `slow` marker, so during development you can skip
them:

```bash
venv/Scripts/python.exe -m pytest tests/ -q -m "not slow"
```

The default `pytest tests/` run still executes everything, including the
`slow` ones.

### Coverage

`pytest-cov` is not installed by default. To measure coverage:

```bash
venv/Scripts/python.exe -m pip install pytest-cov
venv/Scripts/python.exe -m pytest tests/ --cov=model_harness --cov-report=term-missing
```

The included `.coveragerc` targets `model_harness/` and excludes tests,
the venv, and typing-only/defensive lines.

## Project layout

```
run_webapp.py            # entry point (Flask dev server)
model_harness/
  core/                  # config, DTOs, interfaces, provider presets
  mesh/                  # provider adapters + routing mesh
  agents/                # ReAct / reflective / planning agents, modes
  tools/                 # builtin + ported tools, registry, executor
  lsp/                   # JSON-RPC LSP client, per-workspace manager, tools
  memory/                # tiered memory + embeddings
  workflow/              # workflow definitions, scheduling, execution
  skills/                # skill packs
  domains/               # domain knowledge bases / RAG
  user_profiles/         # user profiles and interaction records
  validation/            # runtime validator (Docker build/boot/probe/fix)
  guards/                # content-compliance guards
  web/                   # Flask app, routes, SSE
  factory.py             # wiring / harness construction
tests/                   # pytest suite (offline)
```

## Roadmap

Kucatoo is developed as an open core: the harness, agents, tools, and web
console are MIT-licensed here. Multi-tenant operation, billing, and hosted
management features are developed separately and are not part of this
repository.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports:
[SECURITY.md](SECURITY.md).
