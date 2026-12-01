"""
Phase 6: Skills Library (H6)

Composable, versioned skill packages for the Model Harness.

Skill Types:
  - TOOL:      Wraps a Phase 2 tool
  - AGENT:     Spawns a Phase 3 agent with a prompt + tool set
  - COMPOSITE: Chains multiple sub-skills (sequential or parallel)
  - MEMORY:    Queries Phase 4 MemoryManager for pattern recall

Public API::

    from model_harness.skills import (
        SkillLibrary,
        SkillRegistry,
        SkillExecutor,
        SkillDefinition,
        SkillParameter,
        SkillType,
        SkillResult,
        CompositionLogic,
        register_builtin_skills,
    )

    lib = SkillLibrary(harness=harness, tool_system=ts, agent_framework=af)
    harness.use(lib)

    result = await lib.execute_skill("code_review", {"filepath": "app.py"})
"""

# ── DTOs / data structures ──────────────────────────────────────────
from model_harness.skills.dtos import (
    CircularDependencyError,
    CompositionDepthExceededError,
    CompositionLogic,
    SkillDefinition,
    SkillError,
    SkillExecutionError,
    SkillNotFoundError,
    SkillParameter,
    SkillResult,
    SkillSignatureError,
    SkillTimeoutError,
    SkillType,
    SkillValidationError,
)

# ── Registry ────────────────────────────────────────────────────────
from model_harness.skills.registry import SkillRegistry
from model_harness.skills.policy import SkillCallerContext, SkillExecutionPolicy

# ── Executor ────────────────────────────────────────────────────────
from model_harness.skills.executor import SkillExecutor

# ── Catalog ─────────────────────────────────────────────────────────
from model_harness.skills.catalog import register_builtin_skills

# ── System facade (implements ISkillLibrary) ────────────────────────
from model_harness.skills.system import SkillLibrary

__all__ = [
    # Data structures
    "SkillDefinition",
    "SkillParameter",
    "SkillType",
    "SkillResult",
    "CompositionLogic",
    # Errors
    "SkillError",
    "SkillNotFoundError",
    "SkillValidationError",
    "SkillExecutionError",
    "SkillTimeoutError",
    "CompositionDepthExceededError",
    "CircularDependencyError",
    "SkillSignatureError",
    # Registry
    "SkillRegistry",
    "SkillCallerContext",
    "SkillExecutionPolicy",
    # Executor
    "SkillExecutor",
    # Catalog
    "register_builtin_skills",
    # System facade
    "SkillLibrary",
]
