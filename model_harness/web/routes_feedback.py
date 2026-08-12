"""
Response feedback collection: thumbs up/down on assistant responses
(``POST /api/feedback``). Append-only JSONL at
``<DATA_DIR>/feedback.jsonl`` — collection only, for future model
post-training; there is intentionally no reading/reporting endpoint.

Each record::

    {"ts", "rating": "up"|"down", "model_id", "session_id",
     "trace_id", "profile_version", "excerpt"}

``profile_version`` is resolved server-side
(:func:`model_harness.core.profiles.get_version`) so a vote is pinned to
the profile the model ran with; null when the model has no profile.

Bad input is always a 400; only storage failures are 500.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, request

from model_harness.core import profiles
from model_harness.web.streaming import json_dumps

logger = logging.getLogger(__name__)

bp = Blueprint("feedback", __name__)

# Set once per app via set_data_dir() from register_routes(). Module-level
# for the same reason as the history store (see routes_common).
_DATA_DIR: Path | None = None

#: Cap on the client-supplied response excerpt (chars).
_MAX_EXCERPT_CHARS = 500


def set_data_dir(data_dir: Path | None) -> None:
    """Point the feedback store at ``<data_dir>/feedback.jsonl`` (called once per app)."""
    global _DATA_DIR
    _DATA_DIR = data_dir


@bp.route("/api/feedback", methods=["POST"])
def submit_feedback():
    """Record one thumbs up/down vote for an assistant response."""
    body = request.get_json(silent=True) or {}
    rating = body.get("rating")
    if rating not in ("up", "down"):
        return Response(
            json_dumps({"ok": False, "error": "'rating' must be 'up' or 'down'."}),
            status=400, mimetype="application/json",
        )
    model_id = (body.get("model_id") or "").strip()
    session_id = (body.get("session_id") or "").strip()
    if not model_id or not session_id:
        return Response(
            json_dumps({"ok": False, "error": "'model_id' and 'session_id' are required."}),
            status=400, mimetype="application/json",
        )

    excerpt = body.get("excerpt") or ""
    if not isinstance(excerpt, str):
        excerpt = str(excerpt)
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "rating": rating,
        "model_id": model_id,
        "session_id": session_id,
        "trace_id": body.get("trace_id") or None,
        # Server-side lookup: the vote is pinned to the profile version
        # the model actually ran with (None when no profile exists).
        "profile_version": profiles.get_version(model_id),
        "excerpt": excerpt[:_MAX_EXCERPT_CHARS],
    }

    if _DATA_DIR is None:
        return Response(
            json_dumps({"ok": False, "error": "No data dir configured."}),
            status=500, mimetype="application/json",
        )
    try:
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        with (_DATA_DIR / "feedback.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json_dumps(record) + "\n")
    except Exception as e:
        logger.warning("Failed to record feedback", exc_info=True)
        return Response(
            json_dumps({"ok": False, "error": str(e)}),
            status=500, mimetype="application/json",
        )

    return Response(json_dumps({"ok": True}), mimetype="application/json")


__all__ = ["bp", "set_data_dir"]
