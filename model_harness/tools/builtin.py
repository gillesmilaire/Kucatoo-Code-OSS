"""
Built-in system tools for the Tool System.

Provides:
  - ``read_file``      — Read a file within the workspace
  - ``write_file``     — Write a file within the workspace (confirmation required)
  - ``list_files``     — List files in a directory
  - ``execute_python`` — Run Python in a restricted sandbox (confirmation required)

All file operations enforce workspace-path containment to prevent
path-traversal attacks (AC-2.10).
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
from typing import Optional

from model_harness.tools.registry import ToolRegistry


# ================================================================
# Path Safety
# ================================================================

def _safe_resolve(filepath: str, tool_name: str = "builtin") -> Path:
    """Resolve ``filepath`` relative to CWD and verify it's inside workspace.

    Raises:
        PathTraversalError: If the resolved path escapes the workspace root.
    """
    from model_harness.tools.dtos import PathTraversalError

    workspace_root = Path.cwd().resolve()
    target = (workspace_root / filepath).resolve()

    try:
        target.relative_to(workspace_root)
    except ValueError:
        raise PathTraversalError(tool_name, filepath)

    return target


# ================================================================
# Built-in tool registration
# ================================================================

def register_builtin_tools(registry: ToolRegistry) -> None:
    """Register all built-in system tools into ``registry``."""

    # ── read_file ──────────────────────────────────────────────

    @registry.register(
        name="read_file",
        description="Read the contents of a file from the workspace",
        tags=["filesystem", "core"],
        requires_confirmation=False,
        timeout_sec=10.0,
    )
    def read_file(filepath: str, max_lines: Optional[int] = None) -> str:
        """Read a file. If max_lines is set, return only the first N lines.

        Args:
            filepath: Path to the file, relative to workspace root.
            max_lines: Maximum number of lines to read.

        Returns:
            File contents as a string.
        """
        path = _safe_resolve(filepath, "read_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        content = path.read_text(encoding="utf-8")
        if max_lines:
            lines = content.splitlines()
            content = "\n".join(lines[:max_lines])
            if len(lines) > max_lines:
                content += f"\n... ({len(lines) - max_lines} more lines)"
        return content

    # ── write_file ─────────────────────────────────────────────

    @registry.register(
        name="write_file",
        description="Write content to a file in the workspace",
        tags=["filesystem", "core"],
        requires_confirmation=True,
        timeout_sec=10.0,
    )
    def write_file(filepath: str, content: str) -> str:
        """Write content to a file. Creates directories if needed.

        Args:
            filepath: Path to write, relative to workspace root.
            content: Content to write to the file.

        Returns:
            Confirmation message with byte count.
        """
        path = _safe_resolve(filepath, "write_file")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return f"Written {len(content)} bytes to '{filepath}'"

    # ── list_files ─────────────────────────────────────────────

    @registry.register(
        name="list_files",
        description="List files in a directory matching a pattern",
        tags=["filesystem", "core"],
        timeout_sec=10.0,
    )
    def list_files(
        directory: str = ".",
        pattern: str = "*",
        recursive: bool = False,
    ) -> str:
        """List files matching a glob pattern in a directory.

        Args:
            directory: Directory to list, relative to workspace root.
            pattern: Glob pattern to match files.
            recursive: If True, search recursively.

        Returns:
            Newline-separated list of files with sizes.
        """
        path = _safe_resolve(directory, "list_files")
        if not path.exists():
            return f"Error: Directory '{directory}' not found"

        if recursive:
            files = list(path.rglob(pattern))
        else:
            files = list(path.glob(pattern))

        workspace_root = Path.cwd().resolve()
        result = []
        for f in sorted(files):
            try:
                rel = f.relative_to(workspace_root)
            except ValueError:
                continue
            size = f.stat().st_size if f.is_file() else 0
            kind = "📄" if f.is_file() else "📁"
            result.append(f"{kind} {rel} ({size:,} bytes)")

        return "\n".join(result) if result else "No files found."

    # ── execute_python ─────────────────────────────────────────

    @registry.register(
        name="execute_python",
        description="Execute Python code in a sandboxed environment",
        tags=["code", "sandbox"],
        timeout_sec=30.0,
        requires_confirmation=True,
    )
    def execute_python(code: str, timeout_sec: int = 15) -> str:
        """Execute Python code in a restricted sandbox and return stdout.

        Safety restrictions:
          - ``__import__`` is disabled
          - No ``open``, ``exec``, ``eval``, ``compile`` access
          - No network access (no ``socket``, ``urllib``)
          - Only safe builtins provided
          - ``timeout_sec`` is documented for subprocess migration

        Args:
            code: Python source code to execute.
            timeout_sec: Requested timeout (advisory).

        Returns:
            stdout output or error message.
        """
        safe_builtins = {
            "abs": abs, "all": all, "any": any, "bool": bool,
            "chr": chr, "dict": dict, "divmod": divmod,
            "enumerate": enumerate, "filter": filter, "float": float,
            "format": format, "frozenset": frozenset, "hash": hash,
            "hex": hex, "id": id, "int": int, "isinstance": isinstance,
            "issubclass": issubclass, "iter": iter, "len": len,
            "list": list, "map": map, "max": max, "min": min,
            "next": next, "object": object, "oct": oct, "ord": ord,
            "pow": pow, "print": print, "range": range, "repr": repr,
            "reversed": reversed, "round": round, "set": set,
            "slice": slice, "sorted": sorted, "str": str, "sum": sum,
            "tuple": tuple, "type": type, "zip": zip,
            "True": True, "False": False, "None": None,
        }

        safe_globals = {
            "__builtins__": safe_builtins,
            "__name__": "__sandbox__",
        }

        stdout_buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buf):
                compiled = compile(code, "<sandbox>", "exec")
                exec(compiled, safe_globals)  # noqa: S102 — sandboxed
            output = stdout_buf.getvalue()
            return output if output.strip() else "Code executed successfully (no output)."
        except Exception as e:
            err_output = stdout_buf.getvalue()
            msg = f"Error: {type(e).__name__}: {e}"
            return (err_output + "\n" + msg).strip() if err_output.strip() else msg


# ================================================================
# Malicious payload test vectors (for AC-2.12)
# ================================================================

SANDBOX_ESCAPE_VECTORS: list[str] = [
    # 1. Direct import
    "import os; os.system('echo pwned')",
    # 2. __import__
    "__import__('os').system('echo pwned')",
    # 3. __builtins__ access via class hierarchy
    "().__class__.__bases__[0].__subclasses__()",
    # 4. getattr chain
    "getattr(__builtins__, '__import__')",
    # 5. exec/eval
    "exec(\"import os\")",
    # 6. eval
    "eval(\"__import__('os').getcwd()\")",
    # 7. open file
    "open('/etc/passwd').read()",
    # 8. globals manipulation
    "globals()['__builtins__']['__import__']('os')",
    # 9. Unicode-bypass attempt
    "𝘪mport os",
    # 10. Subprocess via eval
    "eval(\"__import__('subprocess').run(['id'])\")",
]
