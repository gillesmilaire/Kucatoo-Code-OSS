"""
Phase 2: Tool System

Tool registry, schema generation, sandboxed execution, versioning,
and conversation injection for AI-callable tools.
"""

from model_harness.tools.dtos import (
    Tool,
    ToolError,
    ToolExecutionError,
    ToolExecutionResult,
    ToolNotFoundError,
    ToolSpec,
    ToolTimeoutError,
    ToolValidationError,
    PathTraversalError,
    RateLimitExceededError,
    ConfirmationRequiredError,
)
from model_harness.tools.schema_gen import generate_tool_spec
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.handler import ToolCallHandler
from model_harness.tools.versioning import (
    ToolVersionManager,
    parse_semver,
    compare_semver,
)
from model_harness.tools.builtin import register_builtin_tools, SANDBOX_ESCAPE_VECTORS
from model_harness.tools.system import ToolSystem

__all__ = [
    "Tool",
    "ToolSpec",
    "ToolError",
    "ToolExecutionError",
    "ToolExecutionResult",
    "ToolNotFoundError",
    "ToolTimeoutError",
    "ToolValidationError",
    "PathTraversalError",
    "RateLimitExceededError",
    "ConfirmationRequiredError",
    "generate_tool_spec",
    "ToolRegistry",
    "ToolExecutor",
    "ToolCallHandler",
    "ToolVersionManager",
    "parse_semver",
    "compare_semver",
    "register_builtin_tools",
    "SANDBOX_ESCAPE_VECTORS",
    "ToolSystem",
]
