"""
STT assist route: ``POST /api/stt/assist`` — assisted-dictation backend.

Two modes (selected by the request body):

  - cleanup: ``{transcript}`` — clean one finalized STT utterance (fix
    speech-to-text artifacts, disfluencies, false starts; resolve
    explicit self-corrections) without changing its meaning.
  - edit:    ``{instruction, current_draft}`` — apply a spoken edit
    instruction to the current interpreted draft.

Fail-open by contract: any problem (model/provider unavailable, empty
model output) returns HTTP 200 with ``{"ok": false, "fallback": true,
"text": <raw input>}`` so the UI silently degrades to raw-transcript
dictation — dictation must never break because the assist model is down.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import _error_response, get_harness
from model_harness.web.runtime import run

logger = logging.getLogger(__name__)

bp = Blueprint("stt", __name__)

CLEANUP_SYSTEM_PROMPT = (
    "You are a transcription cleaner for dictated speech. Fix "
    "speech-to-text artifacts, disfluencies, repeated words and false "
    "starts, and resolve explicit self-corrections (when the speaker "
    "corrects themselves, keep only the final version). Preserve the "
    "speaker's meaning exactly — never embellish, never answer or "
    "comment on the content. Output only the cleaned text."
)

EDIT_SYSTEM_PROMPT = (
    "You are a text editor. Apply the user's spoken instruction to "
    "their draft. Output only the revised draft — no commentary, no "
    "explanations, no surrounding quotes."
)


@bp.route("/api/stt/assist", methods=["POST"])
def api_stt_assist():
    body = request.get_json(silent=True) or {}
    transcript = (body.get("transcript") or "").strip()
    instruction = (body.get("instruction") or "").strip()
    current_draft = body.get("current_draft") or ""

    if transcript and instruction:
        return _error_response(
            ValueError("pass either 'transcript' or 'instruction', not both."),
            status=400,
        )
    if not transcript and not instruction:
        return _error_response(
            ValueError("'transcript' or 'instruction' is required."),
            status=400,
        )

    harness = get_harness()
    cfg = getattr(harness, "config", None)
    if not getattr(cfg, "stt_assist_enabled", True):
        return _error_response(
            RuntimeError("STT assist is disabled (stt_assist_enabled=false)."),
            status=404,
        )

    mesh = getattr(harness, "provider_mesh", None)
    model = getattr(cfg, "stt_assist_model", "deepseek-chat")
    # What the UI should fall back to displaying if the model call fails.
    raw_fallback = transcript or current_draft

    async def _do() -> str:
        if transcript:
            resp = await mesh.query_complete(
                transcript, model_id=model,
                system_prompt=CLEANUP_SYSTEM_PROMPT,
            )
        else:
            prompt = (
                f"Instruction: {instruction}\n\nDraft:\n{current_draft}"
            )
            resp = await mesh.query_complete(
                prompt, model_id=model,
                system_prompt=EDIT_SYSTEM_PROMPT,
            )
        return (getattr(resp.message, "content", "") or "").strip()

    try:
        if mesh is None:
            raise RuntimeError("no provider mesh")
        text = run(_do())
        if not text:
            raise RuntimeError("empty response from assist model")
        return jsonify({"ok": True, "text": text})
    except Exception as exc:
        logger.debug("STT assist failed, falling back to raw text: %s", exc)
        return jsonify({"ok": False, "fallback": True, "text": raw_fallback})


__all__ = ["bp"]
