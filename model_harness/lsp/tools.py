"""
LSP tools — language-server-backed definition / references / diagnostics.

Lean port of Kucatoo's ``app/agent/lsp/tools.py`` into the harness
ported-tool idiom: plain synchronous functions returning PLAIN STRINGS
(no Kucatoo envelope), registered via ``register_lsp_tools``.

Backed by ``model_harness.lsp`` (LspManager + LspClient). Language
servers are external binaries (pylsp, typescript-language-server,
gopls); when the binary for a file's language is missing the tools
return an ``"Error: ..."`` string — they never raise from the tool
function and never auto-install anything.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

from .client import (
    LspClient,
    LspClientCrashError,
    LspClientError,
    LspClientNotStartedError,
    LspClientResponseError,
    LspClientTimeoutError,
)
from .manager import (
    _path_to_uri,
    _server_spec_for,
    _uri_to_path,
    find_workspace_root,
    get_default_manager,
    language_for_path,
)

_SUPPORTED_EXTS = ".py/.pyi/.ts/.tsx/.js/.jsx/.mjs/.cjs/.go"

_LANGUAGE_LABELS = {
    "python": "Python",
    "typescript": "TypeScript",
    "go": "Go",
}

_CMD_ENV_NAMES = {
    "python": "HARNESS_LSP_PYTHON_CMD",
    "typescript": "HARNESS_LSP_TS_CMD",
    "go": "HARNESS_LSP_GO_CMD",
}

# LSP DiagnosticSeverity: 1=Error, 2=Warning, 3=Information, 4=Hint
_SEVERITY_NAMES = {1: "error", 2: "warning", 3: "information", 4: "hint"}

_SNIPPET_MAX = 240


# ---------------------------------------------------------------------------
# Identifier / source helpers
# ---------------------------------------------------------------------------


def _identifier_positions(text: str, name: str) -> List[Tuple[int, int]]:
    """Return all 0-based ``(line, character)`` matches for the identifier.

    ``\\b`` boundaries avoid matching ``DataMyName`` when looking for
    ``MyName``. The list is in document order — the first entry is the
    earliest occurrence (typically a definition or top-of-file import).
    """
    if not text or not name:
        return []
    pat = re.compile(r"\b" + re.escape(name) + r"\b")
    out: List[Tuple[int, int]] = []
    for line_no, line in enumerate(text.splitlines()):
        for m in pat.finditer(line):
            out.append((line_no, m.start()))
    return out


def _snippet_for(path: str, line: int, *, max_len: int = _SNIPPET_MAX) -> str:
    """Return the trimmed source line at ``line`` (0-based) in ``path``.

    Returns an empty string if the file can't be read or the line is out
    of range. Trims trailing whitespace and clamps to ``max_len`` chars.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for cur, content in enumerate(f):
                if cur == line:
                    snippet = content.rstrip("\r\n").rstrip()
                    if len(snippet) > max_len:
                        snippet = snippet[: max_len - 1] + "\u2026"
                    return snippet
                if cur > line:
                    break
    except Exception:
        return ""
    return ""


# ---------------------------------------------------------------------------
# LSP response normalization
# ---------------------------------------------------------------------------


def _normalize_locations(result: Any) -> List[Dict[str, Any]]:
    """Normalize ``Location | Location[] | LocationLink[] | null`` ->
    a list of dicts shaped ``{"uri", "range": {"start": {line,char},
    "end": {line,char}}}``.

    Unknown shapes return ``[]`` rather than raising.
    """
    if result is None:
        return []
    if isinstance(result, dict):
        items = [result]
    elif isinstance(result, list):
        items = result
    else:
        return []

    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # LocationLink shape uses targetUri + targetSelectionRange (or
        # targetRange). Location shape uses uri + range.
        uri = item.get("uri") or item.get("targetUri")
        rng = (
            item.get("range")
            or item.get("targetSelectionRange")
            or item.get("targetRange")
        )
        if not isinstance(uri, str) or not isinstance(rng, dict):
            continue
        start = rng.get("start") or {}
        end = rng.get("end") or start
        if not isinstance(start, dict):
            continue
        try:
            sl = int(start.get("line", 0))
            sc = int(start.get("character", 0))
        except (TypeError, ValueError):
            continue
        try:
            el = int(end.get("line", sl))
            ec = int(end.get("character", sc))
        except (TypeError, ValueError):
            el, ec = sl, sc
        out.append({
            "uri": uri,
            "range": {
                "start": {"line": sl, "character": sc},
                "end": {"line": el, "character": ec},
            },
        })
    return out


def _format_location_entry(loc: Dict[str, Any]) -> str:
    """Format one normalized location as ``relpath:line:col: snippet``
    with 1-based line/col for display."""
    path = _uri_to_path(loc["uri"])
    sl = loc["range"]["start"]["line"]
    sc = loc["range"]["start"]["character"]
    if path:
        rel = common.display_path(Path(path))
        snippet = _snippet_for(path, sl)
    else:
        rel = loc["uri"]
        snippet = ""
    return f"{rel}:{sl + 1}:{sc + 1}: {snippet}"


# ---------------------------------------------------------------------------
# Shared plumbing
# ---------------------------------------------------------------------------


def _server_missing_error(language: str) -> Optional[str]:
    """Return an ``Error:`` string when the server binary is absent."""
    try:
        cmd, _args = _server_spec_for(language)
    except LspClientError as exc:
        return f"Error: {exc}"
    if os.path.isabs(cmd) and os.path.exists(cmd):
        return None
    if shutil.which(cmd) is not None:
        return None
    label = _LANGUAGE_LABELS.get(language, language)
    env_name = _CMD_ENV_NAMES.get(language, "HARNESS_LSP_CMD")
    return (
        f"Error: language server '{cmd}' for {label} is not installed "
        f"or not on PATH (set {env_name} to override)"
    )


def _prepare(
    tool_name: str,
    file: str,
    name: Optional[str] = None,
    occurrence_index: int = 0,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Resolve ``file``, detect its language, and (when ``name`` is
    given) find the query position.

    Returns ``(context, None)`` on success or ``(None, "Error: ...")``.
    ``PathTraversalError`` from ``common.resolve_path`` propagates —
    same contract as the other ported tools.
    """
    if name is not None and (not name or not name.isidentifier()):
        return None, f"Error: '{name}' is not a valid identifier"
    if not file or not file.strip():
        return None, "Error: 'file' must not be empty"

    path = common.resolve_path(file, tool_name)
    if not path.is_file():
        return None, f"Error: file '{file}' not found"

    language = language_for_path(str(path))
    if language is None:
        return None, (
            f"Error: no language server for '{file}' "
            f"(supported: {_SUPPORTED_EXTS})"
        )

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, f"Error: cannot read '{file}': {exc}"

    ctx: Dict[str, Any] = {
        "path": path,
        "text": text,
        "language": language,
        "uri": _path_to_uri(str(path)),
    }

    if name is not None:
        positions = _identifier_positions(text, name)
        if not positions:
            return None, f"Error: identifier '{name}' not found in {file}"
        if not isinstance(occurrence_index, int) or occurrence_index < 0:
            occurrence_index = 0
        occurrence_index = min(occurrence_index, len(positions) - 1)
        ctx["line"], ctx["character"] = positions[occurrence_index]

    missing = _server_missing_error(language)
    if missing is not None:
        return None, missing

    ctx["workspace"] = (
        find_workspace_root(str(path), language) or str(path.parent)
    )
    return ctx, None


def _did_open(client: LspClient, ctx: Dict[str, Any]) -> Optional[str]:
    """Send textDocument/didOpen; return an ``Error:`` string on failure."""
    try:
        client.send_notification(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": ctx["uri"],
                    "languageId": ctx["language"],
                    "version": 1,
                    "text": ctx["text"],
                }
            },
        )
    except LspClientError as exc:
        return f"Error: LSP server not ready: {exc}"
    return None


def _did_close(client: LspClient, ctx: Dict[str, Any]) -> None:
    try:
        client.send_notification(
            "textDocument/didClose",
            {"textDocument": {"uri": ctx["uri"]}},
        )
    except Exception:
        pass


def _get_client(ctx: Dict[str, Any]) -> Tuple[Optional[LspClient], Optional[str]]:
    """Acquire the shared manager's client for ctx's workspace/language."""
    try:
        client = get_default_manager().get_client_for(
            ctx["workspace"], ctx["language"]
        )
    except LspClientError as exc:
        return None, f"Error: {exc}"
    except Exception as exc:
        return None, f"Error: failed to acquire LSP client: {exc}"
    return client, None


def _send_query(
    client: LspClient,
    method: str,
    params: Dict[str, Any],
) -> Tuple[Any, Optional[str]]:
    """send_request with the typed LSP errors mapped to ``Error:`` strings."""
    try:
        return client.send_request(method, params), None
    except LspClientTimeoutError as exc:
        return None, f"Error: {method} timed out: {exc}"
    except LspClientResponseError as exc:
        return None, f"Error: LSP error {exc.code}: {exc.message}"
    except (LspClientNotStartedError, LspClientCrashError) as exc:
        return None, f"Error: LSP server unavailable: {exc}"
    except LspClientError as exc:
        return None, f"Error: {exc}"


def _position_request(
    tool_name: str,
    method: str,
    name: str,
    file: str,
    occurrence_index: int,
    extra_params: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Shared didOpen -> request -> didClose flow for position-based
    queries (definition / references). Returns ``(locations, error)``."""
    ctx, err = _prepare(tool_name, file, name, occurrence_index)
    if err is not None:
        return [], err

    client, err = _get_client(ctx)
    if err is not None:
        return [], err

    err = _did_open(client, ctx)
    if err is not None:
        return [], err

    params: Dict[str, Any] = {
        "textDocument": {"uri": ctx["uri"]},
        "position": {
            "line": ctx["line"],
            "character": ctx["character"],
        },
    }
    if extra_params:
        params.update(extra_params)

    try:
        raw, err = _send_query(client, method, params)
        if err is not None:
            return [], err
        return _normalize_locations(raw), None
    finally:
        _did_close(client, ctx)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def register_lsp_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the LSP-backed tools into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── lsp_definition ───────────────────────────────────────────────
    @registry.register(
        name="lsp_definition",
        description=(
            "Go to the definition of an identifier via a language server "
            "(textDocument/definition). The identifier is located in "
            "'file' by word-boundary match (occurrence_index picks which "
            "match when it appears several times). Requires the language "
            "server for the file's extension to be installed "
            "(.py/.pyi/.ts/.tsx/.js/.jsx/.mjs/.cjs/.go). Returns "
            "'relpath:line:col: snippet' entries (1-based)."
        ),
        tags=["lsp", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def lsp_definition(
        name: str,
        file: str,
        occurrence_index: int = 0,
    ) -> str:
        """Locate the definition of ``name`` via LSP."""
        locations, err = _position_request(
            "lsp_definition", "textDocument/definition",
            name, file, occurrence_index,
        )
        if err is not None:
            return err
        if not locations:
            return f"No definition of '{name}' found in '{file}'."
        out = [f"{len(locations)} definition(s) of '{name}':"]
        out.extend(_format_location_entry(loc) for loc in locations)
        return common.truncate_output("\n".join(out))

    # ── lsp_references ───────────────────────────────────────────────
    @registry.register(
        name="lsp_references",
        description=(
            "Find references to an identifier via a language server "
            "(textDocument/references). The identifier is located in "
            "'file' by word-boundary match (first occurrence). "
            "include_declaration "
            "controls whether the declaration site is included. Requires "
            "the language server for the file's extension to be "
            "installed (.py/.pyi/.ts/.tsx/.js/.jsx/.mjs/.cjs/.go). "
            "Returns 'relpath:line:col: snippet' entries (1-based), "
            "capped at max_results."
        ),
        tags=["lsp", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def lsp_references(
        name: str,
        file: str,
        include_declaration: bool = True,
        max_results: int = 200,
    ) -> str:
        """Find references to ``name`` via LSP."""
        locations, err = _position_request(
            "lsp_references", "textDocument/references",
            name, file, 0,
            extra_params={
                "context": {"includeDeclaration": bool(include_declaration)}
            },
        )
        if err is not None:
            return err
        if not locations:
            return f"No references to '{name}' found in '{file}'."
        truncated = False
        cap = max(1, max_results)
        if len(locations) > cap:
            locations = locations[:cap]
            truncated = True
        out = [f"{len(locations)} reference(s) to '{name}':"]
        out.extend(_format_location_entry(loc) for loc in locations)
        if truncated:
            out.append(f"... (truncated at max_results={max_results})")
        return common.truncate_output("\n".join(out))

    # ── lsp_diagnostics ──────────────────────────────────────────────
    @registry.register(
        name="lsp_diagnostics",
        description=(
            "Type-check a file via its language server by opening the "
            "buffer and collecting textDocument/publishDiagnostics "
            "pushes for up to wait_seconds (latest batch wins). "
            "Requires the language server for the file's extension to "
            "be installed (.py/.pyi/.ts/.tsx/.js/.jsx/.mjs/.cjs/.go). "
            "Reports error/warning/information/hint counts plus "
            "'relpath:line:col: [severity] message' entries (1-based)."
        ),
        tags=["lsp", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def lsp_diagnostics(file: str, wait_seconds: float = 2.0) -> str:
        """Collect publishDiagnostics for ``file`` via LSP."""
        ctx, err = _prepare("lsp_diagnostics", file)
        if err is not None:
            return err
        rel = common.display_path(ctx["path"])

        client, err = _get_client(ctx)
        if err is not None:
            return err

        # Drain stale notifications so we only see diagnostics triggered
        # by our own didOpen.
        try:
            client.drain_notifications(timeout=0.0)
        except Exception:
            pass

        err = _did_open(client, ctx)
        if err is not None:
            return err

        # Collect publishDiagnostics for our URI within the wait window.
        # A server may push multiple batches; per LSP the LATEST batch
        # replaces prior diagnostics for the same URI, so latest wins.
        deadline = time.monotonic() + max(0.0, wait_seconds)
        last_diagnostics: Optional[List[Dict[str, Any]]] = None
        try:
            while True:
                remaining = max(0.0, deadline - time.monotonic())
                notifications = client.drain_notifications(timeout=remaining)
                if not notifications:
                    break
                for method, params in notifications:
                    if method != "textDocument/publishDiagnostics":
                        continue
                    if not isinstance(params, dict):
                        continue
                    if params.get("uri") != ctx["uri"]:
                        continue
                    last_diagnostics = params.get("diagnostics") or []
                if time.monotonic() >= deadline:
                    break
        finally:
            _did_close(client, ctx)

        if last_diagnostics is None:
            return (
                f"No diagnostics received within {wait_seconds}s for "
                f"'{rel}' — server may still be initializing (this does "
                f"not mean the file is clean)."
            )

        diags: List[Dict[str, Any]] = []
        for d in last_diagnostics:
            if not isinstance(d, dict):
                continue
            rng = d.get("range") or {}
            start = rng.get("start") or {}
            if not isinstance(start, dict):
                continue
            try:
                sl = int(start.get("line", 0))
                sc = int(start.get("character", 0))
            except (TypeError, ValueError):
                continue
            try:
                sev_code = int(d.get("severity", 1))
            except (TypeError, ValueError):
                sev_code = 1
            diags.append({
                "line": sl,
                "character": sc,
                "severity": _SEVERITY_NAMES.get(sev_code, "error"),
                "message": str(d.get("message", "")),
            })

        if not diags:
            return (
                f"No diagnostics reported for '{rel}' — the server "
                f"published an empty batch (file is clean)."
            )

        counts = {"error": 0, "warning": 0, "information": 0, "hint": 0}
        for d in diags:
            counts[d["severity"]] += 1
        out = [
            f"{len(diags)} diagnostic(s) for '{rel}' "
            f"(errors: {counts['error']}, warnings: {counts['warning']}, "
            f"information: {counts['information']}, "
            f"hints: {counts['hint']}):"
        ]
        for d in diags:
            out.append(
                f"{rel}:{d['line'] + 1}:{d['character'] + 1}: "
                f"[{d['severity']}] {d['message']}"
            )
        return common.truncate_output("\n".join(out))


__all__ = ["register_lsp_tools"]
