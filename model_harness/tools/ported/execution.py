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


def _command_tokens(cmd: str) -> list[str]:
    """Split shell operators and operands without discarding Windows slashes.

    This is deliberately a small lexer, not a shell parser. Quotes group
    operands and shell separators/redirections become standalone tokens.
    An unterminated quote raises so the caller can refuse rather than guess.
    """
    tokens: list[str] = []
    buf: list[str] = []
    quote = ""

    def flush() -> None:
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < len(cmd) and cmd[i + 1] in " \t\"'":
            buf.append(cmd[i + 1])
            i += 2
            continue
        if ch.isspace():
            flush()
            i += 1
            continue
        if ch in ";|&<>":
            flush()
            if i + 1 < len(cmd) and cmd[i + 1] == ch and ch in "|&<>":
                tokens.append(ch * 2)
                i += 2
            else:
                tokens.append(ch)
                i += 1
            continue
        buf.append(ch)
        i += 1
    if quote:
        raise ValueError("unterminated quote")
    flush()
    return tokens


def _is_within(path: Path, workspace: Path) -> bool:
    try:
        path.relative_to(workspace)
        return True
    except ValueError:
        return False


def _operand_outside_workspace(
    operand: str,
    workdir: Path,
    workspace: Path,
    *,
    resolve_relative: bool = False,
) -> bool:
    """Whether a shell operand is an out-of-workspace filesystem path.

    Only absolute paths and parent traversal are inferred for ordinary
    command operands. Directory-change and redirection targets are always
    resolved, including through existing symlinks. Shell variables, home
    expansion, and globs in those targets are refused because their actual
    destination cannot be established here.
    """
    windows_absolute = bool(re.match(r"^[A-Za-z]:[\\/]", operand))
    absolute = windows_absolute or operand.startswith(("/", "\\"))
    parent_traversal = ".." in re.split(r"[\\/]", operand)
    if not (resolve_relative or absolute or parent_traversal):
        return False
    if resolve_relative and (
        operand.startswith("~")
        or "$" in operand
        or "%" in operand
        or any(ch in operand for ch in "*?[]")
    ):
        return True
    # Windows path syntax cannot be contained reliably in a POSIX workspace.
    if os.name != "nt" and "\\" in operand:
        return True
    try:
        path = Path(operand)
        resolved = path.resolve() if path.is_absolute() else (workdir / path).resolve()
        return not _is_within(resolved, workspace)
    except (OSError, RuntimeError, ValueError):
        return True


def _nested_shell_script(tokens: list[str]) -> Optional[str]:
    """Extract script text from an explicit shell wrapper, when present."""
    if not tokens:
        return None
    executable = tokens[0].lower()
    if executable in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        for i, token in enumerate(tokens[1:], 1):
            if token.lower() in ("-c", "-command") and i + 1 < len(tokens):
                return tokens[i + 1]
        if len(tokens) > 1 and not tokens[1].startswith("-"):
            return tokens[1]
    elif executable in ("cmd", "cmd.exe"):
        for i, token in enumerate(tokens[1:], 1):
            if token.lower() == "/c" and i + 1 < len(tokens):
                return tokens[i + 1]
    elif executable in ("sh", "bash"):
        for i, token in enumerate(tokens[1:], 1):
            if token == "-c" and i + 1 < len(tokens):
                return tokens[i + 1]
    return None


def _command_outside_workspace(
    cmd: str,
    workdir: Path,
    workspace: Path,
    _depth: int = 0,
) -> Optional[str]:
    """Return a suspect operand, or None when the lexical scope check passes.

    This conservative guard is not an OS sandbox: arbitrary code execution
    still requires operating-system isolation for a security boundary.
    """
    try:
        tokens = _command_tokens(cmd)
    except ValueError:
        return "<unparseable command>"

    nested = _nested_shell_script(tokens)
    if nested is not None:
        if _depth >= 4:
            return "<nested shell command>"
        outside = _command_outside_workspace(
            nested, workdir, workspace, _depth + 1,
        )
        if outside is not None:
            return outside

    separators = {";", "|", "||", "&", "&&"}
    redirections = {"<", "<<", ">", ">>", "<>"}
    directory_commands = {"cd", "pushd", "set-location"}
    directory_options = {"/d", "-path", "-literalpath", "-p", "--"}
    forced_targets: dict[int, str] = {}
    ignored: set[int] = set()

    for i, token in enumerate(tokens):
        lowered = token.lower()
        if lowered in directory_commands:
            j = i + 1
            while j < len(tokens) and tokens[j].lower() in directory_options:
                ignored.add(j)
                j += 1
            if j >= len(tokens) or tokens[j] in separators | redirections:
                # Bare cd/pushd can change to a home or previous directory.
                return token
            target = tokens[j]
            if target.lower().startswith(("-path:", "-literalpath:")):
                target = target.split(":", 1)[1]
            forced_targets[j] = target
        elif token in redirections:
            j = i + 1
            if j < len(tokens) and tokens[j] not in separators | redirections:
                if tokens[j] == "&" or tokens[j].isdigit():
                    continue  # descriptor redirection such as 2>&1
                forced_targets[j] = tokens[j]

    for i, operand in enumerate(tokens):
        if i in ignored or operand in separators | redirections or operand == "&":
            continue
        candidate = forced_targets.get(i, operand)
        if i not in forced_targets and operand.startswith("-") and "=" in operand:
            candidate = operand.split("=", 1)[1]
        if _operand_outside_workspace(
            candidate,
            workdir,
            workspace,
            resolve_relative=i in forced_targets,
        ):
            return candidate
    return None


def _outside_workspace_observation(operand: str, workspace: Path) -> str:
    return (
        f"Error: outside_workspace: command path '{operand}' is outside "
        f"active workspace '{workspace}'"
    )


_POWERSHELL_CMDLETS = frozenset({
    "get-content", "get-item", "get-childitem", "get-location", "test-path",
    "set-content", "set-item", "new-item", "remove-item", "copy-item",
    "move-item", "select-object", "where-object", "foreach-object",
    "measure-object", "sort-object", "select-string", "write-output",
    "write-host", "invoke-webrequest", "invoke-restmethod", "convertto-json",
    "convertfrom-json", "get-ciminstance", "get-process", "get-nettcpconnection",
})
_PS_SEPARATORS = {";", "|", "||", "&", "&&"}


def _looks_like_powershell(cmd: str) -> bool:
    """Recognize statement-leading PowerShell syntax outside quotes only."""
    masked: list[str] = []
    quote = ""
    for char in cmd:
        if quote:
            if char == quote:
                quote = ""
            masked.append(" ")
        elif char in "\"'":
            quote = char
            masked.append(" ")
        else:
            masked.append(char)
    if quote:
        return False
    try:
        tokens = _command_tokens("".join(masked))
    except ValueError:
        return False
    for index, token in enumerate(tokens):
        if index != 0 and tokens[index - 1] not in _PS_SEPARATORS:
            continue
        lowered = token.lower()
        if re.match(r"^\$[a-z_]\w*\s*=", lowered):
            return True
        if re.match(r"^\$env:[a-z_]", lowered):
            return True
        if lowered in _POWERSHELL_CMDLETS:
            return True
    return False


def _powershell_exe() -> str:
    return "pwsh" if shutil.which("pwsh") else "powershell"


def _shell_argv(cmd: str) -> list[str]:
    """Wrap a shell command string in the platform's shell."""
    if os.name == "nt":
        # Route explicit PowerShell invocations straight to PowerShell.
        # Going through cmd.exe mangles the nested quoting of
        # `powershell -Command "..."` (observed: only the echoed command
        # string came back, with no command output).
        ps = re.match(
            r"(?is)^\s*(powershell(?:\.exe)?|pwsh(?:\.exe)?)\s+(.*?)\s*$",
            cmd,
        )
        script = None
        if ps:
            remainder = ps.group(2)
            wrapped = re.match(
                r"(?is)^(?:(?:-noprofile|-nologo|-noninteractive)\s+)*"
                r"-c(?:ommand)?\s+(.*?)\s*$",
                remainder,
            )
            if wrapped:
                script = wrapped.group(1)
            elif not remainder.startswith("-"):
                script = remainder
        if script is not None:
            exe = "pwsh" if ps.group(1).lower().startswith("pwsh") else "powershell"
            # Strip one pair of wrapping quotes — they were for cmd's
            # benefit and would be literal characters to PowerShell.
            if len(script) >= 2 and script[0] == script[-1] and script[0] in "\"'":
                script = script[1:-1]
            return [exe, "-NoProfile", "-Command", script]
        if _looks_like_powershell(cmd):
            return [_powershell_exe(), "-NoProfile", "-Command", cmd]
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
        """Run a shell command after dangerous-command and workspace checks."""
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
        workspace = common.get_workspace_root().resolve()
        if cwd:
            supplied = Path(cwd)
            workdir = (
                supplied.resolve() if supplied.is_absolute()
                else (workspace / supplied).resolve()
            )
            if not _is_within(workdir, workspace):
                return _outside_workspace_observation(cwd, workspace)
        else:
            workdir = workspace
        outside = _command_outside_workspace(cmd, workdir, workspace)
        if outside is not None:
            return _outside_workspace_observation(outside, workspace)
        if cwd and not workdir.is_dir():
            return f"Error: working directory does not exist: {cwd}"
        timeout = max(1, min(timeout, 300))
        return common.run_subprocess(
            _shell_argv(cmd),
            tool_name="run_command",
            cwd=workdir,
            timeout=timeout,
        )

    # ── run_python_code ───────────────────────────────────────────────
    @registry.register(
        name="run_python_code",
        description=(
            "Run inline Python source as ONE argv element (no shell "
            "interpolation), so quotes, newlines, metacharacters, and "
            "Windows paths survive. Prefer existing reproduction scripts "
            "for substantial work."
        ),
        tags=["execution", "python", "ported"],
        timeout_sec=90.0,
        read_only=False,
        requires_confirmation=True,
    )
    def run_python_code(code: str, timeout: int = 60) -> str:
        """Execute inline Python without cmd.exe/PowerShell quoting bugs."""
        if not code.strip():
            return "Error: empty Python code"
        timeout = max(1, min(timeout, 300))
        return common.run_subprocess(
            [sys.executable, "-c", code],
            tool_name="run_python_code",
            cwd=common.get_workspace_root(),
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
