"""
Text-to-speech synthesis via MiniMax and Qwen (DashScope).

Mirrors the ``tools/ported/imagegen.py`` / ``videogen.py`` pattern:
stdlib ``urllib`` only, Bearer auth read from the provider's env var,
no SDK, and failures come back as ``{"ok": False, "error": ...}`` rather
than raising.

Two providers:
  - **MiniMax** — ``POST https://api.minimax.io/v1/t2a_v2``. Non-streaming;
    the response carries hex-encoded audio (decoded to bytes here).
    Models: ``speech-2.8-hd`` / ``speech-2.8-turbo``. Billed per input
    character.
  - **Qwen** — ``POST https://dashscope-intl.aliyuncs.com/api/v1/services/
    audio/tts/SpeechSynthesizer``. Non-streaming; the response carries a
    temporary URL (downloaded to bytes here). Models: ``cosyvoice-v3-flash``
    / ``qwen-audio-3.0-tts-flash``. Billed per input character.

Both keys are already in the app's ``.env``:
  - ``MINIMAX_API_KEY`` (+ ``MINIMAX_GROUP_ID`` header for chat, NOT needed
    for T2A — same as videogen).
  - ``DASHSCOPE_API_KEY``.

The caller (:mod:`model_harness.web.routes_audio`) saves the returned
bytes under ``<workspace>/audio/`` and records the per-call cost.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime
from typing import Optional

from model_harness.audio.pricing import compute_cost

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 60          # synthesis of a long text can take a while
_DOWNLOAD_TIMEOUT = 60

# Provider → endpoint.
_ENDPOINTS = {
    "minimax": "https://api.minimax.io/v1/t2a_v2",
    "qwen": "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer",
}

# Provider → env var holding its API key.
_KEY_ENV = {
    "minimax": "MINIMAX_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
}

# Provider → default model + voice when the caller omits them.
# Qwen defaults to qwen3-tts-flash-realtime: the newest+cheapest model,
# reachable over the generic international WebSocket (no workspace id),
# so it works with a standard DASHSCOPE_API_KEY.
_DEFAULTS = {
    "minimax": {"model": "speech-2.8-turbo", "voice": "English_Graceful_Lady"},
    "qwen": {"model": "qwen3-tts-flash-realtime", "voice": "Cherry"},
}


def _get_api_key(provider: str) -> str:
    env = _KEY_ENV.get(provider, "")
    return os.environ.get(env, "").strip() if env else ""


def _post_json(url: str, headers: dict, payload: dict) -> tuple[int, str]:
    """POST JSON; return (status_code, raw_body_text). Never raises."""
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
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT) as resp:
        return resp.read()


def _save_audio(data: bytes, provider: str, fmt: str) -> str:
    """Save bytes under <workspace>/audio/; return the filename only.

    The web layer serves the file via ``/audio/<filename>``.
    """
    from model_harness.tools.ported import common
    audio_dir = common.get_workspace_root() / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = fmt if fmt in ("mp3", "wav", "pcm", "flac", "opus") else "mp3"
    path = audio_dir / f"tts_{provider}_{stamp}.{ext}"
    counter = 2
    while path.exists():
        path = audio_dir / f"tts_{provider}_{stamp}_{counter}.{ext}"
        counter += 1
    path.write_bytes(data)
    return path.name


def synthesize(
    text: str,
    *,
    provider: str = "minimax",
    model: Optional[str] = None,
    voice: Optional[str] = None,
    audio_format: str = "mp3",
) -> dict:
    """Synthesize ``text`` to an audio file; return a result dict.

    Returns::

        {"ok": bool, "provider": str, "model": str, "voice": str,
         "chars": int, "cost_usd": float,
         "filename": str | None,  # under <workspace>/audio/
         "format": str, "error": str | None}

    Never raises — API/network/key problems come back as ``ok=False`` with
    an ``error`` string, so the route handler can surface it cleanly.
    """
    provider = (provider or "minimax").strip().lower()
    if provider not in _ENDPOINTS:
        return {"ok": False, "error": f"Unknown TTS provider: {provider!r}"}
    if not text or not text.strip():
        return {"ok": False, "error": "No text to synthesize."}

    api_key = _get_api_key(provider)
    if not api_key:
        env = _KEY_ENV[provider]
        return {"ok": False, "error": f"{env} is not set."}

    defs = _DEFAULTS[provider]
    model = model or defs["model"]
    voice = voice or defs["voice"]
    chars = len(text)

    if provider == "minimax":
        result = _synth_minimax(api_key, text, model, voice, audio_format)
    else:
        # Qwen: route to the realtime WebSocket path for any Qwen model.
        # The CosyVoice/qwen-audio HTTP endpoints fail on the international
        # region ("does not support http call" / "url error"); the realtime
        # WS endpoint (qwen3-tts-flash-realtime) is the only one reachable
        # without a workspace id. So normalize every Qwen request to the
        # realtime model + a compatible voice, guaranteeing audio out.
        from model_harness.audio.pricing import AUDIO_PRICING
        entry = AUDIO_PRICING.get(model, {})
        if not model.endswith("-realtime") or entry.get("available") is False:
            model = _DEFAULTS["qwen"]["model"]      # qwen3-tts-flash-realtime
        # The realtime model only accepts the Qwen3-TTS voice family
        # (Cherry, Ethan, Ryan, …). A cloned MiniMax voice id or a
        # CosyVoice voice (longxiaochun_v2, …) is rejected — validate
        # against the catalog and fall back to the default voice.
        from model_harness.audio.voices import voices_for_provider
        valid_ids = {v["id"] for v in voices_for_provider("qwen")}
        if voice not in valid_ids:
            voice = _DEFAULTS["qwen"]["voice"]      # Cherry
        result = _synth_qwen_ws(api_key, text, model, voice, audio_format)

    if not result["ok"]:
        result.update({"provider": provider, "model": model, "voice": voice,
                       "chars": chars, "cost_usd": 0.0, "filename": None})
        return result

    # Save the bytes and attach spend.
    fmt = result.get("format", audio_format)
    filename = _save_audio(result["audio_bytes"], provider, fmt)
    cost = compute_cost(model, chars)
    logger.info("TTS %s/%s: %d chars -> %s ($%.6f)", provider, model, chars, filename, cost)
    return {
        "ok": True, "provider": provider, "model": model, "voice": voice,
        "chars": chars, "cost_usd": cost, "filename": filename, "format": fmt,
        "error": None,
    }


def _synth_minimax(api_key: str, text: str, model: str, voice: str, fmt: str) -> dict:
    """MiniMax T2A v2 — hex-encoded audio in the JSON response."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "text": text,
        "stream": False,
        "voice_setting": {"voice_id": voice},
        "audio_setting": {"format": fmt, "sample_rate": 32000},
    }
    status, body = _post_json(_ENDPOINTS["minimax"], headers, payload)
    if status != 200:
        return {"ok": False, "error": _api_error("MiniMax T2A", status, body)}
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "error": f"MiniMax T2A returned non-JSON: {body[:200]}"}

    # Status check (base_resp.http_status / status_msg).
    base = data.get("base_resp", {})
    if base.get("status_code", 0) != 0:
        return {"ok": False,
                "error": f"MiniMax T2A error: {base.get('status_msg', 'unknown')}"}

    hex_audio = data.get("data", {}).get("audio")
    if not hex_audio:
        return {"ok": False, "error": "MiniMax T2A returned no audio data."}
    try:
        audio_bytes = bytes.fromhex(hex_audio)
    except ValueError:
        return {"ok": False, "error": "MiniMax T2A returned invalid hex audio."}
    return {"ok": True, "audio_bytes": audio_bytes, "format": fmt}


def _synth_qwen(api_key: str, text: str, model: str, voice: str, fmt: str) -> dict:
    """Qwen CosyVoice / Qwen-Audio-TTS — non-streaming returns a URL."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "input": {"text": text, "voice": voice},
        "parameters": {"format": fmt},
    }
    status, body = _post_json(_ENDPOINTS["qwen"], headers, payload)
    if status != 200:
        return {"ok": False, "error": _api_error("Qwen TTS", status, body)}
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return {"ok": False, "error": f"Qwen TTS returned non-JSON: {body[:200]}"}

    # DashScope error shape: {"code": "...", "message": "..."}
    if data.get("code") and data.get("code") != "0":
        return {"ok": False,
                "error": f"Qwen TTS error: {data.get('message', data.get('code'))}"}

    # Non-streaming returns a URL under output.audio.url
    audio_url = None
    try:
        audio_url = data["output"]["audio"]["url"]
    except (KeyError, TypeError):
        pass
    if not audio_url:
        return {"ok": False,
                "error": f"Qwen TTS returned no audio URL: {body[:200]}"}
    try:
        audio_bytes = _download(audio_url)
    except Exception as exc:
        return {"ok": False, "error": f"Qwen TTS audio download failed: {exc}"}
    return {"ok": True, "audio_bytes": audio_bytes, "format": fmt}


# ── Qwen TTS over WebSocket (qwen3-tts-flash-realtime) ───────────────
# The realtime Qwen TTS models are WebSocket-only on the international
# region (HTTP returns "does not support http call"). The generic intl WS
# endpoint (dashscope-intl.aliyuncs.com/api-ws/v1/realtime) needs no
# workspace id — just the Bearer key — so it works with a standard
# DASHSCOPE_API_KEY.
#
# Protocol (DashScope-specific, OpenAI-Realtime-shaped):
#   1. connect to wss://...?model=qwen3-tts-flash-realtime
#   2. send session.update {voice, response_format, sample_rate}
#   3. send input_text_buffer.append {text}
#   4. send input_text_buffer.commit  (trigger synthesis)
#   5. read response.audio.delta events → base64 audio chunks (concatenate)
#   6. on response.audio.done (or session end) → send session.finish

_QWEN_WS_URL = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"
_QWEN_WS_TIMEOUT = 60.0


def _synth_qwen_ws(api_key: str, text: str, model: str, voice: str, fmt: str) -> dict:
    """Qwen realtime TTS over WebSocket. Returns {ok, audio_bytes, format}."""
    import asyncio

    # PCM is the only format guaranteed frame-by-frame over the WS stream;
    # the deltas are raw PCM. The web <audio> player can't play raw PCM,
    # so when mp3 is requested we still fetch PCM and wrap a WAV header
    # (the player handles WAV). This keeps playback working in-browser.
    ws_fmt = "pcm"
    try:
        loop = asyncio.new_event_loop()
        try:
            audio_bytes = loop.run_until_complete(
                _qwen_ws_run(api_key, text, model, voice, ws_fmt)
            )
        finally:
            loop.close()
    except _QwenWSError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": f"Qwen WS TTS failed: {type(exc).__name__}: {exc}"}

    if not audio_bytes:
        return {"ok": False, "error": "Qwen WS TTS returned no audio."}

    # Wrap PCM in a WAV container so the browser <audio> element can play
    # it (raw PCM isn't a playable media type). 24kHz, mono, 16-bit.
    if fmt == "wav" or ws_fmt == "pcm":
        wav = _pcm_to_wav(audio_bytes, sample_rate=24000, channels=1, bits=16)
        return {"ok": True, "audio_bytes": wav, "format": "wav"}
    return {"ok": True, "audio_bytes": audio_bytes, "format": fmt}


class _QwenWSError(Exception):
    """Raised for protocol/auth errors inside the WS coroutine."""


async def _qwen_ws_run(api_key: str, text: str, model: str, voice: str,
                       fmt: str) -> bytes:
    """Open the WS, run one synthesis, return the concatenated PCM bytes."""
    import asyncio
    import base64
    import json as _json

    import websockets

    url = f"{_QWEN_WS_URL}?model={model}"
    headers = {"Authorization": f"Bearer {api_key}"}
    chunks: list[bytes] = []

    try:
        async with websockets.connect(url, additional_headers=headers,
                                      open_timeout=_QWEN_WS_TIMEOUT,
                                      close_timeout=10) as ws:
            # 1. Configure the session (voice + output format).
            await ws.send(_json.dumps({
                "type": "session.update",
                "session": {
                    "mode": "server_commit",
                    "voice": voice,
                    "language_type": "Auto",
                    "response_format": fmt,
                    "sample_rate": 24000,
                },
            }))
            # 2-3. Append the text and commit to trigger synthesis.
            await ws.send(_json.dumps({
                "type": "input_text_buffer.append",
                "text": text,
            }))
            await ws.send(_json.dumps({"type": "input_text_buffer.commit"}))

            # 4. Read events until audio is done or an error arrives.
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=_QWEN_WS_TIMEOUT)
                if isinstance(raw, (bytes, bytearray)):
                    # Binary frames shouldn't appear (audio is base64 in
                    # JSON), but tolerate them defensively.
                    chunks.append(bytes(raw))
                    continue
                evt = _json.loads(raw)
                etype = evt.get("type", "")
                if etype == "response.audio.delta":
                    delta = evt.get("delta")
                    if delta:
                        chunks.append(base64.b64decode(delta))
                elif etype in ("response.audio.done", "session.end"):
                    break
                elif etype == "error":
                    msg = evt.get("error", {}).get("message") or evt.get("message") or raw
                    raise _QwenWSError(f"Qwen WS error: {msg}")
                # Other event types (session.updated, input_audio_buffer.*,
                # response.created, …) are informational; ignore.
    except _QwenWSError:
        raise
    except Exception as exc:
        raise _QwenWSError(f"Qwen WS connection failed: {type(exc).__name__}: {exc}")

    return b"".join(chunks)


def _pcm_to_wav(pcm: bytes, *, sample_rate: int = 24000,
                channels: int = 1, bits: int = 16) -> bytes:
    """Wrap raw PCM bytes in a minimal WAV header (RIFF/WAVE/fmt/data)."""
    import struct
    data_size = len(pcm)
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, bits,
        b"data", data_size,
    )
    return header + pcm


def _api_error(label: str, status: int, body: str) -> str:
    """Compact error string from a non-200 response body."""
    snippet = body.strip().replace("\n", " ")[:300]
    return f"{label} failed (HTTP {status}): {snippet}"
