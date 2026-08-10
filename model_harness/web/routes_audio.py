"""
Audio routes — provider TTS (MiniMax / Qwen), generated-audio serving,
audio settings persistence, voice catalog + cloning, and the pricing
table for the UI.

Endpoints:
  POST /api/audio/tts          — synthesize text to speech via a provider,
                                 save under <workspace>/audio/, record the
                                 per-call cost to workspace stats, return
                                 the playable URL + spend.
  GET  /audio/<filename>       — serve a generated audio file.
  GET  /api/audio/settings     — read the audio preference file.
  POST /api/audio/settings     — write (merge) the audio preference file.
  GET  /api/audio/pricing      — the per-model rate table + current audio
                                 spend, so the UI can show prices before a
                                 call and a live spend dashboard.
  GET  /api/audio/voices       — system voice catalog per provider, plus
                                 any cloned voices saved for this install.
  POST /api/audio/clone-voice  — clone a custom voice from an uploaded
                                 audio sample (MiniMax or Qwen); the new
                                 voice_id is saved and shows in the picker.

Mirrors the patterns from routes_trace.py (settings JSON), routes_video.py
(file serving + workspace-relative media dir), and routes_workspaces.py
(record_workspace_stats for spend tracking).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, jsonify, request, send_from_directory

from model_harness.audio import pricing, voices
from model_harness.audio import tts as tts_mod
from model_harness.audio import voiceclone
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import json_dumps

logger = logging.getLogger(__name__)

bp = Blueprint("audio", __name__)

# Settings file path + cloned-voices registry, set once at app startup.
_SETTINGS_PATH: Path | None = None
_CLONED_VOICES_PATH: Path | None = None

# Keys persisted to audio_settings.json. Anything else in the POST body is
# silently dropped (allowlist, same idiom as /api/trace/settings).
_SETTING_KEYS = (
    "tts_provider", "tts_model", "tts_voice",
    "stt_provider", "stt_model",
    "budget_usd",
    # Wake-word persona voice map: {"bob": {"minimax": …, "omni": …}, …}.
    "personas",
)

# Sensible defaults surfaced to the UI when no preference is saved yet.
_DEFAULT_SETTINGS = {
    "tts_provider": "",       # "" = use the browser's speechSynthesis
    "tts_model": "",
    "tts_voice": "",
    "stt_provider": "",       # "" = use the browser's Web Speech API
    "stt_model": "",
    "budget_usd": 0,          # 0 = no soft cap
    # Per-persona voice overrides keyed by wake name ("bob", "dick",
    # "jane", "pat"); {} = use the built-in defaults in app.js.
    "personas": {},
}


def set_audio_data_dir(data_dir: Path | None) -> None:
    """Point the audio routes at the settings/voices files (once per app)."""
    global _SETTINGS_PATH, _CLONED_VOICES_PATH
    if data_dir is not None:
        _SETTINGS_PATH = Path(data_dir) / "audio_settings.json"
        _CLONED_VOICES_PATH = Path(data_dir) / "audio_cloned_voices.json"


def _read_cloned_voices() -> list[dict]:
    """Return the cloned-voice registry (fail-open → [])."""
    if not _CLONED_VOICES_PATH or not _CLONED_VOICES_PATH.is_file():
        return []
    try:
        return json.loads(_CLONED_VOICES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def _add_cloned_voice(entry: dict) -> None:
    """Append a cloned-voice record to the registry (fail-open)."""
    if not _CLONED_VOICES_PATH:
        return
    try:
        existing = _read_cloned_voices()
        existing.append(entry)
        _CLONED_VOICES_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CLONED_VOICES_PATH.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        logger.debug("cloned-voice registry write failed", exc_info=True)


def _remove_cloned_voice(voice_id: str) -> bool:
    """Remove a cloned-voice record by voice_id. Returns True if removed.

    Only edits the local registry — the clone may still exist on the
    provider's side (deleting it there is a separate provider-API call;
    here we just stop surfacing it). Fail-open: returns False on error.
    """
    if not _CLONED_VOICES_PATH:
        return False
    try:
        existing = _read_cloned_voices()
        before = len(existing)
        existing = [v for v in existing if v.get("voice_id") != voice_id]
        if len(existing) == before:
            return False
        _CLONED_VOICES_PATH.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return True
    except Exception:
        logger.debug("cloned-voice registry delete failed", exc_info=True)
        return False


def _audio_dir() -> Path:
    """Workspace-relative dir where generated audio files are saved."""
    from model_harness.tools.ported import common as ported_common
    return ported_common.get_workspace_root() / "audio"


def _json(payload: dict, status: int = 200) -> Response:
    return Response(json_dumps(payload), status=status, mimetype="application/json")


# ── Generated-audio serving ──────────────────────────────────────────


@bp.route("/audio/<path:filename>")
def serve_audio(filename: str):
    """Serve a generated audio file from <workspace>/audio/."""
    return send_from_directory(str(_audio_dir()), filename)


# ── Settings (GET/POST) ──────────────────────────────────────────────


@bp.route("/api/audio/settings", methods=["GET"])
def get_audio_settings():
    """Read the audio preference file (fail-open → defaults)."""
    data: dict = dict(_DEFAULT_SETTINGS)
    if _SETTINGS_PATH and _SETTINGS_PATH.is_file():
        try:
            data.update(json.loads(_SETTINGS_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    return _json({"ok": True, "settings": data})


@bp.route("/api/audio/settings", methods=["POST"])
def set_audio_settings():
    """Merge-write the audio preference file (allowlisted keys only)."""
    body = request.get_json(silent=True) or {}
    if _SETTINGS_PATH is None:
        return _json({"ok": False, "error": "No data dir configured."}, status=500)
    try:
        _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing: dict = {}
        if _SETTINGS_PATH.is_file():
            existing = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))
        existing.update({k: v for k, v in body.items() if k in _SETTING_KEYS})
        _SETTINGS_PATH.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except Exception as e:
        return _json({"ok": False, "error": str(e)}, status=500)
    return _json({"ok": True, "settings": existing})


# ── Pricing + spend dashboard data ───────────────────────────────────


@bp.route("/api/audio/pricing")
def get_audio_pricing():
    """Return the rate table + current audio spend for the UI dashboard.

    The spend total is read from the workspace stats aggregator so the
    dashboard shows real accrued cost, not just a static number.
    """
    spend = _audio_spend_total()
    return _json({
        "ok": True,
        "pricing": {
            # Only surface TTS models the user can actually call (HTTP-only
            # Qwen models that need a workspace endpoint are hidden).
            "tts": pricing.models_for_modality("tts", available_only=True),
            "stt": pricing.models_for_modality("stt"),
            "sts": pricing.models_for_modality("sts"),
        },
        "spend_usd": spend,
        "defaults": dict(_DEFAULT_SETTINGS),
    })


def _audio_spend_total() -> float:
    """Sum recorded audio cost for the active workspace (fail-open 0.0)."""
    try:
        from model_harness.web.routes_workspaces import (
            _aggregate_stats, _read_stats, _usage_rel_for,
        )
        rel = _usage_rel_for(__import__("model_harness.tools.ported.common",
                                        fromlist=["get_workspace_root"])
                             .get_workspace_root())
        if rel is None:
            return 0.0
        agg = _aggregate_stats(_read_stats(rel))
        return float(agg.get("audio", {}).get("cost_usd", 0.0))
    except Exception:
        logger.debug("audio spend total failed", exc_info=True)
        return 0.0


# ── Voice catalog + cloning ──────────────────────────────────────────


@bp.route("/api/audio/omni-voices")
def get_omni_voices():
    """Full Omni STS voice catalog (80+ voices across 29 languages)."""
    from model_harness.audio.voices import OMNI_VOICES
    return _json({"ok": True, "voices": OMNI_VOICES})


@bp.route("/api/audio/voices")
def get_audio_voices():
    """System voice catalog per provider + this install's cloned voices."""
    cloned = _read_cloned_voices()
    return _json({
        "ok": True,
        "system": {
            "minimax": voices.voices_for_provider("minimax"),
            "qwen": voices.voices_for_provider("qwen"),
        },
        "cloned": cloned,
    })


@bp.route("/api/audio/voices/<path:voice_id>", methods=["DELETE"])
def delete_audio_voice(voice_id: str):
    """Remove a cloned voice from the local registry (hide it in the picker).

    Only edits the local registry — the clone may still exist on the
    provider's servers. Returns 404 if the voice_id isn't a known clone.
    """
    if not voice_id:
        return _json({"ok": False, "error": "voice_id is required."}, status=400)
    removed = _remove_cloned_voice(voice_id)
    if not removed:
        return _json({"ok": False, "error": "No such cloned voice."}, status=404)
    return _json({"ok": True, "voice_id": voice_id, "cloned": _read_cloned_voices()})


@bp.route("/api/audio/clone-voice", methods=["POST"])
def api_audio_clone_voice():
    """Clone a custom voice from an uploaded audio sample.

    Accepts either multipart/form-data (file upload) or JSON with a
    base64 data-URL ``sample``. Body fields: ``provider``, ``voice_id``
    (the id to assign), optional ``format`` (default mp3) and ``text``
    (reference transcript, Qwen only). On success the cloned voice_id is
    saved to the registry and usable in /api/audio/tts immediately.
    """
    provider = None
    voice_id = None
    audio_bytes: bytes | None = None
    fmt = "mp3"
    text = None

    if request.files and "file" in request.files:
        # Multipart upload.
        provider = request.form.get("provider", "").strip().lower()
        voice_id = request.form.get("voice_id", "").strip()
        fmt = request.form.get("format", "mp3").strip().lower() or "mp3"
        text = request.form.get("text") or None
        audio_bytes = request.files["file"].read()
    else:
        body = request.get_json(silent=True) or {}
        provider = (body.get("provider") or "").strip().lower()
        voice_id = (body.get("voice_id") or "").strip()
        fmt = (body.get("format") or "mp3").strip().lower() or "mp3"
        text = body.get("text")
        sample = body.get("sample", "")
        if "," in sample:
            audio_bytes = _decode_data_url(sample)

    if not provider:
        return _json({"ok": False, "error": "Provider is required."}, status=400)
    if not voice_id:
        return _json({"ok": False, "error": "voice_id is required."}, status=400)
    if not audio_bytes:
        return _json({"ok": False, "error": "An audio sample is required."}, status=400)

    result = voiceclone.clone_voice(
        provider, audio_bytes=audio_bytes, voice_id=voice_id,
        audio_format=fmt, text=text,
    )
    if not result.get("ok"):
        return _json({"ok": False, "error": result.get("error", "clone failed")}, status=502)

    # Persist so the voice picker can list it next time.
    _add_cloned_voice({
        "provider": result["provider"],
        "voice_id": result["voice_id"],
        "created_at": datetime.now().isoformat(timespec="seconds"),
    })
    return _json({"ok": True, **result})


def _decode_data_url(data_url: str) -> bytes:
    """Decode a ``data:audio/...;base64,<...>`` string to bytes."""
    import base64
    try:
        _, b64 = data_url.split(",", 1)
        return base64.b64decode(b64)
    except Exception:
        return b""


# ── TTS synthesis ────────────────────────────────────────────────────


@bp.route("/api/audio/tts", methods=["POST"])
def api_audio_tts():
    """Synthesize text to speech via the chosen provider.

    Body: ``{text, provider, model, voice, format}``. Returns the
    playable ``/audio/<file>`` URL plus the per-call cost. Records the
    spend to the workspace-stats JSONL so it shows in the Usage tab and
    the Audio spend dashboard.
    """
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return _json({"ok": False, "error": "Text is required."}, status=400)
    if len(text) > 10000:
        return _json({"ok": False, "error": "Text exceeds the 10,000-character limit."}, status=400)

    # Soft budget cap (0 = no cap). Checked before any provider call so a
    # capped workspace spends nothing on the request.
    budget = _float_or(body.get("budget_usd"), 0.0)
    if budget > 0:
        if _audio_spend_total() >= budget:
            return _json({
                "ok": False,
                "error": f"Audio budget reached (${budget:.2f}). Raise it in Audio settings to continue.",
                "budget_exceeded": True,
            }, status=402)

    provider = body.get("provider") or "minimax"
    result = tts_mod.synthesize(
        text,
        provider=provider,
        model=body.get("model"),
        voice=body.get("voice"),
        audio_format=body.get("format") or "mp3",
    )
    if not result.get("ok"):
        return _json({"ok": False, "error": result.get("error", "synthesis failed")}, status=502)

    # Record spend (fail-open): same JSONL stream as LLM usage, tagged so
    # the aggregator can bucket an "audio" category.
    try:
        record_workspace_stats({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "mode": "audio",
            "kind": "tts",
            "provider": result["provider"],
            "model": result["model"],
            "audio_chars": result["chars"],
            "cost_usd": result["cost_usd"],
            "elapsed_s": 0,
        })
    except Exception:
        logger.debug("audio spend record failed", exc_info=True)

    return _json({
        "ok": True,
        "url": f"/audio/{result['filename']}",
        "filename": result["filename"],
        "format": result["format"],
        "chars": result["chars"],
        "cost_usd": result["cost_usd"],
        "provider": result["provider"],
        "model": result["model"],
        "voice": result["voice"],
    })


def _float_or(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ── Voice chat (STS) — key delivery + session cost ───────────────────


@bp.route("/api/audio/voice-key")
def get_voice_key():
    """Return the DashScope API key for browser-side Omni WebSocket.

    The browser opens the Omni WS directly (for real-time bidirectional
    audio), so it needs the key in-page. Role-gated: owner/token only
    (guests can't use voice chat). The key is already exposed via the
    TTS endpoint's server-side calls — this just delivers it to the page.
    """
    from flask import g
    role = getattr(g, "user_role", None)
    if role == "guest":
        return _json({"ok": False, "error": "Voice chat is not available for guests."}, status=403)
    import os
    key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key:
        return _json({"ok": False, "error": "DASHSCOPE_API_KEY is not set."}, status=500)
    return _json({"ok": True, "key": key, "endpoint": "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"})


@bp.route("/api/audio/voice-session-end", methods=["POST"])
def voice_session_end():
    """Record a completed voice-chat (STS) session's cost.

    Body: ``{duration_s, input_tokens, output_tokens, voice}``. Cost is
    computed from the Omni audio pricing table. Recorded to the workspace
    stats JSONL with kind:"sts" so the Usage tab + Audio dashboard show it.
    """
    body = request.get_json(silent=True) or {}
    input_tokens = int(body.get("input_tokens") or 0)
    output_tokens = int(body.get("output_tokens") or 0)
    duration_s = float(body.get("duration_s") or 0)
    cost = pricing.compute_omni_cost(input_tokens, output_tokens)
    try:
        record_workspace_stats({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "mode": "audio",
            "kind": "sts",
            "provider": "qwen",
            "model": "qwen-omni-turbo-realtime",
            "audio_seconds": duration_s,
            "cost_usd": cost,
            "elapsed_s": duration_s,
        })
    except Exception:
        logger.debug("voice session cost record failed", exc_info=True)
    return _json({"ok": True, "cost_usd": cost})

