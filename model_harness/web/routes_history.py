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
import subprocess
import sys

from flask import Blueprint, jsonify, request, send_from_directory

from model_harness.web.routes_common import _read_history, _save_text
from model_harness.web.streaming import jsonify_safe

logger = logging.getLogger(__name__)


def _open_in_file_manager(path) -> tuple[bool, str]:
    """Open ``path`` in the OS file manager (Explorer / Finder / xdg-open).

    Returns ``(ok, detail)``. Never raises — a failed spawn is reported to
    the caller so the UI can toast it instead of a 500.
    """
    target = str(path)
    try:
        if sys.platform.startswith("win"):
            # os.startfile is the canonical Windows way (honors the user's
            # default file manager, not just Explorer).
            import os
            os.startfile(target)  # noqa: S606 — local path, no shell
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
        return True, target
    except Exception as exc:  # pragma: no cover — platform dependent
        logger.warning("Failed to open %s in file manager", target, exc_info=True)
        return False, str(exc)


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

    @bp.route("/api/storage/paths")
    def api_storage_paths():
        """Resolved save directories, for display in the UI header."""
        return jsonify(jsonify_safe({
            "prompts_dir": str(prompts_dir),
            "responses_dir": str(responses_dir),
        }))

    @bp.route("/api/storage/open/<kind>", methods=["POST"])
    def api_storage_open(kind):
        """Open the prompts/responses save dir in the OS file manager."""
        targets = {"prompts": prompts_dir, "responses": responses_dir}
        target = targets.get(kind)
        if target is None:
            return jsonify({"ok": False, "error": f"Unknown storage kind: {kind}"}), 404
        ok, detail = _open_in_file_manager(target)
        status = 200 if ok else 500
        payload = {"ok": ok, "path": str(target)}
        if not ok:
            payload["error"] = detail
        return jsonify(payload), status

    @bp.route("/prompts/<path:filename>")
    def serve_prompt(filename):
        return send_from_directory(str(prompts_dir), filename)

    @bp.route("/responses/<path:filename>")
    def serve_response(filename):
        return send_from_directory(str(responses_dir), filename)

    return bp


__all__ = ["create_blueprint"]
