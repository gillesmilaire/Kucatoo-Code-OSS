"""
History + save routes: query history (``GET /api/history``), saving
prompts/responses to disk, and serving the saved files.

Unlike the other route modules this one exposes a *blueprint factory*:
the save/serve directories come from ``app.config["STORAGE_PATHS"]`` at
registration time and are captured in closures (verbatim behavior from
the pre-split ``register_routes``), so each app gets its own blueprint
instance. The JSONL history log itself lives in
:mod:`model_harness.web.routes_common` (module-level, because the SSE
stream generators that record it run outside a request context).
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, send_from_directory

from model_harness.web.routes_common import _read_history, _save_text
from model_harness.web.streaming import jsonify_safe

logger = logging.getLogger(__name__)


def create_blueprint(storage: dict) -> Blueprint:
    """Build the history blueprint for one app.

    ``storage`` is ``app.config["STORAGE_PATHS"]``; ``prompts_dir`` and
    ``responses_dir`` are captured by the route closures below, exactly
    as the monolithic ``register_routes`` captured them.
    """
    bp = Blueprint("history", __name__)

    prompts_dir = storage.get("prompts_dir")
    responses_dir = storage.get("responses_dir")

    @bp.route("/api/history")
    def api_history():
        try:
            limit = int(request.args.get("limit", "100"))
        except ValueError:
            limit = 100
        limit = max(1, min(500, limit))
        return jsonify(jsonify_safe({"entries": _read_history(limit)}))

    @bp.route("/api/save/prompt", methods=["POST"])
    def api_save_prompt():
        return _save_text(request, prompts_dir)

    @bp.route("/api/save/response", methods=["POST"])
    def api_save_response():
        return _save_text(request, responses_dir)

    @bp.route("/prompts/<path:filename>")
    def serve_prompt(filename):
        return send_from_directory(str(prompts_dir), filename)

    @bp.route("/responses/<path:filename>")
    def serve_response(filename):
        return send_from_directory(str(responses_dir), filename)

    return bp


__all__ = ["create_blueprint"]
