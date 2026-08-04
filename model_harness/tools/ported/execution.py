"""
Ported command-execution tools (from Kucatoo ``llms/tools.py``).

Lean ports of Kucatoo's ``executor_run_command`` / ``executor_run_script``
/ ``run_python_script`` / ``debugger_run_tests`` / ``env_detect_shell`` /
``env_check_permissions``. Kucatoo's logging, metrics, approval, caching
and command-translation machinery is dropped; the dangerous-command
blocklist is carried over as a compact substring list.

All tools are plain sync functions; the ToolExecutor runs them in a
thread pool.
"""

from __future__ import annotations

import importlib.util
import os
import platform
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Optional

from model_harness.tools.registry import ToolRegistry
from model_harness.tools.ported import common

# Compact dangerous-command blocklist (ported from Kucatoo's
# executor_run_command safety checks). Case-insensitive substring match.
_DANGEROUS_PATTERNS = [
    "rm -rf /",
    "rm -rf ~",
    "del /f /s /q c:\\",
    "format c:",
    "mkfs",
    "dd if=",
    "dd of=",
    ":(){ :|:& };:",  # fork bomb
    "shutdown",
    "reboot",
    "chmod -r 777 /",
    "chown -r root /",
]


def _is_dangerous(cmd: str) -> Optional[str]:
    """Return the matched dangerous pattern, or None if the command is OK."""
    lowered = cmd.lower()
    for pattern in _DANGEROUS_PATTERNS:
        if pattern in lowered:
            return pattern
    return None


def _has_background_operator(cmd: str) -> bool:
    """True if cmd uses a bare '&' (backgrounding / cmd.exe separator).

    Quote-aware: '&' inside quotes (URLs, echo strings) is fine, as are
    '&&' chaining, '2>&1' / '>&' fd redirects, '&>' redirect-both, and
    bash's '|&' pipe. A bare '&' backgrounds the process (or, under
    cmd.exe, chains commands with only the last exit code kept): the
    output is lost to the capture and the real exit code never
    propagates, which agents then misread as success or empty output
    (trace analysis finding #5).
    """
    quote = ""
    for i, ch in enumerate(cmd):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            continue
        if ch != "&":
            continue
        prev = cmd[i - 1] if i > 0 else ""
        nxt = cmd[i + 1] if i + 1 < len(cmd) else ""
        if prev == "&" or nxt == "&":
            continue  # '&&' chaining — fine
        if prev in (">", "|") or nxt == ">":
            continue  # '2>&1' / '>&' / '|&' / '&>' — redirects, fine
        return True
    return False


def _shell_argv(cmd: str) -> list[str]:
    """Wrap a shell command string in the platform's shell."""
    if os.name == "nt":
        # Route explicit PowerShell invocations straight to PowerShell.
        # Going through cmd.exe mangles the nested quoting of
        # `powershell -Command "..."` (observed: only the echoed command
        # string came back, with no command output).
        ps = re.match(
            r"(?is)^\s*(powershell(?:\.exe)?|pwsh(?:\.exe)?)\s+"
            r"(?:-c(?:ommand)?\s+)?(.*?)\s*$",
            cmd,
        )
        if ps and not ps.group(2).startswith("-"):
            exe = "pwsh" if ps.group(1).lower().startswith("pwsh") else "powershell"
            script = ps.group(2)
            # Strip one pair of wrapping quotes — they were for cmd's
            # benefit and would be literal characters to PowerShell.
            if len(script) >= 2 and script[0] == script[-1] and script[0] in "\"'":
                script = script[1:-1]
            return [exe, "-NoProfile", "-Command", script]
        return ["cmd.exe", "/c", cmd]
    return ["sh", "-c", cmd]


def register_execution_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported execution tools into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── run_command ─────────────────────────────────────────────────
    @registry.register(
        name="run_command",
        description=(
            "Run a shell command in the workspace. Output is captured and "
            "returned. Dangerous commands (disk wipes, fork bombs, "
            "shutdown, ...) are refused. Backgrounding with '&' is also "
            "refused — chain commands with '&&' or make separate calls."
        ),
        tags=["execution", "ported"],
        timeout_sec=90.0,
        read_only=False,
        requires_confirmation=True,
    )
    def run_command(cmd: str, timeout: int = 60, cwd: str = "") -> str:
        """Run a shell command with a dangerous-command blocklist."""
        if not cmd.strip():
            return "Error: empty command"
        matched = _is_dangerous(cmd)
        if matched:
            return f"Error: refused to run dangerous command (matched '{matched}')"
        if _has_background_operator(cmd):
            return (
                "Error: refused '&' backgrounding — a backgrounded "
                "command's output is lost and its exit code never "
                "propagates, so the result would be unreliable. Chain "
                "commands with '&&' (stops on first failure), quote any "
                "literal '&' (e.g. in URLs), or make separate "
                "run_command calls."
            )
        if cwd:
            workdir = common.resolve_path(cwd, "run_command")
            if not workdir.is_dir():
                return f"Error: working directory does not exist: {cwd}"
        else:
            workdir = common.get_workspace_root()
        timeout = max(1, min(timeout, 300))
        return common.run_subprocess(
            _shell_argv(cmd),
            tool_name="run_command",
            cwd=workdir,
            timeout=timeout,
        )

    # ── run_script ──────────────────────────────────────────────────
    @registry.register(
        name="run_script",
        description=(
            "Run a script file from the workspace. .sh runs via sh, "
            ".bat/.cmd via cmd.exe, .py via the current Python; other "
            "extensions require an explicit interpreter."
        ),
        tags=["execution", "ported"],
        timeout_sec=90.0,
        read_only=False,
        requires_confirmation=True,
    )
    def run_script(script_path: str, args: str = "", interpreter: str = "") -> str:
        """Run a workspace script with the appropriate interpreter."""
        path = common.resolve_path(script_path, "run_script")
        if not path.is_file():
            return f"Error: script not found: {script_path}"
        suffix = path.suffix.lower()
        if suffix == ".py":
            argv = [sys.executable, str(path)]
        elif suffix == ".sh":
            argv = ["sh", str(path)]
        elif suffix in (".bat", ".cmd"):
            argv = ["cmd.exe", "/c", str(path)]
        elif interpreter:
            argv = [interpreter, str(path)]
        else:
            return (
                f"Error: no interpreter for '{suffix or path.name}' files; "
                "pass interpreter=... explicitly"
            )
        argv += shlex.split(args)
        return common.run_subprocess(
            argv,
            tool_name="run_script",
            cwd=common.get_workspace_root(),
            timeout=60,
        )

    # ── run_python_script ───────────────────────────────────────────
    @registry.register(
        name="run_python_script",
        description=(
            "Run a Python (.py) file from the workspace with the current "
            "Python interpreter and return its output."
        ),
        tags=["execution", "ported"],
        timeout_sec=90.0,
        read_only=False,
        requires_confirmation=True,
    )
    def run_python_script(filepath: str, timeout: int = 60, args: str = "") -> str:
        """Run a workspace .py file with sys.executable."""
        path = common.resolve_path(filepath, "run_python_script")
        if not path.is_file():
            return f"Error: file not found: {filepath}"
        if path.suffix.lower() != ".py":
            return f"Error: not a Python file: {filepath}"
        timeout = max(1, min(timeout, 300))
        argv = [sys.executable, str(path), *shlex.split(args)]
        return common.run_subprocess(
            argv,
            tool_name="run_python_script",
            cwd=common.get_workspace_root(),
            timeout=timeout,
        )

    # ── run_tests ───────────────────────────────────────────────────
    @registry.register(
        name="run_tests",
        description=(
            "Run pytest on a workspace path (or the whole workspace). "
            "Use pattern to select tests by name (-k). Writes no "
            ".pytest_cache directory."
        ),
        tags=["execution", "ported", "testing"],
        timeout_sec=150.0,
        read_only=False,
        requires_confirmation=True,
    )
    def run_tests(
        test_path: str = "",
        pattern: str = "",
        pytest_args: str = "",
        timeout: int = 120,
    ) -> str:
        """Run pytest in the workspace."""
        if importlib.util.find_spec("pytest") is None:
            return "Error: pytest is not installed"
        argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
        if test_path:
            path = common.resolve_path(test_path, "run_tests")
            if not path.exists():
                return f"Error: test path not found: {test_path}"
            argv.append(str(path))
        if pattern:
            argv += ["-k", pattern]
        argv += shlex.split(pytest_args)
        timeout = max(1, min(timeout, 600))
        return common.run_subprocess(
            argv,
            tool_name="run_tests",
            cwd=common.get_workspace_root(),
            timeout=timeout,
        )

    # ── detect_shell ────────────────────────────────────────────────
    @registry.register(
        name="detect_shell",
        description=(
            "Report the OS platform, default shell, which shells are on "
            "PATH, and the Python version."
        ),
        tags=["execution", "ported", "environment"],
        read_only=True,
    )
    def detect_shell() -> str:
        """Detect the platform and available shells."""
        if os.name == "nt":
            default_shell = os.environ.get("COMSPEC", "cmd.exe (assumed)")
        else:
            default_shell = os.environ.get("SHELL", "sh (assumed)")
        available = {
            name: shutil.which(name) or "not found"
            for name in ("bash", "sh", "pwsh", "powershell")
        }
        lines = [
            f"Platform: {platform.system()} ({platform.platform()})",
            f"Default shell: {default_shell}",
            "Shells on PATH:",
        ]
        lines += [f"  {name}: {loc}" for name, loc in available.items()]
        lines.append(f"Python: {sys.version.split()[0]} ({sys.executable})")
        return "\n".join(lines)

    # ── check_permissions ───────────────────────────────────────────
    @registry.register(
        name="check_permissions",
        description=(
            "Check whether a workspace path is readable/writable via "
            "os.access. If the path does not exist yet, the nearest "
            "existing parent is checked instead. Writes nothing."
        ),
        tags=["execution", "ported", "environment"],
        read_only=True,
    )
    def check_permissions(path: str, operation: str = "read") -> str:
        """Check read/write access on a workspace path (no probing writes)."""
        op = operation.lower()
        if op not in ("read", "write"):
            return f"Error: invalid operation '{operation}' (expected 'read' or 'write')"
        resolved = common.resolve_path(path, "check_permissions")
        checked = resolved
        note = ""
        while not checked.exists():
            parent = checked.parent
            if parent == checked:
                return f"Error: no existing parent found for: {path}"
            checked = parent
        if checked != resolved:
            note = (
                f" (path does not exist; checked nearest existing parent: "
                f"{common.display_path(checked)})"
            )
        if op == "read":
            ok = os.access(checked, os.R_OK)
        else:
            ok = os.access(checked, os.W_OK)
        verdict = "yes" if ok else "no"
        return f"{op} access on '{path}': {verdict}{note}"
