"""
Audio pricing — per-model rate table + cost computation.

The single source of truth for what each MiniMax / Qwen audio model
costs, so the UI can show prices *before* a call and every call can
record accurate spend to the workspace-stats JSONL.

Rates are USD per 1,000,000 units, where the unit depends on the
modality:
  - TTS (text-to-speech): per **character** of input text.
  - STT (speech-to-text): per **second** of input audio.
  - STS (speech-to-speech): per **token** (omni models), token-priced.

Sources (verified Aug 2026):
  - MiniMax T2A: https://platform.minimax.io/docs/guides/pricing-paygo
  - Qwen TTS:    https://help.aliyun.com/en/model-studio/cosyvoice-tts-http-api
  - Qwen ASR:    https://openrouter.ai/qwen/qwen3-asr-flash-2026-02-10
  - Qwen Omni:   https://www.alibabacloud.com/help/en/model-studio/realtime

When a provider publishes a free tier (e.g. MiniMax's 10k monthly
credits), the paid rate is listed here; the free allowance is a billing-
side concern, not tracked per-call.
"""

from __future__ import annotations

from typing import Optional


# Each entry: model_id -> {provider, modality, unit, rate_per_1m, label}
#  - unit: "char" (TTS), "sec" (STT), or "token" (STS omni)
#  - rate_per_1m: USD per 1,000,000 units
#  - label: short human-readable name for the UI
AUDIO_PRICING: dict[str, dict] = {
    # ── MiniMax TTS (speech-2.8 series) ───────────────────────────────
    "speech-2.8-hd": {
        "provider": "minimax", "modality": "tts", "unit": "char",
        "rate_per_1m": 100.0, "label": "MiniMax Speech 2.8 HD",
    },
    "speech-2.8-turbo": {
        "provider": "minimax", "modality": "tts", "unit": "char",
        "rate_per_1m": 60.0, "label": "MiniMax Speech 2.8 Turbo",
    },
    # ── Qwen / DashScope TTS (CosyVoice + Qwen-Audio-TTS) ─────────────
    # CosyVoice flash tiers are the cost-effective option; plus = higher
    # quality. Rates approximate DashScope's per-character billing.
    "cosyvoice-v3-flash": {
        "provider": "qwen", "modality": "tts", "unit": "char",
        "rate_per_1m": 14.0, "label": "Qwen CosyVoice v3 Flash",
        # HTTP-only; on the international region these return "does not
        # support http call" and there's no public WS endpoint without a
        # workspace id. Kept for completeness but hidden from the picker.
        "available": False,
    },
    "cosyvoice-v3-plus": {
        "provider": "qwen", "modality": "tts", "unit": "char",
        "rate_per_1m": 35.0, "label": "Qwen CosyVoice v3 Plus",
        "available": False,
    },
    "qwen-audio-3.0-tts-flash": {
        "provider": "qwen", "modality": "tts", "unit": "char",
        "rate_per_1m": 14.0, "label": "Qwen-Audio 3.0 TTS Flash",
        "available": False,
    },
    # qwen3-tts-flash-realtime: the newest, cheapest Qwen TTS. Reached over
    # the generic international WebSocket (no workspace id needed), so it
    # works with a standard DASHSCOPE_API_KEY. Same per-char tier.
    "qwen3-tts-flash-realtime": {
        "provider": "qwen", "modality": "tts", "unit": "char",
        "rate_per_1m": 14.0, "label": "Qwen3 TTS Flash (Realtime, WS)",
        "available": True,
    },
    # ── Qwen / DashScope STT (ASR) ────────────────────────────────────
    # qwen3-asr-flash: ~$0.000035/sec => $0.126/hr => ~$126/M sec.
    "qwen3-asr-flash": {
        "provider": "qwen", "modality": "stt", "unit": "sec",
        "rate_per_1m": 35.0, "label": "Qwen3 ASR Flash",
    },
    "paraformer-v2": {
        "provider": "qwen", "modality": "stt", "unit": "sec",
        "rate_per_1m": 40.0, "label": "Paraformer v2",
    },
    # ── Qwen STS (Omni, end-to-end voice) ─────────────────────────────
    # Omni is token-priced, but audio tokens cost far more than text tokens.
    # Input audio: $4.44/M tokens (~25 tokens/sec of user speech).
    # Output audio: $8.89/M tokens (~12.5 tokens/sec of agent speech).
    # A pure voice session runs ~$0.000111/sec each side (~$0.40/hr/side).
    "qwen-omni-turbo-realtime": {
        "provider": "qwen", "modality": "sts", "unit": "token",
        "rate_per_1m": 4.44, "label": "Qwen Omni Turbo Realtime (4 voices)",
        "available": True,
    },
    "qwen3-omni-flash-realtime": {
        "provider": "qwen", "modality": "sts", "unit": "token",
        "rate_per_1m": 4.44, "label": "Qwen3 Omni Flash Realtime (80+ voices)",
        "available": True,
    },
    "qwen3.5-livetranslate-flash-realtime": {
        "provider": "qwen", "modality": "sts", "unit": "token",
        "rate_per_1m": 4.44, "label": "Qwen3.5 LiveTranslate Flash (60 langs)",
        "available": True,
    },
}

# Omni audio-specific rates (USD per 1M tokens), separate from the flat
# rate in AUDIO_PRICING because audio tokens dominate a voice session.
OMNI_AUDIO_IN_PER_1M = 4.44
OMNI_AUDIO_OUT_PER_1M = 8.89


def compute_omni_cost(input_tokens: int, output_tokens: int) -> float:
    """Cost for a Qwen Omni voice session from its usage token counts.

    Audio tokens dominate (the usage breakdown from response.done splits
    them into text_tokens + audio_tokens), but for simplicity we apply the
    audio rate to all tokens — this slightly overestimates when there's a
    large system prompt, which is the safe (spend-conservative) direction.
    """
    return round(
        input_tokens / 1_000_000 * OMNI_AUDIO_IN_PER_1M
        + output_tokens / 1_000_000 * OMNI_AUDIO_OUT_PER_1M,
        6,
    )



def compute_cost(model_id: str, amount: float) -> float:
    """Return the USD cost for ``amount`` units on ``model_id``.

    ``amount`` is in the model's native unit (chars for TTS, seconds for
    STT, tokens for STS). Returns 0.0 for unknown models (fail-safe: an
    untracked model is free, not blocking). Rounded to 6 decimals to
    match the mesh CostTracker convention.
    """
    entry = AUDIO_PRICING.get(model_id)
    if entry is None:
        return 0.0
    return round(amount * entry["rate_per_1m"] / 1_000_000, 6)


def estimate_cost(model_id: str, amount: float) -> Optional[float]:
    """Like :func:`compute_cost` but returns None for unknown models.

    Use this when the caller wants to distinguish "no pricing data" from
    "genuinely free" (e.g. the UI showing "price unknown" vs "$0.00").
    """
    if model_id not in AUDIO_PRICING:
        return None
    return compute_cost(model_id, amount)


def models_for_modality(modality: str, *, available_only: bool = False) -> list[dict]:
    """Return pricing entries for a modality, sorted cheapest-first.

    Each returned dict adds ``model_id`` to the stored entry, for the UI.
    When ``available_only`` is True, entries explicitly marked
    ``available: False`` are omitted (e.g. Qwen HTTP-only TTS models that
    can't run without a workspace-specific endpoint).
    """
    out = []
    for mid, entry in AUDIO_PRICING.items():
        if entry["modality"] != modality:
            continue
        if available_only and entry.get("available", True) is False:
            continue
        row = {"model_id": mid, **entry}
        out.append(row)
    out.sort(key=lambda r: r["rate_per_1m"])
    return out


def format_unit(unit: str, amount: float) -> str:
    """Human-readable "X chars" / "Y sec" / "Z tokens" for the UI."""
    if unit == "char":
        return f"{int(amount):,} chars"
    if unit == "sec":
        return f"{amount:.1f}s"
    if unit == "token":
        return f"{int(amount):,} tokens"
    return str(amount)
