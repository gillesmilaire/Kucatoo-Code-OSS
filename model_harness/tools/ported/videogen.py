"""
Video generation via MiniMax (MiniMax-H3), the web Video page backend.

MiniMax-H3 is an asynchronous task API, unlike the synchronous
DashScope image endpoint: create a task, poll the query endpoint until
it reaches a terminal status, then download the result. This module
wraps that whole flow in one blocking call (``video_query``) so the web
route stays as simple as the Vision page's.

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
_QUERY_ENDPOINT = "https://api.minimax.io/v2/query/video_generation/{task_id}"

_MODEL = "MiniMax-H3"

RESOLUTIONS = ("768P", "2K")
RATIOS = ("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
DURATION_MIN = 4
DURATION_MAX = 15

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
    }


def _validate(
    prompt: str,
    first_frame: Optional[str],
    last_frame: Optional[str],
    resolution: str,
    duration: int,
    ratio: str,
) -> Optional[str]:
    """Return an "Error: ..." string when the inputs are invalid."""
    if not prompt:
        return "Error: prompt is required"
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
    if last_frame and not first_frame:
        return "Error: last_frame requires a first_frame image"
    if not first_frame and not last_frame and ratio == "adaptive":
        return (
            "Error: ratio is required (and cannot be 'adaptive') for "
            "text-to-video"
        )
    return None


def video_query(
    prompt: str,
    *,
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    resolution: str = "2K",
    duration: int = 5,
    ratio: str = "adaptive",
    poll_interval: float = _DEFAULT_POLL_INTERVAL,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict:
    """Web-Video-page entry point: generate a video with MiniMax-H3.

    Blocks until the asynchronous MiniMax task finishes (or ``timeout``
    seconds pass), then downloads the video into the workspace. Returns
    a dict::

        {"ok": bool, "model": str, "message": str,
         "saved_path": str | None, "filename": str | None,
         "task_id": str | None, "ratio": str, "duration": int,
         "usage": dict}

    Never raises for API/network problems — failures come back as
    ``ok=False`` with the "Error: ..." text in ``message``.
    """
    invalid = _validate(
        prompt.strip(), first_frame, last_frame, resolution, duration, ratio
    )
    if invalid:
        return _error_result(invalid)

    api_key = _get_api_key()
    if not api_key:
        return _error_result(
            "Error: MINIMAX_API_KEY environment variable is not set"
        )

    content: list[dict] = [{"type": "text", "text": prompt.strip()}]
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

    payload = {
        "model": _MODEL,
        "content": content,
        "resolution": resolution,
        "duration": duration,
        "ratio": ratio,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        status, body = _post_json(_CREATE_ENDPOINT, headers, payload)
    except (urllib.error.URLError, OSError) as exc:
        return _error_result(
            f"Error: request failed: {type(exc).__name__}: {exc}"
        )

    if status != 200:
        return _error_result(
            f"Error: MiniMax API returned HTTP {status}: {body[:500]}"
        )
    try:
        task_id = json.loads(body)["task_id"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return _error_result(
            f"Error: unexpected create response: {body[:500]}"
        )

    query_url = _QUERY_ENDPOINT.format(task_id=task_id)
    deadline = time.monotonic() + timeout
    while True:
        try:
            status, body = _get_json(query_url, headers)
        except (urllib.error.URLError, OSError) as exc:
            return _error_result(
                f"Error: task query failed: {type(exc).__name__}: {exc}",
                task_id=task_id,
            )
        if status != 200:
            return _error_result(
                f"Error: MiniMax task query returned HTTP {status}: "
                f"{body[:500]}",
                task_id=task_id,
            )
        try:
            task = json.loads(body)["task"]
        except (json.JSONDecodeError, KeyError, TypeError):
            return _error_result(
                f"Error: unexpected task response: {body[:500]}",
                task_id=task_id,
            )

        task_status = task.get("status", "")
        if task_status == "succeeded":
            break
        if task_status in _FAILED_STATUSES:
            err = task.get("error") or {}
            detail = err.get("message") or task_status
            code = err.get("code")
            suffix = f" (code {code})" if code else ""
            return _error_result(
                f"Error: video task {task_status}: {detail}{suffix}",
                task_id=task_id,
            )
        if time.monotonic() >= deadline:
            return _error_result(
                f"Error: video generation timed out after {timeout:.0f}s "
                f"(last status: {task_status or 'unknown'})",
                task_id=task_id,
            )
        time.sleep(max(0.0, poll_interval))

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
    }


__all__ = ["video_query", "RESOLUTIONS", "RATIOS",
           "DURATION_MIN", "DURATION_MAX"]
