"""Audio provider integration (TTS / STT / STS) for MiniMax and Qwen.

Subpackages:
  - ``pricing`` — per-model rate table + cost computation (the spend-
    tracking foundation shared by every modality).
  - ``tts`` — text-to-speech synthesis via MiniMax (``t2a_v2``) and Qwen
    (CosyVoice / Qwen-Audio-TTS ``SpeechSynthesizer``).

All provider calls are stdlib-only (``urllib``), mirroring the
``tools/ported/videogen.py`` / ``imagegen.py`` pattern: Bearer auth read
from the provider's env var, no SDK, fail-open error strings.
"""
