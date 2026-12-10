# Kucatoo-Code (open source)

Kucatoo-Code is an **MIT-licensed AI model harness** with a simple
command-line interface: chat with models (Kimi, DeepSeek, GLM, Qwen,
MiniMax), ask one-shot questions, or point an **agent** at a folder and
watch it read, write, and test code step by step. This repository is a
**generated export** of the harness primitives from the private
Kucatoo-Code Commercial repository (see NOTICE.md) — the hosted web app,
billing, and fleet console are commercial and are not distributed here.

**No GUI.** This build is terminal-only (`python app.py`). The browser
interface is part of the commercial product.

---

## Beginner tutorial (≈15 minutes, first time)

### 1. Install Python

You need **Python 3.11 or newer**.

- **Windows:** go to <https://www.python.org/downloads/>, click the yellow
  **Download Python 3.x** button, run the installer, and **tick the
  "Add python.exe to PATH" checkbox** before clicking Install Now.
- **Linux (Debian/Ubuntu):**
  `sudo apt update && sudo apt install python3 python3-venv`
- **macOS:** `brew install python` (or download from python.org).

Check it worked — type this in a terminal (see step 2 for how to open one):

```bash
python --version      # Windows / macOS
python3 --version     # Linux
```

You should see 3.11 or newer.

### 2. Open a terminal in the project folder

- **Windows:** press the **Windows key**, type `cmd` (or `PowerShell` or
  `Terminal`), press **Enter**. Then move to the project folder:

  ```bat
  cd C:\path\to\kucatoo-code
  ```

  Tip: type `cd ` (with a trailing space), then **drag the project folder
  from File Explorer into the window** — the path fills itself in.

- **Linux / macOS:** press **Ctrl+Alt+T** (or open Terminal from the app
  menu), then:

  ```bash
  cd /path/to/kucatoo-code
  ```

### 3. Create the virtual environment

A *virtual environment* is a private Python sandbox — it keeps
Kucatoo-Code's packages separate from the rest of your system.

**Windows — easiest (one double-click):** open the project folder in
File Explorer and **double-click `create_venv.bat`**. It creates the
environment, upgrades pip, installs all requirements, and opens a fresh
terminal with the environment already active. From a terminal you can
start it the same way — just type:

```bat
create_venv.bat
```

**Windows — manual:**

```bat
python -m venv venv
venv\Scripts\activate
```

**Linux / macOS — manual:**

```bash
python3 -m venv venv
source venv/bin/activate
```

When the environment is active your prompt starts with `(venv)`.
**Every new terminal** needs the activation step before running the app
(Windows: `venv\Scripts\activate` · Linux/macOS: `source venv/bin/activate`).

### 4. Install the dependencies (skip this if you used the .bat)

```bash
pip install -r requirements.txt
```

### 5. Get an API key

The easiest first setup is OpenRouter (one key unlocks its registered models):

```bash
python app.py setup-credentials
```

Enter your key at the hidden prompt and choose a backup passphrase. This needs
**no credentials JSON**. It creates or merges `.env`, preserves unrelated
settings, and makes an encrypted pre-import backup. OpenRouter is the default;
choose another provider with `--provider kimi`, `--provider deepseek`,
`--provider glm`, `--provider qwen`, `--provider dashscope`, or
`--provider minimax`. Aliases such as `zai` and `moonshot` also work.

Manual alternatives remain available:

- **Windows:** `setx KIMI_API_KEY "sk-…"`  (or `DEEPSEEK_API_KEY`,
  `GLM_API_KEY`, `DASHSCOPE_API_KEY`, `MINIMAX_API_KEY`) — then open a
  **new** terminal window.
- **macOS / Linux:** `export KIMI_API_KEY="sk-…"` (add to `~/.bashrc` to
  keep it).
- **Any OS:** copy `.env.example` to `.env`, fill in a key, and the CLI
  reads it automatically.

Use one provider or several — the mesh routes to the models whose keys you have.

### Portable encrypted provider credentials

Move provider keys and optional base URLs between OSS and commercial
installations with the same encrypted `kucatoo.credentials.v1` package:

```bash
python app.py export-credentials --output kucatoo-provider-credentials.json
python app.py import-credentials --input kucatoo-provider-credentials.json --mode merge
```

Both commands prompt for a hidden passphrase; export asks for confirmation.
For unattended use only, set `KUCATOO_CREDENTIAL_PASSPHRASE` in the current
session (not in `.env` or a file) so no prompt is needed; unset it afterwards.
Export reads the working directory's `.env` and process values (process values
win), and refuses to overwrite a package unless `--force` is given. Import validates and authenticates
the whole package before writing, creates an encrypted pre-import backup under
`backups/credential-imports/`, and atomically updates `.env` and the current
process. `--mode merge` preserves unlisted provider slots; `--mode replace`
removes omitted managed key/base variables while preserving unrelated settings.
Use `--env-file PATH` on either command for a different env file. Any parent
environment variables that can override the next run are reported by name only;
the command never changes the parent shell.

### 6. Check your setup

```bash
python app.py doctor
```

Shows your Python version, which keys are set, your workspace folder, and
whether Docker is available (only needed for full app validation).

### 7. Your first prompt

```bash
python app.py ask "Explain recursion with a short example"
```

Prints the answer, the model it used, and the cost.

### 8. Chat

```bash
python app.py
```

Type a message and press Enter. `/model <id>` switches models,
`/models` lists them, `/exit` (or Ctrl+C) quits.

### 9. Let an agent build and test something

The agent can read, write, and run tests **inside the folder you give
it**. Create a fresh project folder first so nothing you care about can
be touched:

```bash
mkdir my-app && cd my-app
python app.py agent "Create a Flask API with one endpoint /time that
returns the current UTC time as JSON, plus a passing pytest test for
it." --mode write_test --workspace .
```

`--mode` controls what the agent may do:

| Mode | Writes files? | Runs tests? |
|---|---|---|
| `explore` | no (read-only) | no |
| `plan` | no (produces a plan) | no |
| `write_no_test` | yes | no |
| `write_test` | yes | yes |

You'll see each step (thought → action → observation) as it happens.
Every write is scoped to `--workspace`; `--max-steps` caps how long it
runs. `--auto-approve` skips write-permission prompts — only use it in a
throwaway folder.

### 10. Check the result

```bash
python app.py validate .        # runs pytest in the folder
python app.py models            # models + which API keys are set
```

Model listing is **offline by default**: both `python app.py models` and the
interactive `/models` command read the local OpenRouter cache or the committed
snapshot, without making a network request. To update that cache explicitly,
run:

```bash
python app.py models --refresh
```

This fetches OpenRouter's public model catalogue once, then rebuilds and prints
the current listing. If the refresh fails, the previous cache or snapshot is
still listed. OpenRouter inference is BYOK: set your own `OPENROUTER_API_KEY`;
refreshing the public catalogue does not require or send that key.

### Troubleshooting

| Problem | Fix |
|---|---|
| `'python' is not recognized…` / `command not found` | Python is not installed or not on PATH — redo step 1 (tick "Add python.exe to PATH"), then open a new terminal |
| `(venv)` missing from the prompt | Activate the environment (step 3) before running anything |
| `error: …API_KEY not set` | Set the key in step 5, then open a new terminal |
| `unknown model: …` | Run `python app.py models` for the real ids |
| Agent wants to write outside the folder | That's the safety scoping — run it with `--workspace` inside the project folder |
| Tests fail | Feed the output back to the agent: `python app.py agent "fix the failing tests" --mode write_test -w .` |
| No pytest | `pip install pytest` |

### Using it as a library

The primitives live under `model_harness/` (`core`, `mesh`, `agents`,
`tools`, `memory`, `workflow`, `skills`):

```python
import asyncio
from model_harness.factory import create_agent_harness

async def main():
    harness = await create_agent_harness()
    resp = await harness.provider_mesh.query_complete("Hello!")
    print(resp.message, resp.cost_usd)

asyncio.run(main())
```

Offline smoke checks (no network, no API keys):

```bash
python run_evals.py --demo     # scripted demo suite against fake agents
python test_recall.py          # memory recall smoke test
pytest tests                   # the OSS test subset
```

For the optional local-embedding stack (semantic memory recall), install
`requirements-full.txt` instead of the slim `requirements.txt`.
