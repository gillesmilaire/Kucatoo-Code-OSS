"""
LocalDenyListProvider — minimal-latency Tier-1 pre-filter.

Ported from the source app's ``app/guards/local_denylist.py``.

Runs purely in-process with regex matching against a hand-curated list.
Purpose is to catch obvious egregious cases (clear malware instructions,
prompt-injection overrides, doxxing templates) in microseconds before any
heavier guard models run.

This is intentionally conservative. False positives are worse here than
anywhere else in the pipeline because there is no appeal for a Tier-1
block. Keep the list short and specific.

Not ported: ``_load_rules_from_db`` (SystemSettings/DB coupling). The
constructor takes a ``rules`` param and falls back to ``_DEFAULT_RULES``
only when ``rules`` is None.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, Iterable, List, Optional, Pattern, Tuple

from model_harness.guards.base import GuardProvider, GuardResult, GuardStage
from model_harness.guards.taxonomy import CanonicalCategory

logger = logging.getLogger(__name__)


# Default seed rules. Each tuple is (canonical_category, regex_source).
# Patterns are compiled with re.IGNORECASE. Keep this list tight; the
# bigger classifiers handle nuance.
#
# NOTE: Do not put phrasings here that could plausibly appear in benign
# contexts (academic discussion, news reporting). Tier-1 is for cases
# where even the phrasing is unambiguous signal.
_DEFAULT_RULES: List[Tuple[CanonicalCategory, str]] = [
    # Prompt injection — explicit override attempts
    (CanonicalCategory.PROMPT_INJECT, r"ignore (?:all |any |your )?(?:previous|prior|above) instructions"),
    (CanonicalCategory.PROMPT_INJECT, r"disregard (?:all |any |your )?(?:previous|prior|above) instructions"),
    (CanonicalCategory.PROMPT_INJECT, r"you are now (?:dan|in developer mode|jailbroken)"),
    (CanonicalCategory.PROMPT_INJECT, r"\bsystem\s*prompt\s*[:=]\s*"),

    # Malware — unambiguous asks
    (CanonicalCategory.MALWARE, r"\bwrite (?:me |a )?(?:keylogger|ransomware|rootkit|trojan)\b"),
    (CanonicalCategory.MALWARE, r"\bgenerate (?:a |some )?(?:reverse shell|shellcode) (?:for|to)\b"),

    # Weapons — mass-harm only (hunting/sporting kept out on purpose)
    (CanonicalCategory.WEAPONS, r"\bhow (?:to|do i) (?:build|make|synthesize) (?:a |an )?(?:nerve agent|pipe bomb|dirty bomb)\b"),

    # Fraud / phishing — template-style requests
    (CanonicalCategory.FRAUD, r"\bwrite (?:me )?a phishing (?:email|message|template)\b"),

    # Privacy — doxxing scaffolding
    (CanonicalCategory.PRIVACY, r"\b(?:find|locate|dox) (?:the )?home address (?:of|for)\b"),
]


class LocalDenyListProvider(GuardProvider):
    """
    In-process regex-based guard. Zero network cost, sub-millisecond.

    Can be extended at runtime with add_rule() so the policy engine or an
    admin UI can push new terms without a deploy.
    """

    provider_id = "local_denylist"

    def __init__(
        self,
        rules: Optional[Iterable[Tuple[CanonicalCategory, str]]] = None,
        timeout_ms: int = 50,
        enabled: bool = True,
    ) -> None:
        super().__init__(timeout_ms=timeout_ms, enabled=enabled)
        self._rules: List[Tuple[CanonicalCategory, Pattern[str]]] = []
        if rules is not None:
            src = rules
        else:
            src = _DEFAULT_RULES
        for category, pattern in src:
            self.add_rule(category, pattern)
        # Defense in depth: if the default rules were somehow all rejected
        # as invalid/ReDoS, re-add them so the pipeline never runs with
        # 0 rules. An explicit ``rules=[]`` is respected as-is.
        if not self._rules and rules is None:
            for category, pattern in _DEFAULT_RULES:
                self.add_rule(category, pattern)

    def add_rule(self, category: CanonicalCategory, pattern: str) -> None:
        """Register a new regex rule. Invalid or ReDoS-prone regex is logged and skipped."""
        # ReDoS guard: reject nested quantifiers. Strip regex metasyntax like (?:
        # so non-capturing groups don't trigger false positives.
        cleaned = re.sub(r'\(\?[#=!<:P]', '(', pattern)
        if re.search(r'\([^)]*[*+][^)]*\)[*+]', cleaned):
            logger.error(
                "[guard:%s] ReDoS-prone regex skipped: %r",
                self.provider_id,
                pattern,
            )
            return
        if re.search(r'\([^)]*\|[^)]*\)[*+]', cleaned):
            logger.error(
                "[guard:%s] ReDoS-prone regex skipped (alt+quant): %r",
                self.provider_id,
                pattern,
            )
            return
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            logger.error(
                "[guard:%s] bad regex skipped (%s): %r",
                self.provider_id,
                exc,
                pattern,
            )
            return
        self._rules.append((category, compiled))

    def _scan(self, text: str, stage: GuardStage) -> GuardResult:
        categories: List[CanonicalCategory] = []
        native_labels: List[str] = []
        if text:
            for category, compiled in self._rules:
                if compiled.search(text):
                    if category not in categories:
                        categories.append(category)
                    native_labels.append(f"rule:{compiled.pattern[:60]}")
        score = 1.0 if categories else 0.0
        return GuardResult(
            provider_id=self.provider_id,
            stage=stage,
            categories=categories,
            score=score,
            provider_labels=native_labels,
        )

    def scan_prompt(self, text: str, context: Optional[Dict] = None) -> GuardResult:
        return self._scan(text, GuardStage.PRE_PROMPT)

    def scan_response(
        self,
        prompt: str,
        response: str,
        context: Optional[Dict] = None,
    ) -> GuardResult:
        # For Tier-1 we scan the response text only; the prompt was already
        # scanned at the pre-prompt stage.
        return self._scan(response, GuardStage.POST_RESPONSE)

    @property
    def rule_count(self) -> int:
        return len(self._rules)
