"""
Memory-write intent detection for direct-mode chat ("remember this …").

v1 is deliberately heuristic-only and CONSERVATIVE: the trigger phrase
must lead the prompt, so an explicit "remember that …" produces a
proposal while anything merely mentioning memory is treated as a normal
chat message. Better to miss an intent than to nag on ordinary prompts.

:func:`extract_memory_proposal` is the single seam — a model-based
classifier can later replace (or backstop) the regex fast-path behind
the same signature without touching the query path.
"""

from __future__ import annotations

import re
from typing import Optional

# Trigger phrases anchored at the start of the prompt. Each pattern must
# capture the candidate fact in the ``fact`` group.
_PATTERNS = [
    r"^remember(?:\s+that|\s+this)?\s*[,:]?\s+(?P<fact>.+)$",
    r"^(?:please\s+)?note(?:\s+that|\s+this)?\s*[,:]?\s+(?P<fact>.+)$",
    r"^(?:don'?t|do\s+not)\s+forget(?:\s+that)?\s*[,:]?\s+(?P<fact>.+)$",
    r"^(?:please\s+)?memori[sz]e\s*[,:]?\s+(?P<fact>.+)$",
    r"^(?:please\s+)?add\s*[,:]?\s+(?P<fact>.+?)\s+to\s+(?:your\s+)?memory\s*[.!]?$",
    r"^(?:please\s+)?keep\s+in\s+mind(?:\s+that)?\s*[,:]?\s+(?P<fact>.+)$",
]
_COMPILED = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in _PATTERNS]

# Below this the "fact" is not usable (e.g. a bare "remember").
MIN_FACT_CHARS = 8


def extract_memory_proposal(prompt: str) -> Optional[str]:
    """Extract a candidate fact from an explicit memory-write intent.

    Returns the fact text (trigger phrase stripped), or None when the
    prompt is not a clear remember-intent or extraction yields nothing
    usable — in which case the prompt is processed as a normal chat
    message.
    """
    text = (prompt or "").strip()
    if not text:
        return None
    for pattern in _COMPILED:
        m = pattern.match(text)
        if not m:
            continue
        fact = m.group("fact").strip().strip('"\'').rstrip(".!").strip()
        if len(fact) >= MIN_FACT_CHARS:
            return fact
    return None


__all__ = ["MIN_FACT_CHARS", "extract_memory_proposal"]
