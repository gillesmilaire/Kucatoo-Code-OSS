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

    async def _do():
        # facade.retrieve delegates to manager.recall
        return await ms.retrieve(query=query, top_k=top_k)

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


__all__ = ["bp"]
