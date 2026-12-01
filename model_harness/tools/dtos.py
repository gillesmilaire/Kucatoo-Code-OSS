"""
Data Transfer Objects (DTOs) for the Tool System.

This module defines the core data structures used across the
tool registry, executor, handler, and version manager.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional

from model_harness.core.interfaces import HarnessError, ToolDefinition


# ================================================================
# Error Hierarchy
# ================================================================

class ToolError(HarnessError):
    """Base error for tool-system exceptions."""

    def __init__(self, code: str, message: str, tool_name: str = ""):
        self.tool_name = tool_name
        super().__init__(code, message, phase="H2")


class ToolNotFoundError(ToolError):
    """Raised when a tool is not found in the registry."""

    def __init__(self, tool_name: str):
        super().__init__(
            code="TOOL_NOT_FOUND",
            message=f"Tool '{tool_name}' is not registered",
            tool_name=tool_name,
        )


class ToolExecutionError(ToolError):
    """Raised when tool execution fails."""

    def __init__(self, tool_name: str, message: str, original_error: Optional[Exception] = None):
        self.original_error = original_error
        super().__init__(
            code="TOOL_EXECUTION_ERROR",
            message=f"Tool '{tool_name}' failed: {message}",
            tool_name=tool_name,
        )


class ToolTimeoutError(ToolError):
    """Raised when tool execution exceeds the timeout."""

    def __init__(self, tool_name: str, timeout_sec: float):
        super().__init__(
            code="TOOL_TIMEOUT",
            message=f"Tool '{tool_name}' timed out after {timeout_sec}s",
            tool_name=tool_name,
        )


class ToolValidationError(ToolError):
    """Raised when tool arguments fail validation."""

    def __init__(self, tool_name: str, message: str):
        super().__init__(
            code="TOOL_VALIDATION_ERROR",
            message=message,
            tool_name=tool_name,
        )


class PathTraversalError(ToolError):
    """Raised when a file operation attempts to escape the workspace."""

    def __init__(self, tool_name: str, filepath: str):
        super().__init__(
            code="PATH_TRAVERSAL",
            message=f"Path '{filepath}' escapes workspace boundaries",
            tool_name=tool_name,
        )


class RateLimitExceededError(ToolError):
    """Raised when a tool's rate limit is exceeded."""

    def __init__(self, tool_name: str, retry_after_sec: float):
        self.retry_after_sec = retry_after_sec
        super().__init__(
            code="RATE_LIMIT_EXCEEDED",
            message=(
                f"Rate limit exceeded for tool '{tool_name}'. "
                f"Retry after {retry_after_sec:.1f}s"
            ),
            tool_name=tool_name,
        )


class ConfirmationRequiredError(ToolError):
    """Raised when a tool requires confirmation but none was given."""

    def __init__(self, tool_name: str):
        super().__init__(
            code="CONFIRMATION_REQUIRED",
            message=f"Tool '{tool_name}' requires explicit confirmation",
            tool_name=tool_name,
        )


# ================================================================
# Core DTOs
# ================================================================

@dataclass
class ToolSpec:
    """Schema definition for a tool, following OpenAI tool format."""
    name: str
    description: str
    parameters: dict = field(default_factory=dict)  # JSON Schema properties
    required: list[str] = field(default_factory=list)
    # True for tools with no side effects (read_file, list_files,
    # web_search, ask_user). Read-only agent modes (EXPLORE, PLAN) only
    # allow tools flagged read_only.
    read_only: bool = False

    def to_openai_tool(self) -> dict:
        """Convert to OpenAI function-calling format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": list(self.required),
                },
            },
        }


@dataclass
class Tool:
    """A registered tool with metadata and implementation."""
    spec: ToolSpec
    fn: Callable
    version: str = "1.0.0"
    tags: list[str] = field(default_factory=list)
    author: str = "system"
    created_at: datetime = field(default_factory=datetime.now)
    timeout_sec: float = 30.0
    rate_limit_rpm: int = 0
    requires_confirmation: bool = False
    is_async: bool = False

    def to_definition(self) -> ToolDefinition:
        """Convert to the lighter ToolDefinition DTO (for listing/API)."""
        return ToolDefinition(
            name=self.spec.name,
            description=self.spec.description,
            parameters=dict(self.spec.parameters),
            tags=list(self.tags),
            version=self.version,
            requires_confirmation=self.requires_confirmation,
            timeout_sec=self.timeout_sec,
        )


@dataclass
class ToolExecutionResult:
    """Result of a tool execution."""
    tool_name: str
    success: bool = False
    output: Any = None
    error: Optional[str] = None
    duration_ms: int = 0
    confirmed: bool = True
    # Independent production-grant escalation. This is deliberately distinct
    # from ``confirmed``: ordinary confirmation handlers and global auto-
    # approve must never treat a missing production grant as their own gate.
    production_confirmation_required: bool = False
    # Mode-gate escalation signal (Phase 2, 2026-09-03): set when the call
    # was vetoed by the active agent mode's read-only policy. ``blocked_by_mode``
    # is the mode value that blocked it; ``escalation_target`` is the minimal
    # mode that would allow the call (e.g. "plan" when the write would fit in
    # docs/plan, else "write_test"). None/None = no mode gate involved.
    blocked_by_mode: Optional[str] = None
    escalation_target: Optional[str] = None

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "tool_name": self.tool_name,
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "confirmed": self.confirmed,
            "production_confirmation_required": self.production_confirmation_required,
            "blocked_by_mode": self.blocked_by_mode,
            "escalation_target": self.escalation_target,
        }


@dataclass
class RateLimitState:
    """Rate-limit state for a single tool."""
    limit_rpm: int
    window_sec: float = 60.0
    _call_times: list[float] = field(default_factory=list)

    def check(self) -> tuple[bool, float]:
        """Check if a call is allowed.

        Returns:
            (allowed, retry_after_sec)
        """
        now = time.monotonic()
        # Prune old timestamps
        self._call_times = [
            t for t in self._call_times if now - t < self.window_sec
        ]
        if len(self._call_times) >= self.limit_rpm:
            oldest = self._call_times[0]
            retry_after = self.window_sec - (now - oldest)
            return (False, max(0.0, retry_after))
        self._call_times.append(now)
        return (True, 0.0)

    def reset(self) -> None:
        """Reset the rate-limit state."""
        self._call_times.clear()
