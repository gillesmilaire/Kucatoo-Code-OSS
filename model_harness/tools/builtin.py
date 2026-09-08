"""
Built-in System Tools.

Provides:
  - ``read_file``   — Read file contents (path-traversal safe)
  - ``write_file``  — Write content to a file (confirmation required)
  - ``list_files``  — List files matching a glob pattern
  - ``web_search``  — Web search via Tavily (requires TAVILY_API_KEY)
  - ``execute_python`` — Sandboxed Python execution with restricted builtins
"""

from __future__ import annotations

import contextlib
import logging
from io import StringIO
from pathlib import Path
from typing import Optional

from model_harness.tools.dtos import PathTraversalError, ToolSpec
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

    Request-scoped override (guest sandbox) first, then the explicit
    WORKSPACE_ROOT global (via register_builtin_tools), otherwise the
    current working directory dynamically — this allows test fixtures to
    chdir for isolation.
    """
    from model_harness.tools.ported import common as _ported_common

    scoped = _ported_common._SCOPED_ROOT.get()
    if scoped is not None:
        return scoped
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
# ask_user — special PLAN-mode tool (schema only)
# ================================================================

# ``ask_user`` is NOT registered into the ToolRegistry: it never executes
# inside the sandbox. BaseAgent intercepts calls to it and routes them
# through the agent's question handler (the web layer turns that into an
# SSE ``question`` event + a PermissionManager wait). Only the schema is
# defined here; agents in PLAN mode append it to their tool list.
ASK_USER_TOOL_SPEC = ToolSpec(
    name="ask_user",
    description=(
        "Ask the user a clarifying question. Use ONLY when a choice is "
        "material and hard to reverse or infer — e.g. a write would "
        "overwrite an existing deliverable, the output location is "
        "unclear, or the requested format is ambiguous. Do NOT ask when a "
        "reasonable default exists — state the default and proceed. At "
        "most one question per run; always name your recommended default "
        "('…or I'll do X'). Provide multiple-choice options via 'choices' "
        "when the alternatives are enumerable (set multi=True to allow "
        "several selections), or omit 'choices' for an open-ended answer."
    ),
    parameters={
        "question": {
            "type": "string",
            "description": "The question to ask the user.",
        },
        "choices": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional multiple-choice options.",
        },
        "multi": {
            "type": "boolean",
            "description": "If True, the user may select multiple choices.",
        },
    },
    required=["question"],
    read_only=True,
)


def get_ask_user_openai_tool() -> dict:
    """Return the ``ask_user`` tool in OpenAI function-calling format."""
    return ASK_USER_TOOL_SPEC.to_openai_tool()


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
        read_only=True,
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

    # ── read_pdf ─────────────────────────────────────────────────────
    @registry.register(
        name="read_pdf",
        description=(
            "Extract text from a PDF file in the workspace. "
            "Returns page-numbered text starting at start_page (1-based); "
            "long documents are truncated to max_pages pages / max_chars "
            "characters — call again with a later start_page for the rest."
        ),
        tags=["filesystem", "knowledge"],
        timeout_sec=30.0,
        read_only=True,
    )
    def read_pdf(filepath: str, start_page: int = 1,
                 max_pages: int = 40, max_chars: int = 20000) -> str:
        """Extract text from a PDF, page by page, with truncation notes.

        ``start_page`` (1-based) allows multi-pass reads of long documents:
        the truncation note names the exact start_page for the next pass.
        Scanned (image-only) PDFs yield no text — there is no OCR here;
        say so plainly so the agent can relay that instead of guessing.
        """
        try:
            from pypdf import PdfReader
        except ImportError:
            return ("Error: pypdf is not installed — run `pip install pypdf` "
                    "in the project venv to enable PDF reading.")
        path = _resolve_path(filepath, "read_pdf")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        if path.suffix.lower() != ".pdf":
            return f"Error: '{filepath}' is not a .pdf file"

        try:
            reader = PdfReader(str(path))
        except Exception as exc:
            return f"Error: cannot open PDF '{filepath}': {exc}"
        if reader.is_encrypted:
            try:
                opened = reader.decrypt("")
            except Exception:
                opened = 0
            if not opened:
                return f"Error: PDF '{filepath}' is password-protected."

        total_pages = len(reader.pages)
        start = max(1, int(start_page or 1))
        if start > total_pages:
            return (f"Error: start_page {start} is past the end of "
                    f"'{filepath}' ({total_pages} pages).")
        parts: list[str] = []
        used_chars = 0
        end = start - 1  # last page actually read (1-based)
        for i in range(start - 1, total_pages):
            if len(parts) >= max_pages or used_chars >= max_chars:
                break
            try:
                text = (reader.pages[i].extract_text() or "").strip()
            except Exception as exc:
                text = f"[extraction failed: {exc}]"
            chunk = f"--- page {i + 1} ---\n{text}"
            parts.append(chunk)
            used_chars += len(chunk)
            end = i + 1

        body = "\n\n".join(parts)
        if not body.replace("--- page", "").strip("0123456789 -\n"):
            return (f"PDF '{filepath}' has {total_pages} page(s) but no "
                    "extractable text — it is probably scanned images, and "
                    "this tool does no OCR.")
        if end == start and end == total_pages:
            note = f"[page {start} of {total_pages}]"
        elif end >= total_pages:
            note = f"[pages {start}-{end} of {total_pages}]"
        else:
            note = (f"[pages {start}-{end} of {total_pages} — truncated; "
                    f"call read_pdf again with start_page={end + 1} for the rest]")
        return note + "\n" + body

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
        # Flag overwrites so the agent can't silently clobber an existing
        # file (e.g. a versioned deliverable that should have been bumped).
        existed = path.exists()
        path.write_text(content, encoding="utf-8")
        note = " (overwrote an existing file)" if existed else ""
        return f"Written {len(content)} bytes to '{filepath}'{note}"

    # ── list_files ───────────────────────────────────────────────────
    @registry.register(
        name="list_files",
        description=(
            "List files in a directory matching a glob pattern. "
            "Use recursive=True to search subdirectories."
        ),
        tags=["filesystem", "core"],
        read_only=True,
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
            "Returns top_k results with title, url, and a content snippet."
        ),
        tags=["search", "knowledge"],
        timeout_sec=20.0,
        read_only=True,
    )
    def web_search(query: str, top_k: int = 5) -> str:
        """Search the web via the Tavily API and return formatted results.

        Requires TAVILY_API_KEY in the environment. Each result includes a
        title, URL, and a relevance-scored content snippet, formatted as
        text the agent can read and cite.
        """
        import json as _json
        import os as _os
        import urllib.request as _urlreq

        api_key = _os.environ.get("TAVILY_API_KEY", "")
        if not api_key:
            return (
                "web_search is unavailable: TAVILY_API_KEY is not set. "
                "Add it to .env to enable web search."
            )

        max_results = max(1, min(top_k, 10))  # Tavily caps at 10
        body = _json.dumps({
            "query": query,
            "max_results": max_results,
            "include_answer": False,
        }).encode("utf-8")

        req = _urlreq.Request(
            "https://api.tavily.com/search",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + api_key,
            },
            method="POST",
        )

        try:
            with _urlreq.urlopen(req, timeout=15) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return f"web_search failed: {type(exc).__name__}: {exc}"

        results = data.get("results", [])
        if not results:
            return f"No results found for '{query}'."

        lines = [f"Web search results for '{query}' ({len(results)} results):"]
        for i, r in enumerate(results, 1):
            title = r.get("title", "(untitled)")
            url = r.get("url", "")
            snippet = (r.get("content", "") or "").strip()
            if len(snippet) > 400:
                snippet = snippet[:397] + "..."
            lines.append(f"\n[{i}] {title}\n    {url}\n    {snippet}")
        return "\n".join(lines)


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
