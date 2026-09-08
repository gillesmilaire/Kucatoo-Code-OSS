"""
Image generation/editing tools ported from Kucatoo.

Both tools call the DashScope multimodal-generation endpoint
synchronously (no task polling) using stdlib ``urllib`` only — no new
dependencies. Failures are reported as strings starting with "Error:";
nothing raises for API/network problems.

Auth comes from the ``DASHSCOPE_API_KEY`` environment variable.
Generated files are saved under ``<workspace>/images/``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

_ENDPOINT = (
    "https://dashscope-intl.aliyuncs.com/api/v1/services/"
    "aigc/multimodal-generation/generation"
)

_GENERATE_MODEL = "qwen-image-max"
_EDIT_MODEL = "qwen-image-edit-plus"

_SIZE_RE = re.compile(r"^\d+\*\d+$")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

_HTTP_TIMEOUT = 60
_DOWNLOAD_TIMEOUT = 60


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


def _download(url: str) -> bytes:
    """GET raw bytes (the generated image) from ``url``."""
    with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as resp:
        return resp.read()


def _extract_image_url(result: dict) -> str:
    """Pull the image URL out of a DashScope response, or raise."""
    content = result["output"]["choices"][0]["message"]["content"]
    return content[0]["image"]


def _save_image(data: bytes, prefix: str) -> Path:
    """Save bytes under <workspace>/images/ with a timestamped name."""
    images_dir = common.get_workspace_root() / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = images_dir / f"{prefix}_{stamp}.png"
    counter = 2
    while path.exists():
        path = images_dir / f"{prefix}_{stamp}_{counter}.png"
        counter += 1
    path.write_bytes(data)
    return path


def _get_api_key() -> str:
    return os.environ.get("DASHSCOPE_API_KEY", "").strip()


def vision_query(
    prompt: str,
    images: Optional[list[str]] = None,
    *,
    size: str = "1328*1328",
    negative_prompt: str = "",
    seed: Optional[int] = None,
    prompt_extend: bool = True,
    watermark: bool = False,
) -> dict:
    """Web-Vision-page entry point: generate or edit an image.

    Mode is derived from ``images``: none → text-to-image
    (``qwen-image-max``), one or more base64 data-URL images → edit
    (``qwen-image-edit-plus``). Returns a dict::

        {"ok": bool, "model": str, "message": str,
         "saved_path": str | None, "filename": str | None}

    Never raises for API/network problems — failures come back as
    ``ok=False`` with the "Error: ..." text in ``message``. Reuses the
    same request/save helpers as the agent tools; their behavior is
    unchanged.
    """
    api_key = _get_api_key()
    if not api_key:
        return {
            "ok": False,
            "model": "",
            "message": "Error: DASHSCOPE_API_KEY environment variable is not set",
            "saved_path": None,
            "filename": None,
        }

    images = images or []
    is_edit = bool(images)

    parameters = {
        "n": 1,
        "negative_prompt": negative_prompt,
        "prompt_extend": bool(prompt_extend),
        "watermark": bool(watermark),
    }
    if seed is not None:
        parameters["seed"] = int(seed)

    if is_edit:
        model = _EDIT_MODEL
        content = [{"image": data_url} for data_url in images]
        content.append({"text": prompt})
        prefix = "edited"
    else:
        if not _SIZE_RE.match(size):
            return {
                "ok": False,
                "model": _GENERATE_MODEL,
                "message": (
                    f"Error: invalid size '{size}' — expected WIDTH*HEIGHT "
                    "(e.g. '1328*1328')"
                ),
                "saved_path": None,
                "filename": None,
            }
        model = _GENERATE_MODEL
        parameters["size"] = size
        content = [{"text": prompt}]
        prefix = "generated"

    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": parameters,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        status, body = _post_json(_ENDPOINT, headers, payload)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return _vision_error(model, f"Error: request failed: {type(exc).__name__}: {exc}")

    if status != 200:
        return _vision_error(
            model, f"Error: DashScope API returned HTTP {status}: {body[:500]}"
        )

    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        return _vision_error(model, f"Error: invalid JSON in API response: {body[:500]}")

    if "code" in result:
        return _vision_error(
            model, f"Error: DashScope API error: {result.get('message', body[:500])}"
        )

    try:
        image_url = _extract_image_url(result)
    except (KeyError, IndexError, TypeError):
        return _vision_error(model, f"Error: unexpected API response shape: {body[:500]}")

    try:
        image_bytes = _download(image_url)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return _vision_error(
            model, f"Error: image download failed: {type(exc).__name__}: {exc}"
        )

    saved = _save_image(image_bytes, prefix)
    return {
        "ok": True,
        "model": model,
        "message": f"Image saved to {common.display_path(saved)}",
        "saved_path": str(saved),
        "filename": saved.name,
    }


def _vision_error(model: str, message: str) -> dict:
    """Shape a vision_query failure result."""
    return {
        "ok": False,
        "model": model,
        "message": message,
        "saved_path": None,
        "filename": None,
    }


def register_imagegen_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported image generation/editing tools."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── generate_image ───────────────────────────────────────────────
    @registry.register(
        name="generate_image",
        description=(
            "Generate an image from a text prompt via DashScope "
            "(qwen-image-max) and save it under images/ in the workspace. "
            "Requires the DASHSCOPE_API_KEY environment variable."
        ),
        tags=["media", "ported"],
        requires_confirmation=True,
        read_only=False,
    )
    def generate_image(
        prompt: str,
        size: str = "1328*1328",
        negative_prompt: str = "",
        seed: str = "",
    ) -> str:
        """Generate an image from a text prompt and save it locally."""
        api_key = _get_api_key()
        if not api_key:
            return "Error: DASHSCOPE_API_KEY environment variable is not set"

        if not _SIZE_RE.match(size):
            return (
                f"Error: invalid size '{size}' — expected WIDTH*HEIGHT "
                "(e.g. '1328*1328')"
            )

        parameters = {
            "n": 1,
            "negative_prompt": negative_prompt,
            "prompt_extend": True,
            "watermark": False,
            "size": size,
        }
        if seed:
            try:
                parameters["seed"] = int(seed)
            except ValueError:
                pass  # non-integer seed strings are ignored

        payload = {
            "model": _GENERATE_MODEL,
            "input": {
                "messages": [
                    {"role": "user", "content": [{"text": prompt}]}
                ]
            },
            "parameters": parameters,
        }

        return _call_and_save(
            payload, api_key, prefix="generated", tool_name="generate_image"
        )

    # ── edit_image ───────────────────────────────────────────────────
    @registry.register(
        name="edit_image",
        description=(
            "Edit an existing workspace image per a text instruction via "
            "DashScope (qwen-image-edit-plus) and save the result under "
            "images/. Requires the DASHSCOPE_API_KEY environment variable."
        ),
        tags=["media", "ported"],
        requires_confirmation=True,
        read_only=False,
    )
    def edit_image(
        image_path: str,
        instruction: str,
        negative_prompt: str = "",
    ) -> str:
        """Edit an existing image per an instruction and save the result."""
        api_key = _get_api_key()
        if not api_key:
            return "Error: DASHSCOPE_API_KEY environment variable is not set"

        try:
            resolved = common.resolve_path(image_path, "edit_image")
        except PathTraversalError as exc:
            return f"Error: {exc}"
        if not resolved.is_file():
            return f"Error: image file not found: {image_path}"
        ext = resolved.suffix.lower()
        if ext not in _IMAGE_EXTS:
            return (
                f"Error: unsupported image type '{ext}' — expected one of "
                + ", ".join(sorted(_IMAGE_EXTS))
            )

        data = base64.b64encode(resolved.read_bytes()).decode("ascii")
        mime_ext = "jpeg" if ext in (".jpg", ".jpeg") else ext.lstrip(".")
        data_url = f"data:image/{mime_ext};base64,{data}"

        payload = {
            "model": _EDIT_MODEL,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"image": data_url},
                            {"text": instruction},
                        ],
                    }
                ]
            },
            "parameters": {
                "n": 1,
                "negative_prompt": negative_prompt,
                "prompt_extend": True,
                "watermark": False,
            },
        }

        return _call_and_save(
            payload, api_key, prefix="edited", tool_name="edit_image"
        )


def _call_and_save(
    payload: dict, api_key: str, *, prefix: str, tool_name: str
) -> str:
    """Shared request/response/save flow for both image tools."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        status, body = _post_json(_ENDPOINT, headers, payload)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return f"Error: {tool_name} request failed: {type(exc).__name__}: {exc}"

    if status != 200:
        return (
            f"Error: DashScope API returned HTTP {status}: "
            f"{body[:500]}"
        )

    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        return f"Error: invalid JSON in API response: {body[:500]}"

    if "code" in result:
        return f"Error: DashScope API error: {result.get('message', body[:500])}"

    try:
        image_url = _extract_image_url(result)
    except (KeyError, IndexError, TypeError):
        return f"Error: unexpected API response shape: {body[:500]}"

    try:
        image_bytes = _download(image_url)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return (
            f"Error: image download failed: {type(exc).__name__}: {exc}"
        )

    saved = _save_image(image_bytes, prefix)
    return f"Image saved to {common.display_path(saved)}"
