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
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

_ENDPOINT_HOST_DEFAULT = "https://dashscope-intl.aliyuncs.com"
_ENDPOINT_PATH = ("/api/v1/services/"
                  "aigc/multimodal-generation/generation")


def _endpoint() -> str:
    """The generation endpoint. DASHSCOPE_IMAGE_BASE_URL switches the
    whole image pipeline onto the Bailian TOKEN PLAN gateway (owner
    2026-10-21: the plan's native API at
    token-plan.ap-southeast-1.maas.aliyuncs.com serves qwen-image AND
    wan models on credits — including models the standard free-tier
    key locks out)."""
    host = (os.environ.get("DASHSCOPE_IMAGE_BASE_URL") or "").strip().rstrip("/")
    return (host or _ENDPOINT_HOST_DEFAULT) + _ENDPOINT_PATH


# Kept for backwards compatibility with tests that pin the URL.
_ENDPOINT = (
    "https://dashscope-intl.aliyuncs.com/api/v1/services/"
    "aigc/multimodal-generation/generation"
)

# The qwen-image line rotates IDs (qwen-image-max and qwen-image-edit-plus
# were retired and now 404 with "Model not exist" — owner report
# 2026-10-20). Capabilities below were VERIFIED live per model
# (2026-10-20): every qwen-image handles BOTH text-to-image and
# instruction edit (the mode is the content shape: text-only vs
# image+instruction); the wan2.7 and z-image models reject image input
# (t2i only). Cost tiers are relative ($ lowest .. $$$$ highest), not
# exact per-image prices. Override the per-mode DEFAULT without a code
# change: DASHSCOPE_IMAGE_MODEL / DASHSCOPE_IMAGE_EDIT_MODEL.
_MODELS: dict = {
    "qwen-image-2.0": {
        "label": "Qwen Image 2.0",
        "modes": ("generate", "edit"),
        "cost": "$",
        "blurb": "Balanced quality — the everyday default. "
                 "Text→image and editing.",
    },
    "qwen-image-2.0-pro": {
        "label": "Qwen Image 2.0 Pro",
        "modes": ("generate", "edit"),
        "cost": "$$",
        "blurb": "Sharper detail and better text rendering than 2.0. "
                 "Text→image and editing.",
    },
    "qwen-image-3.0": {
        "label": "Qwen Image 3.0",
        "modes": ("generate", "edit"),
        "cost": "$$$",
        "blurb": "Newest generation — stronger prompt following. "
                 "Text→image and editing.",
    },
    "qwen-image-3.0-pro": {
        "label": "Qwen Image 3.0 Pro",
        "modes": ("generate", "edit"),
        "cost": "$$$$",
        "blurb": "Flagship quality — slowest and most expensive. "
                 "Text→image and editing.",
    },
    "wan2.7-image": {
        "label": "Wan 2.7 Image",
        "modes": ("generate",),
        "cost": "$",
        "blurb": "Fast, economical generations. Text→image ONLY — "
                 "cannot edit images.",
    },
    "wan2.7-image-pro": {
        "label": "Wan 2.7 Image Pro",
        "modes": ("generate",),
        "cost": "$$",
        "blurb": "Wan's higher-fidelity tier. Text→image ONLY — "
                 "cannot edit images.",
    },
    "z-image-turbo": {
        "label": "Z Image Turbo",
        "modes": ("generate",),
        "cost": "$",
        "blurb": "Fastest and cheapest — good for drafts. Text→image "
                 "ONLY — cannot edit images.",
    },
}

_GENERATE_MODEL = "qwen-image-2.0"
_EDIT_MODEL = "qwen-image-2.0"


def catalog() -> list:
    """The model list for the Vision page selector (single source of
    truth — the UI builds its dropdown from /api/vision/models)."""
    return [
        {"id": mid, "label": m["label"], "modes": list(m["modes"]),
         "cost": m["cost"], "blurb": m["blurb"]}
        for mid, m in _MODELS.items()
    ]


def _default_model(mode: str) -> str:
    import os
    env = (os.environ.get(
        "DASHSCOPE_IMAGE_MODEL" if mode == "generate"
        else "DASHSCOPE_IMAGE_EDIT_MODEL") or "").strip()
    if env and env in _MODELS and mode in _MODELS[env]["modes"]:
        return env
    fallback = _GENERATE_MODEL if mode == "generate" else _EDIT_MODEL
    return fallback if fallback in _MODELS else next(iter(_MODELS))


def _generate_model() -> str:
    return _default_model("generate")


def _edit_model() -> str:
    return _default_model("edit")


def resolve_model(requested, mode):
    """(model, error). A user-picked model must exist and support the
    mode; anything else falls back with a clear reason string."""
    if not requested or not requested.strip():
        return _default_model(mode), None
    wanted = requested.strip()
    if wanted not in _MODELS:
        return _default_model(mode), (
            f"Unknown model '{wanted}' — using {_default_model(mode)}."
        )
    if mode not in _MODELS[wanted]["modes"]:
        return _default_model(mode), (
            f"{_MODELS[wanted]['label']} cannot {mode} (text→image only) "
            f"— using {_default_model(mode)}."
        )
    return wanted, None

_SIZE_RE = re.compile(r"^\d+\*\d+$")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# Generation (not download) timeout: pro-tier models on the token-plan
# gateway can take several minutes per image. The 60s and 180s limits both
# produced 'The read operation timed out' on real 3.0-pro runs.
_GENERATE_TIMEOUT = 600
_DOWNLOAD_TIMEOUT = 60


def _post_json(url: str, headers: dict, payload: dict,
               timeout: int = _GENERATE_TIMEOUT) -> tuple[int, str]:
    """POST JSON and return (status_code, raw_body_text)."""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


#: A fresh result URL is served from an OSS/CDN host, and that host's DNS
#: answer flaps inside the container: reproduced in production 2026-10-26 with
#: the SAME url three requests in a row (resolve, "Temporary failure in name
#: resolution", resolve). One attempt therefore throws away an image the
#: customer has already been charged for, so retry with backoff.
_DOWNLOAD_ATTEMPTS = 4
_DOWNLOAD_BACKOFF = (0.5, 1.5, 3.0)


def _download(url: str) -> bytes:
    """GET raw bytes (the generated image), retrying transient failures."""
    last: Exception | None = None
    for attempt in range(_DOWNLOAD_ATTEMPTS):
        try:
            with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as resp:
                return resp.read()
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            last = exc
            if attempt + 1 >= _DOWNLOAD_ATTEMPTS:
                break
            time.sleep(_DOWNLOAD_BACKOFF[min(attempt,
                                              len(_DOWNLOAD_BACKOFF) - 1)])
    assert last is not None
    raise last


def _download_error(url: str, exc: Exception) -> str:
    """Name the host in a download failure: "unknown host" alone is useless."""
    host = urllib.parse.urlsplit(url).hostname or "(unparseable URL)"
    return (f"Error: image download failed from {host} after "
            f"{_DOWNLOAD_ATTEMPTS} attempts: {type(exc).__name__}: {exc}")


def _extract_image_url(result: dict) -> str:
    """Pull the image URL out of a DashScope response, or raise."""
    content = result["output"]["choices"][0]["message"]["content"]
    return content[0]["image"]


def _save_image(data: bytes, prefix: str, dest_dir: Optional[Path] = None) -> Path:
    """Save bytes under ``dest_dir`` (default: <workspace>/images/).

    The web vision page passes its own directory so the gallery lists exactly
    what the page saved; the agent tools keep the workspace default.
    """
    images_dir = Path(dest_dir) if dest_dir else common.get_workspace_root() / "images"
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
    """DASHSCOPE_IMAGE_API_KEY (e.g. the Bailian token-plan key) wins
    over the standard DASHSCOPE_API_KEY."""
    return ((os.environ.get("DASHSCOPE_IMAGE_API_KEY")
             or os.environ.get("DASHSCOPE_API_KEY") or "")).strip()


def vision_query(
    prompt: str,
    images: Optional[list[str]] = None,
    *,
    size: str = "1328*1328",
    negative_prompt: str = "",
    seed: Optional[int] = None,
    prompt_extend: bool = True,
    watermark: bool = False,
    model: Optional[str] = None,
    dest_dir: Optional[Path] = None,
) -> dict:
    """Web-Vision-page entry point: generate or edit an image.

    Mode is derived from ``images``: none → text-to-image, one or more
    base64 data-URL images → edit. ``model`` is the user's picker choice
    — it must exist in the catalog and support the mode, else the mode
    default runs and the reason rides along in ``message``. Returns a dict::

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
            "message": "Error: DASHSCOPE_API_KEY (or DASHSCOPE_IMAGE_API_KEY) environment variable is not set",
            "saved_path": None,
            "filename": None,
        }

    images = images or []
    is_edit = bool(images)
    mode = "edit" if is_edit else "generate"
    model, model_note = resolve_model(model, mode)

    parameters = {
        "n": 1,
        "negative_prompt": negative_prompt,
        "prompt_extend": bool(prompt_extend),
        "watermark": bool(watermark),
    }
    if seed is not None:
        parameters["seed"] = int(seed)

    if is_edit:
        content = [{"image": data_url} for data_url in images]
        content.append({"text": prompt})
        prefix = "edited"
    else:
        if not _SIZE_RE.match(size):
            return {
                "ok": False,
                "model": model,
                "message": (
                    f"Error: invalid size '{size}' — expected WIDTH*HEIGHT "
                    "(e.g. '1328*1328')"
                ),
                "saved_path": None,
                "filename": None,
            }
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
        status, body = _post_json(_endpoint(), headers, payload)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return _vision_error(model, f"Error: request failed: {type(exc).__name__}: {exc}")

    if status != 200:
        return _vision_error(model, _api_error_text(model, status, body))

    try:
        result = json.loads(body)
    except json.JSONDecodeError:
        return _vision_error(model, f"Error: invalid JSON in API response: {body[:500]}")

    if "code" in result:
        return _vision_error(model, _api_error_text(
            model, status, json.dumps(result)[:500]))

    try:
        image_url = _extract_image_url(result)
    except (KeyError, IndexError, TypeError):
        return _vision_error(model, f"Error: unexpected API response shape: {body[:500]}")

    try:
        image_bytes = _download(image_url)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return _vision_error(model, _download_error(image_url, exc))

    saved = _save_image(image_bytes, prefix, dest_dir)
    note = f"{model_note} " if model_note else ""
    return {
        "ok": True,
        "model": model,
        "message": f"{note}Image saved to {common.display_path(saved)}",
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


def _api_error_text(model: str, status: int, body: str) -> str:
    """Quota-class failures get an actionable message — the DashScope
    'free tier only' lock (AllocationQuota.FreeTierOnly) reads as an
    opaque 403 otherwise (owner report 2026-10-21: qwen-image-3.0-pro
    exhausted its free allocation)."""
    if ("AllocationQuota" in body or "free quota" in body):
        return (
            f"Error: {model}'s quota on this DashScope account is used up "
            "(the key is in free-tier-only mode). Enable billing or turn "
            "off 'use free tier only' in the DashScope console — or pick "
            f"a lower-cost model. [HTTP {status}: {body[:160]}]"
        )
    return f"Error: DashScope API returned HTTP {status}: {body[:500]}"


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
            return "Error: DASHSCOPE_API_KEY (or DASHSCOPE_IMAGE_API_KEY) environment variable is not set"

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
            "model": _generate_model(),
            "input": {
                "messages": [
                    {"role": "user", "content": [{"text": prompt}]}
                ]
            },
            "parameters": parameters,
        }

        return _call_and_save(
            payload, api_key, prefix="generated", tool_name="generate_image",
            model=payload.get("model"),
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
            return "Error: DASHSCOPE_API_KEY (or DASHSCOPE_IMAGE_API_KEY) environment variable is not set"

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
            "model": _edit_model(),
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
            payload, api_key, prefix="edited", tool_name="edit_image",
            model=payload.get("model"),
        )


def _call_and_save(
    payload: dict, api_key: str, *, prefix: str, tool_name: str,
    model: Optional[str] = None,
) -> str:
    """Shared request/response/save flow for both image tools.

    ``model`` labels errors; it used to be an undeclared name here, so any
    non-200 response from a tool call died with a NameError instead of
    reporting the API error.
    """
    model = model or payload.get("model") or ""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        status, body = _post_json(_endpoint(), headers, payload)
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return f"Error: {tool_name} request failed: {type(exc).__name__}: {exc}"

    if status != 200:
        return _api_error_text(model, status, body)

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
        return _download_error(image_url, exc)

    # The agent tools save into the workspace they are working in (unchanged).
    saved = _save_image(image_bytes, prefix)
    return f"Image saved to {common.display_path(saved)}"
