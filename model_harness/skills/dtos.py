"""
Data Transfer Objects (DTOs) for the Skills Library (Phase 6).

This module defines the core data structures used across the
skill registry, executor, and system facade.

Skill Types (AC-6.5 through AC-6.9):
  - TOOL:      Wraps a single Phase 2 tool
  - AGENT:     Spawns a Phase 3 agent with a prompt + tool set
  - COMPOSITE: Chains multiple sub-skills (sequential or parallel)
  - MEMORY:    Queries Phase 4 MemoryManager for pattern recall
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from model_harness.core.interfaces import HarnessError


# ================================================================
# Enums
# ================================================================

class SkillType(str, Enum):
    """Classification of skill capabilities."""

    TOOL = "tool"            # Wraps a single Phase 2 tool
    AGENT = "agent"          # Agent with prompt + tool set
    COMPOSITE = "composite"  # Chains multiple sub-skills
    MEMORY = "memory"        # Memory-based reasoning pattern


class CompositionLogic(str, Enum):
    """How composite skills chain sub-skills."""

    SEQUENTIAL = "sequential"  # Sub-skills run one after another
    PARALLEL = "parallel"      # Sub-skills run concurrently
    CONDITIONAL = "conditional"  # Branch on runtime condition
    FALLBACK = "fallback"      # Try sub-skills until one succeeds


# ================================================================
# Error Hierarchy
# ================================================================

class SkillError(HarnessError):
    """Base error for skill-system exceptions."""

    def __init__(self, code: str, message: str, skill_id: str = ""):
        self.skill_id = skill_id
        super().__init__(code, message, phase="H6")


class SkillNotFoundError(SkillError):
    """Raised when a skill is not found in the registry."""

    def __init__(self, skill_id: str):
        super().__init__(
            code="SKILL_NOT_FOUND",
            message=f"Skill '{skill_id}' is not registered",
            skill_id=skill_id,
        )


class SkillValidationError(SkillError):
    """Raised when skill parameters fail validation."""

    def __init__(self, skill_id: str, message: str):
        super().__init__(
            code="SKILL_VALIDATION_ERROR",
            message=message,
            skill_id=skill_id,
        )


class SkillExecutionError(SkillError):
    """Raised when skill execution fails."""

    def __init__(self, skill_id: str, message: str, original_error: Optional[Exception] = None):
        self.original_error = original_error
        super().__init__(
            code="SKILL_EXECUTION_ERROR",
            message=f"Skill '{skill_id}' failed: {message}",
            skill_id=skill_id,
        )


class SkillTimeoutError(SkillError):
    """Raised when skill execution exceeds timeout."""

    def __init__(self, skill_id: str, timeout_sec: float):
        super().__init__(
            code="SKILL_TIMEOUT",
            message=f"Skill '{skill_id}' timed out after {timeout_sec}s",
            skill_id=skill_id,
        )


class CompositionDepthExceededError(SkillError):
    """Raised when composite skill depth exceeds the max."""

    def __init__(self, depth: int, max_depth: int):
        super().__init__(
            code="COMPOSITION_DEPTH_EXCEEDED",
            message=f"Max composition depth exceeded (depth={depth}, max={max_depth})",
        )


class CircularDependencyError(SkillError):
    """Raised when circular dependency is detected in composite skills."""

    def __init__(self, cycle: list[str]):
        super().__init__(
            code="CIRCULAR_DEPENDENCY",
            message=f"Circular dependency detected: {' -> '.join(cycle)}",
        )


class SkillSignatureError(SkillError):
    """Raised when code-signed skill tampering is detected."""

    def __init__(self, skill_id: str, expected: str, actual: str):
        super().__init__(
            code="SKILL_SIGNATURE_MISMATCH",
            message=f"Skill '{skill_id}' signature verification failed: "
                    f"expected={expected[:16]}... actual={actual[:16]}...",
            skill_id=skill_id,
        )


# ================================================================
# Core DTOs
# ================================================================

@dataclass
class SkillParameter:
    """Parameter schema for a skill (AC-6.20)."""

    name: str
    type: str = "string"   # string | integer | boolean | file | code
    description: str = ""
    required: bool = True
    default: Any = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "description": self.description,
            "required": self.required,
            "default": self.default,
        }

    @classmethod
    def from_dict(cls, d: dict) -> SkillParameter:
        return cls(
            name=d["name"],
            type=d.get("type", "string"),
            description=d.get("description", ""),
            required=d.get("required", True),
            default=d.get("default"),
        )


@dataclass
class SkillDefinition:
    """Definition of a reusable, versioned skill package.

    Supports four skill types (SkillType enum):
      - TOOL:      Uses ``tool_name`` + ``tool_args_template``
      - AGENT:     Uses ``system_prompt_template`` + ``required_tools`` + ``agent_type``
      - COMPOSITE: Uses ``sub_skills`` + ``composition_logic``
      - MEMORY:    Uses ``memory_query_template``
    """

    id: str
    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    skill_type: SkillType = SkillType.AGENT
    author: str = "system"
    tags: list[str] = field(default_factory=list)
    deprecated: bool = False
    # Verification-gated admission: "committed" skills are resolvable and
    # executable; "candidate" skills are registered but excluded from
    # get/search/list/execute until promoted via SkillRegistry.commit().
    # YAMLs written before this field existed load as "committed".
    admission: str = "committed"
    # Operator review metadata is lifecycle state, not signed content.
    reviewer: str = ""
    review_digest: str = ""

    # Parameters
    parameters: list[SkillParameter] = field(default_factory=list)

    # For TOOL skills
    tool_name: str = ""
    tool_args_template: dict = field(default_factory=dict)

    # For AGENT skills
    system_prompt_template: str = ""
    required_tools: list[str] = field(default_factory=list)
    agent_type: str = "reflective"
    model_preference: Optional[str] = None
    max_steps: int = 10

    # For COMPOSITE skills
    sub_skills: list[str] = field(default_factory=list)
    composition_logic: CompositionLogic = CompositionLogic.SEQUENTIAL
    # CONDITIONAL gate: expression evaluated against the current params
    # before each sub-skill; the sub-skill runs only when it is truthy.
    # Evaluated with the same AST allow-list pattern as workflow
    # conditions (names resolve to params; no eval/exec). Empty means
    # "no gate" (all sub-skills run, like SEQUENTIAL).
    condition: str = ""

    # For MEMORY skills
    memory_query_template: str = ""
    memory_importance_threshold: float = 0.5

    # Performance hints
    estimated_tokens: int = 1000
    timeout_sec: int = 60
    cost_category: str = "low"  # low | medium | high

    # Examples for few-shot prompting
    examples: list[dict] = field(default_factory=list)

    # Security: SHA256 hash for code-signed skills (AC-6.18)
    signature: str = ""

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dict."""
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "skill_type": self.skill_type.value if isinstance(self.skill_type, SkillType) else str(self.skill_type),
            "author": self.author,
            "tags": list(self.tags),
            "deprecated": self.deprecated,
            "admission": self.admission,
            "reviewer": self.reviewer,
            "review_digest": self.review_digest,
            "parameters": [p.to_dict() for p in self.parameters],
            "tool_name": self.tool_name,
            "tool_args_template": dict(self.tool_args_template),
            "system_prompt_template": self.system_prompt_template,
            "required_tools": list(self.required_tools),
            "agent_type": self.agent_type,
            "model_preference": self.model_preference,
            "max_steps": self.max_steps,
            "sub_skills": list(self.sub_skills),
            "composition_logic": (
                self.composition_logic.value
                if isinstance(self.composition_logic, CompositionLogic)
                else str(self.composition_logic)
            ),
            "condition": self.condition,
            "memory_query_template": self.memory_query_template,
            "memory_importance_threshold": self.memory_importance_threshold,
            "estimated_tokens": self.estimated_tokens,
            "timeout_sec": self.timeout_sec,
            "cost_category": self.cost_category,
            "examples": list(self.examples),
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, d: dict) -> SkillDefinition:
        """Deserialize from a dict (YAML or JSON)."""
        st = d.get("skill_type", d.get("type", "agent"))
        if isinstance(st, str):
            st = SkillType(st)

        cl = d.get("composition_logic", "sequential")
        if isinstance(cl, str):
            cl = CompositionLogic(cl)

        params_raw = d.get("parameters", [])
        params = [SkillParameter.from_dict(p) if isinstance(p, dict) else p for p in params_raw]

        return cls(
            id=d["id"],
            name=d.get("name", d.get("id", "")),
            version=d.get("version", "1.0.0"),
            description=d.get("description", ""),
            skill_type=st,
            author=d.get("author", "system"),
            tags=d.get("tags", []),
            deprecated=d.get("deprecated", False),
            # Legacy YAMLs (pre-admission) have no field: they are committed.
            admission=d.get("admission", "committed"),
            reviewer=d.get("reviewer", ""),
            review_digest=d.get("review_digest", ""),
            parameters=params,
            tool_name=d.get("tool_name", ""),
            tool_args_template=d.get("tool_args_template", {}),
            system_prompt_template=d.get("system_prompt_template", ""),
            required_tools=d.get("required_tools", []),
            agent_type=d.get("agent_type", "reflective"),
            model_preference=d.get("model_preference"),
            max_steps=d.get("max_steps", 10),
            sub_skills=d.get("sub_skills", []),
            composition_logic=cl,
            condition=d.get("condition", ""),
            memory_query_template=d.get("memory_query_template", ""),
            memory_importance_threshold=d.get("memory_importance_threshold", 0.5),
            estimated_tokens=d.get("estimated_tokens", 1000),
            timeout_sec=d.get("timeout_sec", 60),
            cost_category=d.get("cost_category", "low"),
            examples=d.get("examples", []),
            signature=d.get("signature", ""),
        )

    def compute_signature(self) -> str:
        """Hash immutable content, not review/lifecycle state.

        Promotion, withdrawal, and reviewer attestations therefore do not
        invalidate a signature over the skill's actual executable content.
        """
        d = self.to_dict()
        for key in (
            "signature", "admission", "deprecated", "reviewer",
            "review_digest",
        ):
            d.pop(key, None)
        canonical = json.dumps(d, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def compute_legacy_signature(
        self,
        *,
        admission: Optional[str] = None,
        deprecated: Optional[bool] = None,
        include_admission: bool = True,
    ) -> str:
        """Reproduce pre-hardening digests for safe lifecycle compatibility."""
        d = self.to_dict()
        for key in ("signature", "reviewer", "review_digest"):
            d.pop(key, None)
        if include_admission:
            d["admission"] = self.admission if admission is None else admission
        else:
            d.pop("admission", None)
        d["deprecated"] = self.deprecated if deprecated is None else deprecated
        canonical = json.dumps(d, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class SkillResult:
    """Result of a skill execution (AC-6.19, AC-6.20, AC-6.21)."""

    success: bool = False
    output: Any = None
    error: Optional[str] = None
    skill_id: str = ""
    skill_type: str = ""
    version: str = ""
    sha256: str = ""
    duration_ms: float = 0.0
    sub_results: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "skill_id": self.skill_id,
            "skill_type": self.skill_type,
            "version": self.version,
            "sha256": self.sha256,
            "duration_ms": self.duration_ms,
            "sub_results": dict(self.sub_results),
        }
