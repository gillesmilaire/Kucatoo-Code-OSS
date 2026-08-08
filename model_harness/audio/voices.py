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


# ── Omni STS voice catalog ───────────────────────────────────────────
# The full voice list for Qwen Omni realtime models (qwen3-omni-flash-
# realtime, qwen-omni-turbo-realtime, qwen3.5-livetranslate-flash-realtime).
# Source: https://www.alibabacloud.com/help/en/model-studio/omni-voice-list
# 80+ voices across up to 29 languages. Male voices listed first.
# Note: turbo only supports {Chelsie, Serena, Cherry, Ethan}; flash and
# LiveTranslate support the full list. The JS filters by model.

OMNI_VOICES: list[dict] = [
    # ── Male ──────────────────────────────────────────────────────────
    {"id": "Ethan", "g": "male", "lang": "29 lang", "desc": "Standard Mandarin, bright warm energetic"},
    {"id": "Ryan", "g": "male", "lang": "29 lang", "desc": "High-energy dramatic, realism meets intensity"},
    {"id": "Aiden", "g": "male", "lang": "29 lang", "desc": "Sunny American, skilled in cooking"},
    {"id": "Aleks", "g": "male", "lang": "29 lang", "desc": "Cold like Russian spirit, warm underneath"},
    {"id": "Andre", "g": "male", "lang": "29 lang", "desc": "Magnetic, natural, steady presence"},
    {"id": "Arthur", "g": "male", "lang": "10 lang", "desc": "Earthy, steeped in time and tobacco"},
    {"id": "Bodega", "g": "male", "lang": "29 lang", "desc": "Warm enthusiastic Spanish man"},
    {"id": "Dolce", "g": "male", "lang": "29 lang", "desc": "Laid-back Italian man"},
    {"id": "Dylan", "g": "male", "lang": "10 lang", "desc": "Beijing hutong youth"},
    {"id": "Eldric Sage", "g": "male", "lang": "10 lang", "desc": "Calm wise elder, weathered like pine"},
    {"id": "Elias", "g": "male", "lang": "10 lang", "desc": "Academic rigor with storytelling"},
    {"id": "Emilien", "g": "male", "lang": "29 lang", "desc": "Romantic French big brother"},
    {"id": "Eric", "g": "male", "lang": "10 lang", "desc": "Lively Chengdu man from Sichuan"},
    {"id": "Evan", "g": "male", "lang": "29 lang", "desc": "College student, youthful endearing"},
    {"id": "Gold", "g": "male", "lang": "29 lang", "desc": "West Coast Black rapper"},
    {"id": "Harvey", "g": "male", "lang": "29 lang", "desc": "Deep, mellow, weight of time"},
    {"id": "Jakub", "g": "male", "lang": "29 lang", "desc": "Charismatic Polish young man"},
    {"id": "Joseph Chen", "g": "male", "lang": "29 lang", "desc": "Overseas Chinese, Hokkien, warm"},
    {"id": "Joyner", "g": "male", "lang": "29 lang", "desc": "Funny, exaggerated, down-to-earth"},
    {"id": "Lenn", "g": "male", "lang": "29 lang", "desc": "Rational rebellious German youth"},
    {"id": "Li", "g": "male", "lang": "10 lang", "desc": "Grumpy uncle / patient yoga teacher"},
    {"id": "Li Cassian", "g": "male", "lang": "29 lang", "desc": "Restrained, seven parts reading the room"},
    {"id": "Marcus", "g": "male", "lang": "10 lang", "desc": "Shaanxi dialect, deep voice, sincere"},
    {"id": "Neil", "g": "male", "lang": "10 lang", "desc": "Professional news anchor, clear"},
    {"id": "Peter", "g": "male", "lang": "10 lang", "desc": "Tianjin xiangsheng performer"},
    {"id": "Pip", "g": "male", "lang": "10 lang", "desc": "Playful mischievous boy, childlike wonder"},
    {"id": "Radio Gol", "g": "male", "lang": "29 lang", "desc": "Passionate football commentator"},
    {"id": "Raymond", "g": "male", "lang": "29 lang", "desc": "Clear-voiced homebody"},
    {"id": "Rizky", "g": "male", "lang": "29 lang", "desc": "Young Indonesian with distinctive voice"},
    {"id": "Rocky", "g": "male", "lang": "10 lang", "desc": "Witty humorous Cantonese companion"},
    {"id": "Roy", "g": "male", "lang": "10 lang", "desc": "Humorous lively Taiwanese guy"},
    {"id": "Theo Calm", "g": "male", "lang": "29 lang", "desc": "Understanding in silence, healing words"},
    {"id": "Vincent", "g": "male", "lang": "10 lang", "desc": "Raspy smoky voice, evokes armies"},
    {"id": "Wil", "g": "male", "lang": "29 lang", "desc": "Shenzhen youth, HK-Taiwan accent"},
    # ── Neutral ───────────────────────────────────────────────────────
    {"id": "Arda", "g": "neutral", "lang": "29 lang", "desc": "Clean crisp gently warm"},
    {"id": "Kai", "g": "neutral", "lang": "10 lang", "desc": "Soothing audio spa for ears"},
    {"id": "Mochi", "g": "neutral", "lang": "10 lang", "desc": "Quick-witted, childlike innocence"},
    {"id": "Moon", "g": "neutral", "lang": "10 lang", "desc": "Effortlessly cool Moon White"},
    {"id": "Nofish", "g": "neutral", "lang": "29 lang", "desc": "Designer who can't do retroflex"},
    {"id": "Seren", "g": "neutral", "lang": "10 lang", "desc": "Gentle soothing, helps you sleep"},
    # ── Female ────────────────────────────────────────────────────────
    {"id": "Chelsie", "g": "female", "lang": "29 lang", "desc": "Virtual girlfriend, 2D"},
    {"id": "Serena", "g": "female", "lang": "29 lang", "desc": "Gentle young woman"},
    {"id": "Cherry", "g": "female", "lang": "10 lang", "desc": "Sunny positive friendly natural"},
    {"id": "Angel", "g": "female", "lang": "29 lang", "desc": "Taiwanese-accented, very sweet"},
    {"id": "Bea", "g": "female", "lang": "29 lang", "desc": "Sweet Filipino who loves coffee"},
    {"id": "Bella", "g": "female", "lang": "10 lang", "desc": "Playful bubbly mischievous"},
    {"id": "Bellona", "g": "female", "lang": "10 lang", "desc": "Powerful clear, brings characters alive"},
    {"id": "Bunny", "g": "female", "lang": "10 lang", "desc": "Little girl overflowing with cuteness"},
    {"id": "Chloe", "g": "female", "lang": "29 lang", "desc": "Malaysian office worker"},
    {"id": "Cindy", "g": "female", "lang": "29 lang", "desc": "Sweet-talking young woman from Taiwan"},
    {"id": "Ebona", "g": "female", "lang": "10 lang", "desc": "Whisper like rusty key in dark corner"},
    {"id": "Eliška", "g": "female", "lang": "29 lang", "desc": "Central European craftsmanship and warmth"},
    {"id": "Griet", "g": "female", "lang": "29 lang", "desc": "Mature artistic Dutch woman"},
    {"id": "Hana", "g": "female", "lang": "29 lang", "desc": "Mature Vietnamese who loves dogs"},
    {"id": "Ingrid", "g": "female", "lang": "29 lang", "desc": "Woman from rural Norway"},
    {"id": "Jada", "g": "female", "lang": "10 lang", "desc": "Fast-paced energetic Shanghai auntie"},
    {"id": "Jennifer", "g": "female", "lang": "29 lang", "desc": "Premium cinematic American voice"},
    {"id": "Katerina", "g": "female", "lang": "29 lang", "desc": "Mature commanding, rich rhythm"},
    {"id": "Kiki", "g": "female", "lang": "10 lang", "desc": "Sweet Cantonese girlfriend-next-door"},
    {"id": "Liora Mira", "g": "female", "lang": "29 lang", "desc": "Gentle, weaves warmth into daily life"},
    {"id": "Maia", "g": "female", "lang": "29 lang", "desc": "Blend of intellect and gentleness"},
    {"id": "Marina", "g": "female", "lang": "29 lang", "desc": "Raised in multicultural city"},
    {"id": "Mia", "g": "female", "lang": "29 lang", "desc": "Slow-living aesthetics, soothing"},
    {"id": "Mione", "g": "female", "lang": "29 lang", "desc": "Mature intelligent British neighbor"},
    {"id": "Momo", "g": "female", "lang": "29 lang", "desc": "Playful mischievous, cheers you up"},
    {"id": "Nini", "g": "female", "lang": "10 lang", "desc": "Soft clingy voice like sweet rice cakes"},
    {"id": "Ono Anna", "g": "female", "lang": "29 lang", "desc": "Clever playful childhood friend"},
    {"id": "Qiao", "g": "female", "lang": "29 lang", "desc": "Sweet surface, full of personality"},
    {"id": "Roya", "g": "female", "lang": "29 lang", "desc": "Sporty free-spirited girl"},
    {"id": "Siiri", "g": "female", "lang": "29 lang", "desc": "Reserved gentle, calm lake-like pace"},
    {"id": "Sigga", "g": "female", "lang": "29 lang", "desc": "Intellectual young Icelandic woman"},
    {"id": "Sohee", "g": "female", "lang": "29 lang", "desc": "Warm cheerful Korean unnie"},
    {"id": "Sonrisa", "g": "female", "lang": "29 lang", "desc": "Warm outgoing Latin American"},
    {"id": "Stella", "g": "female", "lang": "10 lang", "desc": "Cloyingly sweet dazed teenage-girl"},
    {"id": "Sunny", "g": "female", "lang": "10 lang", "desc": "Sweet Sichuan girl warms your heart"},
    {"id": "Sunnybobi", "g": "female", "lang": "29 lang", "desc": "Cheerful socially awkward neighbor"},
    {"id": "Tina", "g": "female", "lang": "29 lang", "desc": "Warm cup of cocoa, sweet cozy sharp"},
    {"id": "Vivian", "g": "female", "lang": "10 lang", "desc": "Confident cute slightly feisty"},
]


def omni_voices_for_model(model: str) -> list[dict]:
    """Return Omni voices available for a specific STS model.

    Turbo only supports 4 voices; flash and LiveTranslate support the full
    80+ list. Returns copies with a formatted ``label`` field for the UI.
    """
    model = (model or "").strip().lower()
    if "turbo" in model:
        # Turbo only: Chelsie, Serena, Cherry, Ethan.
        ids = {"Chelsie", "Serena", "Cherry", "Ethan"}
        return [{"id": v["id"], "label": f'{v["id"]} ({v["g"]}) — {v["desc"]}',
                 "g": v["g"], "lang": v["lang"]}
                for v in OMNI_VOICES if v["id"] in ids]
    # Flash + LiveTranslate: full list.
    return [{"id": v["id"], "label": f'{v["id"]} ({v["g"]}) — {v["desc"]}',
             "g": v["g"], "lang": v["lang"]}
            for v in OMNI_VOICES]
