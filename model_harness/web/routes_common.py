"""
Shared helpers for the per-domain route modules.

Everything the blueprint modules need that is not a route itself lives
here: runtime access, JSON/error helpers, filename sanitizing, the
save-to-disk helper, and the query-history store.

Import direction is strictly one-way to avoid cycles:

    routes_common  <-  routes_<domain> modules  <-  routes (facade)

The single exception is :func:`get_harness`, which resolves the harness
*through the facade at call time* (lazy import inside the function).
That indirection keeps the historical monkeypatch contract working:
tests patch ``model_harness.web.routes.get_harness`` and every route
module observes the patched value.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

from flask import Response, request

from model_harness.core import profiles
from model_harness.core.interfaces import HarnessError
from model_harness.web.streaming import json_dumps

logger = logging.getLogger(__name__)

# Project root (the harness project dir, i.e. the parent of model_harness/).
# Used only for the static favicon fallback and asset cache-busting; all
# generated-file locations (prompts/responses/data/logs) are resolved from
# env vars in app.py and read from app.config["STORAGE_PATHS"].
BASE_DIR = Path(__file__).resolve().parents[2]


def public_base_url() -> str:
    """The public (external) base URL of this app for the current request.

    Fly.io's edge terminates TLS and forwards plain HTTP to the app without a
    standard ``X-Forwarded-Proto`` header, so ``request.scheme`` reads ``http``
    even though the visitor used https. Recover the public scheme from the
    forwarded-proto headers when present, and otherwise force ``https`` for the
    hosted control plane (``KUCATOO_REMOTE=1`` / ``ENVIRONMENT=production``,
    where the edge has ``force_https``). Local dev stays ``http``.

    Returns ``scheme://host`` with no trailing slash.
    """
    scheme = ""
    for header in ("X-Forwarded-Proto", "Fly-Forwarded-Proto"):
        value = (request.headers.get(header) or "").split(",")[0].strip().lower()
        if value in ("http", "https"):
            scheme = value
            break
    if not scheme:
        if (os.environ.get("KUCATOO_REMOTE") == "1"
                or os.environ.get("ENVIRONMENT") == "production"):
            scheme = "https"
        else:
            scheme = request.scheme
    return f"{scheme}://{request.host}"


def get_harness():
    """Resolve the harness via the ``model_harness.web.routes`` facade.

    The facade holds the canonical ``get_harness`` reference (imported
    from :mod:`model_harness.web.runtime`); tests monkeypatch it there.
    Looking it up through the facade at call time means every route
    module sees the patched value without importing the facade at module
    import time (which would be circular).
    """
    from model_harness.web import routes as facade
    return facade.get_harness()


def _safe_filename(text: str, default: str = "item") -> str:
    """Reduce ``text`` to a filesystem-safe stub (alnum + underscore)."""
    import re
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return cleaned[:48] or default


def _error_response(exc: Exception, status: int = 500) -> Response:
    """Map an exception to a JSON error response using the harness contract."""
    if isinstance(exc, HarnessError):
        # HarnessError.to_dict() -> {"error": {code, message, phase}}
        return Response(
            json_dumps(exc.to_dict()),
            status=status,
            mimetype="application/json",
        )
    # AllProvidersExhaustedError and anything else: best-effort.
    payload = {"error": {"code": type(exc).__name__, "message": str(exc), "phase": "H0"}}
    return Response(json_dumps(payload), status=status, mimetype="application/json")


def _default_model_id(harness) -> str:
    """The model the UI selects on first load."""
    return getattr(harness.config, "default_model", None) or (
        harness.list_models()[0] if harness.list_models() else "kimi-for-coding"
    )


# ──────────────────────────────────────────────────────────────────────
# Query history (append-only JSONL under DATA_DIR)
# ──────────────────────────────────────────────────────────────────────

# Set by register_routes from STORAGE_PATHS (see the /api/history endpoint).
# Module-level because the SSE stream generators that record history run
# outside a request context and cannot reach current_app.
_HISTORY_DIR: Path | None = None


def set_history_dir(data_dir: Path | None) -> None:
    """Point the history store at ``<data_dir>/history`` (called once per app)."""
    global _HISTORY_DIR
    _HISTORY_DIR = (data_dir or (BASE_DIR / "data")) / "history"


def _record_history(entry: dict) -> None:
    """Append one query/response pair to the JSONL history log.

    Fail-open by design: history is a convenience, never worth breaking
    a query for.
    """
    if _HISTORY_DIR is None:
        return
    try:
        _HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        with (_HISTORY_DIR / "history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json_dumps(entry) + "\n")
    except Exception:
        logger.warning("Failed to record query history", exc_info=True)


def _read_history(limit: int = 100) -> list[dict]:
    """Read up to ``limit`` most recent history entries, newest first."""
    import json
    if _HISTORY_DIR is None:
        return []
    path = _HISTORY_DIR / "history.jsonl"
    if not path.exists():
        return []
    try:
        entries = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
        return entries[-limit:][::-1]
    except Exception:
        logger.warning("Failed to read query history", exc_info=True)
        return []


# ──────────────────────────────────────────────────────────────────────
# Agent traces (one JSON file per run under DATA_DIR/traces)
# ──────────────────────────────────────────────────────────────────────

_TRACES_DIR: Path | None = None


def set_traces_dir(traces_dir: Path | None) -> None:
    """Point the trace store at ``<data_dir>/traces`` (called once per app)."""
    global _TRACES_DIR
    _TRACES_DIR = traces_dir


def _record_trace(entry: dict) -> None:
    """Write one agent run trace as a JSON file.

    Fail-open: traces are diagnostic, never worth breaking a query for.
    Filename: ``YYYYMMDD_HHMMSS_<agent_type>_<goal_slug>.json``
    """
    if _TRACES_DIR is None:
        return
    try:
        # Tag the run with the model + profile version that produced it
        # (post-training data collection). ``model_id`` mirrors the
        # historical "model" field; ``profile_version`` is None when the
        # model has no profile. Additive only — trace readers ignore
        # unknown keys.
        model_id = entry.get("model_id") or entry.get("model")
        if model_id and "model_id" not in entry:
            entry["model_id"] = model_id
        entry["profile_version"] = profiles.get_version(model_id)
        _TRACES_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        agent_type = entry.get("agent_type", "agent")
        goal = entry.get("goal", "")
        slug = _safe_filename(goal[:60]) if goal else "run"
        path = _TRACES_DIR / f"{stamp}_{agent_type}_{slug}.json"
        path.write_text(json_dumps(entry, indent=2), encoding="utf-8")
    except Exception:
        logger.warning("Failed to record agent trace", exc_info=True)


def _save_text(req, target_dir: Path) -> Response:
    body = req.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return Response(
            json_dumps({"ok": False, "error": "Empty content."}),
            status=400, mimetype="application/json",
        )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{stamp}_{_safe_filename(text[:60])}"
    path = target_dir / f"{base}.txt"
    path.write_text(text, encoding="utf-8")
    result = {"ok": True, "filename": path.name, "path": str(path)}
    # Optional companion file: the agent trace captured alongside a response.
    # Saved as <same-name>.trace.txt so the two files sort together.
    trace = (body.get("trace") or "").strip()
    if trace:
        tpath = target_dir / f"{base}.trace.txt"
        tpath.write_text(trace, encoding="utf-8")
        result["trace_filename"] = tpath.name
        result["trace_path"] = str(tpath)
    # Optional companion file: the model's thinking/reasoning captured
    # alongside a response. Saved as <same-name>.thinking.txt so the files
    # sort together.
    thinking = (body.get("thinking") or "").strip()
    if thinking:
        thpath = target_dir / f"{base}.thinking.txt"
        thpath.write_text(thinking, encoding="utf-8")
        result["thinking_filename"] = thpath.name
        result["thinking_path"] = str(thpath)
    return Response(
        json_dumps(result),
        mimetype="application/json",
    )


def self_workspace_active() -> bool:
    """True when the workspace root is the app's own source tree.

    That is the registered Kucatoo-Code project (projects.json points at
    BASE_DIR). The self-workspace moat (2026-09-03) is role-gated: the
    operator keeps full self-maintenance in any mode; everyone else gets
    total denial (see :func:`self_workspace_denied`).
    """
    from model_harness.tools.ported import common as ported_common

    try:
        return os.path.normcase(str(ported_common.get_workspace_root())) == \
            os.path.normcase(str(BASE_DIR))
    except OSError:
        return False


def self_workspace_denied() -> bool:
    """True when the workspace is the app's own source AND the requester is
    not the operator.

    The moat (plan: docs/plan/ux-mode-model-injection-plan-2026-09-03.md,
    decision 2): the operator may work on the app's own source through the
    app (self-maintenance preserved); customers/guests/unauthenticated
    users get total denial — no run, tool call, or injection that could
    read or modify the app tree. Fail-closed: outside a request context
    (no resolvable role) the answer is deny.
    """
    if not self_workspace_active():
        return False
    try:
        from model_harness.web.auth import is_operator

        return not is_operator()
    except (ImportError, RuntimeError):
        return True


__all__ = [
    "BASE_DIR",
    "get_harness",
    "public_base_url",
    "self_workspace_active",
    "self_workspace_denied",
    "set_history_dir",
    "set_traces_dir",
    "_record_trace",
]
