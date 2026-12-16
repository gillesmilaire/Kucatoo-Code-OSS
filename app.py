#!/usr/bin/env python3
"""
Kucatoo-Code — open-source AI harness CLI.

Run the harness from your terminal:

    python app.py                 # interactive agent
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
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import filelock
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


async def _ask_user(prompt, choices, multi):
    """Render agent questions, including the existing step-cap extension."""
    text = prompt.get("text", "") if isinstance(prompt, dict) else str(prompt)
    typer.echo("\n" + text)
    choices = list(choices or [])
    for index, choice in enumerate(choices, 1):
        typer.echo(f"  {index}. {choice}")
    stop = next((choice for choice in choices
                 if str(choice).strip().lower() == "stop"), None)
    try:
        answer = input("  choice: " if choices else "  answer: ").strip()
    except (EOFError, KeyboardInterrupt):
        return stop
    if not answer and stop is not None:
        return stop
    if choices and answer.isdigit():
        index = int(answer) - 1
        if 0 <= index < len(choices):
            return choices[index]
    if choices:
        selected = next((choice for choice in choices
                         if str(choice).strip().lower() == answer.lower()), None)
        if selected is not None:
            return selected
    return answer


def _crawl_consent(request: dict) -> bool:
    """Show robots first and let the local user decide whether to crawl."""
    robots = request.get("robots") or {}
    typer.echo(f"\nWebsite crawl requested: {request.get('url', '')}")
    typer.echo(f"robots.txt: {robots.get('url', '')}")
    if robots.get("error"):
        typer.echo(f"  unavailable: {robots['error']}")
    elif robots.get("allowed") is False:
        typer.echo("  The requested start URL is disallowed by robots.txt.")
    elif robots.get("allowed") is True:
        typer.echo("  The requested start URL is allowed by robots.txt.")
    if robots.get("content"):
        typer.echo("\n--- robots.txt ---\n" + robots["content"]
                   + "\n--- end robots.txt ---")
    typer.echo("Proceed only where you are authorized (for example, your own "
               "site or a customer site being tested).")
    try:
        answer = input("  Proceed with this crawl regardless? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")


def _build_harness(workspace: Optional[str] = None):
    """Return the harness coroutine after installing CLI reference callbacks.

    Setting contextvars synchronously makes them visible to chat-native /ref
    commands and to the subsequent agent/tool execution.
    """
    from model_harness import references
    from model_harness.factory import create_agent_harness

    # The local terminal user explicitly manages read-only grants with /ref.
    # A stable identity keeps those grants persistent across CLI processes.
    references.set_principal("local-cli", is_operator=True)
    references.set_crawl_consent_handler(_crawl_consent)
    root = Path(workspace).resolve() if workspace else Path.cwd()
    return create_agent_harness(workspace_root=root)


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


def _record_usage(harness, *, workspace: str, session_id: str, model_id: str,
                  token_usage: dict, duration_ms: float) -> None:
    """Persist one content-free usage event without interrupting the run."""
    try:
        from model_harness.usage import UsageLog

        cfg = getattr(harness, "registry", {}).get(model_id)
        UsageLog(Path.cwd() / "data" / "usage.jsonl").record(
            workspace=workspace, session_id=session_id,
            provider=str(getattr(cfg, "provider", "") or "unknown"),
            model_id=model_id or "unknown",
            prompt_tokens=int(token_usage.get(
                "prompt_tokens", token_usage.get("prompt", 0)) or 0),
            completion_tokens=int(token_usage.get(
                "completion_tokens", token_usage.get("completion", 0)) or 0),
            duration_ms=duration_ms,
        )
    except Exception:  # noqa: BLE001 — telemetry must never stop model work
        pass


def _print_usage(records: list[dict]) -> None:
    if not records:
        typer.echo("  no matching usage records")
        return
    prompt_total = 0
    completion_total = 0
    duration_total = 0.0
    for event in records:
        prompt = int(event.get("prompt_tokens", 0) or 0)
        completion = int(event.get("completion_tokens", 0) or 0)
        duration = float(event.get("duration_ms", 0.0) or 0.0)
        prompt_total += prompt
        completion_total += completion
        duration_total += duration
        typer.echo(
            f"  {event.get('timestamp', '?')} · {event.get('provider', '?')}/"
            f"{event.get('model_id', '?')} · workspace={event.get('workspace', '?')}"
            f" · session={event.get('session_id', '?')} · in={prompt} "
            f"out={completion} · {duration:.0f}ms")
    typer.echo(
        f"  total: {len(records)} events · in={prompt_total} "
        f"out={completion_total} · tokens={prompt_total + completion_total} "
        f"· time={duration_total / 1000:.3f}s")


def _handle_usage(line: str, workspace: str, session_id: str) -> None:
    """Report usage for current/all sessions, a workspace, session, or model."""
    from model_harness.usage import UsageLog

    args = line.split()
    view = args[1] if len(args) > 1 else "session"
    value = " ".join(args[2:]).strip() if len(args) > 2 else ""
    filters = {}
    if view == "session":
        filters["session_id"] = value or session_id
    elif view == "workspace":
        filters["workspace"] = value or workspace
    elif view == "model":
        if not value:
            typer.echo("  usage: /usage model <id>")
            return
        filters["model_id"] = value
    elif view != "all":
        typer.echo("  usage: /usage [all|workspace [path]|session [id]|model <id>]")
        return
    try:
        records = UsageLog(Path.cwd() / "data" / "usage.jsonl").read(
            limit=100, **filters)
    except (OSError, filelock.Timeout) as exc:  # type: ignore[name-defined]
        typer.echo(f"  usage read error: {exc}")
        return
    typer.echo(f"Usage ({view}{': ' + value if value else ''}; latest 100 max):")
    _print_usage(records)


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


async def _stream_query(harness, prompt: str, *, model: Optional[str] = None,
                        messages: Optional[list[dict]] = None):
    """Stream and flush direct model chunks, preserving QueryResponse metadata."""
    from model_harness.core.interfaces import Message, QueryResponse

    mesh = harness.provider_mesh
    start = time.monotonic()
    if hasattr(mesh, "query"):
        chunks = []
        kwargs = {"model_id": model}
        if messages is not None:
            kwargs["messages"] = messages
        async for chunk in mesh.query(prompt, **kwargs):
            text = str(chunk or "")
            if not text:
                continue
            sys.stdout.write(text)
            sys.stdout.flush()
            chunks.append(text)
        sys.stdout.write("\n")
        sys.stdout.flush()
        elapsed = time.monotonic() - start
        usage = getattr(mesh, "_last_usage", {}) or {}
        tokens = {
            "prompt": usage.get("prompt_tokens", 0),
            "completion": usage.get("completion_tokens", 0),
        }
        tokens["total"] = tokens["prompt"] + tokens["completion"]
        return QueryResponse(
            message=Message(role="assistant", content="".join(chunks)),
            model_used=(getattr(mesh, "_last_successful_model", "")
                        or model or "unknown"),
            cost_usd=float(getattr(mesh, "_last_cost", 0.0) or 0.0),
            tokens=tokens,
            elapsed_sec=elapsed,
        )

    # Test doubles and legacy meshes may expose only the complete-query API.
    resp = await mesh.query_complete(
        prompt, model_id=model, **({"messages": messages} if messages else {}))
    sys.stdout.write(_response_text(resp) + "\n")
    sys.stdout.flush()
    return resp


def _agent_goal(prompt: str, history: list[dict]) -> str:
    """Carry interactive session context into a fresh agent run."""
    if not history:
        return prompt
    context = "\n\n".join(
        f"{str(message.get('role', 'unknown')).upper()}:\n"
        f"{message.get('content', '')}"
        for message in history
    )
    return (
        "Use this earlier interactive session as context for the current "
        "request. Do not repeat earlier work unless it is needed again.\n\n"
        f"{context}\n\nCURRENT REQUEST:\n{prompt}"
    )


_REF_USAGE = """Usage: /ref [list]
       /ref add <file|folder|https-url> [--name <name>] [--global]
       /ref <source> (shorthand for add)
       /ref enable|disable|remove <id>

Adds a persistent read-only reference for the agent. Relative paths resolve
against the current /workspace and are limited to that workspace by default.
--global makes a reference available in every workspace. Removing a reference
only removes the grant; it never modifies the source."""


def _reference_source(record: dict) -> str:
    source = record.get("source") or {}
    if record.get("type") == "local":
        return str(source.get("path", ""))
    if record.get("type") == "web":
        return str(source.get("url", ""))
    if record.get("type") == "github":
        return f"github:{source.get('owner', '')}/{source.get('repo', '')}"
    return str(source.get("catalog_id", "catalog"))


def _handle_ref_command(line: str, workspace: str) -> Optional[dict]:
    """Manage grants; return the new record after a successful add."""
    import shlex

    from model_harness import references

    try:
        # POSIX shlex silently removes every backslash from an unquoted
        # Windows path (F:\Kucatoo becomes F:Kucatoo). Non-POSIX splitting
        # preserves drive paths; remove only matching outer quotes so quoted
        # paths and --name values containing spaces still work.
        args = [
            value[1:-1] if (len(value) >= 2 and value[0] == value[-1]
                            and value[0] in {"\"", "'"}) else value
            for value in shlex.split(line, posix=False)[1:]
        ]
        if not args or args == ["list"]:
            records = references.list_records(active_workspace=workspace)
            if not records:
                typer.echo("  no references (add one with /ref add <source>)")
                return
            for record in records:
                state = ("available" if record.get("available")
                         else str(record.get("reason") or "unavailable"))
                scope = ("global" if record.get("scope") == "any_workspace"
                         else str(record.get("scope", "current_workspace")))
                typer.echo(
                    f"  {record['name']} · {record['type']} · {record['id']}\n"
                    f"    {_reference_source(record)}\n"
                    f"    {state} · {scope} · read-only")
            return

        action = args[0]
        if action in {"enable", "disable", "remove"}:
            if len(args) != 2:
                typer.echo(_REF_USAGE)
                return
            if action == "remove":
                references.remove_record(args[1])
                typer.echo(f"  reference removed: {args[1]}")
            else:
                record = references.set_enabled(args[1], action == "enable")
                typer.echo(f"  reference {action}d: {record['name']} ({record['id']})")
            return

        if action == "add":
            args = args[1:]
        source_args = []
        name = None
        global_grant = False
        index = 0
        while index < len(args):
            value = args[index]
            if value == "--global":
                global_grant = True
            elif value == "--name":
                index += 1
                if index >= len(args):
                    raise ValueError("--name requires a value")
                name = args[index]
            elif value.startswith("--"):
                raise ValueError(f"unknown /ref option: {value}")
            else:
                source_args.append(value)
            index += 1
        if len(source_args) != 1:
            typer.echo(_REF_USAGE)
            return

        raw_source = source_args[0]
        if raw_source.lower().startswith("https://"):
            reference_type = "web"
            source = raw_source
            default_name = urlsplit(raw_source).hostname or raw_source
        else:
            if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw_source):
                raise ValueError("web references require an HTTPS URL")
            reference_type = "local"
            path = Path(raw_source).expanduser()
            if not path.is_absolute():
                path = Path(workspace) / path
            path = path.resolve()
            source = str(path)
            default_name = path.name or str(path)
        record = references.add_record(
            name or default_name, reference_type, source,
            scope="any_workspace" if global_grant else "current_workspace",
            active_workspace=workspace)
        typer.echo(
            f"  reference added: {record['name']} · {record['type']} · "
            f"{record['id']}\n    {_reference_source(record)}\n"
            f"    {record['scope']} · read-only")
        return record
    except (references.ReferenceError, ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"  ref error: {exc}")


def _handle_dir_command(line: str, workspace: str, harness) -> None:
    """Use the registered workspace-safe list_files tool for /dir."""
    parts = line.split(None, 1)
    target = parts[1].strip() if len(parts) > 1 else "."
    if (len(target) >= 2 and target[0] == target[-1]
            and target[0] in {"\"", "'"}):
        target = target[1:-1]
    try:
        from model_harness.tools.ported import common

        common.set_workspace_root(Path(workspace))
        registry = getattr(getattr(harness, "tool_system", None), "registry", None)
        tool = registry.get("list_files") if registry is not None else None
        if tool is None:
            raise RuntimeError("list_files tool is unavailable")
        typer.echo(tool.fn(directory=target or ".", pattern="*", recursive=False))
    except Exception as exc:  # noqa: BLE001 — command errors must not kill chat
        typer.echo(f"  dir error: {exc}")


#: Slash commands available in interactive chat (printed by /help).
CHAT_COMMANDS = (
    ("/help", "show this command list (/help <cmd> for details)"),
    ("/models", "list available models"),
    ("/model <id>", "switch the model used by the agent"),
    ("/clear", "clear the conversation history"),
    ("/compact", "summarize the conversation to shrink token usage"),
    ("/save <name>", "save this conversation as a named session"),
    ("/sessions", "list saved sessions"),
    ("/load <name>", "load a saved session"),
    ("/rename <old> <new>", "rename a saved session without overwriting"),
    ("/delete <name>", "delete a saved session"),
    ("/mode <name>", "set the mode for agent runs"),
    ("/max-steps [n]", "show or set the persistent agent step budget"),
    ("/workspace <dir>", "set the default agent workspace"),
    ("/dir [path]", "list directory contents inside the active workspace"),
    ("/settings", "show current model, mode, workspace, and approval settings"),
    ("/usage [view]", "show token use and time by session/workspace/model"),
    ("/ref [source]", "list or add persistent read-only references"),
    ("/zip [source] [out]", "create a ZIP inside the active workspace"),
    ("/unzip <archive> [out]", "safely extract a ZIP into a new directory"),
    ("/upload <zip> <url>", "upload a ZIP to HTTP(S) after confirmation"),
    ("/download <url> [zip]", "download HTTP(S) ZIP after confirmation"),
    ("/gitignore", "show the active workspace .gitignore"),
    ("/+gitignore <pattern>", "add a pattern without duplication"),
    ("/-gitignore <pattern>", "remove an exact gitignore pattern"),
    ("/export …", "export credentials (encrypted by default, --plain optional)"),
    ("/import …", "import credentials with an encrypted backup"),
    ("/certificate [host]", "generate a self-signed local HTTPS certificate"),
    ("/cert [host]", "short alias for /certificate"),
    ("/auto-approve", "toggle auto-approval of agent writes (no y/N prompts)"),
    ("/exit", "quit (Ctrl+C also works)"),
    ("/<command> …", 'run any CLI command, e.g. /ask "explain recursion"'),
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
        "Switches the model used for agent runs. The id must exist in\n"
        "the registry (see /models). Also affects explicit /agent runs\n"
        "that don't pass --model themselves."
    ),
    "/dir": (
        "Usage: /dir [path]\n"
        "Lists files and immediate subdirectories in the active workspace,\n"
        "or in a workspace-contained path. Uses the existing list_files tool."
    ),
    "/settings": (
        "Usage: /settings\n"
        "Shows the live interaction mode, model, agent mode, workspace,\n"
        "max steps, session, auto-approve state, and settings-file location.\n"
        "Never prints API keys."
    ),
    "/usage": (
        "Usage: /usage [all]\n"
        "       /usage workspace [path]\n"
        "       /usage session [id]\n"
        "       /usage model <id>\n"
        "Shows provider/model input/output tokens and elapsed time. Bare\n"
        "/usage filters to the current session. No model content is logged."
    ),
    "/max-steps": (
        "Usage: /max-steps [positive-integer]\n"
        "Shows or sets the persistent step budget for ordinary and /agent\n"
        "runs. At the cap, choose 20 more, 60 more, or Stop."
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
        "Usage: /mode <chat|direct|agent|agentic|explore|plan|write_no_test|write_test>\n"
        "chat/direct selects tool-less conversational completion; agent/agentic\n"
        "selects the full tool-capable agent. explore/plan are read-only;\n"
        "write_no_test writes files; write_test writes files and runs tests.\n"
        "The interaction mode persists between sessions."
    ),
    "/workspace": (
        "Usage: /workspace [dir|https-url]\n"
        "       /workspace new <path>\n"
        "Sets the default local agent workspace (all writes stay inside\n"
        "it). 'new' creates the directory and parents, then selects it;\n"
        "existing targets are never overwritten. An HTTPS URL is added as\n"
        "a read-only reference instead; the local write workspace stays\n"
        "unchanged. Bare /workspace shows the current value."
    ),
    "/ref": _REF_USAGE,
    "/auto-approve": (
        "Usage: /auto-approve\n"
        "Toggles auto-approval of agent write/exec actions. OFF (the\n"
        "default): each action pauses for a y/N prompt. ON: agent runs\n"
        "proceed without asking. This setting persists between sessions —\n"
        "only enable it in a folder you can afford to lose."
    ),
    "/exit": (
        "Usage: /exit\n"
        "Quits the interactive agent. Ctrl+C or Ctrl+D works too."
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
    "/rename": (
        "Usage: /rename <old> <new>\n"
        "Renames a saved session without changing its contents. The source\n"
        "must exist and an existing destination is never overwritten. Does\n"
        "not alter the current in-memory conversation or settings."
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
    typer.echo("  Ordinary prompts run the full agent with its tools.")
    typer.echo('  For a tool-less answer, run: /ask "<question>"')
    typer.echo("  Modes:")
    for name, desc in AGENT_MODES:
        typer.echo(f"    {name:<15} {desc}")


def _dispatch_cli_command(line: str, auto_approve: bool = False,
                          mode: Optional[str] = None,
                          workspace: Optional[str] = None,
                          max_steps: int = 15,
                          session_id: Optional[str] = None) -> None:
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
        # Preserve unquoted Windows drive paths while retaining quoted values.
        args = [
            value[1:-1] if (len(value) >= 2 and value[0] == value[-1]
                            and value[0] in {"\"", "'"}) else value
            for value in shlex.split(line[1:], posix=False)
        ]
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
        if "--max-steps" not in args:
            args.extend(["--max-steps", str(max_steps)])
        if session_id and "--session-id" not in args:
            args.extend(["--session-id", session_id])
    if (args[0] in {"zip", "unzip", "upload", "download", "gitignore",
                    "+gitignore", "-gitignore", "certificate", "cert"}
            and workspace and "--workspace" not in args):
        args.extend(["--workspace", workspace])
    if args[0] == "-gitignore":
        # Click would otherwise parse the requested command name as an option.
        args.insert(0, "--")
    try:
        get_command(app).main(args=args, standalone_mode=False)
    except click.exceptions.Exit:
        pass  # command finished (e.g. validate's exit code) — chat continues
    except click.ClickException as exc:
        exc.show()  # usage errors, "No such command", etc.
    except Exception as exc:  # noqa: BLE001 — a failed command must not kill chat
        typer.echo(f"  error: {exc}")


def _settings_file() -> Path:
    return Path.home() / ".kucatoo" / "settings.json"


def _load_chat_settings() -> dict:
    """Read persistent interactive settings without blocking startup."""
    path = _settings_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("settings root is not an object")
        return data
    except (OSError, ValueError, UnicodeError) as exc:
        typer.echo(f"  note: could not load saved settings: {exc}")
        return {}


def _save_chat_settings(*, model: Optional[str], mode: str,
                        workspace: str, auto_approve: bool,
                        max_steps: int, interaction_mode: str = "agent") -> None:
    """Persist current interactive settings; a failed save never kills chat."""
    path = _settings_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "model": model,
            "mode": mode,
            "workspace": workspace,
            "auto_approve": auto_approve,
            "max_steps": max_steps,
            "interaction_mode": interaction_mode,
        }, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        typer.echo(f"  note: could not save settings: {exc}")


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


class _SlashCompleter:
    """Complete slash commands and guide arguments for every command."""

    _MODE_META = {
        "chat": "simple tool-less conversation",
        "direct": "alias for chat",
        "agent": "full tool-capable agent",
        "agentic": "alias for agent",
        "explore": "read-only exploration",
        "plan": "read-only planning",
        "write_no_test": "write files without tests",
        "write_test": "write files and run tests",
    }
    _COMMAND_META = {
        "/usage": {
            "all": "all sessions/workspaces", "workspace": "filter by workspace",
            "session": "filter by session", "model": "filter by model",
        },
        "/workspace": {"new": "create and select a workspace"},
        "/max-steps": {
            "15": "default step budget", "20": "20 steps", "40": "40 steps",
            "60": "60 steps",
        },
        "/agent": {
            "--mode": "agent permission", "--model": "model override",
            "--workspace": "workspace path", "--max-steps": "step cap",
            "--auto-approve": "skip write confirmations",
        },
        "/ref": {
            "list": "list grants", "add": "add a source", "enable": "enable a grant",
            "disable": "disable a grant", "remove": "remove a grant",
            "--global": "allow every workspace", "--name": "reference display name",
        },
        "/export": {
            "--plain": "unencrypted JSON", "--force": "overwrite output",
            "--env-file": "source env file", "--output": "output package",
        },
        "/import": {
            "--plain": "unencrypted JSON", "--mode": "merge or replace",
            "--env-file": "destination env file", "--input": "input package",
        },
        "/certificate": {
            "localhost": "localhost certificate", "127.0.0.1": "IPv4 loopback",
            "::1": "IPv6 loopback", "--days": "validity days",
            "--force": "regenerate existing pair",
        },
        "/cert": {
            "localhost": "localhost certificate", "127.0.0.1": "IPv4 loopback",
            "::1": "IPv6 loopback", "--days": "validity days",
            "--force": "regenerate existing pair",
        },
        "/zip": {"--workspace": "archive workspace"},
        "/unzip": {"--workspace": "extraction workspace"},
        "/upload": {"--workspace": "upload workspace"},
        "/download": {"--workspace": "download workspace"},
    }

    def __init__(self, base, harness=None, workspace=None):
        self.base = base
        self.words = base.words
        self.harness = harness
        self.workspace = workspace

    def _dynamic_options(self, head: str, text: str) -> dict[str, str]:
        if head == "/model" and self.harness is not None:
            return {model: "registered model" for model in self.harness.registry}
        if head in {"/save", "/load", "/rename", "/delete"}:
            try:
                return {path.stem: "saved session"
                        for path in _sessions_dir().glob("*.json")}
            except OSError:
                return {}
        if head == "/ref" and text.split()[1:2] in (["enable"], ["disable"], ["remove"]):
            try:
                from model_harness import references
                from model_harness.tools.ported.common import get_workspace_root

                records = references.list_records(
                    active_workspace=get_workspace_root())
                return {record["id"]: f"{record['name']} ({record['type']})"
                        for record in records}
            except Exception:
                return {}
        if head == "/-gitignore":
            try:
                path = Path(self.workspace or get_workspace_root()) / ".gitignore"
                return {line: "existing gitignore pattern"
                        for line in path.read_text(encoding="utf-8").splitlines()
                        if line.strip()}
            except (OSError, NameError):
                return {}
        if head in {"/dir", "/zip", "/unzip", "/upload", "/workspace"}:
            return self._path_options(
                directories_only=head == "/workspace",
                zip_only=head in {"/unzip", "/upload"},
            )
        return {}

    def _path_options(self, *, directories_only=False, zip_only=False) -> dict[str, str]:
        from model_harness.tools.ported.common import get_workspace_root

        try:
            root = Path(self.workspace or get_workspace_root())
            options = {}
            for path in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                if path.name.startswith(".") or path.name in {
                        "node_modules", "venv", "__pycache__", "certs"}:
                    continue
                if directories_only and not path.is_dir():
                    continue
                if zip_only and path.suffix.lower() != ".zip":
                    continue
                options[path.name + ("/" if path.is_dir() else "")] = (
                    "directory" if path.is_dir() else "file")
                if len(options) >= 50:
                    break
            return options
        except OSError:
            return {}

    def get_completions(self, document, complete_event):
        from prompt_toolkit.completion import Completion

        text = document.text_before_cursor
        match = re.match(r"^/mode(?:\s+(\S*))?$", text)
        if match is not None:
            fragment = match.group(1) or ""
            for value, description in self._MODE_META.items():
                if value.startswith(fragment):
                    yield Completion(
                        value, start_position=-len(fragment), display_meta=description)
            return

        head = text.split(None, 1)[0]
        fragment = text[len(head):].lstrip()
        if head == "/ref" and text.split()[1:2] in (["enable"], ["disable"], ["remove"]):
            # The ID is the argument after the action, not the action itself.
            parts = text.split(None, 2)
            fragment = parts[2] if len(parts) > 2 else ""
        options = dict(self._COMMAND_META.get(head, {}))
        options.update(self._dynamic_options(head, text))
        if not options:
            yield from self.base.get_completions(document, complete_event)
            return
        for value, description in options.items():
            if value.startswith(fragment):
                yield Completion(
                    value, start_position=-len(fragment), display_meta=description)

    async def get_completions_async(self, document, complete_event):
        """prompt_toolkit's async driver uses this protocol, not the sync one."""
        for item in self.get_completions(document, complete_event):
            yield item


def _make_slash_completer(harness=None, workspace=None):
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
    return _SlashCompleter(
        WordCompleter(words, meta_dict=meta, sentence=True), harness, workspace)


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
    """Interactive agent. Type a task or question; /exit or Ctrl+C quits."""
    # The no-command callback calls chat_cmd() bare, bypassing typer's
    # option processing — in that case `model` is the raw OptionInfo
    # default object, not None.
    if model is not None and not isinstance(model, str):
        model = None
    harness = _run(_build_harness())
    session = _make_chat_session()
    auto_approve = False  # /auto-approve toggles agent confirmations
    mode = "write_no_test"  # /mode controls ordinary and /agent runs
    workspace = str(Path.cwd())  # /workspace scopes ordinary and /agent runs
    completer = (_make_slash_completer(harness, workspace)
                 if session is not None else None)
    settings = _load_chat_settings()
    saved_model = settings.get("model")
    if model is None and isinstance(saved_model, str) and saved_model:
        if saved_model in getattr(harness, "registry", {}):
            model = saved_model
        else:
            typer.echo(f"  note: saved model '{saved_model}' is not in the registry")
    if settings.get("mode") in MODES:
        mode = settings["mode"]
    interaction_mode = settings.get("interaction_mode", "agent")
    if interaction_mode not in {"agent", "chat"}:
        interaction_mode = "agent"
    saved_workspace = settings.get("workspace")
    if isinstance(saved_workspace, str) and saved_workspace:
        if Path(saved_workspace).is_dir():
            workspace = saved_workspace
        else:
            typer.echo(f"  note: saved workspace {saved_workspace} no longer "
                       "exists — keeping current")
    auto_approve = bool(settings.get("auto_approve", auto_approve))
    max_steps = 15
    saved_steps = settings.get("max_steps")
    if type(saved_steps) is int and saved_steps > 0:
        max_steps = saved_steps
    elif saved_steps is not None:
        typer.echo("  note: saved max-steps is invalid — using 15")
    model_label = model or "registry default"
    session_id = uuid.uuid4().hex
    history: list[dict] = []  # conversation so far; /clear resets it
    typer.echo("Kucatoo-Code agent — code.kucatoo.ai")
    typer.echo("Type /help for commands.")

    def _persist_settings() -> None:
        _save_chat_settings(
            model=model, mode=mode, workspace=workspace,
            auto_approve=auto_approve, max_steps=max_steps,
            interaction_mode=interaction_mode)

    def _status_line() -> str:
        return (f"interaction: {interaction_mode} · model: {model_label} · "
                f"mode: {mode} · ws: {workspace} · "
                f"steps: {max_steps} · "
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
                resp = _run(_stream_query(
                    harness, compact_prompt, model=model,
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
        if line == "/max-steps" or line.startswith("/max-steps "):
            parts = line.split(None, 1)
            if len(parts) == 1:
                typer.echo(f"  max steps: {max_steps}")
                continue
            try:
                candidate_steps = int(parts[1].strip())
                if candidate_steps <= 0:
                    raise ValueError
            except ValueError:
                typer.echo("  max-steps must be a positive integer")
                continue
            max_steps = candidate_steps
            _persist_settings()
            typer.echo(f"  max steps -> {max_steps}")
            continue
        if line.startswith("/mode "):
            candidate = line.split(None, 1)[1].strip()
            if candidate in {"chat", "direct"}:
                interaction_mode = "chat"
                _persist_settings()
                typer.echo("  interaction -> chat")
            elif candidate in {"agent", "agentic"}:
                interaction_mode = "agent"
                _persist_settings()
                typer.echo("  interaction -> agent")
            elif candidate in MODES:
                interaction_mode = "agent"
                mode = candidate
                _persist_settings()
                typer.echo(f"  mode -> {candidate}")
            else:
                typer.echo(f"  unknown mode: {candidate} "
                           "(one of: chat, direct, agent, agentic, "
                           + ", ".join(MODES) + ")")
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
                "max_steps": max_steps,
                "interaction_mode": interaction_mode,
                "session_id": session_id,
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
            saved_session = data.get("session_id")
            if isinstance(saved_session, str) and saved_session.strip():
                session_id = saved_session
            model = data.get("model")
            model_label = data.get("model_label") or model or "registry default"
            if model and model not in getattr(harness, "registry", {}):
                typer.echo(f"  note: model '{model}' is not in the registry")
            if data.get("mode") in MODES:
                mode = data["mode"]
            auto_approve = bool(data.get("auto_approve", auto_approve))
            saved_steps = data.get("max_steps")
            if type(saved_steps) is int and saved_steps > 0:
                max_steps = saved_steps
            saved_interaction = data.get("interaction_mode")
            if saved_interaction in {"agent", "chat"}:
                interaction_mode = saved_interaction
            ws = data.get("workspace")
            if ws and Path(ws).is_dir():
                workspace = ws
            elif ws:
                typer.echo(f"  note: saved workspace {ws} no longer "
                           "exists — keeping current")
            _persist_settings()
            typer.echo(f"  loaded '{name}' ({len(history)} messages)")
            continue
        if line == "/rename" or line.startswith("/rename "):
            parts = line.split()
            if len(parts) != 3:
                typer.echo("  usage: /rename <old> <new>")
                continue
            old_name, new_name = parts[1:]
            try:
                source = _session_file(old_name)
                destination = _session_file(new_name)
            except ValueError as exc:
                typer.echo(f"  {exc}")
                continue
            if not source.is_file():
                typer.echo(f"  no session named '{old_name}'")
                continue
            if destination.exists():
                typer.echo(f"  session already exists: '{new_name}'")
                continue
            try:
                source.rename(destination)
            except OSError as exc:
                typer.echo(f"  could not rename session: {exc}")
                continue
            typer.echo(f"  renamed '{old_name}' -> '{new_name}'")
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
                raw_workspace = parts[1].strip()
                create_workspace = (raw_workspace == "new"
                                    or raw_workspace.startswith("new "))
                if create_workspace:
                    raw_workspace = raw_workspace[3:].strip()
                    if (len(raw_workspace) >= 2
                            and raw_workspace[0] == raw_workspace[-1]
                            and raw_workspace[0] in {"\"", "'"}):
                        raw_workspace = raw_workspace[1:-1]
                    if not raw_workspace:
                        typer.echo("  usage: /workspace new <path>")
                        continue
                    candidate_path = Path(raw_workspace).expanduser().resolve()
                    try:
                        candidate_path.mkdir(parents=True, exist_ok=False)
                    except FileExistsError:
                        typer.echo(f"  workspace already exists: {candidate_path}; "
                                   "use /workspace <dir> to select it")
                        continue
                    except OSError as exc:
                        typer.echo(f"  could not create workspace: {exc}")
                        continue
                    workspace = str(candidate_path)
                    _persist_settings()
                    typer.echo(f"  workspace created: {candidate_path}")
                    typer.echo(f"  workspace -> {candidate_path}")
                    continue
                if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw_workspace):
                    record = _handle_ref_command(
                        f'/ref add "{raw_workspace}"', workspace)
                    if record:
                        typer.echo(
                            f"  web workspace -> {record['source']['url']} "
                            "(read-only reference)")
                        typer.echo(f"  local workspace unchanged: {workspace}")
                    continue
                candidate = str(Path(raw_workspace).expanduser().resolve())
                if Path(candidate).is_dir():
                    workspace = candidate
                    _persist_settings()
                    typer.echo(f"  workspace -> {candidate}")
                else:
                    typer.echo(f"  not a directory: {candidate}")
            continue
        if line == "/settings":
            typer.echo("  Current settings:")
            typer.echo(f"    interaction: {interaction_mode}")
            typer.echo(f"    model: {model_label}")
            typer.echo(f"    mode: {mode}")
            typer.echo(f"    workspace: {workspace}")
            typer.echo(f"    max steps: {max_steps}")
            typer.echo(f"    auto-approve: {'on' if auto_approve else 'off'}")
            typer.echo(f"    session: {session_id}")
            typer.echo(f"    settings file: {_settings_file()}")
            continue
        if line == "/usage" or line.startswith("/usage "):
            _handle_usage(line, workspace, session_id)
            continue
        if line == "/dir" or line.startswith("/dir "):
            _handle_dir_command(line, workspace, harness)
            continue
        if line == "/ref" or line.startswith("/ref "):
            _handle_ref_command(line, workspace)
            continue
        if line == "/auto-approve":
            auto_approve = not auto_approve
            _persist_settings()
            if auto_approve:
                typer.echo("  auto-approve ON — agent writes won't ask. "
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
                _persist_settings()
                typer.echo(f"  model -> {candidate}")
            else:
                typer.echo(f"  unknown model: {candidate} (try /models)")
            continue
        if line.startswith("/"):
            head = line[1:].split(None, 1)[0] if line[1:].strip() else ""
            if head in _cli_command_names():
                _dispatch_cli_command(line, auto_approve=auto_approve,
                                      mode=mode, workspace=workspace,
                                      max_steps=max_steps, session_id=session_id)
                continue
            # Not in the command list — the "/" is just a "/": fall through
            # and run the line as a normal prompt in the selected interaction mode.
        if interaction_mode == "chat":
            history.append({"role": "user", "content": line})
            try:
                resp = _run(_stream_query(
                    harness, line, model=model, messages=list(history)))
                text = _response_text(resp)
                history.append({"role": "assistant", "content": text})
                _record_usage(
                    harness, workspace=workspace, session_id=session_id,
                    model_id=getattr(resp, "model_used", "") or model or "unknown",
                    token_usage=getattr(resp, "tokens", {}) or {},
                    duration_ms=float(getattr(resp, "elapsed_sec", 0.0) or 0.0)
                    * 1000)
                typer.echo(_footer(resp) + "\n")
            except Exception as exc:  # noqa: BLE001 — chat keeps going
                history.pop()
                typer.echo(f"  error: {exc}")
            continue
        goal = _agent_goal(line, history)
        history.append({"role": "user", "content": line})
        try:
            # Ordinary interactive prompts are agent runs, not tool-less
            # completions. Use the full command path so model, workspace,
            # mode, confirmations, tools, and streaming behave identically
            # to an explicit /agent invocation.
            output = agent(
                goal=goal, mode=mode, agent_type="reflective",
                workspace=workspace, model=model, max_steps=max_steps,
                auto_approve=auto_approve, session_id=session_id)
            if output:
                history.append({"role": "assistant", "content": output})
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
    resp = _run(_stream_query(harness, prompt, model=model))
    _record_usage(
        harness, workspace=str(Path.cwd()), session_id=uuid.uuid4().hex,
        model_id=getattr(resp, "model_used", "") or model or "unknown",
        token_usage=getattr(resp, "tokens", {}) or {},
        duration_ms=float(getattr(resp, "elapsed_sec", 0.0) or 0.0) * 1000)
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
    session_id: Optional[str] = typer.Option(
        None, "--session-id", hidden=True),
) -> Optional[str]:
    """Run an agent and return its final output for interactive callers.

    The agent reads, writes, and (in write_test mode) tests code.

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
    if max_steps <= 0:
        typer.echo("error: --max-steps must be a positive integer", err=True)
        raise typer.Exit(code=2)

    session_id = session_id or uuid.uuid4().hex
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

    # The shared loop already offers 20/60 extra steps or Stop. Installing
    # the question handler enables that path; auto-approve does not bypass it.
    agent_obj.question_handler = _ask_user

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
        logged_steps = set()
        async for step in framework.run_agent_streaming(agent_obj, goal):
            final = step
            tokens = getattr(step, "token_usage", {}) or {}
            if tokens and step.step_number not in logged_steps:
                _record_usage(
                    harness, workspace=str(root), session_id=session_id,
                    model_id=(getattr(step, "model_id", None)
                              or getattr(agent_obj, "model_id", None)
                              or model or "unknown"),
                    token_usage=tokens,
                    duration_ms=float(getattr(step, "duration_ms", 0.0) or 0.0))
                logged_steps.add(step.step_number)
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
    output = None
    if last is not None and getattr(last, "output", None):
        output = str(last.output)
        typer.echo("\n" + output + "\n")
    typer.echo("done.")
    return output


def _archive_result(operation):
    from model_harness import archives

    try:
        return operation()
    except archives.ArchiveError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)


def _confirm_transfer(action: str, local_path: str, url: str) -> bool:
    parsed = urlsplit(url)
    host = parsed.hostname or "invalid host"
    typer.echo(f"{action}: {local_path} -> {host}")
    if action == "Upload":
        typer.echo("This sends the ZIP contents to the specified host.")
    if parsed.username is not None or parsed.password is not None:
        typer.echo("Embedded credentials will be used and are not displayed.")
    if parsed.scheme.lower() == "http":
        typer.echo("Warning: HTTP traffic is not encrypted.")
    try:
        return input("  proceed? [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


@app.command("zip")
def zip_archive(
    source: str = typer.Argument(".", help="Workspace file/folder to archive"),
    output: Optional[str] = typer.Argument(None, help="New output .zip"),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Create a ZIP inside the selected workspace."""
    from model_harness import archives

    result = _archive_result(lambda: archives.zip_path(
        source, output, workspace=workspace))
    typer.echo(f"Created {result['output']} ({result['entries']} entries, "
               f"{result['bytes']} bytes)")


@app.command("unzip")
def unzip_archive(
    archive: str = typer.Argument(..., help="Workspace ZIP to extract"),
    output: Optional[str] = typer.Argument(None, help="New output directory"),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Safely extract a ZIP into a new workspace directory."""
    from model_harness import archives

    result = _archive_result(lambda: archives.unzip_path(
        archive, output, workspace=workspace))
    typer.echo(f"Extracted {result['entries']} entries to {result['output']}")


@app.command("upload")
def upload_zip(
    archive: str = typer.Argument(..., help="Workspace ZIP to upload"),
    url: str = typer.Argument(..., help="HTTP(S) URL receiving HTTP PUT"),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Upload a workspace ZIP after explicit confirmation."""
    from model_harness import archives

    if not _confirm_transfer("Upload", archive, url):
        typer.echo("Upload cancelled.")
        return
    result = _archive_result(lambda: archives.upload_archive(
        archive, url, workspace=workspace))
    typer.echo(f"Uploaded {result['bytes']} bytes to "
               f"{urlsplit(url).hostname or result['url']}")


@app.command("download")
def download_zip(
    url: str = typer.Argument(..., help="HTTP(S) ZIP URL"),
    output: Optional[str] = typer.Argument(None, help="New output .zip"),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Download a ZIP into the workspace after explicit confirmation."""
    from model_harness import archives

    if not _confirm_transfer("Download", output or "derived ZIP", url):
        typer.echo("Download cancelled.")
        return
    result = _archive_result(lambda: archives.download_archive(
        url, output, workspace=workspace))
    typer.echo(f"Downloaded {result['bytes']} bytes to {result['output']}")


def _gitignore_file(workspace: str) -> Path:
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("workspace must be an existing directory")
    return root / ".gitignore"


def _edit_gitignore(workspace: str, pattern: str, *, add: bool) -> tuple[Path, bool]:
    path = _gitignore_file(workspace)
    pattern = str(pattern or "").strip()
    if not pattern or "\x00" in pattern or "\n" in pattern or "\r" in pattern:
        raise ValueError("gitignore pattern must be one non-empty line")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if add:
        if pattern in lines:
            return path, False
        lines.append(pattern)
    else:
        kept = [line for line in lines if line != pattern]
        if len(kept) == len(lines):
            return path, False
        lines = kept
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path, True


@app.command("gitignore")
def show_gitignore(
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Show the selected workspace's .gitignore."""
    try:
        path = _gitignore_file(workspace)
        if not path.exists():
            typer.echo(f"No .gitignore in {path.parent}")
        else:
            typer.echo(f"{path}:")
            typer.echo(path.read_text(encoding="utf-8"), nl=False)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)


@app.command("+gitignore")
def add_gitignore(
    pattern: str = typer.Argument(...),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Append one pattern to .gitignore without duplicating it."""
    try:
        path, changed = _edit_gitignore(workspace, pattern, add=True)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"{'Added' if changed else 'Already present'}: {pattern} in {path}")


@app.command("-gitignore")
def remove_gitignore(
    pattern: str = typer.Argument(...),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Remove exact pattern lines from .gitignore, preserving all others."""
    try:
        path, changed = _edit_gitignore(workspace, pattern, add=False)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"{'Removed' if changed else 'Not found'}: {pattern} in {path}")


@app.command("certificate")
def certificate(
    host: str = typer.Argument("localhost", help="DNS name or IP address"),
    days: int = typer.Option(30, "--days", help="Validity in days (1-3650)"),
    force: bool = typer.Option(
        False, "--force", help="Replace an existing certificate pair"),
    workspace: str = typer.Option(".", "--workspace", "-w"),
) -> None:
    """Generate a self-signed certificate and key for local HTTPS development."""
    from model_harness import certificates

    try:
        result = certificates.generate_self_signed_certificate(
            workspace, host=host, days=days, force=force)
    except certificates.CertificateError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Certificate: {result['certificate']}")
    typer.echo(f"Private key: {result['key']}")
    typer.echo("Hosts: " + ", ".join(result["hosts"]))
    typer.echo(f"Expires: {result['expires_at']}")
    typer.echo("Use these paths as the app's certfile/keyfile settings. "
               "Self-signed certificates require local trust and are not for production.")

# Short alias uses exactly the same callback and options.
app.command("cert")(certificate)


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


def _print_base_urls(result: dict) -> None:
    """Print non-secret configured endpoints, never provider API keys."""
    for provider, base_url in sorted((result.get("base_urls") or {}).items()):
        typer.echo(f"  {provider} base_url: {base_url}")


@app.command()
def export_credentials(
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Env file to read (process values win)"),
    output: Path = typer.Option(
        ..., "--output", help="Credential package to create"),
    force: bool = typer.Option(
        False, "--force", help="Overwrite an existing output package"),
    plain: bool = typer.Option(
        False, "--plain", help="Write unencrypted JSON (contains secrets)"),
) -> None:
    """Export provider keys; encrypted by default, plaintext only with --plain."""
    from model_harness.core import credential_exchange

    try:
        if plain:
            result = credential_exchange.export_provider_credentials_plain(
                env_file, output, force=force)
        else:
            passphrase = _credential_passphrase(confirm=True)
            result = credential_exchange.export_provider_credentials(
                env_file, output, passphrase, force=force)
    except credential_exchange.CredentialExchangeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1)
    except Exception:  # noqa: BLE001 — filesystem errors must stay secret-free
        typer.echo("error: credential export failed", err=True)
        raise typer.Exit(code=1)
    typer.echo(
        f"Exported {len(result['providers'])} provider slot(s) to {output}"
        + (" (UNENCRYPTED)." if plain else "."))
    typer.echo("Providers: " + ", ".join(result["providers"]))
    _print_base_urls(result)


@app.command()
def import_credentials(
    env_file: Path = typer.Option(
        Path(".env"), "--env-file", help="Env file to update atomically"),
    input_path: Path = typer.Option(
        ..., "--input", help="Encrypted or --plain credential package to import"),
    mode: str = typer.Option(
        "merge", "--mode", help="merge preserves unlisted slots; replace removes them"),
    plain: bool = typer.Option(
        False, "--plain", help="Read the explicit plaintext credential schema"),
) -> None:
    """Import provider credentials with an encrypted pre-import backup."""
    from model_harness.core import credential_exchange

    # Even plaintext imports require this passphrase for the encrypted backup.
    passphrase = _credential_passphrase(confirm=False)
    try:
        if input_path.stat().st_size > credential_exchange.MAX_PACKAGE_BYTES:
            raise credential_exchange.CredentialExchangeError(
                "credential package is too large")
        package = json.loads(input_path.read_text(encoding="utf-8"))
        if plain:
            items = credential_exchange.validate_plain_provider_package(package)
            result = credential_exchange.apply_provider_payload(
                items, env_file, passphrase, mode=mode,
                parent_environ=_PARENT_ENV)
        else:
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
        f"Imported {len(result['providers'])} provider slot(s) in {mode} mode"
        + (" from plaintext." if plain else "."))
    _print_base_urls(result)
    typer.echo(f"Encrypted pre-import backup: {result['backup']}")
    typer.echo("Current process updated; the parent shell environment is unchanged.")
    if result["override_warnings"]:
        typer.echo(
            "Parent environment values may override the next run: "
            + ", ".join(result["override_warnings"]))

# Short interactive/standalone aliases reuse the exact same callbacks.
app.command("export")(export_credentials)
app.command("import")(import_credentials)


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
    _print_base_urls(result)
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
    """python app.py with no command opens the interactive agent."""
    if ctx.invoked_subcommand is None:
        chat_cmd()


if __name__ == "__main__":
    # Preserve the requested standalone `python app.py -gitignore …` spelling;
    # the option boundary keeps Click from treating the command as a flag.
    if len(sys.argv) > 1 and sys.argv[1] == "-gitignore":
        sys.argv.insert(1, "--")
    app()
