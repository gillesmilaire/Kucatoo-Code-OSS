"""
Voice catalogs for the provider TTS models.

Verified system voice IDs per provider, grouped by language, so the
Audio tab can offer a picker instead of a blank free-text field. A user
may still type any voice_id (incl. a cloned one) — these are known-good
defaults, surfaced as a dropdown.

Voice cloning: both providers support creating a custom voice from a
short audio sample (MiniMax ~10s–5min via ``/v1/voice_clone``; Qwen
10–20s via the voice-enrollment API). A cloned voice_id works exactly
like a system one in the TTS call. The clone flow lives in
:mod:`model_harness.audio.voiceclone`; this module only catalogs the
built-in voices.

Sources:
  - MiniMax system voices: platform.minimax.io/docs/api-reference/speech-t2a-http
  - Qwen CosyVoice voices: help.aliyun.com/zh/model-studio/cosyvoice-voice-list
    (version-specific: v3 uses long*_v3 names; v2 uses longxiaochun_v2)
  - Qwen-TTS family: qwenlm.github.io/blog/qwen-tts/ (Cherry, Ethan, …)
"""

from __future__ import annotations


# Provider → list of {id, label, lang, note?}
VOICES: dict[str, list[dict]] = {
    "minimax": [
        # ── English ───────────────────────────────────────────────────
        {"id": "English_Graceful_Lady", "label": "Graceful Lady (EN)", "lang": "English"},
        {"id": "English_Insightful_Speaker", "label": "Insightful Speaker (EN)", "lang": "English"},
        {"id": "English_radiant_girl", "label": "Radiant Girl (EN)", "lang": "English"},
        {"id": "English_Persuasive_Man", "label": "Persuasive Man (EN)", "lang": "English"},
        {"id": "English_Lucky_Robot", "label": "Lucky Robot (EN)", "lang": "English"},
        # ── Chinese (Mandarin) ────────────────────────────────────────
        {"id": "Chinese (Mandarin)_Lyrical_Voice", "label": "Lyrical Voice (ZH)", "lang": "Chinese"},
        {"id": "Chinese (Mandarin)_HK_Flight_Attendant", "label": "HK Flight Attendant (ZH)", "lang": "Chinese"},
        # ── Cantonese (needs language_boost=Chinese,Yue at the API) ───
        {"id": "Cantonese_GentleLady", "label": "Gentle Lady (Yue)", "lang": "Cantonese"},
        {"id": "Cantonese_podacast_host_1", "label": "Podcast Host (Yue)", "lang": "Cantonese"},
        # ── Japanese ──────────────────────────────────────────────────
        {"id": "Japanese_Whisper_Belle", "label": "Whisper Belle (JA)", "lang": "Japanese"},
    ],
    "qwen": [
        # ── Native English voices (qwen3-tts-flash-realtime, verified live) ──
        # Curated for podcast + agent-interaction use: a mix of male/female
        # voices with varied tones. All confirmed distinct (different audio
        # output for the same text) and working on the intl realtime WS API.
        {"id": "Ryan", "label": "Ryan (EN, male — dynamic)", "lang": "English"},
        {"id": "Aiden", "label": "Aiden (EN, male — warm American)", "lang": "English"},
        {"id": "Emma", "label": "Emma (EN, female)", "lang": "English"},
        {"id": "Olivia", "label": "Olivia (EN, female)", "lang": "English"},
        {"id": "Sophia", "label": "Sophia (EN, female)", "lang": "English"},
        {"id": "Ava", "label": "Ava (EN, female)", "lang": "English"},
        {"id": "Grace", "label": "Grace (EN, female)", "lang": "English"},
        {"id": "Scarlett", "label": "Scarlett (EN, female)", "lang": "English"},
        {"id": "Hannah", "label": "Hannah (EN, female)", "lang": "English"},
        {"id": "Emily", "label": "Emily (EN, female)", "lang": "English"},
        {"id": "Chloe", "label": "Chloe (EN, female)", "lang": "English"},
        {"id": "Lily", "label": "Lily (EN, female)", "lang": "English"},
        {"id": "Leo", "label": "Leo (EN, male)", "lang": "English"},
        {"id": "Owen", "label": "Owen (EN, male)", "lang": "English"},
        {"id": "Jack", "label": "Jack (EN, male)", "lang": "English"},
        {"id": "Liam", "label": "Liam (EN, male)", "lang": "English"},
        {"id": "Noah", "label": "Noah (EN, male)", "lang": "English"},
        {"id": "Felix", "label": "Felix (EN, male)", "lang": "English"},
        {"id": "Bunny", "label": "Bunny (EN)", "lang": "English"},
        # ── Bilingual / multilingual voices (verified on realtime API) ──
        {"id": "Cherry", "label": "Cherry (ZH/EN, female)", "lang": "Chinese/English"},
        {"id": "Chelsie", "label": "Chelsie (ZH/EN, female)", "lang": "Chinese/English"},
        {"id": "Ethan", "label": "Ethan (ZH/EN, male)", "lang": "Chinese/English"},
        {"id": "Serena", "label": "Serena (ZH, female)", "lang": "Chinese"},
        {"id": "Vivian", "label": "Vivian (ZH, female)", "lang": "Chinese"},
    ],
}


def voices_for_provider(provider: str) -> list[dict]:
    """Return the system voice list for ``provider`` (empty if unknown)."""
    return list(VOICES.get((provider or "").strip().lower(), ()))


def default_voice(provider: str) -> str:
    """The first system voice for a provider (the dropdown's default)."""
    vs = voices_for_provider(provider)
    return vs[0]["id"] if vs else ""
