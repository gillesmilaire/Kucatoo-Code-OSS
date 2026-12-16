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

The shorter `/export` and `/import` commands (also available as `python app.py
export` / `python app.py import`) use the same implementation. Encryption is the
default. Add `--plain` to write or read an explicitly versioned, unencrypted
JSON package. Plain exports contain provider secrets and require no passphrase;
plain imports still prompt for a passphrase so the pre-import backup remains
encrypted. Secrets are never printed to the terminal.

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

### 8. Interactive agent

```bash
python app.py
```

Type a task or question and press Enter. By default, ordinary prompts run the
**full agent**, including filesystem, command, test, and other configured tools,
with step-by-step thought/action/observation output. Use `/mode chat` or
`/mode direct` for a simple conversational, tool-less completion path instead.
Use `/mode agent` or `/mode agentic` to restore the full agent. The interaction
mode and agent permission persist across sessions. In a real terminal, typing
a slash command followed by a space displays accepted arguments in a completion
dropdown, filtered as you continue typing. This includes interaction modes,
static flags, registered models, saved sessions, reference IDs, and bounded
workspace paths.

The default agent permission is `write_no_test`, and the default workspace is
the current folder. Use `/mode write_test` to allow tests, `/workspace <dir>` to
scope the agent to another folder, and `/model <id>` to switch models. Writes
ask for confirmation unless you explicitly enable `/auto-approve`. `/clear`
resets session context; `/help` lists all commands. For an explicitly tool-less
one-shot answer inside the session, use `/ask "your question"`; explicit
`/agent` runs are also available as one-off overrides. Direct answers from
`/mode chat`, `/ask`, and `/compact` stream and flush chunks immediately as the
provider returns them; agent execution continues to stream step, action, and
observation events.

Create and immediately select a fresh workspace with `/workspace new "my-app"`.
Missing parent directories are created, no Git repository is initialized, and
an existing target is never overwritten. Continue to use `/workspace <dir>` to
select an existing directory.

The `chat`/`agent` interaction mode, `/model`, `/mode`, `/max-steps`, local
`/workspace`, and `/auto-approve` settings are saved to
`~/.kucatoo/settings.json` whenever they change and restored on the next launch. Auto-approve therefore remains enabled between sessions until you
explicitly toggle it off. Conversation history is still saved only through
`/save <name>`. Rename a saved session with `/rename <old> <new>`; the JSON is
preserved and an existing destination is never overwritten.

Use `/max-steps <n>` to set a positive step budget for ordinary and explicit
agent runs. Bare `/max-steps` shows the current value. When a run reaches its
cap without finishing, the CLI offers **20 more steps**, **60 more steps**, or
**Stop**; approving an extension resumes the same run.

Use `/settings` to inspect the live model, mode, workspace, max steps,
auto-approve state, and settings-file location without exposing API keys. Use `/dir` to list the
active workspace's immediate files and subdirectories, or `/dir "nested/folder"`
for a workspace-contained subdirectory. `/dir` reuses the read-only
`list_files` tool and never changes the workspace.

#### Token and time reporting

The CLI appends content-free usage events to `data/usage.jsonl` with workspace,
session, provider, actual serving model, input/output tokens, and elapsed time.
Named sessions retain their session ID; `/settings` displays it.

```text
/usage                         # current session
/usage all                     # all stored records
/usage workspace [path]        # current or named workspace
/usage session [id]            # current or explicit session
/usage model <model-id>        # one model across sessions
```

Reports show per-event token/time data plus totals. No prompts, responses, tool
arguments, credentials, or reference contents are written to the usage log.

#### ZIP archives and transfers

Create and extract archives inside the active workspace:

```text
/zip [source] [archive.zip]              # source defaults to the workspace
/unzip <archive.zip> [new-directory]
/upload <archive.zip> <https-url>
/download <https-url> [archive.zip]
```

The same operations work outside interactive mode as `python app.py zip …`,
`python app.py unzip …`, `python app.py upload …`, and `python app.py download …`;
all accept `--workspace <dir>`. Archive destinations must be new. Extraction
rejects traversal, absolute/drive paths, symlinks, invalid archives, and
excessive expanded content.

Upload and download require a separate y/N confirmation before any network
request. Upload sends the archive contents to the specified host using HTTP PUT.
Direct CLI transfers support HTTP, HTTPS, local/private hosts, and optional
embedded URL credentials for local testing. The confirmation warns about HTTP
and credentials without displaying secrets. Transfers do not inherit ambient
proxy credentials or cookies, follow redirects, or read/write outside the
selected workspace.

#### Gitignore management

Use `/gitignore` to display the active workspace `.gitignore`, `/+gitignore
"dist/"` to append a pattern without duplication, and `/-gitignore "dist/"` to
remove exact matching lines. The same commands are available standalone with
`--workspace`. They edit only `.gitignore` and never invoke Git.

#### Local HTTPS certificates

Generate a self-signed certificate and private key with `/cert` or
`/certificate`. The default creates `certs/localhost.crt` and
`certs/localhost.key` in the active workspace, with SANs for localhost, IPv4,
and IPv6 loopback:

```text
/cert
/cert app.example.test --days 90
/certificate --force
```

Standalone equivalents accept `--workspace <dir>`. Existing pairs are not
replaced unless `--force` is explicit. Supply the printed paths as your app's
SSL `certfile`/`keyfile` settings. Self-signed certificates require local trust
and are intended for development, not production identity.

#### Read-only references (`/ref`)

Grant the agent read access to material outside the workspace without making
that material writable. Local files, folders, HTTPS pages, and text PDFs are
supported; folder grants retain the registry's traversal, symlink, and common
secret/dependency exclusions. References persist under `data/references/`.

```text
/ref add "docs/spec.pdf" --name "Product specification"
/ref add "../shared-documents" --name "Shared docs"
/ref add https://example.com/documentation --name "Upstream docs" --global
/ref                                      # list grants and IDs
/ref disable <id>                         # temporarily revoke access
/ref enable <id>
/ref remove <id>                          # remove the grant, not the source
```

`/ref <source>` is shorthand for `/ref add <source>`. Relative paths resolve
against the current `/workspace`, and grants default to that workspace only;
`--global` permits use in any workspace. Available references appear in the
agent's system context. The agent uses `reference_list`, `reference_read`, and
`reference_search` to inspect them; these tools never write. PDF extraction is
bounded to 40 pages and 20,000 characters per read.

For convenience, `/workspace https://example.com/docs` adds a current-workspace
web reference instead of attempting to turn the URL into a local directory.
The local workspace remains unchanged and continues to bound all writes.

Multi-page website crawls use `reference_crawl`. Before fetching the starting
page or any links, the agent retrieves the origin's `/robots.txt`, displays the
result, and asks whether to proceed. You may proceed even when a directive
disallows the crawl—for example when testing your own site or an authorized
customer site—but the decision is always yours. This consent is not bypassed by
`/auto-approve`. Crawls are read-only and capped at 20 pages, depth 3, and
100,000 extracted characters. Ordinary single-page reads do not trigger the
crawl consent flow.

### 9. Run an agent directly

The same agent is available as a one-shot command. It can read, write, and run
tests **inside the folder you give it**. Create a fresh project folder first
so nothing you care about can be touched:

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

Every write is scoped to `--workspace`; `--max-steps` caps how long it runs.
`--auto-approve` skips write-permission prompts — only use it in a throwaway
folder.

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
