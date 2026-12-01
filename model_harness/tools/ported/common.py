"""
Shared helpers for the ported tool modules.

Mirrors the workspace-resolution pattern from
``model_harness.tools.builtin``: when ``WORKSPACE_ROOT`` is None the
current working directory is used dynamically at call time, so test
fixtures that chdir into temp directories get proper isolation.

All ported tools are plain synchronous functions — the ToolExecutor
already runs sync tools in its thread pool, so no explicit
``asyncio.to_thread`` wrapping is needed at the registration site.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional, Sequence

from model_harness.tools.dtos import PathTraversalError

# When None, uses Path.cwd() dynamically (see builtin.py for the same
# pattern and rationale).
WORKSPACE_ROOT: Optional[Path] = None

# Request-scoped override (contextvar): when set, get_workspace_root() returns
# it instead of the global. web/auth.py sets it per guest request to sandbox
# guests into their own subdirectory. The ToolExecutor runs sync tools via
# run_in_executor on a thread pool, where contextvars do NOT propagate by
# default — model_harness/tools/executor.py wraps the call in copy_context()
# so the scoped root reaches tool code.
import contextvars as _contextvars

_SCOPED_ROOT: _contextvars.ContextVar[Optional[Path]] = _contextvars.ContextVar(
    "workspace_scoped_root", default=None)

# Cap on tool output so a runaway command cannot flood the agent context.
MAX_OUTPUT_CHARS = 12000


def set_workspace_root(root: Optional[Path]) -> None:
    """Pin the workspace root for all ported tools (None = dynamic cwd).

    Also syncs ``tools.builtin.WORKSPACE_ROOT`` — the builtin tool family
    keeps its OWN global (pinned once at startup by register_builtin_tools),
    and without this sync workspace switches only moved the ported tools'
    boundary while builtin write_file kept resolving against the stale
    startup root (files landing outside the selected workspace).
    """
    global WORKSPACE_ROOT
    WORKSPACE_ROOT = Path(root).resolve() if root is not None else None
    try:
        from model_harness.tools import builtin
        builtin.WORKSPACE_ROOT = WORKSPACE_ROOT
    except Exception:
        pass  # builtin tools not in use in this process


def get_workspace_root() -> Path:
    """Return the current workspace root (scoped override > pinned > cwd)."""
    scoped = _SCOPED_ROOT.get()
    if scoped is not None:
        return scoped
    if WORKSPACE_ROOT is not None:
        return WORKSPACE_ROOT
    return Path.cwd().resolve()


def get_explicit_workspace_root() -> Optional[Path]:
    """Scoped override or pinned root; None when only the cwd fallback
    applies — writers of per-workspace state files use this to avoid
    dropping state into a directory the process merely happens to run
    from (test suites, ad-hoc CLI runs)."""
    scoped = _SCOPED_ROOT.get()
    if scoped is not None:
        return scoped
    return WORKSPACE_ROOT


def set_scoped_root(root: Optional[Path]) -> None:
    """Set the request-scoped workspace root (None clears the override)."""
    _SCOPED_ROOT.set(Path(root).resolve() if root is not None else None)


def resolve_path(filepath: str, tool_name: str) -> Path:
    """Resolve ``filepath`` safely within the workspace.

    Relative paths resolve against the workspace root; absolute paths
    must already be inside it. Raises PathTraversalError otherwise.
    """
    workspace = get_workspace_root()
    p = Path(filepath)
    resolved = p.resolve() if p.is_absolute() else (workspace / filepath).resolve()
    try:
        resolved.relative_to(workspace)
    except ValueError:
        raise PathTraversalError(tool_name, filepath)
    return resolved


def display_path(path: Path) -> str:
    """Return ``path`` relative to the workspace when possible."""
    try:
        return str(path.relative_to(get_workspace_root()))
    except ValueError:
        return str(path)


def truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    """Truncate long tool output with a visible marker."""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n... (truncated, {len(text) - max_chars} more chars)"


def run_subprocess(
    cmd: Sequence[str],
    *,
    tool_name: str,
    cwd: Optional[Path] = None,
    timeout: int = 60,
) -> str:
    """Run a command and return combined stdout/stderr as text.

    Never raises for non-zero exits — the exit code is reported in the
    returned text so the agent can read it. Only genuine launch failures
    (missing binary, timeout) produce an ``Error:`` string.
    """
    workspace = get_workspace_root().resolve()
    workdir = Path(cwd).resolve() if cwd is not None else workspace
    try:
        workdir.relative_to(workspace)
    except ValueError:
        return (
            f"Error: outside_workspace: {tool_name} working directory "
            f"'{workdir}' is outside active workspace '{workspace}'"
        )

    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
        )
    except FileNotFoundError:
        return f"Error: command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return f"Error: {tool_name} timed out after {timeout}s"
    except Exception as exc:  # pragma: no cover - defensive
        return f"Error: {type(exc).__name__}: {exc}"

    parts = []
    if proc.stdout:
        parts.append(proc.stdout.rstrip())
    if proc.stderr:
        parts.append("[stderr]\n" + proc.stderr.rstrip())
    body = "\n".join(parts) if parts else "(no output)"
    if proc.returncode != 0:
        body += f"\n[exit code {proc.returncode}]"
    return truncate_output(body)
