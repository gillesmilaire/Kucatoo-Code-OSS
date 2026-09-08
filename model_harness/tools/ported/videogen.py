"""
Video generation via MiniMax (MiniMax-H3), the web Video page backend.

MiniMax-H3 is an asynchronous task API, unlike the synchronous
DashScope image endpoint: create a task, poll the query endpoint until
it reaches a terminal status, then download the result. This module
wraps that whole flow in one blocking call per entry point so the web
routes stay as simple as the Vision page's:

  - ``video_query``        — t2v / i2v (first/last frame) / r2v
                             (multimodal reference) generation, 2K direct
  - ``video_regenerate``   — re-render an existing H3 768P clip to 2K
                             (``role=base_video``)
  - ``h3_context_ir``      — H3-Context-IR prompt enhancement; returns a
                             structured, enriched prompt (no video)

Stdlib ``urllib`` only — no new dependencies. Failures are reported as
strings/dicts with "Error: ..." messages; nothing raises for API/network
problems.

Auth comes from the ``MINIMAX_API_KEY`` environment variable (Bearer
JWT; the GroupId header used by the chat API is not needed here).
Generated files are saved under ``<workspace>/videos/``.

Not registered as an agent tool on purpose: a 2K video render can take
several minutes, which would stall the agent loop far beyond tool
timeouts.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common

_CREATE_ENDPOINT = "https://api.minimax.io/v2/video_generation"
_IR_CREATE_ENDPOINT = "https://api.minimax.io/v2/h3_context_ir"
_REGEN_CREATE_ENDPOINT = "https://api.minimax.io/v2/video_regeneration"
_QUERY_ENDPOINT = "https://api.minimax.io/v2/query/video_generation/{task_id}"

_MODEL = "MiniMax-H3"

RESOLUTIONS = ("768P", "2K")
RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
DURATION_MIN = 4
DURATION_MAX = 15
PROMPT_MAX_CHARS = 7000

# Multimodal reference (r2va) limits, from the MiniMax-H3 docs.
REF_IMAGE_MAX = 9
REF_VIDEO_MAX = 3
REF_AUDIO_MAX = 3
REF_TOTAL_MAX = 12

_HTTP_TIMEOUT = 60
_DOWNLOAD_TIMEOUT = 300
_DEFAULT_POLL_INTERVAL = 10.0
_DEFAULT_TIMEOUT = 900.0

# Terminal task statuses (queued/running keep polling).
_FAILED_STATUSES = ("failed", "cancelled")


def _post_json(url: str, headers: dict, payload: dict) -> tuple[int, str]:
    """POST JSON and return (status_code, raw_body_text)."""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


def _get_json(url: str, headers: dict) -> tuple[int, str]:
    """GET and return (status_code, raw_body_text)."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


def _download(url: str) -> bytes:
    """GET raw bytes (the generated video) from ``url``."""
    with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as resp:
        return resp.read()


def _save_video(data: bytes) -> Path:
    """Save bytes under <workspace>/videos/ with a timestamped name."""
    videos_dir = common.get_workspace_root() / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = videos_dir / f"h3_{stamp}.mp4"
    counter = 2
    while path.exists():
        path = videos_dir / f"h3_{stamp}_{counter}.mp4"
        counter += 1
    path.write_bytes(data)
    return path


def _get_api_key() -> str:
    return os.environ.get("MINIMAX_API_KEY", "").strip()


def _error_result(message: str, task_id: Optional[str] = None) -> dict:
    return {
        "ok": False,
        "model": _MODEL,
        "message": message,
        "saved_path": None,
        "filename": None,
        "task_id": task_id,
        "ratio": "",
        "duration": 0,
        "usage": {},
        "enhanced_prompt": None,
    }


def _validate_media(
    prompt: str,
    first_frame: Optional[str],
    last_frame: Optional[str],
    reference_images: list,
    reference_videos: list,
    reference_audios: list,
) -> Optional[str]:
    """Validate the multimodal content parts shared by generation and
    H3-Context-IR. Return an "Error: ..." string when invalid."""
    if not prompt:
        return "Error: prompt is required"
    if len(prompt) > PROMPT_MAX_CHARS:
        return (
            f"Error: prompt is {len(prompt)} characters — the MiniMax-H3 "
            f"limit is {PROMPT_MAX_CHARS}"
        )
    has_frames = bool(first_frame or last_frame)
    has_refs = bool(reference_images or reference_videos or reference_audios)
    if last_frame and not first_frame:
        return "Error: last_frame requires a first_frame image"
    if has_frames and has_refs:
        return (
            "Error: reference media (reference_image/video/audio) cannot "
            "be combined with first/last frame images — the MiniMax-H3 "
            "API treats image-to-video and reference-to-video as "
            "mutually exclusive"
        )
    if len(reference_images) > REF_IMAGE_MAX:
        return (
            f"Error: at most {REF_IMAGE_MAX} reference images "
            f"(got {len(reference_images)})"
        )
    if len(reference_videos) > REF_VIDEO_MAX:
        return (
            f"Error: at most {REF_VIDEO_MAX} reference videos "
            f"(got {len(reference_videos)})"
        )
    if len(reference_audios) > REF_AUDIO_MAX:
        return (
            f"Error: at most {REF_AUDIO_MAX} reference audios "
            f"(got {len(reference_audios)})"
        )
    total = (len(reference_images) + len(reference_videos)
             + len(reference_audios))
    if total > REF_TOTAL_MAX:
        return (
            f"Error: at most {REF_TOTAL_MAX} reference files in total "
            f"(got {total})"
        )
    if reference_audios and not (reference_images or reference_videos):
        return (
            "Error: reference audio cannot be sent alone — add at least "
            "one reference image or video"
        )
    return None


def _validate(
    prompt: str,
    first_frame: Optional[str],
    last_frame: Optional[str],
    reference_images: list,
    reference_videos: list,
    reference_audios: list,
    resolution: str,
    duration: int,
    ratio: str,
) -> Optional[str]:
    """Return an "Error: ..." string when the inputs are invalid."""
    invalid = _validate_media(
        prompt, first_frame, last_frame,
        reference_images, reference_videos, reference_audios,
    )
    if invalid:
        return invalid
    if resolution not in RESOLUTIONS:
        return (
            f"Error: invalid resolution '{resolution}' — expected one of "
            + ", ".join(RESOLUTIONS)
        )
    if not isinstance(duration, int) or isinstance(duration, bool):
        return "Error: duration must be an integer"
    if not DURATION_MIN <= duration <= DURATION_MAX:
        return (
            f"Error: invalid duration {duration} — expected "
            f"{DURATION_MIN}-{DURATION_MAX} seconds"
        )
    if ratio not in RATIOS:
        return (
            f"Error: invalid ratio '{ratio}' — expected one of "
            + ", ".join(RATIOS)
        )
    has_media = bool(
        first_frame or last_frame
        or reference_images or reference_videos or reference_audios
    )
    if not has_media and ratio == "adaptive":
        return (
            "Error: ratio is required (and cannot be 'adaptive') for "
            "text-to-video"
        )
    return None


def _build_content(
    prompt: str,
    first_frame: Optional[str],
    last_frame: Optional[str],
    reference_images: list,
    reference_videos: list,
    reference_audios: list,
) -> list:
    """Build the multimodal ``content`` array (text first, then media
    with their ``role`` annotations)."""
    content: list[dict] = [{"type": "text", "text": prompt}]
    if first_frame:
        content.append({
            "type": "image_url",
            "image_url": {"url": first_frame},
            "role": "first_frame",
        })
    if last_frame:
        content.append({
            "type": "image_url",
            "image_url": {"url": last_frame},
            "role": "last_frame",
        })
    for url in reference_images:
        content.append({
            "type": "image_url",
            "image_url": {"url": url},
            "role": "reference_image",
        })
    for url in reference_videos:
        content.append({
            "type": "video_url",
            "video_url": {"url": url},
            "role": "reference_video",
        })
    for url in reference_audios:
        content.append({
            "type": "audio_url",
            "audio_url": {"url": url},
            "role": "reference_audio",
        })
    return content


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_get_api_key()}",
        "Content-Type": "application/json",
    }


def _submit(create_endpoint: str, payload: dict) -> tuple[Optional[str], Optional[dict]]:
    """POST the create request. Return (task_id, None) or (None, error)."""
    try:
        status, body = _post_json(create_endpoint, _headers(), payload)
    except (urllib.error.URLError, OSError) as exc:
        return None, _error_result(
            f"Error: request failed: {type(exc).__name__}: {exc}"
        )
    if status != 200:
        return None, _error_result(
            f"Error: MiniMax API returned HTTP {status}: {body[:500]}"
        )
    try:
        return json.loads(body)["task_id"], None
    except (json.JSONDecodeError, KeyError, TypeError):
        return None, _error_result(
            f"Error: unexpected create response: {body[:500]}"
        )


def _poll(
    task_id: str,
    poll_interval: float,
    timeout: float,
) -> tuple[Optional[dict], Optional[dict]]:
    """Poll the query endpoint until a terminal status. Return
    (task, None) on success or (None, error_result)."""
    query_url = _QUERY_ENDPOINT.format(task_id=task_id)
    headers = _headers()
    deadline = time.monotonic() + timeout
    while True:
        try:
            status, body = _get_json(query_url, headers)
        except (urllib.error.URLError, OSError) as exc:
            return None, _error_result(
                f"Error: task query failed: {type(exc).__name__}: {exc}",
                task_id=task_id,
            )
        if status != 200:
            return None, _error_result(
                f"Error: MiniMax task query returned HTTP {status}: "
                f"{body[:500]}",
                task_id=task_id,
            )
        try:
            task = json.loads(body)["task"]
        except (json.JSONDecodeError, KeyError, TypeError):
            return None, _error_result(
                f"Error: unexpected task response: {body[:500]}",
                task_id=task_id,
            )

        task_status = task.get("status", "")
        if task_status == "succeeded":
            return task, None
        if task_status in _FAILED_STATUSES:
            err = task.get("error") or {}
            detail = err.get("message") or task_status
            code = err.get("code")
            suffix = f" (code {code})" if code else ""
            return None, _error_result(
                f"Error: video task {task_status}: {detail}{suffix}",
                task_id=task_id,
            )
        if time.monotonic() >= deadline:
            return None, _error_result(
                f"Error: video generation timed out after {timeout:.0f}s "
                f"(last status: {task_status or 'unknown'})",
                task_id=task_id,
            )
        time.sleep(max(0.0, poll_interval))


def _finish_video(task: dict, task_id: str, ratio: str, duration: int) -> dict:
    """Download the succeeded task's video and build the result dict."""
    video_url = (task.get("content") or {}).get("url")
    if not video_url:
        return _error_result(
            "Error: task succeeded but no video URL was returned",
            task_id=task_id,
        )
    try:
        video_bytes = _download(video_url)
    except (urllib.error.URLError, OSError) as exc:
        return _error_result(
            f"Error: video download failed: {type(exc).__name__}: {exc}",
            task_id=task_id,
        )
    saved = _save_video(video_bytes)
    return {
        "ok": True,
        "model": _MODEL,
        "message": f"Video saved to {common.display_path(saved)}",
        "saved_path": str(saved),
        "filename": saved.name,
        "task_id": task_id,
        "ratio": task.get("ratio") or ratio,
        "duration": task.get("duration") or duration,
        "usage": task.get("usage") or {},
        "enhanced_prompt": None,
    }


def video_query(
    prompt: str,
    *,
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    reference_images: Optional[list] = None,
    reference_videos: Optional[list] = None,
    reference_audios: Optional[list] = None,
    resolution: str = "2K",
    duration: int = 5,
    ratio: str = "adaptive",
    poll_interval: float = _DEFAULT_POLL_INTERVAL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict:
    """Web-Video-page entry point: generate a video with MiniMax-H3.

    Modes (picked automatically from the inputs):
      - text-to-video  (t2va): prompt only — ``ratio`` required
      - image-to-video (i2va): ``first_frame`` and/or ``last_frame``
      - reference-to-video (r2va): ``reference_images`` (<=9),
        ``reference_videos`` (<=3) and/or ``reference_audios`` (<=3,
        never alone), <=12 files total. Mutually exclusive with
        first/last frames.

    Blocks until the asynchronous MiniMax task finishes (or ``timeout``
    seconds pass), then downloads the video into the workspace. Returns
    a dict::

        {"ok": bool, "model": str, "message": str,
         "saved_path": str | None, "filename": str | None,
         "task_id": str | None, "ratio": str, "duration": int,
         "usage": dict, "enhanced_prompt": str | None}

    Never raises for API/network problems — failures come back as
    ``ok=False`` with the "Error: ..." text in ``message``.
    """
    prompt = prompt.strip()
    ref_images = list(reference_images or [])
    ref_videos = list(reference_videos or [])
    ref_audios = list(reference_audios or [])

    invalid = _validate(
        prompt, first_frame, last_frame,
        ref_images, ref_videos, ref_audios,
        resolution, duration, ratio,
    )
    if invalid:
        return _error_result(invalid)
    if not _get_api_key():
        return _error_result(
            "Error: MINIMAX_API_KEY environment variable is not set"
        )

    payload = {
        "model": _MODEL,
        "content": _build_content(
            prompt, first_frame, last_frame,
            ref_images, ref_videos, ref_audios,
        ),
        "resolution": resolution,
        "duration": duration,
        "ratio": ratio,
    }
    task_id, err = _submit(_CREATE_ENDPOINT, payload)
    if err:
        return err
    task, err = _poll(task_id, poll_interval, timeout)
    if err:
        return err
    return _finish_video(task, task_id, ratio, duration)


def video_regenerate(
    prompt: str,
    *,
    base_video: str,
    poll_interval: float = _DEFAULT_POLL_INTERVAL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict:
    """Re-generate an existing MiniMax-H3 768P clip as 2K.

    ``base_video`` is the source clip (a URL MiniMax can fetch, or a
    data URL). The API expects the original generation content
    resubmitted verbatim plus exactly one ``role=base_video`` item;
    this entry point covers the common text-to-video case (prompt +
    base video). Not a general upscaler — the source must be an H3
    768P output.

    Same blocking behaviour and result shape as ``video_query``.
    """
    prompt = prompt.strip()
    if not prompt:
        return _error_result("Error: prompt is required")
    if len(prompt) > PROMPT_MAX_CHARS:
        return _error_result(
            f"Error: prompt is {len(prompt)} characters — the MiniMax-H3 "
            f"limit is {PROMPT_MAX_CHARS}"
        )
    if not base_video:
        return _error_result("Error: base_video (source 768P video) is required")
    if not _get_api_key():
        return _error_result(
            "Error: MINIMAX_API_KEY environment variable is not set"
        )

    payload = {
        "model": _MODEL,
        "content": [
            {"type": "text", "text": prompt},
            {
                "type": "video_url",
                "video_url": {"url": base_video},
                "role": "base_video",
            },
        ],
        "resolution": "2K",
    }
    task_id, err = _submit(_REGEN_CREATE_ENDPOINT, payload)
    if err:
        return err
    task, err = _poll(task_id, poll_interval, timeout)
    if err:
        return err
    return _finish_video(task, task_id, ratio="", duration=0)


def h3_context_ir(
    prompt: str,
    *,
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    reference_images: Optional[list] = None,
    reference_videos: Optional[list] = None,
    reference_audios: Optional[list] = None,
    duration: Optional[int] = None,
    ratio: Optional[str] = None,
    poll_interval: float = _DEFAULT_POLL_INTERVAL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict:
    """H3-Context-IR prompt enhancement (no video is generated).

    Deeply understands the multimodal context (same ``content`` inputs
    as generation) and returns a structured, semantically enriched
    prompt in ``result["enhanced_prompt"]`` — feed it back into
    ``video_query`` for better results. ``duration`` and ``ratio`` are
    optional hints for the target video. Same blocking behaviour and
    result shape as ``video_query`` (minus the saved file).
    """
    prompt = prompt.strip()
    ref_images = list(reference_images or [])
    ref_videos = list(reference_videos or [])
    ref_audios = list(reference_audios or [])

    invalid = _validate_media(
        prompt, first_frame, last_frame, ref_images, ref_videos, ref_audios
    )
    if invalid:
        return _error_result(invalid)
    if duration is not None:
        if not isinstance(duration, int) or isinstance(duration, bool):
            return _error_result("Error: duration must be an integer")
        if not DURATION_MIN <= duration <= DURATION_MAX:
            return _error_result(
                f"Error: invalid duration {duration} — expected "
                f"{DURATION_MIN}-{DURATION_MAX} seconds"
            )
    if ratio is not None and ratio not in RATIOS:
        return _error_result(
            f"Error: invalid ratio '{ratio}' — expected one of "
            + ", ".join(RATIOS)
        )
    if not _get_api_key():
        return _error_result(
            "Error: MINIMAX_API_KEY environment variable is not set"
        )

    payload = {
        "model": _MODEL,
        "content": _build_content(
            prompt, first_frame, last_frame,
            ref_images, ref_videos, ref_audios,
        ),
    }
    if duration is not None:
        payload["duration"] = duration
    if ratio is not None:
        payload["ratio"] = ratio

    task_id, err = _submit(_IR_CREATE_ENDPOINT, payload)
    if err:
        return err
    task, err = _poll(task_id, poll_interval, timeout)
    if err:
        return err

    enhanced = (task.get("content") or {}).get("prompt")
    if not enhanced:
        return _error_result(
            "Error: task succeeded but no enhanced prompt was returned",
            task_id=task_id,
        )
    return {
        "ok": True,
        "model": _MODEL,
        "message": "Prompt enhanced by H3-Context-IR",
        "saved_path": None,
        "filename": None,
        "task_id": task_id,
        "ratio": task.get("ratio") or (ratio or ""),
        "duration": task.get("duration") or (duration or 0),
        "usage": task.get("usage") or {},
        "enhanced_prompt": enhanced,
    }


__all__ = [
    "video_query", "video_regenerate", "h3_context_ir",
    "RESOLUTIONS", "RATIOS", "DURATION_MIN", "DURATION_MAX",
    "PROMPT_MAX_CHARS",
    "REF_IMAGE_MAX", "REF_VIDEO_MAX", "REF_AUDIO_MAX", "REF_TOTAL_MAX",
]
