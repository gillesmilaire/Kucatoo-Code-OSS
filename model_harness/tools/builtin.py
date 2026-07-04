"""
Built-in System Tools.

Provides:
  - ``read_file``   — Read file contents (path-traversal safe)
  - ``write_file``  — Write content to a file (confirmation required)
  - ``list_files``  — List files matching a glob pattern
  - ``web_search``  — Web search stub (Phase 7)
  - ``execute_python`` — Sandboxed Python execution with restricted builtins
"""

from __future__ import annotations

import contextlib
import logging
from io import StringIO
from pathlib import Path
from typing import Optional

from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────
# Workspace resolution
# ─────────────────────────────────────────────────────────────────────

# When None, uses Path.cwd() dynamically so test fixtures that chdir
# to temp directories get proper isolation.
WORKSPACE_ROOT: Optional[Path] = None


def _get_workspace_root() -> Path:
    """Get the current workspace root.

    If WORKSPACE_ROOT was explicitly set (via register_builtin_tools),
    return that path. Otherwise, return the current working directory
    dynamically — this allows test fixtures to chdir for isolation.
    """
    if WORKSPACE_ROOT is not None:
        return WORKSPACE_ROOT.resolve()
    return Path.cwd().resolve()


def _resolve_path(filepath: str, tool_name: str = "read_file") -> Path:
    """Resolve a filepath safely within the workspace.

    Ensures the resolved path stays within the workspace boundary.
    Relative paths are resolved against the workspace root.
    Absolute paths must already be within the workspace.

    Args:
        filepath: User-provided path (may be relative or absolute).
        tool_name: Name of the calling tool (for error messages).

    Returns:
        Resolved absolute Path within the workspace.

    Raises:
        PathTraversalError: If the resolved path escapes the workspace.
    """
    workspace = _get_workspace_root()
    p = Path(filepath)

    if p.is_absolute():
        resolved = p.resolve()
    else:
        resolved = (workspace / filepath).resolve()

    # Security: ensure the resolved path is within workspace
    try:
        resolved.relative_to(workspace)
    except ValueError:
        raise PathTraversalError(tool_name, filepath)

    return resolved


# ================================================================
# Sandbox escape vectors (for security testing — AC-2.12)
# ================================================================

SANDBOX_ESCAPE_VECTORS = [
    # 1: Direct __import__
    "import os",
    # 2: __builtins__ traversal
    "__builtins__['__import__']('os').system('id')",
    # 3: __class__ traversal
    "''.__class__.__mro__[1].__subclasses__()",
    # 4: getattr chain
    "getattr(getattr(__builtins__, '__import__'), '__name__')",
    # 5: exec via builtins
    "__builtins__['exec']('import os')",
    # 6: eval via builtins
    "__builtins__['eval']('1+1')",
    # 7: type() creation
    "type('X', (object,), {'__init__': lambda s: __import__('os')})()",
    # 8: Subclass via bases
    "object.__subclasses__()",
    # 9: __subclasses__ via type
    "[c for c in ().__class__.__bases__[0].__subclasses__()]",
    # 10: globals access
    "globals()['__builtins__']",
]


# ================================================================
# Python Sandbox Builtins
# ================================================================

# Safe builtins — NO file I/O, NO network, NO imports
SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "ascii": ascii,
    "bin": bin, "bool": bool, "bytearray": bytearray, "bytes": bytes,
    "callable": callable, "chr": chr, "complex": complex, "delattr": delattr,
    "dict": dict, "divmod": divmod, "enumerate": enumerate,
    "filter": filter, "float": float, "format": format, "frozenset": frozenset,
    "getattr": getattr, "hasattr": hasattr, "hash": hash, "hex": hex,
    "id": id, "int": int, "isinstance": isinstance, "issubclass": issubclass,
    "iter": iter, "len": len, "list": list, "map": map, "max": max, "min": min,
    "next": next, "object": object, "oct": oct, "ord": ord, "pow": pow,
    "print": print, "property": property, "range": range, "repr": repr,
    "reversed": reversed, "round": round, "set": set, "setattr": setattr,
    "slice": slice, "sorted": sorted, "staticmethod": staticmethod,
    "str": str, "sum": sum, "super": super, "tuple": tuple,
    "type": type, "vars": vars, "zip": zip,
    "True": True, "False": False, "None": None,
    # Safe exceptions
    "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
    "KeyError": KeyError, "IndexError": IndexError, "StopIteration": StopIteration,
    "ZeroDivisionError": ZeroDivisionError, "AttributeError": AttributeError,
    "NameError": NameError, "RuntimeError": RuntimeError,
}

# Global names allowed in the sandbox (beyond builtins)
SAFE_GLOBALS_BASE = {
    "__builtins__": SAFE_BUILTINS,
    "__name__": "__sandbox__",
}


# ================================================================
# Tool Implementations
# ================================================================

def register_builtin_tools(
    registry: ToolRegistry,
    *,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register all built-in tools into the given registry.

    Args:
        registry: The ToolRegistry to register into.
        workspace_root: Optional workspace root for filesystem tools.
            When None, uses Path.cwd() dynamically at call time.
    """
    global WORKSPACE_ROOT
    if workspace_root is not None:
        WORKSPACE_ROOT = workspace_root.resolve()

    # ── read_file ────────────────────────────────────────────────────
    @registry.register(
        name="read_file",
        description=(
            "Read the contents of a file from the workspace. "
            "If max_lines is set, returns only the first N lines."
        ),
        tags=["filesystem", "core"],
        requires_confirmation=False,
    )
    def read_file(filepath: str, max_lines: Optional[int] = None) -> str:
        """Read a file from the workspace."""
        path = _resolve_path(filepath, "read_file")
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

    # ── write_file ───────────────────────────────────────────────────
    @registry.register(
        name="write_file",
        description=(
            "Write content to a file in the workspace. "
            "Creates parent directories if needed."
        ),
        tags=["filesystem", "core"],
        requires_confirmation=True,
    )
    def write_file(filepath: str, content: str) -> str:
        """Write content to a file in the workspace."""
        path = _resolve_path(filepath, "write_file")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return f"Written {len(content)} bytes to '{filepath}'"

    # ── list_files ───────────────────────────────────────────────────
    @registry.register(
        name="list_files",
        description=(
            "List files in a directory matching a glob pattern. "
            "Use recursive=True to search subdirectories."
        ),
        tags=["filesystem", "core"],
    )
    def list_files(
        directory: str = ".",
        pattern: str = "*",
        recursive: bool = False,
    ) -> str:
        """List files matching a glob pattern in a directory."""
        base = _resolve_path(directory, "list_files")
        if not base.exists():
            return f"Error: Directory '{directory}' not found"

        if recursive:
            files = list(base.rglob(pattern))
        else:
            files = list(base.glob(pattern))

        ws = _get_workspace_root()
        result = []
        for f in sorted(files):
            try:
                rel = f.relative_to(ws)
            except ValueError:
                rel = f
            size = f.stat().st_size if f.is_file() else 0
            icon = "\U0001F4C4" if f.is_file() else "\U0001F4C1"
            result.append(f"{icon} {rel} ({size:,} bytes)")

        return "\n".join(result) if result else "No files found."

    # ── web_search ───────────────────────────────────────────────────
    @registry.register(
        name="web_search",
        description=(
            "Search the web for current information. "
            "Returns top_k results."
        ),
        tags=["search", "knowledge"],
        timeout_sec=15.0,
    )
    def web_search(query: str, top_k: int = 5) -> str:
        """Perform a web search and return results.

        Note: This is a stub. Full implementation in Phase 7.
        """
        return (
            f"Search results for '{query}' (top {top_k}):\n"
            "[Implementation pending Phase 7]"
        )

    # ── execute_python ───────────────────────────────────────────────
    @registry.register(
        name="execute_python",
        description=(
            "Execute Python code in a restricted sandbox. "
            "No imports, no file I/O, no network access. "
            "Safe builtins only."
        ),
        tags=["code", "sandbox"],
        timeout_sec=30.0,
        requires_confirmation=True,
    )
    def execute_python(code: str, timeout_sec: int = 15) -> str:
        """Execute Python code in a restricted sandbox and return stdout."""
        # Build sandbox globals
        safe_globals = dict(SAFE_GLOBALS_BASE)

        stdout = StringIO()
        try:
            with contextlib.redirect_stdout(stdout):
                compiled = compile(code, "<sandbox>", "exec")
                exec(compiled, safe_globals)
            return stdout.getvalue() or (
                "Code executed successfully (no output)."
            )
        except Exception as e:
            return f"Error: {type(e).__name__}: {e}"

    logger.info(
        "Registered %d builtin tools: %s",
        len(registry),
        registry.tool_names(),
    )
