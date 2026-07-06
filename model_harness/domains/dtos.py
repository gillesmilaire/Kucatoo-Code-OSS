"""
Data Transfer Objects (DTOs) for Domain Adaptation (Phase 7).

Defines the core data structures used across domain detection,
knowledge indexing (RAG), and domain prompt libraries.

Error Hierarchy:
  HarnessError (Phase 0)
    └─ DomainError (H7)
        ├─ DomainNotFoundError
        └─ KnowledgeBaseError
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from model_harness.core.interfaces import HarnessError


# ================================================================
# Enums
# ================================================================

class ChunkingStrategy(str, Enum):
    """Strategy for splitting documents into chunks."""

    FIXED = "fixed"        # Fixed-size word chunks
    SEMANTIC = "semantic"  # Paragraph/sentence boundaries
    RECURSIVE = "recursive"  # Recursive character splitting


# ================================================================
# Error Hierarchy
# ================================================================

class DomainError(HarnessError):
    """Base error for domain-adaptation exceptions."""

    def __init__(self, code: str, message: str, domain_id: str = ""):
        self.domain_id = domain_id
        super().__init__(code, message, phase="H7")


class DomainNotFoundError(DomainError):
    """Raised when a domain is not registered."""

    def __init__(self, domain_id: str):
        super().__init__(
            code="DOMAIN_NOT_FOUND",
            message=f"Domain '{domain_id}' is not registered",
            domain_id=domain_id,
        )


class KnowledgeBaseError(DomainError):
    """Raised when a knowledge base operation fails."""

    def __init__(self, message: str, domain_id: str = ""):
        super().__init__(
            code="KNOWLEDGE_BASE_ERROR",
            message=message,
            domain_id=domain_id,
        )


# ================================================================
# Core DTOs
# ================================================================

@dataclass
class DomainDefinition:
    """Definition of a knowledge domain.

    Encapsulates detection rules, knowledge-base config,
    prompt overrides, and model preferences for a domain.

    Attributes:
        id: Unique domain identifier (e.g. ``software_engineering``).
        name: Human-readable display name.
        description: Short description of the domain.
        keywords: List of keywords for fast-path detection.
        embedding_threshold: Minimum cosine similarity to accept a match.
        knowledge_base_path: Filesystem path to the domain KB.
        chunking_strategy: How to split documents.
        chunk_size: Target chunk size in words.
        chunk_overlap: Overlap between adjacent chunks in words.
        system_prompt_template: System prompt prepended to every request.
        constraint_rules: Additional rules appended to the prompt.
        preferred_model: Model ID preference for this domain.
        temperature: Default temperature for this domain.
        domain_skills: List of skill IDs to auto-load.
        ltm_importance_boost: Boost factor for domain-relevant memories.
    """

    id: str
    name: str = ""
    description: str = ""
    # Detection
    keywords: list[str] = field(default_factory=list)
    embedding_threshold: float = 0.75
    # Knowledge
    knowledge_base_path: str = ""
    chunking_strategy: str = "semantic"
    chunk_size: int = 512
    chunk_overlap: int = 64
    # Prompt overrides
    system_prompt_template: str = ""
    constraint_rules: list[str] = field(default_factory=list)
    # Model preferences
    preferred_model: str = ""
    temperature: float = 0.2
    # Skills
    domain_skills: list[str] = field(default_factory=list)
    # Memory config
    ltm_importance_boost: float = 0.2

    def to_dict(self) -> dict:
        """Serialize to dictionary."""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "keywords": list(self.keywords),
            "embedding_threshold": self.embedding_threshold,
            "knowledge_base_path": self.knowledge_base_path,
            "chunking_strategy": self.chunking_strategy,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "system_prompt_template": self.system_prompt_template,
            "constraint_rules": list(self.constraint_rules),
            "preferred_model": self.preferred_model,
            "temperature": self.temperature,
            "domain_skills": list(self.domain_skills),
            "ltm_importance_boost": self.ltm_importance_boost,
        }

    @classmethod
    def from_dict(cls, d: dict) -> DomainDefinition:
        """Deserialize from dictionary."""
        return cls(
            id=d["id"],
            name=d.get("name", d["id"]),
            description=d.get("description", ""),
            keywords=d.get("keywords", []),
            embedding_threshold=d.get("embedding_threshold", 0.75),
            knowledge_base_path=d.get("knowledge_base_path", ""),
            chunking_strategy=d.get("chunking_strategy", "semantic"),
            chunk_size=d.get("chunk_size", 512),
            chunk_overlap=d.get("chunk_overlap", 64),
            system_prompt_template=d.get("system_prompt_template", ""),
            constraint_rules=d.get("constraint_rules", []),
            preferred_model=d.get("preferred_model", ""),
            temperature=d.get("temperature", 0.2),
            domain_skills=d.get("domain_skills", []),
            ltm_importance_boost=d.get("ltm_importance_boost", 0.2),
        )


@dataclass
class DocumentChunk:
    """A chunk of a document with metadata and optional embedding."""

    id: str
    content: str
    metadata: dict = field(default_factory=dict)
    embedding: Optional[list[float]] = None
    source_file: str = ""
    chunk_index: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "metadata": dict(self.metadata),
            "source_file": self.source_file,
            "chunk_index": self.chunk_index,
        }


@dataclass
class DomainConfig:
    """Configuration entry for a single domain (from YAML/dict)."""

    name: str = ""
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    threshold: float = 0.7
    knowledge_sources: list[str] = field(default_factory=list)
    chunk_size: int = 512
    chunk_overlap: int = 64
    system_template: str = ""
    constraint_rules: list[str] = field(default_factory=list)
    preferred_model: str = ""
    temperature: float = 0.2
    skills: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> DomainConfig:
        """Parse from YAML-style dict."""
        detection = d.get("detection", {})
        knowledge = d.get("knowledge", {})
        prompt = d.get("prompt", {})
        models = d.get("models", {})
        return cls(
            name=d.get("name", ""),
            description=d.get("description", ""),
            keywords=detection.get("keywords", []),
            threshold=detection.get("threshold", 0.7),
            knowledge_sources=knowledge.get("sources", []),
            chunk_size=knowledge.get("chunk_size", 512),
            chunk_overlap=knowledge.get("chunk_overlap", 64),
            system_template=prompt.get("system_template", ""),
            constraint_rules=prompt.get("constraint_rules", []),
            preferred_model=models.get("preferred", ""),
            temperature=models.get("temperature", 0.2),
            skills=d.get("skills", []),
        )


@dataclass
class DomainDetectionResult:
    """Result of domain detection for a query.

    Attributes:
        domain_id: The detected domain ID, or None if no domain matched.
        domain: The full DomainDefinition, or None.
        confidence: Detection confidence score in [0, 1].
        all_scores: Scores for all evaluated domains.
    """

    domain_id: Optional[str] = None
    domain: Optional[DomainDefinition] = None
    confidence: float = 0.0
    all_scores: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "domain_id": self.domain_id,
            "confidence": self.confidence,
            "all_scores": dict(self.all_scores),
        }


# ================================================================
# Helper Functions
# ================================================================

def build_domain_from_config(
    domain_id: str, config: DomainConfig
) -> DomainDefinition:
    """Build a DomainDefinition from a DomainConfig.

    Args:
        domain_id: The unique domain identifier.
        config: Parsed configuration entry.

    Returns:
        A fully populated DomainDefinition.
    """
    return DomainDefinition(
        id=domain_id,
        name=config.name or domain_id,
        description=config.description,
        keywords=config.keywords,
        embedding_threshold=config.threshold,
        knowledge_base_path="",
        chunk_size=config.chunk_size,
        chunk_overlap=config.chunk_overlap,
        system_prompt_template=config.system_template,
        constraint_rules=config.constraint_rules,
        preferred_model=config.preferred_model,
        temperature=config.temperature,
        domain_skills=config.skills,
    )


def hash_content(content: str) -> str:
    """Generate a short hash for content identification."""
    return hashlib.sha256(content.encode()).hexdigest()[:16]
