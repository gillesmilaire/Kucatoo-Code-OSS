"""
Memory routes: recall (``GET /api/memory``) and remember
(``POST /api/memory/remember``).
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import _error_response, get_harness
from model_harness.web.runtime import run
from model_harness.web.streaming import jsonify_safe

logger = logging.getLogger(__name__)

bp = Blueprint("memory", __name__)


@bp.route("/api/memory")
def api_memory():
    harness = get_harness()
    ms = harness.memory_systems
    if ms is None:
        return jsonify({"items": []})
    query = request.args.get("query", "")
    top_k = int(request.args.get("top_k", "5"))
    # Admin opt-in: uncommitted candidates are excluded by default.
    include_candidates = request.args.get(
        "include_candidates", ""
    ).lower() in ("1", "true", "yes")

    async def _do():
        # facade.retrieve delegates to manager.recall
        return await ms.retrieve(
            query=query, top_k=top_k, include_candidates=include_candidates
        )

    try:
        items = run(_do())
        return jsonify({"items": jsonify_safe(items), "query": query})
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/memory/stats")
def api_memory_stats():
    """Memory subsystem status, incl. embedding health flags.

    Exposes ``embedding_degraded`` / ``embedding_provider`` so the UI can
    warn when semantic recall is running in keyword-grade fallback mode.
    """
    harness = get_harness()
    ms = harness.memory_systems
    if ms is None:
        return jsonify({"embedding_degraded": True, "embedding_provider": "none"})

    async def _do():
        return await ms.stats()

    try:
        return jsonify(jsonify_safe(run(_do())))
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/memory/remember", methods=["POST"])
def api_memory_remember():
    body = request.get_json(silent=True) or {}
    content = (body.get("content") or "").strip()
    importance = float(body.get("importance", 0.6))
    if not content:
        return _error_response(ValueError("'content' is required."), status=400)
    harness = get_harness()
    ms = harness.memory_systems
    if ms is None:
        return _error_response(RuntimeError("Memory system not wired."), status=503)

    async def _do():
        mm = getattr(ms, "manager", ms)
        return await mm.remember(
            content=content, importance=importance,
            session_id=body.get("session_id"),
        )

    try:
        item_id = run(_do())
        return jsonify({"ok": True, "id": item_id})
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/memory/candidates")
def api_memory_candidates():
    """List uncommitted (candidate) memories across all tiers.

    Admin view for the verification-gated admission lifecycle: candidates
    are agent/run-produced memories written without verifier-class
    evidence; they stay invisible to recall until committed.
    """
    harness = get_harness()
    ms = harness.memory_systems
    if ms is None:
        return jsonify({"items": []})

    async def _do():
        mm = getattr(ms, "manager", ms)
        if hasattr(mm, "list_candidates"):
            return await mm.list_candidates()
        return []

    try:
        items = run(_do())
        return jsonify({"items": jsonify_safe(items)})
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/memory/commit", methods=["POST"])
def api_memory_commit():
    """Promote a candidate memory to committed (body: {"id": ...})."""
    body = request.get_json(silent=True) or {}
    item_id = (body.get("id") or body.get("memory_id") or "").strip()
    if not item_id:
        return _error_response(ValueError("'id' is required."), status=400)
    harness = get_harness()
    ms = harness.memory_systems
    if ms is None:
        return _error_response(RuntimeError("Memory system not wired."), status=503)

    async def _do():
        mm = getattr(ms, "manager", ms)
        return await mm.commit(item_id)

    try:
        ok = run(_do())
        if not ok:
            return _error_response(
                LookupError(f"Memory '{item_id}' not found."), status=404
            )
        return jsonify({"ok": True, "id": item_id})
    except Exception as exc:
        return _error_response(exc, status=500)


__all__ = ["bp"]
