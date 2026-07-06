"""
Domain Adaptation — Phase 7

Public API for domain detection, RAG knowledge bases, and domain prompt
libraries.

Usage::

    from model_harness.domains import DomainKit

    dk = DomainKit(harness=harness, embedding_provider=ep)
    harness.use(dk)

    # List domains
    print(dk.list_domains())

    # Detect domain for a query
    domain_id, conf = await dk.detect("How do I optimize a PostgreSQL JOIN?")

    # Get RAG-augmented context
    context = await dk.get_prompt_context("software_engineering", "...")
"""

from __future__ import annotations

from model_harness.domains.catalog import register_builtin_domains
from model_harness.domains.config_loader import load_domain_config
from model_harness.domains.detector import DomainDetector
from model_harness.domains.dtos import (
    DocumentChunk,
    DocumentIngester,
    DomainConfig,
    DomainDefinition,
    DomainDetectionResult,
    DomainError,
    DomainNotFoundError,
    KnowledgeBaseError,
    build_domain_from_config,
)
from model_harness.domains.knowledge_base import KnowledgeBase
from model_harness.domains.prompt_library import DomainPromptLibrary
from model_harness.domains.system import DomainKit

__all__ = [
    "DomainKit",
    "DomainDetector",
    "DomainDefinition",
    "DomainConfig",
    "DomainDetectionResult",
    "DomainError",
    "DomainNotFoundError",
    "KnowledgeBaseError",
    "DocumentChunk",
    "DocumentIngester",
    "KnowledgeBase",
    "DomainPromptLibrary",
    "build_domain_from_config",
    "load_domain_config",
    "register_builtin_domains",
]
