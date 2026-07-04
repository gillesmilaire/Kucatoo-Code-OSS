"""
Tool Executor — sandboxed execution with timeout, validation, and serialization.

The executor wraps tool calls with:
  1. Argument validation against the tool's JSON Schema
  2. Timeout enforcement (asyncio.wait_for)
  3. Output serialization to JSON-safe types
  4. Structured error wrapping in ToolExecutionResult

Both sync and async tool functions are supported.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from model_harness.tools.dtos import (
    RateLimitState,
    Tool,
    ToolExecutionError,
    ToolExecutionResult,
    ToolTimeoutError,
    ToolValidationError,
)

logger = logging.getLogger(__name__)

# Type alias: JSON-Schema type string → Python type tuple
_JSON_TYPE_MAP: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (dict,),
    "null": (type(None),),
}


class ToolExecutor:
    """Executes tools with sandboxing, timeouts, and resource limits.

    Args:
        max_workers: Thread-pool size for running sync tools.
        max_memory_mb: Target memory ceiling (informational; Python does not
                       enforce hard memory limits from userland — documented
                       for future OS-level integration).
    """

    def __init__(self, max_workers: int = 4, max_memory_mb: int = 512) -> None:
        self._thread_pool = ThreadPoolExecutor(max_workers=max_workers)
        self._max_memory_mb = max_memory_mb
        self._rate_limits: dict[str, RateLimitState] = {}

    # ──────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────

    async def execute(
        self,
        tool: Tool,
        arguments: dict,
        *,
        confirm: bool = False,
    ) -> ToolExecutionResult:
        """Execute a tool with the given arguments.

        Args:
            tool: The Tool to execute.
            arguments: Keyword arguments for the tool function.
            confirm: If True, overrides the requires_confirmation gate.

        Returns:
            ToolExecutionResult with success status, output, and timing.
        """
        result = ToolExecutionResult(tool_name=tool.spec.name)
        start = time.monotonic()

        try:
            # 1. Confirmation gate
            if tool.requires_confirmation and not confirm:
                result.error = (
                    f"Tool '{tool.spec.name}' requires confirmation. "
                    "Call again with confirm=True."
                )
                result.confirmed = False
                logger.info("Tool '%s' pending confirmation", tool.spec.name)
                return result

            result.confirmed = True

            # 2. Rate-limit check
            self._check_rate_limit(tool)

            # 3. Validate arguments
            self._validate_arguments(tool, arguments)

            # 4. Execute with timeout
            if tool.is_async:
                output = await asyncio.wait_for(
                    tool.fn(**arguments),
                    timeout=tool.timeout_sec,
                )
            else:
                output = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(
                        self._thread_pool,
                        functools.partial(tool.fn, **arguments),
                    ),
                    timeout=tool.timeout_sec,
                )

            # 5. Serialize output
            result.output = self._serialize_output(output)
            result.success = True

            # AC-2.8: Log at DEBUG with truncation
            log_out = str(result.output)
            if len(log_out) > 1000:
                log_out = log_out[:1000] + "...(truncated)"
            logger.debug(
                "Tool '%s' executed: args=%s output=%s",
                tool.spec.name,
                arguments,
                log_out,
            )

        except asyncio.TimeoutError:
            result.error = (
                f"Tool execution timed out after {tool.timeout_sec}s"
            )
            logger.warning("Tool '%s' timed out (%ss)", tool.spec.name, tool.timeout_sec)
        except ToolExecutionError as e:
            result.error = str(e)
        except Exception as e:
            result.error = f"{type(e).__name__}: {e}"
            logger.debug(
                "Tool '%s' raised %s: %s\n%s",
                tool.spec.name,
                type(e).__name__,
                e,
                traceback.format_exc(),
            )

        result.duration_ms = int((time.monotonic() - start) * 1000)
        return result

    # ──────────────────────────────────────────────────────────────
    # Argument Validation (AC-2.6, AC-2.8)
    # ──────────────────────────────────────────────────────────────

    def _validate_arguments(self, tool: Tool, args: dict) -> None:
        """Validate ``args`` against the tool's JSON Schema.

        Checks required fields and performs loose type-checking.
        """
        spec = tool.spec

        # Check required parameters
        for req in spec.required:
            if req not in args:
                raise ToolValidationError(
                    spec.name,
                    f"Missing required argument: '{req}'",
                )

        # Type-check provided arguments
        for key, value in args.items():
            prop = spec.parameters.get(key)
            if prop is None:
                # Unknown argument — allow but warn
                logger.debug("Tool '%s': unknown argument '%s'", spec.name, key)
                continue

            expected = prop.get("type")
            if expected and not self._type_check(value, expected):
                raise ToolValidationError(
                    spec.name,
                    f"Argument '{key}' expected type '{expected}', "
                    f"got '{type(value).__name__}'",
                )

    @staticmethod
    def _type_check(value: Any, expected_type: str) -> bool:
        """Check if a value matches a JSON-Schema type string."""
        py_types = _JSON_TYPE_MAP.get(expected_type)
        if py_types is None:
            return True  # Unknown schema type — skip
        # Special case: bool is subclass of int in Python
        if expected_type == "integer" and isinstance(value, bool):
            return False
        return isinstance(value, py_types)

    # ──────────────────────────────────────────────────────────────
    # Rate Limiting (AC-2.20, AC-2.21)
    # ──────────────────────────────────────────────────────────────

    def _check_rate_limit(self, tool: Tool) -> None:
        """Enforce per-tool rate limits."""
        if tool.rate_limit_rpm <= 0:
            return  # Unlimited

        if tool.spec.name not in self._rate_limits:
            self._rate_limits[tool.spec.name] = RateLimitState(
                limit_rpm=tool.rate_limit_rpm
            )

        allowed, retry_after = self._rate_limits[tool.spec.name].check()
        if not allowed:
            from model_harness.tools.dtos import RateLimitExceededError
            raise RateLimitExceededError(tool.spec.name, retry_after)

    def reset_rate_limit(self, tool_name: str) -> None:
        """Reset the rate-limit window for a tool (for testing)."""
        if tool_name in self._rate_limits:
            self._rate_limits[tool_name].reset()

    # ──────────────────────────────────────────────────────────────
    # Output Serialization
    # ──────────────────────────────────────────────────────────────

    @classmethod
    def _serialize_output(cls, output: Any) -> Any:
        """Convert output to a JSON-serializable structure."""
        if output is None:
            return None
        if isinstance(output, (str, int, float, bool)):
            return output
        if isinstance(output, (list, tuple)):
            return [cls._serialize_output(item) for item in output]
        if isinstance(output, dict):
            return {
                str(k): cls._serialize_output(v) for k, v in output.items()
            }
        # Custom objects → string representation
        return str(output)

    # ──────────────────────────────────────────────────────────────
    # Cleanup
    # ──────────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Shut down the thread pool."""
        self._thread_pool.shutdown(wait=False)
