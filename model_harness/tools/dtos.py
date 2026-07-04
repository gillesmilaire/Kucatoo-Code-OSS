"""
Data Transfer Objects for the Tool System (Phase 2).

These are the internal data structures used by the registry, executor,
handler, and versioning components. They are distinct from the public
ToolDefinition in interfaces.py, which is the cross-module DTO.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional


# ================================================================
# Exceptions
# ================================================================

class ToolError(Exception):
    """Base exception for tool-system errors."""

    def __init__(self, tool_name: str, message: str, code: str = "TOOL_ERROR"):
        self.tool_name = tool_name
        self.code = code
        super().__init__(f"[{code}] {tool_name}: {message}")


class ToolNotFoundError(ToolError):
    """Raised when a requested tool does not exist."""

    def __init__(self, tool_name: str):
        super().__init__(tool_name, f"Tool '{tool_name}' is not registered.", "TOOL_NOT_FOUND")


class ToolTimeoutError(ToolError):
    """Raised when a tool exceeds its timeout."""

    def __init__(self, tool_name: str, timeout_sec: float):
        self.timeout_sec = timeout_sec
        super().__init__(
            tool_name,
            f"Execution timed out after {timeout_sec}s.",
            "TOOL_TIMEOUT",
        )


class ToolExecutionError(ToolError):
    """Wraps an exception raised during tool execution."""

    def __init__(self, tool_name: str, message: str, original: Optional[Exception] = None):
        self.original = original
        super().__init__(tool_name, message, "TOOL_EXECUTION_ERROR")


class ToolValidationError(ToolError):
    """Raised when arguments fail schema validation."""

    def __init__(self, tool_name: str, message: str):
        super().__init__(tool_name, message, "TOOL_VALIDATION_ERROR")


class PathTraversalError(ToolError):
    """Raised when a path escapes the workspace root."""

    def __init__(self, tool_name: str, path: str):
        super().__init__(
            tool_name,
            f"Path '{path}' escapes the workspace root (path traversal blocked).",
            "PATH_TRAVERSAL",
        )


class RateLimitExceededError(ToolError):
    """Raised when a tool exceeds its rate limit."""

    def __init__(self, tool_name: str, retry_after_sec: float):
        self.retry_after_sec = retry_after_sec
        super().__init__(
            tool_name,
            f"Rate limit exceeded. Retry after {retry_after_sec:.0f}s.",
            "RATE_LIMIT_EXCEEDED",
        )


class ConfirmationRequiredError(ToolError):
    """Raised when a tool requires confirmation before execution."""

    def __init__(self, tool_name: str):
        super().__init__(
            tool_name,
            "Tool requires confirmation. Call execute_tool again with confirm=True.",
            "CONFIRMATION_REQUIRED",
        )


# ================================================================
# Tool Spec & Tool
# ================================================================

@dataclass
class ToolSpec:
    """JSON-Schema-compatible specification for a tool.

    Follows the OpenAI tool format: the ``parameters`` field is a dict
    of ``property_name → JSON Schema fragment`` and ``required`` lists
    the mandatory parameter names.
    """
    name: str
    description: str
    parameters: dict[str, dict] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)

    def to_openai_tool(self) -> dict:
        """Convert to the OpenAI function-calling tool dict."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": dict(self.parameters),
                    "required": list(self.required),
                },
            },
        }


@dataclass
class Tool:
    """A registered tool with metadata, schema, and implementation."""
    spec: ToolSpec
    fn: Callable[..., Any]
    version: str = "1.0.0"
    tags: list[str] = field(default_factory=list)
    author: str = "system"
    created_at: datetime = field(default_factory=datetime.now)
    timeout_sec: float = 30.0
    rate_limit_rpm: int = 0          # 0 = unlimited
    requires_confirmation: bool = False
    is_async: bool = False

    def to_definition(self) -> "ToolDefinition":
        """Convert to the public ToolDefinition DTO from interfaces.py."""
        from model_harness.core.interfaces import ToolDefinition
        return ToolDefinition(
            name=self.spec.name,
            description=self.spec.description,
            parameters=self.spec.parameters,
            tags=list(self.tags),
            version=self.version,
            requires_confirmation=self.requires_confirmation,
            timeout_sec=self.timeout_sec,
        )


# ================================================================
# Execution Result
# ================================================================

@dataclass
class ToolExecutionResult:
    """Structured result returned by the executor."""
    tool_name: str
    success: bool = False
    output: Any = None
    error: Optional[str] = None
    duration_ms: int = 0
    confirmed: bool = False

    def to_dict(self) -> dict:
        return {
            "tool_name": self.tool_name,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "confirmed": self.confirmed,
        }


# ================================================================
# Rate Limit State (in-memory token-bucket)
# ================================================================

@dataclass
class RateLimitState:
    """Simple sliding-window rate-limit tracker."""
    limit_rpm: int
    window_sec: float = 60.0
    _calls: list[float] = field(default_factory=list)

    def check(self, now: Optional[float] = None) -> tuple[bool, float]:
        """Return (allowed, retry_after_sec)."""
        now = now or time.monotonic()
        # Evict expired entries
        self._calls = [t for t in self._calls if now - t < self.window_sec]
        if len(self._calls) >= self.limit_rpm:
            oldest = self._calls[0]
            retry_after = self.window_sec - (now - oldest)
            return False, max(retry_after, 0.0)
        self._calls.append(now)
        return True, 0.0

    def reset(self) -> None:
        """Clear all recorded calls (used for testing)."""
        self._calls.clear()
