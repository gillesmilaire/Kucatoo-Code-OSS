# Module: model_harness.tools
"""
Phase 2: Tool System

Tool registry, schema generation, sandboxed execution, versioning,
and conversation injection for AI-callable tools.

Public API exports for convenience imports::

    from model_harness.tools import (
        Tool, ToolSpec, ToolRegistry, ToolExecutor, ToolCallHandler,
        ToolSystem, ToolVersionManager, generate_tool_spec,
        parse_semver, compare_semver, SANDBOX_ESCAPE_VECTORS,
    )
"""

# ── DTOs / data structures ────────────────────────────────────────
from model_harness.tools.dtos import (
    Tool,
    ToolExecutionResult,
    ToolSpec,
    # Errors
    ToolError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolTimeoutError,
    ToolValidationError,
    PathTraversalError,
    RateLimitExceededError,
    ConfirmationRequiredError,
)

# ── Schema generator ──────────────────────────────────────────────
from model_harness.tools.schema_gen import generate_tool_spec

# ── Registry ──────────────────────────────────────────────────────
from model_harness.tools.registry import ToolRegistry

# ── Executor ──────────────────────────────────────────────────────
from model_harness.tools.executor import ToolExecutor

# ── Handler (conversation injection) ──────────────────────────────
from model_harness.tools.handler import ToolCallHandler

# ── Versioning ────────────────────────────────────────────────────
from model_harness.tools.versioning import (
    ToolVersionManager,
    parse_semver,
    compare_semver,
)

# ── Built-in tools + sandbox vectors ──────────────────────────────
from model_harness.tools.builtin import SANDBOX_ESCAPE_VECTORS

# ── System facade (implements IToolSystem) ────────────────────────
from model_harness.tools.system import ToolSystem

__all__ = [
    # Data structures
    "Tool",
    "ToolSpec",
    "ToolExecutionResult",
    # Errors
    "ToolError",
    "ToolNotFoundError",
    "ToolExecutionError",
    "ToolTimeoutError",
    "ToolValidationError",
    "PathTraversalError",
    "RateLimitExceededError",
    "ConfirmationRequiredError",
    # Schema
    "generate_tool_spec",
    # Registry
    "ToolRegistry",
    # Executor
    "ToolExecutor",
    # Handler
    "ToolCallHandler",
    # Versioning
    "ToolVersionManager",
    "parse_semver",
    "compare_semver",
    # Built-ins
    "SANDBOX_ESCAPE_VECTORS",
    # System facade
    "ToolSystem",
]
