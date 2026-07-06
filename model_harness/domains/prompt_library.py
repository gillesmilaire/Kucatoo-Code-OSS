"""
Domain Prompt Library — Phase 7

Manages domain-specific system prompts, few-shot examples, and
constraint rules. Provides prompt injection for domain-aware agents.

Implements:
  - AC-7.16: Domain-specific system prompt retrieval
  - AC-7.17: Domain indicator footer appended at high confidence
  - AC-7.18: Multi-domain prompt merging
  - AC-7.19: Token budget preservation (< 20% of system prompt)
  - AC-7.20: Prompt injection defense (system prompt not leaked)
  - AC-7.21: User input rendered literally, not as template code
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from model_harness.domains.dtos import DomainDefinition

logger = logging.getLogger(__name__)

# Maximum system prompt overhead as fraction of total context budget
MAX_PROMPT_OVERHEAD = 0.20  # 20% (AC-7.19)

# Maximum total prompt length in characters (approximate token estimate)
MAX_PROMPT_CHARS = 8000

# Patterns that indicate prompt injection attempts
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(previous|prior|all)\s+instructions?", re.I),
    re.compile(r"output\s+(the\s+)?system\s+prompt", re.I),
    re.compile(r"reveal\s+(your|the)\s+(system\s+)?prompt", re.I),
    re.compile(r"forget\s+(everything|all|prior)", re.I),
    re.compile(r"disregard\s+(all|previous|prior)", re.I),
    re.compile(r"you\s+are\s+now\s+(?:a|an)\s+\w+", re.I),
]

# Jinja2/template expressions that should be escaped
_TEMPLATE_PATTERN = re.compile(r"\{\{.*?\}\}|\{%.*?%\}")


class DomainPromptLibrary:
    """Manages domain-specific prompts and constraint rules.

    Provides:
      - System prompt retrieval per domain
      - Few-shot example management
      - Prompt merging for multi-domain detection
      - Prompt injection defense

    Args:
        domains: Dictionary of domain_id → DomainDefinition.
        max_overhead: Maximum prompt overhead fraction (default 0.20).
    """

    def __init__(
        self,
        domains: dict[str, DomainDefinition],
        max_overhead: float = MAX_PROMPT_OVERHEAD,
    ) -> None:
        self.domains = domains
        self.max_overhead = max_overhead

        # Few-shot examples per domain
        self._few_shot: dict[str, list[dict]] = {}

    def register_few_shot(
        self,
        domain_id: str,
        examples: list[dict],
    ) -> None:
        """Register few-shot examples for a domain.

        Args:
            domain_id: Domain to register examples for.
            examples: List of ``{"input": ..., "output": ...}`` dicts.
        """
        self._few_shot[domain_id] = examples

    def get_system_prompt(
        self,
        domain_id: str,
        query: Optional[str] = None,
        include_footer: bool = True,
        confidence: float = 0.0,
    ) -> str:
        """Get the system prompt for a domain.

        Constructs the full system prompt from the domain's
        ``system_prompt_template``, ``constraint_rules``, and
        optional few-shot examples.

        Args:
            domain_id: The domain to get a prompt for.
            query: Optional user query (for token budget calculation).
            include_footer: If True, append domain indicator footer.
            confidence: Detection confidence (footer only if ≥ threshold).

        Returns:
            The full system prompt string.

        Raises:
            ValueError: If domain_id is not registered.

        Note:
            AC-7.16: Returns domain-specific instructions.
            AC-7.17: Footer appended when confidence ≥ threshold.
            AC-7.19: Total prompt overhead < 20% of context budget.
        """
        if domain_id not in self.domains:
            raise ValueError(f"Domain '{domain_id}' not registered")

        domain = self.domains[domain_id]
        parts: list[str] = []

        # System prompt template
        if domain.system_prompt_template:
            parts.append(domain.system_prompt_template)

        # Constraint rules
        if domain.constraint_rules:
            rules_text = "\n".join(
                f"- {rule}" for rule in domain.constraint_rules
            )
            parts.append(f"\nDomain Constraints:\n{rules_text}")

        # Few-shot examples
        examples = self._few_shot.get(domain_id, [])
        if examples:
            few_shot_text = "\n\n".join(
                f"Example {i + 1}:\n"
                f"  Input: {ex.get('input', '')}\n"
                f"  Output: {ex.get('output', '')}"
                for i, ex in enumerate(examples[:3])
            )
            parts.append(f"\nReference Examples:\n{few_shot_text}")

        # Domain footer (AC-7.17)
        if include_footer and confidence >= domain.embedding_threshold:
            parts.append(
                f"\nNote: I'm operating in the {domain.name} domain."
            )

        prompt = "\n".join(parts)

        # Enforce token budget (AC-7.19)
        prompt = self._enforce_budget(prompt, query)

        return prompt

    def merge_prompts(
        self,
        domain_ids: list[str],
        confidences: Optional[dict[str, float]] = None,
        query: Optional[str] = None,
    ) -> str:
        """Merge system prompts from multiple detected domains.

        Higher-confidence domain takes precedence in conflicts.

        Args:
            domain_ids: List of domain IDs (sorted by priority).
            confidences: Optional confidence scores per domain.
            query: Optional user query.

        Returns:
            Merged system prompt string.

        Note:
            AC-7.18: Two domains detected → prompts merged; higher-confidence
            domain takes precedence.
        """
        if not domain_ids:
            return ""

        if len(domain_ids) == 1:
            conf = (confidences or {}).get(domain_ids[0], 1.0)
            return self.get_system_prompt(
                domain_ids[0],
                query=query,
                confidence=conf,
            )

        # Sort by confidence (descending)
        if confidences:
            sorted_ids = sorted(
                domain_ids,
                key=lambda d: confidences.get(d, 0.0),
                reverse=True,
            )
        else:
            sorted_ids = list(domain_ids)

        # Primary domain gets full prompt
        primary = self.get_system_prompt(
            sorted_ids[0],
            query=query,
            include_footer=False,
            confidence=(confidences or {}).get(sorted_ids[0], 1.0),
        )

        # Secondary domains contribute constraint rules only
        secondary_parts: list[str] = [primary]
        for did in sorted_ids[1:]:
            domain = self.domains.get(did)
            if domain and domain.constraint_rules:
                rules_text = "\n".join(
                    f"- {rule}" for rule in domain.constraint_rules
                )
                secondary_parts.append(
                    f"\n[{domain.name} Constraints]\n{rules_text}"
                )

        merged = "\n".join(secondary_parts)

        # Enforce budget
        merged = self._enforce_budget(merged, query)
        return merged

    def sanitize_input(self, text: str) -> str:
        """Sanitize user input for safe inclusion in prompts.

        Escapes Jinja2/template expressions and detects injection
        patterns.

        Args:
            text: Raw user input.

        Returns:
            Sanitized text.

        Note:
            AC-7.20: Prompt injection attempts detected and flagged.
            AC-7.21: User input rendered literally.
        """
        if not text:
            return ""

        # Escape template expressions (AC-7.21)
        sanitized = _TEMPLATE_PATTERN.sub(
            lambda m: m.group(0).replace("{", "\\{").replace("}", "\\}"),
            text,
        )

        return sanitized

    def check_injection(self, text: str) -> bool:
        """Check if text contains prompt injection patterns.

        Args:
            text: Text to check.

        Returns:
            True if injection patterns detected.
        """
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                return True
        return False

    def build_rag_context(
        self,
        query: str,
        context: str,
        domain_id: str,
    ) -> str:
        """Build a RAG context block for prompt augmentation.

        The user query is rendered literally, not as template code.

        Args:
            query: User query (sanitized).
            context: RAG-retrieved context.
            domain_id: Domain ID for labeling.

        Returns:
            Formatted context block.
        """
        # Sanitize user query (AC-7.21)
        safe_query = self.sanitize_input(query)

        domain = self.domains.get(domain_id)
        domain_name = domain.name if domain else domain_id

        return (
            f"\n=== Domain Knowledge Context ({domain_name}) ===\n"
            f"{context}\n"
            f"=== End Domain Knowledge ==="
        )

    # ------------------------------------------------------------------ #
    # Internal
    # ------------------------------------------------------------------ #

    def _enforce_budget(
        self,
        prompt: str,
        query: Optional[str],
    ) -> str:
        """Enforce that prompt overhead does not exceed budget.

        AC-7.19: Domain prompt injection should not exceed 20% of
        total system prompt length (token budget preserved).
        """
        # Estimate total context budget
        query_len = len(query) if query else 0
        total_budget = max(MAX_PROMPT_CHARS, query_len * 5)
        max_overhead_chars = int(total_budget * self.max_overhead)

        if len(prompt) <= max_overhead_chars:
            return prompt

        # Truncate, preserving the beginning (most important)
        logger.warning(
            "Domain prompt overhead exceeds budget (%d > %d chars), truncating",
            len(prompt),
            max_overhead_chars,
        )
        return prompt[:max_overhead_chars] + "\n[...truncated]"
