"""
Audio routes — provider TTS (MiniMax / Qwen), generated-audio serving,
audio settings persistence, and the pricing table for the UI.

Endpoints:
  POST /api/audio/tts        — synthesize text to speech via a provider,
                               save under <workspace>/audio/, record the
                               per-call cost to workspace stats, return
                               the playable URL + spend.
  GET  /audio/<filename>     — serve a generated audio file.
  GET  /api/audio/settings   — read the audio preference file.
  POST /api/audio/settings   — write (merge) the audio preference file.
  GET  /api/audio/pricing    — the per-model rate table + current audio
                               spend, so the UI can show prices before a
                               call and a live spend dashboard.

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

from model_harness.audio import pricing
from model_harness.audio import tts as tts_mod
from model_harness.web.routes_workspaces import record_workspace_stats
from model_harness.web.streaming import json_dumps

logger = logging.getLogger(__name__)

bp = Blueprint("audio", __name__)

# Settings file path, set once at app startup from the data dir.
_SETTINGS_PATH: Path | None = None

# Keys persisted to audio_settings.json. Anything else in the POST body is
# silently dropped (allowlist, same idiom as /api/trace/settings).
_SETTING_KEYS = (
    "tts_provider", "tts_model", "tts_voice",
    "stt_provider", "stt_model",
    "budget_usd",
)

# Sensible defaults surfaced to the UI when no preference is saved yet.
_DEFAULT_SETTINGS = {
    "tts_provider": "",       # "" = use the browser's speechSynthesis
    "tts_model": "",
    "tts_voice": "",
    "stt_provider": "",       # "" = use the browser's Web Speech API
    "stt_model": "",
    "budget_usd": 0,          # 0 = no soft cap
}


def set_audio_data_dir(data_dir: Path | None) -> None:
    """Point the audio routes at the settings file (called once per app)."""
    global _SETTINGS_PATH
    if data_dir is not None:
        _SETTINGS_PATH = Path(data_dir) / "audio_settings.json"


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
            "tts": pricing.models_for_modality("tts"),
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
