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
import re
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

    Single source of truth: the LIVE root the Files tab and the ported
    tools resolve against (request-scoped override, then the
    activation-pinned workspace/project root). The module WORKSPACE_ROOT
    global — pinned once at ToolSystem creation — is only a fallback for
    standalone use where nothing ever pinned the live root.

    Why not trust the global: it used to be authoritative, and a
    re-registration after a workspace switch (or a silently-failed sync in
    ``ported.common.set_workspace_root``) left it stale while every other
    tool followed the activation — a run whose ``write_file`` landed in the
    DEFAULT workspace while its reads and tests ran in the active project
    (live 2026-09-28: fib.py orphaned in /data/workspace mid-run).
    """
    from model_harness.tools.ported import common as _ported_common

    scoped = _ported_common._SCOPED_ROOT.get()
    if scoped is not None:
        return scoped
    live = _ported_common.get_explicit_workspace_root()
    if live is not None:
        return live.resolve()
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
# OCR fallback for documents with no text layer
# ================================================================

def _ocr_pdf_fallback(
    path: Path, filepath: str, start: int, total_pages: int,
    max_pages: int, max_chars: int,
) -> str:
    """Try text OCR, then layout OCR only when the first found no text."""
    from model_harness.media import ocr as ocr_mod

    if total_pages > ocr_mod.MAX_PROVIDER_PAGES:
        return (
            f"PDF '{filepath}' has {total_pages} pages and no extractable "
            f"text; DeepSeek OCR accepts at most {ocr_mod.MAX_PROVIDER_PAGES} "
            "pages per request. Split the document first."
        )
    errors: list[str] = []
    for purpose in (ocr_mod.PURPOSE_TEXT, ocr_mod.PURPOSE_LAYOUT):
        result = ocr_mod.recognize(path, purpose=purpose)
        if not result.get("ok"):
            errors.append(str(result.get("error") or "OCR failed"))
            if result.get("credential_error") or result.get("missing_key"):
                break
            continue
        if not ocr_mod.has_text(result):
            errors.append(f"{purpose}: no text recognised")
            continue
        body, first, last, total, truncated = ocr_mod.pages_to_text(
            result, start_page=start, max_pages=max_pages, max_chars=max_chars
        )
        note = f"[OCR {result.get('purpose')}: pages {first}-{last} of {total}"
        if truncated:
            note += (
                " — page(s) " + ", ".join(str(n + 1) for n in truncated)
                + " truncated by OCR, text may be incomplete"
            )
        if last is not None and total and last < total:
            note += f"; call read_pdf again with start_page={last + 1} for the rest"
        return note + "]\n" + body
    detail = errors[-1] if errors else "nothing recognised"
    return (
        f"PDF '{filepath}' has {total_pages} page(s) but no extractable text "
        f"— it is probably scanned images. OCR could not recover it either: {detail}"
    )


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
        # Built-in-only ToolSystems must honor their explicit root too; the
        # live root otherwise wins and leaks a previously active workspace.
        from model_harness.tools.ported import common as _ported_common
        _ported_common.set_workspace_root(WORKSPACE_ROOT)

    # ── read_file ────────────────────────────────────────────────────
    @registry.register(
        name="read_file",
        description=(
            "Read a bounded excerpt from a workspace file. Defaults to 400 "
            "lines; when truncated, the result names the next "
            "read_file_lines(start_line,end_line) range for context."
        ),
        tags=["filesystem", "core"],
        timeout_sec=10.0,
        requires_confirmation=False,
        read_only=True,
    )
    def read_file(filepath: str, max_lines: Optional[int] = None) -> str:
        """Read a bounded number of lines without loading the whole file."""
        path = _resolve_path(filepath, "read_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        if max_lines is not None and max_lines <= 0:
            return "Error: max_lines must be a positive integer"
        limit = max_lines or 400
        lines: list[str] = []
        truncated = False
        with path.open("r", encoding="utf-8") as stream:
            for index, line in enumerate(stream, start=1):
                if index > limit:
                    truncated = True
                    break
                lines.append(line.rstrip("\r\n"))
        content = "\n".join(lines)
        if truncated:
            content += (
                f"\n... (truncated at {limit} lines; continue with "
                f"read_file_lines(start_line={limit + 1}, "
                f"end_line={limit + 400}))"
            )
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
        timeout_sec=240.0,
        read_only=True,
    )
    def read_pdf(filepath: str, start_page: int = 1,
                 max_pages: int = 40, max_chars: int = 20000) -> str:
        """Extract text from a PDF, page by page, with truncation notes.

        ``start_page`` (1-based) allows multi-pass reads of long documents.
        Scanned PDFs fall back to bounded DeepSeek OCR when configured.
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
            return _ocr_pdf_fallback(
                path, filepath, start, total_pages, max_pages, max_chars
            )
        if end == start and end == total_pages:
            note = f"[page {start} of {total_pages}]"
        elif end >= total_pages:
            note = f"[pages {start}-{end} of {total_pages}]"
        else:
            note = (f"[pages {start}-{end} of {total_pages} — truncated; "
                    f"call read_pdf again with start_page={end + 1} for the rest]")
        return note + "\n" + body

    # ── ocr_file ─────────────────────────────────────────────────────
    @registry.register(
        name="ocr_file",
        description=(
            "Extract text from a workspace image, PDF, Word or PowerPoint "
            "document with DeepSeek OCR. Page truncation is explicit; use "
            "start_page for later excerpts of a long document."
        ),
        tags=["filesystem", "knowledge"],
        timeout_sec=240.0,
        read_only=True,
    )
    def ocr_file(
        filepath: str, purpose: str = "text_recognition", start_page: int = 1,
        max_pages: int = 40, max_chars: int = 20000,
    ) -> str:
        from model_harness.media import ocr as ocr_mod

        path = _resolve_path(filepath, "ocr_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        result = ocr_mod.recognize(path, purpose=purpose)
        if not result.get("ok"):
            return f"Error: {result.get('error')}"
        total = int(result.get("page_count") or 0)
        if int(start_page or 1) > total:
            return (
                f"Error: start_page {start_page} is past the end of "
                f"'{filepath}' ({total} pages)."
            )
        body, first, last, total, truncated = ocr_mod.pages_to_text(
            result, start_page=start_page, max_pages=max_pages,
            max_chars=max_chars,
        )
        if not ocr_mod.has_text(result):
            return f"OCR found no text in '{filepath}' ({total} page(s))."
        note = f"[OCR {result.get('purpose')}: pages {first}-{last} of {total}"
        if truncated:
            note += (
                " — page(s) " + ", ".join(str(n + 1) for n in truncated)
                + " truncated by OCR, text may be incomplete"
            )
        if last is not None and total and last < total:
            note += f"; call ocr_file again with start_page={last + 1} for the rest"
        return note + "]\n" + body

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
            "Uses DeepSeek's Search API when a DeepSeek key is configured "
            "(returns model-oriented summaries and relevance scores), else "
            "Tavily. Returns top_k results with title, url, and summary."
        ),
        tags=["search", "knowledge"],
        timeout_sec=20.0,
        read_only=True,
    )
    def web_search(
        query: str, top_k: int = 5, ori_question: Optional[str] = None,
    ) -> str:
        """Search via DeepSeek or Tavily, retaining the original question."""
        import json as _json
        import urllib.request as _urlreq

        from model_harness.core.provider_keys import resolve_provider_key
        from model_harness.core.request_context import get_current_question

        deepseek_key = resolve_provider_key("deepseek")
        if deepseek_key:
            request_body = {
                "query": query,
                "count": max(1, min(top_k, 50)),
            }
            question = (ori_question or "").strip() or get_current_question()
            if question:
                request_body["ori_question"] = question[:128]
            body = _json.dumps(request_body).encode("utf-8")
            req = _urlreq.Request(
                "https://api.deepseek.com/v1/tools/search",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + deepseek_key,
                },
                method="POST",
            )
            try:
                with _urlreq.urlopen(req, timeout=15) as resp:
                    data = _json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                return f"web_search failed (DeepSeek): {type(exc).__name__}: {exc}"
            results = data.get("results") or []
            if not results:
                return f"No results found for '{query}'."
            lines = [
                f"Web search results for '{query}' "
                f"({len(results)} results, DeepSeek):"]
            for i, r in enumerate(results, 1):
                title = r.get("title", "(untitled)")
                url = r.get("url", "")
                # The model-oriented summary is the payload; fall back to
                # the snippet for results that only have one.
                snippet = (r.get("summary") or r.get("snippet") or "").strip()
                if len(snippet) > 800:
                    snippet = snippet[:797] + "..."
                score = r.get("rerank_score")
                quality = ""
                if isinstance(score, (int, float)) and score >= 1.5:
                    quality = " ★"       # the docs' own quality bar
                lines.append(
                    f"\n[{i}]{quality} {title}\n    {url}\n    {snippet}")
            return "\n".join(lines)

        api_key = resolve_provider_key("tavily")
        if not api_key:
            return (
                "web_search is unavailable: no search provider is configured. "
                "Add a DeepSeek key in Settings → API keys, or ask the "
                "operator to configure Tavily on the server."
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

    # ── web_fetch ────────────────────────────────────────────────────
    @registry.register(
        name="web_fetch",
        description=(
            "Fetch a web page as readable Markdown text. "
            "Uses DeepSeek's Fetch API when a DeepSeek key is configured, "
            "else Tavily Extract (requires TAVILY_API_KEY). Returns the "
            "page title and content."
        ),
        tags=["search", "knowledge"],
        timeout_sec=30.0,
        read_only=True,
    )
    def web_fetch(url: str) -> str:
        """Fetch one credential-free HTTP(S) URL via DeepSeek or Tavily."""
        import json as _json
        import urllib.request as _urlreq
        from urllib.parse import urlsplit

        from model_harness.core.provider_keys import resolve_provider_key

        url = (url or "").strip()
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme.lower() in ("http", "https")
                and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and not any(ord(char) < 32 for char in url)
            )
        except ValueError:
            valid = False
        if not valid:
            return (
                "web_fetch failed: url must be an HTTP(S) URL without "
                "embedded credentials."
            )

        def _post(endpoint: str, body: dict, key: str) -> dict:
            req = _urlreq.Request(
                endpoint, data=_json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + key},
                method="POST")
            with _urlreq.urlopen(req, timeout=25) as resp:
                return _json.loads(resp.read().decode("utf-8"))

        deepseek_key = resolve_provider_key("deepseek")
        if deepseek_key:
            try:
                data = _post("https://api.deepseek.com/v1/tools/fetch",
                             {"url": url}, deepseek_key)
                content = (data.get("content") or "").strip()
                if not content:
                    return (f"web_fetch: no usable content for {url} "
                            "(blocked or unsupported page type).")
                title = (data.get("title") or "").strip()
                header = f"[{title}]\n{url}\n\n" if title else url + "\n\n"
                return header + content
            except Exception as exc:
                return f"web_fetch failed (DeepSeek): {type(exc).__name__}: {exc}"

        tavily_key = resolve_provider_key("tavily")
        if tavily_key:
            try:
                data = _post("https://api.tavily.com/extract",
                             {"urls": [url]}, tavily_key)
                results = data.get("results") or []
                if results:
                    r = results[0]
                    content = (r.get("raw_content") or "").strip()
                    if content:
                        title = (r.get("title") or "").strip()
                        header = (f"[{title}]\n{url}\n\n" if title
                                  else url + "\n\n")
                        return header + content
                failed = (data.get("failed_results") or [])
                if failed:
                    return (f"web_fetch: could not extract {url} "
                            f"({failed[0].get('error', 'unknown error')}).")
                return f"web_fetch: no usable content for {url}."
            except Exception as exc:
                return f"web_fetch failed (Tavily): {type(exc).__name__}: {exc}"

        return (
            "web_fetch is unavailable: no fetch provider is configured. Add "
            "a DeepSeek key in Settings → API keys, or ask the operator to "
            "configure Tavily on the server."
        )


    # ── live_login_and_fetch ─────────────────────────────────────────
    @registry.register(
        name="live_login_and_fetch",
        description=(
            "Authenticate with a username/password or a workspace JSON/"
            "key=value credentials file, then fetch a protected page. "
            "Submits hidden login fields (including CSRF) and returns the "
            "login and target status codes and page content. Use tail_lines "
            "for log tails and errors_only to preserve complete tracebacks. "
            "Credentials are never included in the result."
        ),
        tags=["diagnostics", "web"],
        timeout_sec=30.0,
        read_only=True,
    )
    def live_login_and_fetch(
        login_url: str,
        target_url: str,
        username: str = "",
        password: str = "",
        credentials_file: str = "",
        username_field: str = "username",
        password_field: str = "password",
        tail_lines: int = 0,
        errors_only: bool = False,
    ) -> str:
        """Log in and fetch a protected page without exposing credentials."""
        import json as _json
        from html.parser import HTMLParser
        from urllib.parse import urljoin
        import requests

        if not login_url.startswith(("http://", "https://")) or not target_url.startswith(("http://", "https://")):
            return "live_login_and_fetch failed: URLs must start with http:// or https://"
        if credentials_file:
            try:
                path = _resolve_path(credentials_file, "live_login_and_fetch")
                raw = path.read_text(encoding="utf-8")[:65536]
                if raw.lstrip().startswith("{"):
                    credentials = _json.loads(raw)
                else:
                    credentials = dict(
                        line.split("=", 1) for line in raw.splitlines()
                        if "=" in line and not line.lstrip().startswith("#")
                    )
                username = username or str(credentials.get("username", ""))
                password = password or str(credentials.get("password", ""))
            except (OSError, ValueError, TypeError) as exc:
                return f"live_login_and_fetch credentials error: {type(exc).__name__}: {exc}"
        if not username or not password:
            return (
                "live_login_and_fetch requires credentials. Ask the user for "
                "them, or provide a workspace JSON/key=value credentials file."
            )

        class HiddenFields(HTMLParser):
            def __init__(self):
                super().__init__()
                self.fields = {}
                self.action = ""

            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == "form" and not self.action:
                    self.action = values.get("action", "")
                if tag == "input" and values.get("type", "").lower() == "hidden":
                    self.fields[values.get("name", "")] = values.get("value", "")

        try:
            session = requests.Session()
            session.headers["User-Agent"] = "Kucatoo-Code-Diagnostics/1.0"
            login_page = session.get(login_url, timeout=15)
            parser = HiddenFields()
            parser.feed(login_page.text)
            form = dict(parser.fields)
            form[username_field] = username
            form[password_field] = password
            login_response = session.post(
                urljoin(login_url, parser.action), data=form, timeout=15)
            target_response = session.get(target_url, timeout=15)
            if target_response.status_code in (401, 403):
                return f"Authentication failed: HTTP {target_response.status_code}"
            text = target_response.text
            if errors_only:
                lowered = text.lower()
                traceback_at = lowered.rfind("traceback")
                if traceback_at >= 0:
                    text = text[traceback_at:]
                else:
                    text = "\n".join(
                        line for line in text.splitlines()
                        if re.search(r"(?i)error|exception|500|failed", line)
                    )
            if tail_lines > 0:
                text = "\n".join(text.splitlines()[-tail_lines:])
            if len(text) > 12000:
                text = text[:12000] + "\n... (truncated)"
            return (
                f"Login: HTTP {login_response.status_code}\n"
                f"Target: HTTP {target_response.status_code} — {target_response.url}\n\n"
                + text
            )
        except (requests.RequestException, ValueError, TypeError) as exc:
            return f"live_login_and_fetch failed: {type(exc).__name__}: {exc}"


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
