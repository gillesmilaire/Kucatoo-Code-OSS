# Kucatoo

Kucatoo is an open-source AI IDE console and model harness, built China-first:
it targets the Chinese model ecosystem (Kimi, DeepSeek, GLM, Qwen, MiniMax)
through their international API endpoints, and wraps them in a Flask web app
backed by an async agent harness with tools, memory, workflows, and skills.

Licensed under MIT. Python 3.11+.

## What it does

- **Provider mesh** — one OpenAI-compatible adapter layer over five providers
  (Kimi K3/K2.7, DeepSeek V4, GLM 5.2, Qwen 3.7, MiniMax M3) with per-model
  capability configs, cost/context metadata, routing priorities, and API-key
  fallback env vars.
- **Multimodal + reasoning controls** — vision input (base64 image parts),
  `reasoning_effort` levels where the model supports them, Kimi/GLM-style
  `thinking` toggles (sent via `extra_body`), and replay of
  `reasoning_content` across tool-loop turns.
- **Agent framework** — ReAct, reflective, and planning agents with three
  permission modes (explore / plan / write-test), interactive permission
  gating for write tools, loop detection, retries, and token budgets.
- **Tools** — builtin file/web/python tools plus 46 ported tools: file
  operations, code editing (unified diff, snapshots), git operations,
  execution, validation, regex/AST search, environment detection, image
  generation/editing via DashScope, and LSP-backed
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
- **939-test suite** covering all eight subsystems offline (no network, no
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
| `HOST` / `PORT` | Web server bind (default `0.0.0.0:5000`) |
| `HARNESS_LSP_*` | LSP server command/args overrides, idle timeout |

Get provider keys from the **international** portals (api.moonshot.ai,
platform.deepseek.com, z.ai, dashscope-intl, platform.minimax.io) — the code
targets the international endpoints. Language servers are optional external
binaries; the LSP tools report a clear error when one is missing and never
auto-install.

## Testing

```bash
venv/Scripts/python.exe -m pytest tests/ -q
```

The suite runs fully offline using fakes and a scripted fake LSP server.
One opt-in integration test runs only when `pylsp` is installed.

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
