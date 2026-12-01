"""Seedance video generation through OpenRouter's asynchronous Video API.

The public ``video_query`` entry point mirrors the MiniMax videogen result
shape: submit, poll to a terminal status, then download an authenticated
``unsigned_urls`` asset into ``<workspace>/videos``.  Only the five verified
Seedance model IDs in ``MODEL_METADATA`` are accepted.  Stdlib ``urllib`` is
used throughout and API/network failures are returned as ``ok=False`` results.

No live inference is performed by this module's tests.  ``previous_job_id``
continuation is deliberately unsupported until it has a separately tested
lifecycle; it is never routed to MiniMax regeneration.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common

_API_BASE = "https://openrouter.ai"
_CREATE_ENDPOINT = f"{_API_BASE}/api/v1/videos"
_QUERY_ENDPOINT = _CREATE_ENDPOINT + "/{job_id}"

DEFAULT_MODEL = "bytedance/seedance-2.5-flash"
MODEL_METADATA: dict[str, dict] = {
    "bytedance/seedance-2.5-flash": {
        "name": "ByteDance Seedance 2.5 Flash",
        "durations": (-1, *range(4, 31)),
        "resolutions": ("480p", "720p"),
        "aspect_ratios": ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9"),
        "frame_images": ("first_frame", "last_frame"),
    },
    "bytedance/seedance-2.0-mini": {
        "name": "ByteDance Seedance 2.0 Mini",
        "durations": tuple(range(4, 16)),
        "resolutions": ("480p", "720p"),
        "aspect_ratios": ("1:1", "3:4", "9:16", "4:3", "16:9", "21:9", "9:21"),
        "frame_images": ("first_frame", "last_frame"),
    },
    "bytedance/seedance-2.5": {
        "name": "ByteDance Seedance 2.5",
        "durations": (-1, *range(4, 31)),
        "resolutions": ("480p", "720p", "1080p"),
        "aspect_ratios": ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9"),
        "frame_images": ("first_frame", "last_frame"),
    },
    "bytedance/seedance-2.0": {
        "name": "ByteDance Seedance 2.0",
        "durations": tuple(range(4, 16)),
        "resolutions": ("480p", "720p", "1080p", "4K"),
        "aspect_ratios": ("1:1", "3:4", "9:16", "4:3", "16:9", "21:9", "9:21"),
        "frame_images": ("first_frame", "last_frame"),
    },
    "bytedance/seedance-2.0-fast": {
        "name": "ByteDance Seedance 2.0 Fast",
        "durations": tuple(range(4, 16)),
        "resolutions": ("480p", "720p"),
        "aspect_ratios": ("1:1", "3:4", "9:16", "4:3", "16:9", "21:9", "9:21"),
        "frame_images": ("first_frame", "last_frame"),
    },
}
MODELS = tuple(MODEL_METADATA)

PROMPT_MAX_CHARS = 7000
REF_IMAGE_MAX = 9
REF_VIDEO_MAX = 3
REF_AUDIO_MAX = 3
REF_TOTAL_MAX = 12
MAX_MEDIA_BYTES = 48 * 1024 * 1024

_HTTP_TIMEOUT = 60
_DOWNLOAD_TIMEOUT = 300
_DEFAULT_POLL_INTERVAL = 10.0
_DEFAULT_TIMEOUT = 900.0
_FAILED_STATUSES = ("failed", "cancelled", "expired")
_HIGH_RESOLUTION_MODELS = ("bytedance/seedance-2.0", "bytedance/seedance-2.5")


def _get_api_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_get_api_key()}",
        "Content-Type": "application/json",
    }


def _redact(text: object) -> str:
    value = str(text)
    key = _get_api_key()
    return value.replace(key, "[redacted]") if key else value


def _error_result(
    message: str,
    *,
    model: str = DEFAULT_MODEL,
    task_id: Optional[str] = None,
    ratio: str = "",
    duration: int = 0,
) -> dict:
    return {
        "ok": False,
        "provider": "openrouter",
        "model": model,
        "message": _redact(message),
        "saved_path": None,
        "filename": None,
        "task_id": task_id,
        "ratio": ratio,
        "duration": duration,
        "usage": {},
        "enhanced_prompt": None,
    }


def _post_json(url: str, headers: dict, payload: dict) -> tuple[int, str]:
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
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _get_json(url: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _download(url: str, headers: dict) -> bytes:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=_DOWNLOAD_TIMEOUT) as resp:
        return resp.read()


def _json_object(body: str) -> Optional[dict]:
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _api_error(body: str) -> str:
    data = _json_object(body)
    error = (data or {}).get("error")
    if isinstance(error, dict) and error.get("message"):
        return _redact(str(error["message"])[:500])
    if isinstance(error, str) and error:
        return _redact(error[:500])
    return "no error detail returned"


def _save_video(model: str, data: bytes) -> Path:
    videos_dir = common.get_workspace_root() / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    model_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", model.split("/", 1)[-1])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = f"openrouter_{model_slug}_{stamp}"
    path = videos_dir / f"{stem}.mp4"
    counter = 2
    while path.exists():
        path = videos_dir / f"{stem}_{counter}.mp4"
        counter += 1
    path.write_bytes(data)
    return path


def _map_resolution(model: str, resolution: str) -> str:
    if resolution == "768P":
        return "720p"
    if resolution == "2K":
        return "1080p" if model in _HIGH_RESOLUTION_MODELS else "720p"
    return resolution


def _validate_media(
    prompt: str,
    first_frame: Optional[str],
    last_frame: Optional[str],
    reference_images: list,
    reference_videos: list,
    reference_audios: list,
) -> Optional[str]:
    if not prompt:
        return "Error: prompt is required"
    if len(prompt) > PROMPT_MAX_CHARS:
        return f"Error: prompt exceeds the {PROMPT_MAX_CHARS}-character limit"
    has_frames = bool(first_frame or last_frame)
    has_refs = bool(reference_images or reference_videos or reference_audios)
    if last_frame and not first_frame:
        return "Error: last_frame requires a first_frame image"
    if has_frames and has_refs:
        return (
            "Error: reference media and first/last frame images are "
            "mutually exclusive"
        )
    for values, limit, label in (
        (reference_images, REF_IMAGE_MAX, "reference images"),
        (reference_videos, REF_VIDEO_MAX, "reference videos"),
        (reference_audios, REF_AUDIO_MAX, "reference audios"),
    ):
        if len(values) > limit:
            return f"Error: at most {limit} {label} (got {len(values)})"
        if not all(isinstance(value, str) and value for value in values):
            return f"Error: {label} must contain non-empty strings"
    if sum(map(len, (reference_images, reference_videos, reference_audios))) > REF_TOTAL_MAX:
        return f"Error: at most {REF_TOTAL_MAX} reference files in total"
    if reference_audios and not (reference_images or reference_videos):
        return "Error: reference audio cannot be sent alone"
    all_media = ([first_frame, last_frame] if has_frames else []) + list(
        reference_images + reference_videos + reference_audios
    )
    total_bytes = sum(len(value.encode("utf-8")) for value in all_media if value)
    if total_bytes > MAX_MEDIA_BYTES:
        return f"Error: media payload exceeds the {MAX_MEDIA_BYTES}-byte limit"
    return None


def _validate(
    model: str,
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
    if model not in MODEL_METADATA:
        return f"Error: unsupported OpenRouter video model '{model}'"
    invalid = _validate_media(
        prompt, first_frame, last_frame,
        reference_images, reference_videos, reference_audios,
    )
    if invalid:
        return invalid
    metadata = MODEL_METADATA[model]
    mapped = _map_resolution(model, resolution)
    if mapped not in metadata["resolutions"]:
        return (
            f"Error: invalid resolution '{resolution}' for {model}; expected one of "
            + ", ".join(("768P", "2K", *metadata["resolutions"]))
        )
    if not isinstance(duration, int) or isinstance(duration, bool):
        return "Error: duration must be an integer"
    if duration not in metadata["durations"]:
        return f"Error: invalid duration {duration} for {model}"
    if ratio != "adaptive" and ratio not in metadata["aspect_ratios"]:
        return f"Error: invalid aspect ratio '{ratio}' for {model}"
    return None


def _build_media(
    first_frame: Optional[str],
    last_frame: Optional[str],
    reference_images: list,
    reference_videos: list,
    reference_audios: list,
) -> tuple[list, list]:
    frames = []
    for frame_type, url in (("first_frame", first_frame), ("last_frame", last_frame)):
        if url:
            frames.append({
                "type": "image_url",
                "image_url": {"url": url},
                "frame_type": frame_type,
            })
    references = [
        {"type": "image_url", "image_url": {"url": url}}
        for url in reference_images
    ]
    references.extend(
        {"type": "video_url", "video_url": {"url": url}}
        for url in reference_videos
    )
    references.extend(
        {"type": "audio_url", "audio_url": {"url": url}}
        for url in reference_audios
    )
    return frames, references


def _submit(model: str, payload: dict) -> tuple[Optional[str], Optional[dict]]:
    try:
        status, body = _post_json(_CREATE_ENDPOINT, _headers(), payload)
    except (urllib.error.URLError, OSError) as exc:
        return None, _error_result(
            f"Error: OpenRouter submit failed: {type(exc).__name__}: {exc}", model=model
        )
    if status not in (200, 201, 202):
        return None, _error_result(
            f"Error: OpenRouter API returned HTTP {status}: {_api_error(body)}", model=model
        )
    data = _json_object(body)
    job_id = (data or {}).get("id")
    if not isinstance(job_id, str) or not job_id.strip():
        return None, _error_result(
            "Error: unexpected OpenRouter submit response (missing job id)", model=model
        )
    return job_id.strip(), None


def _poll(
    model: str,
    job_id: str,
    poll_interval: float,
    timeout: float,
) -> tuple[Optional[dict], Optional[dict]]:
    query_url = _QUERY_ENDPOINT.format(job_id=urllib.parse.quote(job_id, safe=""))
    deadline = time.monotonic() + timeout
    while True:
        try:
            status, body = _get_json(query_url, _headers())
        except (urllib.error.URLError, OSError) as exc:
            return None, _error_result(
                f"Error: OpenRouter poll failed: {type(exc).__name__}: {exc}",
                model=model, task_id=job_id,
            )
        if status != 200:
            return None, _error_result(
                f"Error: OpenRouter poll returned HTTP {status}: {_api_error(body)}",
                model=model, task_id=job_id,
            )
        job = _json_object(body)
        if job is None:
            return None, _error_result(
                "Error: unexpected OpenRouter poll response (expected an object)",
                model=model, task_id=job_id,
            )
        job_status = job.get("status")
        if job_status == "completed":
            return job, None
        if job_status in _FAILED_STATUSES:
            detail = job.get("error") or job_status
            if isinstance(detail, dict):
                detail = detail.get("message") or job_status
            return None, _error_result(
                f"Error: OpenRouter video job {job_status}: {detail}",
                model=model, task_id=job_id,
            )
        if job_status not in ("pending", "in_progress"):
            return None, _error_result(
                f"Error: unexpected OpenRouter job status '{job_status}'",
                model=model, task_id=job_id,
            )
        if time.monotonic() >= deadline:
            return None, _error_result(
                f"Error: OpenRouter video generation timed out after {timeout:.0f}s "
                f"(last status: {job_status})",
                model=model, task_id=job_id,
            )
        time.sleep(max(0.0, poll_interval))


def _content_url(job: dict, job_id: str) -> Optional[str]:
    urls = job.get("unsigned_urls")
    if not isinstance(urls, list) or not urls or not isinstance(urls[0], str):
        return None
    url = urllib.parse.urljoin(_API_BASE, urls[0])
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "openrouter.ai"
        or not parsed.path.startswith("/api/v1/videos/")
    ):
        return None
    return url


def _finish_video(
    model: str,
    job: dict,
    job_id: str,
    ratio: str,
    duration: int,
) -> dict:
    video_url = _content_url(job, job_id)
    if not video_url:
        return _error_result(
            "Error: completed OpenRouter job has no safe unsigned video URL",
            model=model, task_id=job_id, ratio=ratio, duration=duration,
        )
    try:
        video_bytes = _download(video_url, _headers())
    except (urllib.error.URLError, OSError) as exc:
        return _error_result(
            f"Error: OpenRouter video download failed: {type(exc).__name__}: {exc}",
            model=model, task_id=job_id, ratio=ratio, duration=duration,
        )
    try:
        saved = _save_video(model, video_bytes)
    except OSError as exc:
        return _error_result(
            f"Error: could not save OpenRouter video: {type(exc).__name__}: {exc}",
            model=model, task_id=job_id, ratio=ratio, duration=duration,
        )
    return {
        "ok": True,
        "provider": "openrouter",
        "model": model,
        "message": f"Video saved to {common.display_path(saved)}",
        "saved_path": str(saved),
        "filename": saved.name,
        "task_id": job_id,
        "ratio": job.get("aspect_ratio") or ratio,
        "duration": job.get("duration") or duration,
        "usage": job.get("usage") or {},
        "enhanced_prompt": None,
    }


def video_query(
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    reference_images: Optional[list] = None,
    reference_videos: Optional[list] = None,
    reference_audios: Optional[list] = None,
    resolution: str = "2K",
    duration: int = 5,
    ratio: str = "adaptive",
    generate_audio: Optional[bool] = None,
    previous_job_id: Optional[str] = None,
    poll_interval: float = _DEFAULT_POLL_INTERVAL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict:
    """Generate one Seedance video, blocking through submit/poll/download.

    Legacy UI resolutions are mapped before per-model validation: ``2K`` means
    1080p for Seedance 2.0/2.5 and 720p for the other three; ``768P`` means
    720p.  ``ratio='adaptive'`` omits ``aspect_ratio`` so the serving endpoint
    chooses its default.  Frames and references retain the MiniMax page's
    mutual-exclusion and count/payload limits.
    """
    prompt = prompt.strip()
    resolution = str(resolution).strip()
    ratio = str(ratio).strip()
    ref_images = list(reference_images or [])
    ref_videos = list(reference_videos or [])
    ref_audios = list(reference_audios or [])
    invalid = _validate(
        model, prompt, first_frame, last_frame,
        ref_images, ref_videos, ref_audios, resolution, duration, ratio,
    )
    if invalid:
        return _error_result(invalid, model=model, ratio=ratio, duration=duration)
    if previous_job_id:
        return _error_result(
            "Error: previous_job_id regeneration is not supported for OpenRouter",
            model=model, ratio=ratio, duration=duration,
        )
    if not _get_api_key():
        return _error_result(
            "Error: OPENROUTER_API_KEY environment variable is not set",
            model=model, ratio=ratio, duration=duration,
        )

    payload = {
        "model": model,
        "prompt": prompt,
        "duration": duration,
        "resolution": _map_resolution(model, resolution),
    }
    if ratio != "adaptive":
        payload["aspect_ratio"] = ratio
    if generate_audio is not None:
        payload["generate_audio"] = generate_audio
    frames, references = _build_media(
        first_frame, last_frame, ref_images, ref_videos, ref_audios
    )
    if frames:
        payload["frame_images"] = frames
    if references:
        payload["input_references"] = references

    job_id, err = _submit(model, payload)
    if err:
        return err
    job, err = _poll(model, job_id, poll_interval, timeout)
    if err:
        return err
    return _finish_video(model, job, job_id, ratio, duration)


__all__ = [
    "video_query", "MODEL_METADATA", "MODELS", "DEFAULT_MODEL",
    "PROMPT_MAX_CHARS", "REF_IMAGE_MAX", "REF_VIDEO_MAX", "REF_AUDIO_MAX",
    "REF_TOTAL_MAX", "MAX_MEDIA_BYTES",
]
