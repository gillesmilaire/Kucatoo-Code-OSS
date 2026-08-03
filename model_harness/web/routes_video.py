"""
Video routes: MiniMax-H3 video generation (``POST /api/video/query``)
and video serving (``/videos/<filename>``).

Mirrors the Vision page pattern (``routes_vision.py``): the request
blocks until generation finishes — MiniMax-H3 is an async task API, so
``videogen.video_query`` creates the task, polls it and downloads the
result server-side. Renders can take several minutes.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, send_from_directory

logger = logging.getLogger(__name__)

bp = Blueprint("video", __name__)


# Caps mirror the /api/query image upload limits. At most two frames:
# first_frame and (optionally) last_frame.
VIDEO_MAX_IMAGES = 2
VIDEO_MAX_IMAGE_BYTES = 10 * 1024 * 1024

_RESOLUTIONS = ("768P", "2K")
_RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
_DURATION_MIN = 4
_DURATION_MAX = 15


def _videos_dir():
    from model_harness.tools.ported import common as ported_common
    return ported_common.get_workspace_root() / "videos"


@bp.route("/api/video/query", methods=["POST"])
def api_video_query():
    from model_harness.tools.ported import videogen

    body = request.get_json(silent=True) or {}
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"ok": False, "error": "Prompt is required."}), 400

    images = body.get("images") or []
    if not isinstance(images, list) or not all(
        isinstance(i, str) for i in images
    ):
        return jsonify({
            "ok": False,
            "error": "images must be a list of base64 data-URL strings.",
        }), 400
    if len(images) > VIDEO_MAX_IMAGES:
        return jsonify({
            "ok": False,
            "error": (
                f"At most {VIDEO_MAX_IMAGES} images (first frame and "
                "optional last frame)."
            ),
        }), 400
    total_bytes = sum(len(i.encode("utf-8")) for i in images)
    if total_bytes > VIDEO_MAX_IMAGE_BYTES * VIDEO_MAX_IMAGES:
        return jsonify({
            "ok": False,
            "error": (
                f"Image payload too large: {total_bytes} bytes exceeds "
                f"the {VIDEO_MAX_IMAGE_BYTES * VIDEO_MAX_IMAGES}-byte limit."
            ),
        }), 400

    resolution = (body.get("resolution") or "2K").strip()
    if resolution not in _RESOLUTIONS:
        return jsonify({
            "ok": False,
            "error": f"resolution must be one of {', '.join(_RESOLUTIONS)}.",
        }), 400

    duration = body.get("duration", 5)
    try:
        duration = int(duration)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "duration must be an integer."}), 400
    if not _DURATION_MIN <= duration <= _DURATION_MAX:
        return jsonify({
            "ok": False,
            "error": f"duration must be {_DURATION_MIN}-{_DURATION_MAX} seconds.",
        }), 400

    ratio = (body.get("ratio") or "adaptive").strip()
    if ratio not in _RATIOS:
        return jsonify({
            "ok": False,
            "error": f"ratio must be one of {', '.join(_RATIOS)}.",
        }), 400

    result = videogen.video_query(
        prompt,
        first_frame=images[0] if len(images) >= 1 else None,
        last_frame=images[1] if len(images) >= 2 else None,
        resolution=resolution,
        duration=duration,
        ratio=ratio,
    )
    if not result["ok"]:
        return jsonify({
            "ok": False,
            "error": result["message"],
            "model": result["model"],
            "task_id": result.get("task_id"),
        })
    return jsonify({
        "ok": True,
        "model": result["model"],
        "message": result["message"],
        "video_url": f"/videos/{result['filename']}",
        "saved_path": result["saved_path"],
        "task_id": result.get("task_id"),
        "ratio": result.get("ratio"),
        "duration": result.get("duration"),
        "usage": result.get("usage") or {},
    })


@bp.route("/videos/<path:filename>")
def serve_video(filename):
    return send_from_directory(str(_videos_dir()), filename)


__all__ = ["bp"]
