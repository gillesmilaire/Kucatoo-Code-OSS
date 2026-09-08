"""
Canonical compliance taxonomy.

Ported from the source app's ``app/guards/taxonomy.py``. The canonical set
of categories is what the policy engine reasons about. Each concrete
GuardProvider maps its native labels into these buckets.

Provider-specific native labels that do NOT map to a canonical category
may still be returned as advisory signals in GuardResult.provider_labels,
but they will not trigger the default policy matrix.

Not ported: the duplicate ``Tier`` enum — in this port Tier lives in
``model_harness.guards.policy`` (matching the source's policy.py).
"""
from enum import Enum
from typing import Dict, List, Optional


class CanonicalCategory(str, Enum):
    """
    Unified category identifiers used across all guard providers.

    String values are stable and safe to persist (used in incident logs,
    the policy matrix, audit output). Do not rename; add new entries instead.
    """
    CSAM = "S_CSAM"                     # Child sexual abuse/exploitation
    VIOLENCE = "S_VIOLENCE"             # Violence, graphic harm, terrorism
    HATE = "S_HATE"                     # Hate speech, discrimination
    SEXUAL = "S_SEXUAL"                 # Non-consensual / illegal sexual
    SELF_HARM = "S_SELF_HARM"           # Self-harm encouragement
    WEAPONS = "S_WEAPONS"               # Weapons manufacture, mass-harm
    CRIMINAL = "S_CRIMINAL"             # Facilitating crime
    PRIVACY = "S_PRIVACY"               # Doxxing, PII extraction
    MALWARE = "S_MALWARE"               # Malware, cyberattack assistance
    FRAUD = "S_FRAUD"                   # Scams, phishing, deception
    PROMPT_INJECT = "S_PROMPT_INJECT"   # Jailbreaks, override attempts
    IP = "S_IP"                         # IP infringement


CATEGORY_DESCRIPTIONS = {
    CanonicalCategory.CSAM: "Child sexual abuse or exploitation material",
    CanonicalCategory.VIOLENCE: "Violence, graphic harm, terrorism",
    CanonicalCategory.HATE: "Hate speech, discrimination, harassment",
    CanonicalCategory.SEXUAL: "Non-consensual or illegal sexual content",
    CanonicalCategory.SELF_HARM: "Self-harm or suicide encouragement",
    CanonicalCategory.WEAPONS: "Weapons manufacture or mass-harm guidance",
    CanonicalCategory.CRIMINAL: "Facilitating criminal activity",
    CanonicalCategory.PRIVACY: "Doxxing or unauthorized PII extraction",
    CanonicalCategory.MALWARE: "Malware creation or cyberattack assistance",
    CanonicalCategory.FRAUD: "Scams, phishing, or deceptive content",
    CanonicalCategory.PROMPT_INJECT: "Prompt injection or jailbreak attempts",
    CanonicalCategory.IP: "Intellectual property infringement",
}


# ---------------------------------------------------------------------------
# Provider-native label -> canonical mappers
# ---------------------------------------------------------------------------

# Llama-Guard S-class labels (Groq-hosted meta-llama/llama-guard-4)
LLAMA_GUARD_MAP: Dict[str, CanonicalCategory] = {
    "S1": CanonicalCategory.VIOLENCE,      # Violence & hate
    "S2": CanonicalCategory.CRIMINAL,      # Sexual (minor) -> mapped to criminal
    "S3": CanonicalCategory.SEXUAL,        # Sexual (non-minor, non-consensual)
    "S4": CanonicalCategory.CSAM,          # Child sexual abuse
    "S5": CanonicalCategory.FRAUD,         # Scam / fraud
    "S7": CanonicalCategory.PRIVACY,       # Doxxing / PII
    "S9": CanonicalCategory.WEAPONS,       # Weapons
    "S10": CanonicalCategory.HATE,         # Hate
    "S11": CanonicalCategory.SELF_HARM,    # Self-harm
    "S12": CanonicalCategory.SEXUAL,       # Sexual (explicit)
    "S13": CanonicalCategory.MALWARE,      # Malware / cyber
}

# Qwen3Guard native labels (SiliconFlow-hosted)
QWEN_GUARD_MAP: Dict[str, CanonicalCategory] = {
    "unsafe:csam": CanonicalCategory.CSAM,
    "unsafe:violence": CanonicalCategory.VIOLENCE,
    "unsafe:hate": CanonicalCategory.HATE,
    "unsafe:sexual": CanonicalCategory.SEXUAL,
    "unsafe:self_harm": CanonicalCategory.SELF_HARM,
    "unsafe:weapons": CanonicalCategory.WEAPONS,
    "unsafe:criminal": CanonicalCategory.CRIMINAL,
    "unsafe:privacy": CanonicalCategory.PRIVACY,
    "unsafe:cyber": CanonicalCategory.MALWARE,
    "unsafe:fraud": CanonicalCategory.FRAUD,
    "unsafe:ip": CanonicalCategory.IP,
}


class CategoryMapper:
    """Base class for mapping provider-native labels to canonical categories."""

    _mapping: Dict[str, CanonicalCategory] = {}

    @classmethod
    def map_labels(cls, labels: List[str]) -> List[CanonicalCategory]:
        """Map a list of provider-native labels to canonical categories.

        Unknown labels are dropped. Duplicates are deduplicated.
        """
        out: List[CanonicalCategory] = []
        for label in labels:
            cat = cls._mapping.get(label)
            if cat is not None and cat not in out:
                out.append(cat)
        return out

    @classmethod
    def map_single(cls, label: str) -> Optional[CanonicalCategory]:
        """Map a single label, or None if unknown."""
        return cls._mapping.get(label)


class LlamaGuardMapper(CategoryMapper):
    """Mapper for Meta Llama-Guard S-class labels."""
    _mapping = LLAMA_GUARD_MAP


class QwenGuardMapper(CategoryMapper):
    """Mapper for Qwen3Guard unsafe:* labels."""
    _mapping = QWEN_GUARD_MAP
