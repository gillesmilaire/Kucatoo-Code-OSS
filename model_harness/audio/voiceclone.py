"""
Voice cloning — create a custom voice from an audio sample.

Both providers support zero-shot voice cloning (no model training):
  - **MiniMax** — upload the sample → ``file_id`` → clone into a chosen
    ``voice_id`` via ``POST /v1/voice_clone``. The cloned id is then used
    like any system voice in ``t2a_v2``. ~10s–5min sample.
  - **Qwen** — voice-enrollment via the DashScope voice-cloning HTTP API:
    register the sample → a ``voice_id`` → use it in CosyVoice TTS.
    10–20s sample, no training.

Returns a dict shaped like the TTS result: ``{"ok", "provider",
"voice_id", "error"}``. Never raises — API/key problems come back as
``ok=False``.

Cloned voice_ids are stored alongside the audio settings (so the voice
picker can list them); see ``routes_audio``.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Optional

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 120          # an upload + clone can take a while

# Reuse the same key/env mapping as tts.py.
_KEY_ENV = {
    "minimax": "MINIMAX_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
}

# MiniMax endpoints.
_MINIMAX_UPLOAD = "https://api.minimax.io/v1/files/upload"
_MINIMAX_CLONE = "https://api.minimax.io/v1/voice_clone"
# Qwen DashScope (intl) voice-enrollment: register a cloned voice.
_QWEN_CLONE = "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/voice-enrollment"


def _get_api_key(provider: str) -> str:
    env = _KEY_ENV.get(provider, "")
    return os.environ.get(env, "").strip() if env else ""


def _post(url: str, headers: dict, data: bytes, content_type: str) -> tuple[int, str]:
    """POST raw bytes; return (status, body_text). Never raises."""
    req = urllib.request.Request(url, data=data, headers={
        **headers, "Content-Type": content_type,
    }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"


def clone_voice(
    provider: str,
    *,
    audio_bytes: bytes,
    voice_id: str,
    audio_format: str = "mp3",
    text: Optional[str] = None,
) -> dict:
    """Clone a custom voice from ``audio_bytes``.

    Args:
        provider: ``"minimax"`` or ``"qwen"``.
        audio_bytes: the raw sample audio (mp3/wav/m4a).
        voice_id: the id to assign the cloned voice (user-chosen). For
            MiniMax it must start with a letter, 8–256 chars.
        audio_format: the sample's format (default mp3).
        text: optional reference transcript (Qwen accepts one).

    Returns ``{"ok": bool, "provider": str, "voice_id": str, "error": str|None}``.
    """
    provider = (provider or "").strip().lower()
    if provider not in _KEY_ENV:
        return {"ok": False, "error": f"Unknown provider: {provider!r}",
                "provider": provider, "voice_id": voice_id}
    if not audio_bytes:
        return {"ok": False, "error": "No audio sample provided.",
                "provider": provider, "voice_id": voice_id}
    if not voice_id or not voice_id.isidentifier() and not voice_id[0].isalpha():
        return {"ok": False, "error": "voice_id must start with a letter.",
                "provider": provider, "voice_id": voice_id}

    api_key = _get_api_key(provider)
    if not api_key:
        return {"ok": False, "error": f"{_KEY_ENV[provider]} is not set.",
                "provider": provider, "voice_id": voice_id}

    if provider == "minimax":
        return _clone_minimax(api_key, audio_bytes, voice_id, audio_format)
    return _clone_qwen(api_key, audio_bytes, voice_id, audio_format, text)


def _clone_minimax(api_key: str, audio_bytes: bytes, voice_id: str, fmt: str) -> dict:
    """MiniMax two-step: upload sample → file_id → voice_clone."""
    auth = {"Authorization": f"Bearer {api_key}"}

    # Step 1: upload the sample as a multipart file → file_id.
    boundary = "----kucatooVoiceClone0123456789"
    filename = f"sample.{fmt}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="purpose"\r\n\r\n'
        f"voice_clone\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: audio/{fmt}\r\n\r\n"
    ).encode("utf-8") + audio_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    status, resp_text = _post(
        _MINIMAX_UPLOAD, auth, body, f"multipart/form-data; boundary={boundary}",
    )
    if status != 200:
        return {"ok": False, "provider": "minimax", "voice_id": voice_id,
                "error": f"MiniMax upload failed (HTTP {status}): {resp_text[:300]}"}
    try:
        file_id = json.loads(resp_text).get("file", {}).get("file_id")
    except json.JSONDecodeError:
        file_id = None
    if not file_id:
        return {"ok": False, "provider": "minimax", "voice_id": voice_id,
                "error": f"MiniMax upload returned no file_id: {resp_text[:200]}"}

    # Step 2: clone the uploaded file into a voice_id.
    payload = json.dumps({"file_id": file_id, "voice_id": voice_id}).encode("utf-8")
    status, resp_text = _post(_MINIMAX_CLONE, auth, payload, "application/json")
    if status != 200:
        return {"ok": False, "provider": "minimax", "voice_id": voice_id,
                "error": f"MiniMax voice_clone failed (HTTP {status}): {resp_text[:300]}"}
    try:
        base = json.loads(resp_text).get("base_resp", {})
        if base.get("status_code", 0) != 0:
            return {"ok": False, "provider": "minimax", "voice_id": voice_id,
                    "error": f"MiniMax voice_clone error: {base.get('status_msg', 'unknown')}"}
    except json.JSONDecodeError:
        pass
    logger.info("MiniMax voice cloned: %s", voice_id)
    return {"ok": True, "provider": "minimax", "voice_id": voice_id, "error": None}


def _clone_qwen(api_key: str, audio_bytes: bytes, voice_id: str, fmt: str,
                text: Optional[str]) -> dict:
    """Qwen DashScope voice-enrollment: register a sample → voice_id."""
    import base64

    # DashScope voice-enrollment expects a base64-encoded audio payload
    # under input.audio (data URL form) + the target voice id.
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    data_url = f"data:audio/{fmt};base64,{b64}"
    payload = {
        "model": "cosyvoice-clone-v2",
        "input": {
            "action": "create_voice",
            "voice_id": voice_id,
            "url": data_url,
        },
        "parameters": {"format": fmt},
    }
    if text:
        payload["input"]["text"] = text
    body = json.dumps(payload).encode("utf-8")
    status, resp_text = _post(
        _QWEN_CLONE, {"Authorization": f"Bearer {api_key}"}, body, "application/json",
    )
    if status != 200:
        return {"ok": False, "provider": "qwen", "voice_id": voice_id,
                "error": f"Qwen voice clone failed (HTTP {status}): {resp_text[:300]}"}
    try:
        data = json.loads(resp_text)
        if data.get("code") and data.get("code") not in ("0", "", None):
            return {"ok": False, "provider": "qwen", "voice_id": voice_id,
                    "error": f"Qwen voice clone error: {data.get('message', data.get('code'))}"}
    except json.JSONDecodeError:
        pass
    logger.info("Qwen voice cloned: %s", voice_id)
    return {"ok": True, "provider": "qwen", "voice_id": voice_id, "error": None}
