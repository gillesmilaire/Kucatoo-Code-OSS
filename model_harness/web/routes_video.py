"""
Video routes: MiniMax-H3 video generation (``POST /api/video/query``),
2K regeneration (``POST /api/video/regenerate``), H3-Context-IR prompt
enhancement (``POST /api/video/enhance-prompt``) and video serving
(``/videos/<filename>``).

Mirrors the Vision page pattern (``routes_vision.py``): the request
blocks until generation finishes — MiniMax-H3 is an async task API, so
``videogen`` creates the task, polls it and downloads the result
server-side. Renders can take several minutes.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, send_from_directory

logger = logging.getLogger(__name__)

bp = Blueprint("video", __name__)


# Caps mirror the /api/query image upload limits. Frames: first_frame
# and (optionally) last_frame.
VIDEO_MAX_IMAGES = 2
VIDEO_MAX_IMAGE_BYTES = 10 * 1024 * 1024

# Multimodal reference (r2v) limits, from the MiniMax-H3 docs.
VIDEO_MAX_REF_IMAGES = 9
VIDEO_MAX_REF_VIDEOS = 3
VIDEO_MAX_REF_AUDIOS = 3
VIDEO_MAX_REF_TOTAL = 12
# The MiniMax request-body cap is 64 MB; keep the base64 payload under
# this so the API doesn't reject it outright.
VIDEO_MAX_MEDIA_BYTES = 48 * 1024 * 1024

_RESOLUTIONS = ("768P", "2K")
_RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
_DURATION_MIN = 4
_DURATION_MAX = 15
_PROMPT_MAX_CHARS = 7000


def _videos_dir():
    from model_harness.tools.ported import common as ported_common
    return ported_common.get_workspace_root() / "videos"


def _bad(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _get_prompt(body: dict):
    """Extract and validate the prompt. Return (prompt, error_response)."""
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return None, _bad("Prompt is required.")
    if len(prompt) > _PROMPT_MAX_CHARS:
        return None, _bad(
            f"Prompt is {len(prompt)} characters — the MiniMax-H3 limit "
            f"is {_PROMPT_MAX_CHARS}."
        )
    return prompt, None


def _get_str_list(body: dict, key: str, max_count: int, label: str):
    """Validate an optional list-of-strings field. Return
    (value, error_response)."""
    value = body.get(key) or []
    if not isinstance(value, list) or not all(
        isinstance(i, str) and i for i in value
    ):
        return None, _bad(f"{key} must be a list of non-empty strings.")
    if len(value) > max_count:
        return None, _bad(f"At most {max_count} {label}.")
    return value, None


def _get_duration(body: dict, default: int = 5):
    """Validate the optional duration field. Return (value, error)."""
    duration = body.get("duration", default)
    try:
        duration = int(duration)
    except (TypeError, ValueError):
        return None, _bad("duration must be an integer.")
    if not _DURATION_MIN <= duration <= _DURATION_MAX:
        return None, _bad(
            f"duration must be {_DURATION_MIN}-{_DURATION_MAX} seconds."
        )
    return duration, None


def _result_payload(result: dict) -> dict:
    """Map a videogen result dict to the JSON response body."""
    if not result["ok"]:
        return {
            "ok": False,
            "error": result["message"],
            "model": result["model"],
            "task_id": result.get("task_id"),
        }
    payload = {
        "ok": True,
        "model": result["model"],
        "message": result["message"],
        "saved_path": result.get("saved_path"),
        "task_id": result.get("task_id"),
        "ratio": result.get("ratio"),
        "duration": result.get("duration"),
        "usage": result.get("usage") or {},
        "enhanced_prompt": result.get("enhanced_prompt"),
    }
    if result.get("filename"):
        payload["video_url"] = f"/videos/{result['filename']}"
    return payload


@bp.route("/api/video/query", methods=["POST"])
def api_video_query():
    from model_harness.tools.ported import videogen

    body = request.get_json(silent=True) or {}
    prompt, err = _get_prompt(body)
    if err:
        return err

    images, err = _get_str_list(body, "images", VIDEO_MAX_IMAGES,
                                "frame images (first + optional last)")
    if err:
        return err
    ref_images, err = _get_str_list(body, "reference_images",
                                    VIDEO_MAX_REF_IMAGES, "reference images")
    if err:
        return err
    ref_videos, err = _get_str_list(body, "reference_videos",
                                    VIDEO_MAX_REF_VIDEOS, "reference videos")
    if err:
        return err
    ref_audios, err = _get_str_list(body, "reference_audios",
                                    VIDEO_MAX_REF_AUDIOS, "reference audios")
    if err:
        return err
    if (len(ref_images) + len(ref_videos) + len(ref_audios)
            > VIDEO_MAX_REF_TOTAL):
        return _bad(
            f"At most {VIDEO_MAX_REF_TOTAL} reference files in total."
        )

    all_media = images + ref_images + ref_videos + ref_audios
    total_bytes = sum(len(i.encode("utf-8")) for i in all_media)
    if total_bytes > VIDEO_MAX_MEDIA_BYTES:
        return _bad(
            f"Media payload too large: {total_bytes} bytes exceeds the "
            f"{VIDEO_MAX_MEDIA_BYTES}-byte limit (use public URLs for "
            "large files)."
        )

    resolution = (body.get("resolution") or "2K").strip()
    if resolution not in _RESOLUTIONS:
        return _bad(
            f"resolution must be one of {', '.join(_RESOLUTIONS)}."
        )

    duration, err = _get_duration(body)
    if err:
        return err

    ratio = (body.get("ratio") or "adaptive").strip()
    if ratio not in _RATIOS:
        return _bad(f"ratio must be one of {', '.join(_RATIOS)}.")

    result = videogen.video_query(
        prompt,
        first_frame=images[0] if len(images) >= 1 else None,
        last_frame=images[1] if len(images) >= 2 else None,
        reference_images=ref_images,
        reference_videos=ref_videos,
        reference_audios=ref_audios,
        resolution=resolution,
        duration=duration,
        ratio=ratio,
    )
    return jsonify(_result_payload(result))


@bp.route("/api/video/regenerate", methods=["POST"])
def api_video_regenerate():
    from model_harness.tools.ported import videogen

    body = request.get_json(silent=True) or {}
    prompt, err = _get_prompt(body)
    if err:
        return err
    base_video = (body.get("base_video") or "").strip()
    if not base_video:
        return _bad(
            "base_video is required — the URL (or data URL) of the "
            "MiniMax-H3 768P clip to regenerate as 2K."
        )
    result = videogen.video_regenerate(prompt, base_video=base_video)
    return jsonify(_result_payload(result))


@bp.route("/api/video/enhance-prompt", methods=["POST"])
def api_video_enhance_prompt():
    from model_harness.tools.ported import videogen

    body = request.get_json(silent=True) or {}
    prompt, err = _get_prompt(body)
    if err:
        return err

    images, err = _get_str_list(body, "images", VIDEO_MAX_IMAGES,
                                "frame images (first + optional last)")
    if err:
        return err
    ref_images, err = _get_str_list(body, "reference_images",
                                    VIDEO_MAX_REF_IMAGES, "reference images")
    if err:
        return err
    ref_videos, err = _get_str_list(body, "reference_videos",
                                    VIDEO_MAX_REF_VIDEOS, "reference videos")
    if err:
        return err
    ref_audios, err = _get_str_list(body, "reference_audios",
                                    VIDEO_MAX_REF_AUDIOS, "reference audios")
    if err:
        return err

    duration = None
    if body.get("duration") is not None:
        duration, err = _get_duration(body)
        if err:
            return err
    ratio = (body.get("ratio") or "").strip() or None
    if ratio is not None and ratio not in _RATIOS:
        return _bad(f"ratio must be one of {', '.join(_RATIOS)}.")

    result = videogen.h3_context_ir(
        prompt,
        first_frame=images[0] if len(images) >= 1 else None,
        last_frame=images[1] if len(images) >= 2 else None,
        reference_images=ref_images,
        reference_videos=ref_videos,
        reference_audios=ref_audios,
        duration=duration,
        ratio=ratio,
    )
    return jsonify(_result_payload(result))


@bp.route("/videos/<path:filename>")
def serve_video(filename):
    return send_from_directory(str(_videos_dir()), filename)


__all__ = ["bp"]
