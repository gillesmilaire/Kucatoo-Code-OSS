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
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer

# Load a local .env if present (copy .env.example to .env and put your
# API keys there — the CLI reads them automatically).
try:
    from dotenv import load_dotenv
    load_dotenv()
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
    ("KIMI_API_KEY", "Kimi (k3, k3-256k, kimi-for-coding, highspeed)"),
    ("DEEPSEEK_API_KEY", "DeepSeek (v4-pro, v4-flash, v4-flash-vision-exp)"),
    ("GLM_API_KEY", "GLM (5.3, 5.3-flash, 5.2)"),
    ("DASHSCOPE_API_KEY", "Qwen (3.8-max, 3.7-max, via DashScope)"),
    ("MINIMAX_API_KEY", "MiniMax (M3)"),
)


def _run(coro):
    return asyncio.run(coro)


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


def chat_cmd(
    model: Optional[str] = typer.Option(None, "--model", "-m",
                                        help="Model id to use (default: the registry default)"),
) -> None:
    """Interactive chat. Type your message, then Enter. /exit or Ctrl+C quits."""
    harness = _run(_build_harness())
    typer.echo("Kucatoo-Code chat — type a message and press Enter.")
    typer.echo("Commands: /model <id> (switch model) · /models (list) · /exit")
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nBye.")
            return
        if not line:
            continue
        if line == "/exit":
            typer.echo("Bye.")
            return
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
                typer.echo(f"  model -> {candidate}")
            else:
                typer.echo(f"  unknown model: {candidate} (try /models)")
            continue
        if line.startswith("/"):
            typer.echo("  commands: /model <id>, /models, /exit")
            continue
        try:
            resp = _run(harness.provider_mesh.query_complete(line, model_id=model))
            typer.echo("\n" + (resp.message or "") + "\n")
            typer.echo(_footer(resp) + "\n")
        except Exception as exc:  # noqa: BLE001 — chat keeps going
            typer.echo(f"  error: {exc}")


@app.command()
def ask(
    prompt: str = typer.Argument(..., help="Your question or task — put it in quotes"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
) -> None:
    """One-shot prompt: prints the answer, the model used, and the cost."""
    harness = _run(_build_harness())
    resp = _run(harness.provider_mesh.query_complete(prompt, model_id=model))
    typer.echo(resp.message or "")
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
            auto_approve=auto_approve, max_steps=max_steps)
    except TypeError:
        agent_obj = framework.create_agent(agent_type, model_id=model, mode=mode)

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
def models() -> None:
    """List the models in the registry and whether their API key is set."""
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
        marker = "set" if (env_name and os.environ.get(env_name)) else "—"
        typer.echo(f"{model_id:<28} {provider:<14} {marker}")


def _env_for_provider(provider: str) -> Optional[str]:
    mapping = {
        "kimi": "KIMI_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "glm": "GLM_API_KEY",
        "qwen": "DASHSCOPE_API_KEY",
        "dashscope": "DASHSCOPE_API_KEY",
        "minimax": "MINIMAX_API_KEY",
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
        state = "set" if os.environ.get(env_name) else "not set"
        typer.echo(f"  {env_name:<18} {state:<8} ({label})")
    typer.echo(f"Workspace (folder agents write into): {Path.cwd().resolve()}")
    typer.echo(f"Docker (for full app validation): "
               f"{'available' if _docker_ok() else 'not detected — optional'}")
    typer.echo("\nNext: set one API key (setx KIMI_API_KEY sk-… on Windows, or "
               "export in your shell), then try: python app.py ask \"Hello!\"")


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
