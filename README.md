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

Pick one provider and sign up for an API key (they all use
OpenAI-compatible endpoints). Then tell Kucatoo-Code where it is:

- **Windows:** `setx KIMI_API_KEY "sk-…"`  (or `DEEPSEEK_API_KEY`,
  `GLM_API_KEY`, `DASHSCOPE_API_KEY`, `MINIMAX_API_KEY`) — then open a
  **new** terminal window.
- **macOS / Linux:** `export KIMI_API_KEY="sk-…"` (add to `~/.bashrc` to
  keep it).
- **Any OS:** copy `.env.example` to `.env`, fill in a key, and the CLI
  reads it automatically.

You can use any one of the five providers — the mesh routes to the
models whose keys you have.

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

Type a message and press Enter. `/help` lists the commands:
`/model <id>` switches models, `/models` lists them, `/exit` (or Ctrl+C)
quits. Chat keeps conversation context between messages (the model sees
the whole session); `/clear` resets it.

### 9. Let an agent build and test something

The agent can read, write, and run tests **inside the folder you give
it**. Create a fresh project folder first so nothing you care about can
be touched:

```bash
mkdir my-app
python app.py agent "Create a Flask API with one endpoint /time that returns the current UTC time as JSON, plus a passing pytest test for it." --mode write_test --workspace my-app
```

Run this from the repo root (where `app.py` lives); `--workspace` is what
points the agent at the fresh folder. Keep the command on a single line —
cmd.exe executes each pasted line separately, so a line break inside the
quoted goal will mangle the command.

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
python app.py validate my-app   # runs pytest in the folder
python app.py models            # models + which API keys are set
```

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
