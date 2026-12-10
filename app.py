#!/usr/bin/env python3
"""
Kucatoo-Code — open-source AI harness CLI.

Run the harness from your terminal:

    python app.py                 # interactive chat
    python app.py ask "…"         # one-shot prompt
    python app.py agent "…"       # agent that reads, writes and tests code
    python app.py models          # list models and their API keys
    python app.py doctor          # check your setup
    python app.py validate ./app  # run the workspace's test suite

The agent's writes are scoped to the folder you pass with --workspace.
See README.md for the full beginner tutorial.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer

from model_harness.core.config import is_placeholder_api_key

# Keep a copy of values inherited from the parent before loading .env. Credential
# imports use it to warn when those values will override the edited file next run.
_PARENT_ENV = dict(os.environ)

# Load only the working directory's .env (copy .env.example and add keys).
# Never import credentials from a parent directory or the source checkout.
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=Path.cwd() / ".env")
except Exception:  # noqa: BLE001 — dotenv is optional convenience
    pass

app = typer.Typer(
    help="Kucatoo-Code CLI — chat, ask, or run an agent that writes and tests code.",
    no_args_is_help=False,
    add_completion=False,
)

MODES = ("explore", "plan", "write_no_test", "write_test")
AGENT_TYPES = ("react", "planner", "reflective")

#: Provider API keys the CLI looks for in the environment.
KEY_ENVS = (
    ("KIMI_API_KEY", "Kimi / Moonshot"),
    ("DEEPSEEK_API_KEY", "DeepSeek"),
    ("GLM_API_KEY", "GLM"),
    ("BAILIAN_CODING_PLAN_API_KEY", "Qwen coding plan"),
    ("DASHSCOPE_API_KEY", "DashScope audio / voice"),
    ("MINIMAX_API_KEY", "MiniMax"),
    ("OPENROUTER_API_KEY", "OpenRouter"),
    ("TAVILY_API_KEY", "Tavily"),
)


def _env_key_status(env_name: str) -> str:
    """Report one slot, including documented aliases such as ZAI/Moonshot."""
    from model_harness.core.provider_keys import PROVIDER_KEY_ENV
    names = next((names for names in PROVIDER_KEY_ENV.values()
                  if env_name == names[0]), (env_name,))
    values = [os.environ.get(name) for name in names]
    if not any(values):
        return "not set"
    if all(not value or is_placeholder_api_key(value) for value in values):
        return "placeholder (ignored)"
    return "set"


_loop = None


def _run(coro):
    """Run a coroutine on the process-wide event loop.

    A single persistent loop (not asyncio.run per call): asyncio.run
    creates and CLOSES a fresh loop each time, while the httpx/OpenAI
    clients cached in the mesh outlive any one loop — their connections
    then close on a dead loop, producing the "Event loop is closed"
    traceback on Windows' Proactor loop after an agent run.
    """
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
    return _loop.run_until_complete(coro)


async def _build_harness(workspace: Optional[str] = None):
    """Wire mesh + tools + agents; tools act inside ``workspace``."""
    from model_harness.factory import create_agent_harness
    root = Path(workspace).resolve() if workspace else Path.cwd()
    return await create_agent_harness(workspace_root=root)


def _minimal_harness():
    from model_harness.factory import create_minimal_harness
    return create_minimal_harness()


def _docker_ok() -> bool:
    try:
        from model_harness.validation.docker_backend import docker_available
        return bool(docker_available())
    except Exception:  # noqa: BLE001 — doctor must never crash
        return False


def _footer(resp) -> str:
    model = getattr(resp, "model_used", None) or "?"
    cost = getattr(resp, "cost_usd", None)
    cost_s = f"${cost:.6f}" if isinstance(cost, (int, float)) else "—"
    return f"(model: {model} · cost: {cost_s})"


def _key_status() -> dict:
    status = {}
    for env_name, label in KEY_ENVS:
        status[env_name] = bool(os.environ.get(env_name))
    return status


def _response_text(resp) -> str:
    """Printable text from a QueryResponse. The mesh returns a Message
    object; test doubles and older callers may hand back a plain string."""
    msg = getattr(resp, "message", "") or ""
    return getattr(msg, "content", msg) or ""


#: Slash commands available in interactive chat (printed by /help).
CHAT_COMMANDS = (
    ("/help", "show this command list (/help <cmd> for details)"),
    ("/models", "list available models"),
    ("/model <id>", "switch the model used for answers"),
    ("/clear", "clear the conversation history"),
    ("/compact", "summarize the conversation to shrink token usage"),
    ("/save <name>", "save this conversation as a named session"),
    ("/sessions", "list saved sessions"),
    ("/load <name>", "load a saved session"),
    ("/delete <name>", "delete a saved session"),
    ("/mode <name>", "set the agent mode for /agent runs"),
    ("/workspace <dir>", "set the default workspace for /agent runs"),
    ("/auto-approve", "toggle auto-approval of agent writes (no y/N prompts)"),
    ("/exit", "quit (Ctrl+C also works)"),
    ("/<command> …", 'run any CLI command, e.g. /agent "fix tests" --mode write_test'),
)

#: Detailed help for chat-native commands (/help <cmd>). CLI commands
# (/agent, /doctor, …) render their own --help instead.
CHAT_COMMAND_DETAILS = {
    "/help": (
        "Usage: /help [command]\n"
        "Without arguments, lists all commands. With a command name,\n"
        "shows detailed help — e.g. /help mode or /help agent."
    ),
    "/models": (
        "Usage: /models\n"
        "Lists every model id in the registry. For provider and API-key\n"
        "status as well, run: python app.py models"
    ),
    "/model": (
        "Usage: /model <id>\n"
        "Switches the model used for chat answers. The id must exist in\n"
        "the registry (see /models). Affects chat and /agent runs that\n"
        "don't pass --model themselves."
    ),
    "/clear": (
        "Usage: /clear\n"
        "Forgets the whole conversation: the next message starts a fresh\n"
        "context with no memory of earlier turns."
    ),
    "/compact": (
        "Usage: /compact\n"
        "Asks the model to summarize the conversation so far, then\n"
        "replaces the full history with that summary. Keeps context\n"
        "useful while making later turns cheaper (every turn resends\n"
        "the whole history). Costs one extra model call."
    ),
    "/mode": (
        "Usage: /mode <explore|plan|write_no_test|write_test>\n"
        "Sets the default agent mode, injected into /agent runs that\n"
        "don't pass --mode explicitly. Controls what the agent may do:\n"
        "explore/plan are read-only; write_no_test writes files;\n"
        "write_test writes files and runs tests."
    ),
    "/workspace": (
        "Usage: /workspace [dir]\n"
        "Sets the default workspace for /agent runs (all agent writes\n"
        "stay inside it). Bare /workspace shows the current value.\n"
        "The directory must already exist."
    ),
    "/auto-approve": (
        "Usage: /auto-approve\n"
        "Toggles auto-approval of agent write/exec actions. OFF (the\n"
        "default): each action pauses for a y/N prompt. ON: /agent runs\n"
        "proceed without asking — only enable this in a folder you can\n"
        "afford to lose."
    ),
    "/exit": (
        "Usage: /exit\n"
        "Quits the chat. Ctrl+C or Ctrl+D works too."
    ),
    "/save": (
        "Usage: /save <name>\n"
        "Saves the current session — full conversation history plus the\n"
        "model, mode, workspace and auto-approve settings — to\n"
        "~/.kucatoo/sessions/<name>.json. Overwrites an existing session\n"
        "with the same name."
    ),
    "/sessions": (
        "Usage: /sessions\n"
        "Lists saved sessions with their save date and message count."
    ),
    "/load": (
        "Usage: /load <name>\n"
        "Replaces the current session with a saved one: conversation\n"
        "history and all settings are restored. The current unsaved\n"
        "conversation is lost — /save it first if you care."
    ),
    "/delete": (
        "Usage: /delete <name>\n"
        "Deletes a saved session file. Does not affect the current\n"
        "conversation."
    ),
}

#: Agent modes and what each permits (printed by /help and agent --help).
AGENT_MODES = (
    ("explore", "read-only: the agent can look but not touch"),
    ("plan", "read-only, and produces a plan instead of changes"),
    ("write_no_test", "may write files, but does not run tests"),
    ("write_test", "may write files and run tests"),
)


def _print_chat_help(topic: Optional[str] = None) -> None:
    """Print the command list, or detailed help for one command.

    `/help mode` reads from CHAT_COMMAND_DETAILS; `/help agent` (any CLI
    command) renders that command's own --help output.
    """
    if topic:
        key = topic if topic.startswith("/") else "/" + topic
        if key in CHAT_COMMAND_DETAILS:
            typer.echo(CHAT_COMMAND_DETAILS[key])
            return
        name = topic.lstrip("/")
        if name in _cli_command_names():
            import click
            from typer.main import get_command
            try:
                get_command(app).main(args=[name, "--help"],
                                      standalone_mode=False)
            except click.exceptions.Exit:
                pass
            except click.ClickException as exc:
                exc.show()
            return
        typer.echo(f"  unknown command: {topic} (try /help)")
        return
    for cmd, desc in CHAT_COMMANDS:
        typer.echo(f"  {cmd:<14} {desc}")
    typer.echo("  Chat answers questions. To have an agent build/fix things,")
    typer.echo('  run: /agent "<goal>" --mode <mode>  (or exit and use the CLI)')
    typer.echo("  Modes:")
    for name, desc in AGENT_MODES:
        typer.echo(f"    {name:<15} {desc}")


def _dispatch_cli_command(line: str, auto_approve: bool = False,
                          mode: Optional[str] = None,
                          workspace: Optional[str] = None) -> None:
    """Run a slash-prefixed CLI command in-process (`/agent "goal" --mode …`).

    Parses like the shell (shlex) and dispatches through the same click
    group the command line uses, so every registered command — agent,
    ask, models, doctor, validate — is available inside chat. Runs with
    standalone_mode=False so output and interactive prompts (the write
    approval y/N) go to the real terminal instead of being captured.

    Chat-level defaults (the /auto-approve, /mode and /workspace
    toggles) are injected into `/agent …` runs unless the command
    already specifies the flag explicitly.
    """
    import shlex

    import click
    from typer.main import get_command

    try:
        args = shlex.split(line[1:])
    except ValueError as exc:
        typer.echo(f"  parse error: {exc}")
        return
    if not args:
        _print_chat_help()
        return
    if args[0] == "agent":
        if auto_approve and "--auto-approve" not in args:
            args.append("--auto-approve")
        if mode and "--mode" not in args:
            args.extend(["--mode", mode])
        if (workspace and "--workspace" not in args and "-w" not in args):
            args.extend(["--workspace", workspace])
    try:
        get_command(app).main(args=args, standalone_mode=False)
    except click.exceptions.Exit:
        pass  # command finished (e.g. validate's exit code) — chat continues
    except click.ClickException as exc:
        exc.show()  # usage errors, "No such command", etc.
    except Exception as exc:  # noqa: BLE001 — a failed command must not kill chat
        typer.echo(f"  error: {exc}")


def _sessions_dir() -> Path:
    """Directory holding saved chat sessions (~/.kucatoo/sessions/)."""
    d = Path.home() / ".kucatoo" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _session_file(name: str) -> Path:
    """Path for a session name; rejects anything filesystem-unsafe."""
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError(
            "session names may contain only letters, digits, _ and -")
    return _sessions_dir() / f"{name}.json"


def _make_chat_session():
    """A prompt_toolkit session with persistent arrow-key history, or None.

    Only used when stdin is a real terminal — under pipes/tests (no TTY)
    the caller falls back to builtin input(), which also keeps CliRunner
    and `printf ... | python app.py` working. History persists across runs
    in ~/.kucatoo/chat_history.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory
    except ImportError:
        return None
    try:
        hist = Path.home() / ".kucatoo" / "chat_history"
        hist.parent.mkdir(parents=True, exist_ok=True)
        return PromptSession(history=FileHistory(str(hist)))
    except Exception:  # noqa: BLE001 — history is a nice-to-have
        return None


def _make_slash_completer():
    """prompt_toolkit completer for the / dropdown at the chat prompt.

    Offers the chat-native commands plus every registered CLI command
    (/agent, /ask, /doctor, /validate, …), each with its description in
    the dropdown's side panel. Only activates when prompt_toolkit drives
    the prompt (a real terminal); the input() fallback has no completion.
    """
    try:
        from prompt_toolkit.completion import WordCompleter
    except ImportError:
        return None
    words, meta = [], {}
    for cmd, desc in CHAT_COMMANDS:
        word = cmd.split()[0]
        if word.startswith("/") and "<" not in word:
            words.append(word)
            meta[word] = desc
    for cmd in app.registered_commands:
        name = cmd.name or (
            cmd.callback.__name__.replace("_", "-") if cmd.callback else "")
        if not name:
            continue
        word = "/" + name
        if word not in meta:
            words.append(word)
            meta[word] = (cmd.help or "").strip().splitlines()[0] if cmd.help else ""
    return WordCompleter(words, meta_dict=meta, sentence=True)


def _cli_command_names() -> set:
    """Names of registered CLI commands that /… dispatches to.

    Typer leaves CommandInfo.name None unless one was given explicitly;
    the real command name is derived from the callback's function name
    (underscores become dashes), mirroring typer's own naming."""
    names = set()
    for c in app.registered_commands:
        if c.name:
            names.add(c.name)
        elif c.callback is not None:
            names.add(c.callback.__name__.replace("_", "-"))
    return names


def chat_cmd(
    model: Optional[str] = typer.Option(None, "--model", "-m",
                                        help="Model id to use (default: the registry default)"),
) -> None:
    """Interactive chat. Type your message, then Enter. /exit or Ctrl+C quits."""
    # The no-command callback calls chat_cmd() bare, bypassing typer's
    # option processing — in that case `model` is the raw OptionInfo
    # default object, not None.
    if model is not None and not isinstance(model, str):
        model = None
    harness = _run(_build_harness())
    session = _make_chat_session()
    completer = _make_slash_completer() if session is not None else None
    auto_approve = False  # /auto-approve toggles; applies to /agent runs
    mode = "write_no_test"  # /mode changes; injected into /agent runs
    workspace = str(Path.cwd())  # /workspace changes; injected into /agent runs
    model_label = model or "registry default"
    history: list[dict] = []  # conversation so far; /clear resets it
    typer.echo("Kucatoo-Code chat — code.kucatoo.ai")
    typer.echo("Type /help for commands.")

    def _status_line() -> str:
        return (f"model: {model_label} · mode: {mode} · ws: {workspace} · "
                f"auto-approve: {'on' if auto_approve else 'off'} · "
                f"/help · /auto-approve")

    typer.echo(_status_line())
    while True:
        try:
            if session is not None:
                # prompt_toolkit renders the status as a bottom toolbar
                # below the text input, refreshed on every prompt; typing
                # "/" opens the command dropdown (completer).
                line = session.prompt(
                    "kucatoo> ",
                    bottom_toolbar=lambda: " " + _status_line(),
                    completer=completer,
                ).strip()
            else:
                line = input("kucatoo> ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nBye.")
            return
        if not line:
            continue
        if line == "/exit":
            typer.echo("Bye.")
            return
        if line == "/help" or line.startswith("/help "):
            parts = line.split(None, 1)
            _print_chat_help(parts[1].strip() if len(parts) > 1 else None)
            continue
        if line == "/compact":
            if not history:
                typer.echo("  nothing to compact — no conversation yet")
                continue
            compact_prompt = (
                "Summarize the conversation so far as a compact brief for "
                "your future self: key facts, decisions, user preferences, "
                "and any pending tasks. Terse bullets, no fluff.")
            try:
                resp = _run(harness.provider_mesh.query_complete(
                    compact_prompt, model_id=model,
                    messages=list(history)
                    + [{"role": "user", "content": compact_prompt}]))
                summary = _response_text(resp)
                old_len = len(history)
                history.clear()
                history.append({
                    "role": "system",
                    "content": "Summary of the earlier conversation:\n" + summary,
                })
                typer.echo(f"  compacted — a {len(summary)}-char summary "
                           f"replaces {old_len} messages")
            except Exception as exc:  # noqa: BLE001 — history untouched on failure
                typer.echo(f"  compact failed: {exc}")
            continue
        if line.startswith("/mode "):
            candidate = line.split(None, 1)[1].strip()
            if candidate in MODES:
                mode = candidate
                typer.echo(f"  mode -> {candidate}")
            else:
                typer.echo(f"  unknown mode: {candidate} "
                           f"(one of: {', '.join(MODES)})")
            continue
        if line == "/clear":
            history.clear()
            typer.echo("  conversation cleared")
            continue
        if line.startswith("/save "):
            name = line.split(None, 1)[1].strip()
            try:
                path = _session_file(name)
            except ValueError as exc:
                typer.echo(f"  {exc}")
                continue
            path.write_text(json.dumps({
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "model": model,
                "model_label": model_label,
                "mode": mode,
                "workspace": workspace,
                "auto_approve": auto_approve,
                "history": history,
            }, indent=2), encoding="utf-8")
            typer.echo(f"  saved '{name}' ({len(history)} messages)")
            continue
        if line == "/sessions":
            files = sorted(_sessions_dir().glob("*.json"))
            if not files:
                typer.echo("  no saved sessions")
            for f in files:
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    typer.echo(f"  {f.stem:<20} {data.get('saved_at', '?'):<20} "
                               f"{len(data.get('history', []))} messages")
                except Exception:  # noqa: BLE001 — one bad file must not hide the rest
                    typer.echo(f"  {f.stem:<20} (unreadable)")
            continue
        if line.startswith("/load "):
            name = line.split(None, 1)[1].strip()
            try:
                path = _session_file(name)
            except ValueError as exc:
                typer.echo(f"  {exc}")
                continue
            if not path.exists():
                typer.echo(f"  no session named '{name}' (try /sessions)")
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            history.clear()
            history.extend(data.get("history", []))
            model = data.get("model")
            model_label = data.get("model_label") or model or "registry default"
            if model and model not in getattr(harness, "registry", {}):
                typer.echo(f"  note: model '{model}' is not in the registry")
            if data.get("mode") in MODES:
                mode = data["mode"]
            auto_approve = bool(data.get("auto_approve", auto_approve))
            ws = data.get("workspace")
            if ws and Path(ws).is_dir():
                workspace = ws
            elif ws:
                typer.echo(f"  note: saved workspace {ws} no longer "
                           "exists — keeping current")
            typer.echo(f"  loaded '{name}' ({len(history)} messages)")
            continue
        if line.startswith("/delete "):
            name = line.split(None, 1)[1].strip()
            try:
                path = _session_file(name)
            except ValueError as exc:
                typer.echo(f"  {exc}")
                continue
            if not path.exists():
                typer.echo(f"  no session named '{name}'")
                continue
            path.unlink()
            typer.echo(f"  deleted '{name}'")
            continue
        if line == "/workspace" or line.startswith("/workspace "):
            parts = line.split(None, 1)
            if len(parts) == 1:
                typer.echo(f"  workspace: {workspace}")
            else:
                candidate = str(Path(parts[1].strip()).expanduser().resolve())
                if Path(candidate).is_dir():
                    workspace = candidate
                    typer.echo(f"  workspace -> {candidate}")
                else:
                    typer.echo(f"  not a directory: {candidate}")
            continue
        if line == "/auto-approve":
            auto_approve = not auto_approve
            if auto_approve:
                typer.echo("  auto-approve ON — /agent writes won't ask. "
                           "Only use this in a folder you can afford to lose.")
            else:
                typer.echo("  auto-approve OFF — you'll be asked y/N per write.")
            continue
        if line == "/models":
            try:
                for mid in harness.registry:
                    typer.echo("  " + mid)
            except Exception:
                typer.echo("  (registry unavailable)")
            continue
        if line.startswith("/model "):
            candidate = line.split(None, 1)[1].strip()
            if candidate in getattr(harness, "registry", {}):
                model = candidate
                model_label = candidate
                typer.echo(f"  model -> {candidate}")
            else:
                typer.echo(f"  unknown model: {candidate} (try /models)")
            continue
        if line.startswith("/"):
            head = line[1:].split(None, 1)[0] if line[1:].strip() else ""
            if head in _cli_command_names():
                _dispatch_cli_command(line, auto_approve=auto_approve,
                                      mode=mode, workspace=workspace)
                continue
            # Not in the command list — the "/" is just a "/": fall through
            # and send the line to the model as a normal chat message.
        try:
            # Conversation context: the full history INCLUDING this line
            # goes to the model (when `messages` is given, the adapter
            # sends it as-is — the bare prompt is not appended).
            history.append({"role": "user", "content": line})
            resp = _run(harness.provider_mesh.query_complete(
                line, model_id=model, messages=list(history)))
            text = _response_text(resp)
            typer.echo("\n" + text + "\n")
            history.append({"role": "assistant", "content": text})
            typer.echo(_footer(resp) + "\n")
        except Exception as exc:  # noqa: BLE001 — chat keeps going
            history.pop()  # failed turn — don't poison the history
            typer.echo(f"  error: {exc}")


@app.command()
def ask(
    prompt: str = typer.Argument(..., help="Your question or task — put it in quotes"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
) -> None:
    """One-shot prompt: prints the answer, the model used, and the cost."""
    harness = _run(_build_harness())
    resp = _run(harness.provider_mesh.query_complete(prompt, model_id=model))
    typer.echo(_response_text(resp))
    typer.echo(_footer(resp))


@app.command()
def agent(
    goal: str = typer.Argument(..., help="What the agent should do — put it in quotes"),
    mode: str = typer.Option("write_no_test", "--mode",
                             help="explore (read-only) | plan (read-only + plans) | "
                                  "write_no_test | write_test (writes and runs tests)"),
    agent_type: str = typer.Option("reflective", "--type",
                                   help="react | planner | reflective"),
    workspace: str = typer.Option(".", "--workspace", "-w",
                                  help="Folder the agent works in — all writes stay inside it"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    max_steps: int = typer.Option(15, "--max-steps", help="Step budget (safety cap)"),
    auto_approve: bool = typer.Option(False, "--auto-approve",
                                      help="Skip permission prompts for writes (dangerous — "
                                           "only in a folder you can afford to lose)"),
) -> None:
    """Run an agent that reads, writes, and (in write_test mode) tests code.

    Every file write is scoped to --workspace. Watch it think step by step.

    \b
    Modes (--mode):
      explore        read-only: the agent can look but not touch
      plan           read-only, and produces a plan instead of changes
      write_no_test  may write files, but does not run tests
      write_test     may write files and run tests

    Without --auto-approve you are prompted to approve each write/exec
    action (y/N).
    """
    if mode not in MODES:
        typer.echo(f"error: --mode must be one of {', '.join(MODES)}", err=True)
        raise typer.Exit(code=2)
    if agent_type not in AGENT_TYPES:
        typer.echo(f"error: --type must be one of {', '.join(AGENT_TYPES)}", err=True)
        raise typer.Exit(code=2)

    root = Path(workspace).resolve()
    typer.echo(f"workspace: {root}")
    typer.echo(f"mode: {mode} · agent: {agent_type} · max steps: {max_steps}\n")
    harness = _run(_build_harness(str(root)))
    framework = harness.agent_framework
    try:
        agent_obj = framework.create_agent(
            agent_type, model_id=model, mode=mode,
            # CLI --auto-approve maps to the agent's auto_confirm_tools:
            # it is what lets write/exec tools run without a confirmation
            # prompt. (Passing auto_approve= here TypeErrors — the agent
            # constructor has no such parameter — and the flag was
            # silently dropped by the fallback below.)
            auto_confirm_tools=auto_approve, max_steps=max_steps)
    except TypeError:
        agent_obj = framework.create_agent(agent_type, model_id=model, mode=mode)

    if not auto_approve:
        # Without --auto-approve the confirmation gate blocks every
        # write/exec tool. Install an interactive handler so the user can
        # approve each action y/n instead of the run just dying on
        # "Confirmation required".
        async def _confirm(tool_name, arguments):
            target = ""
            if isinstance(arguments, dict):
                target = (arguments.get("filepath") or arguments.get("path")
                          or arguments.get("cmd") or arguments.get("command") or "")
            typer.echo(f"\nagent wants to run '{tool_name}'"
                       + (f" on: {target}" if target else ""))
            try:
                answer = input("  approve? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return False
            return answer in ("y", "yes")

        agent_obj.confirmation_handler = _confirm

    async def _stream():
        final = None
        async for step in framework.run_agent_streaming(agent_obj, goal):
            final = step
            parts = [f"step {step.step_number}"]
            if step.thought:
                parts.append("thinking…")
            if step.action:
                parts.append(f"action: {step.action}")
            if step.observation:
                obs = str(step.observation).strip().replace("\n", " ")
                if len(obs) > 160:
                    obs = obs[:160] + "…"
                parts.append(f"-> {obs}")
            typer.echo(" · ".join(parts))
            if step.output:
                final = step
        return final

    last = _run(_stream())
    if last is not None and getattr(last, "output", None):
        typer.echo("\n" + str(last.output) + "\n")
    typer.echo("done.")


@app.command()
def models(
    refresh: bool = typer.Option(
        False, "--refresh", help="Refresh the public OpenRouter catalogue first"),
) -> None:
    """List the models in the registry and whether their API key is set."""
    if refresh:
        from model_harness.openrouter import catalog
        try:
            result = catalog.refresh()
        except Exception as exc:  # noqa: BLE001 — retain the offline listing
            result = {"ok": False, "error": str(exc)[:200]}
        if result.get("ok"):
            typer.echo(f"OpenRouter catalogue refreshed: {result.get('count', 0)} models")
        else:
            typer.echo(f"OpenRouter refresh failed: {result.get('error') or 'unknown error'}")
    # Rebuild after an explicit refresh so this listing reads the new cache.
    # Ordinary listing and interactive /models never call catalog.refresh().
    h = _minimal_harness()
    registry = getattr(h, "registry", {}) or {}
    if not registry:
        typer.echo("no models in the registry")
        return
    keys = _key_status()
    typer.echo(f"{'model':<28} {'provider':<14} key")
    typer.echo("-" * 56)
    for model_id, cfg in registry.items():
        provider = str(getattr(cfg, "provider", "") or "?")
        env_name = _env_for_provider(provider)
        marker = _env_key_status(env_name) if env_name else "—"
        if marker == "not set":
            marker = "—"
        typer.echo(f"{model_id:<28} {provider:<14} {marker}")


def _env_for_provider(provider: str) -> Optional[str]:
    mapping = {
        "kimi": "KIMI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "glm": "GLM_API_KEY",
        "qwen": "BAILIAN_CODING_PLAN_API_KEY",
        "dashscope": "DASHSCOPE_API_KEY",
        "minimax": "MINIMAX_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "tavily": "TAVILY_API_KEY",
    }
    for prefix, env_name in mapping.items():
        if provider and prefix in provider.lower():
            return env_name
    return None


@app.command()
def doctor() -> None:
    """Check your setup: Python, API keys, workspace, Docker."""
    typer.echo(f"Python: {sys.version.split()[0]}")
    typer.echo("API keys:")
    for env_name, label in KEY_ENVS:
        typer.echo(f"  {env_name:<18} {_env_key_status(env_name):<8} ({label})")
    typer.echo(f"Workspace (folder agents write into): {Path.cwd().resolve()}")
    typer.echo(f"Docker (for full app validation): "
               f"{'available' if _docker_ok() else 'not detected — optional'}")
    typer.echo("\nNext: set one API key (setx KIMI_API_KEY sk-… on Windows, or "
               "export in your shell), then try: python app.py ask \"Hello!\"")


def _credential_passphrase(*, confirm: bool) -> str:
    """Use a session-only automation secret, or prompt without echoing."""
    automated = os.environ.get("KUCATOO_CREDENTIAL_PASSPHRASE")
    if automated is not None:
        return automated
    return typer.prompt(
        "Passphrase", hide_input=True, confirmation_prompt=confirm)


@app.command()
def export_credentials(
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Env file to read (process values win)"),
    output: Path = typer.Option(
        ..., "--output", help="Encrypted credential package to create"),
    force: bool = typer.Option(
        False, "--force", help="Overwrite an existing output package"),
) -> None:
    """Export provider keys and base URLs as an encrypted package."""
    from model_harness.core import credential_exchange

    passphrase = _credential_passphrase(confirm=True)
    try:
        result = credential_exchange.export_provider_credentials(
            env_file, output, passphrase, force=force)
    except credential_exchange.CredentialExchangeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    except Exception:  # noqa: BLE001 — filesystem errors must stay secret-free
        typer.echo("error: credential export failed", err=True)
        raise typer.Exit(code=1)
    typer.echo(
        f"Exported {len(result['providers'])} provider slot(s) to {output}.")
    typer.echo("Providers: " + ", ".join(result["providers"]))


@app.command()
def import_credentials(
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Env file to update atomically"),
    input_path: Path = typer.Option(
        ..., "--input", help="Encrypted credential package to import"),
    mode: str = typer.Option(
        "merge", "--mode", help="merge preserves unlisted slots; replace removes them"),
) -> None:
    """Import provider credentials with an encrypted pre-import backup."""
    from model_harness.core import credential_exchange

    passphrase = _credential_passphrase(confirm=False)
    try:
        if input_path.stat().st_size > credential_exchange.MAX_PACKAGE_BYTES:
            raise credential_exchange.CredentialExchangeError(
                "credential package is too large")
        package = json.loads(input_path.read_text(encoding="utf-8"))
        result = credential_exchange.import_provider_credentials(
            package, env_file, passphrase, mode=mode,
            parent_environ=_PARENT_ENV)
    except credential_exchange.CredentialExchangeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    except Exception:  # noqa: BLE001 — JSON/filesystem errors stay secret-free
        typer.echo("error: credential import failed", err=True)
        raise typer.Exit(code=1)
    typer.echo(
        f"Imported {len(result['providers'])} provider slot(s) in {mode} mode.")
    typer.echo(f"Encrypted pre-import backup: {result['backup']}")
    typer.echo("Current process updated; the parent shell environment is unchanged.")
    if result["override_warnings"]:
        typer.echo(
            "Parent environment values may override the next run: "
            + ", ".join(result["override_warnings"]))


@app.command()
def setup_credentials(
    provider: str = typer.Option(
        "openrouter", "--provider", help="Provider to configure (default: OpenRouter)"),
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Env file to create or update"),
    base_url: str = typer.Option(
        "", "--base-url", help="Optional custom provider endpoint"),
) -> None:
    """Set one provider key interactively, without a credentials JSON file."""
    from model_harness.core import credential_exchange
    from model_harness.core.provider_keys import PROVIDER_KEY_ENV

    aliases = {"zai": "glm", "moonshot": "kimi", "bailian": "qwen",
               "open-router": "openrouter"}
    selected = aliases.get(provider.strip().lower(), provider.strip().lower())
    if selected not in PROVIDER_KEY_ENV:
        typer.echo("error: provider must be one of: "
                   + ", ".join(PROVIDER_KEY_ENV), err=True)
        raise typer.Exit(code=2)
    api_key = typer.prompt(f"{selected} API key", hide_input=True)
    passphrase = _credential_passphrase(confirm=False)
    try:
        result = credential_exchange.apply_provider_payload(
            [{"provider": selected, "api_key": api_key,
              "base_url": base_url or None}],
            env_file, passphrase, mode="merge", parent_environ=_PARENT_ENV)
    except credential_exchange.CredentialExchangeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    except Exception:  # noqa: BLE001 — filesystem errors never expose the key
        typer.echo("error: credential setup failed", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Configured {selected} in {env_file}.")
    typer.echo(f"Encrypted pre-import backup: {result['backup']}")
    typer.echo("Next: python app.py doctor, then python app.py models")


@app.command()
def validate(
    path: str = typer.Argument(".", help="Folder to test (default: current folder)"),
) -> None:
    """Run the workspace's test suite (pytest when present) — the quick
    check for code the agent just wrote. Full Docker build→boot validation
    is available via the model_harness.validation module."""
    root = Path(path).resolve()
    if not root.is_dir():
        typer.echo(f"error: not a directory: {root}", err=True)
        raise typer.Exit(code=2)
    typer.echo(f"testing: {root}")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=root, capture_output=True, text=True, timeout=600)
    except FileNotFoundError:
        typer.echo("pytest not found — install it: pip install pytest")
        raise typer.Exit(code=1)
    except subprocess.TimeoutExpired:
        typer.echo("tests timed out after 10 minutes", err=True)
        raise typer.Exit(code=1)
    output = (proc.stdout or "") + (proc.stderr or "")
    typer.echo(output[-4000:] if len(output) > 4000 else output)
    if proc.returncode == 0:
        typer.echo("✓ all tests passed")
    elif proc.returncode == 5:
        # pytest exit 5 = no tests collected. An empty folder is not a
        # failing suite — don't suggest a fix-it agent run for it.
        typer.echo("no tests collected — nothing to validate in this folder.")
        raise typer.Exit(code=5)
    else:
        typer.echo("✗ tests failed — see the output above; feed it to the agent:")
        typer.echo("  python app.py agent \"fix the failing tests\" "
                   "--mode write_test -w " + str(root))
        raise typer.Exit(code=proc.returncode)


@app.callback(invoke_without_command=True)
def _default(ctx: typer.Context) -> None:
    """python app.py with no command opens interactive chat."""
    if ctx.invoked_subcommand is None:
        chat_cmd()


if __name__ == "__main__":
    app()
