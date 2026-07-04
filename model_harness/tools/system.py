"""
Tool System — main facade implementing the IToolSystem protocol.

This is the module that plugs into the ModelHarness via ``harness.use(tool_system)``.
It composes the registry, executor, handler, and version manager into a
single cohesive interface.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.core.interfaces import (
    IToolSystem,
    MCPConnection,
    ToolDefinition,
)
from model_harness.tools.builtin import register_builtin_tools
from model_harness.tools.dtos import (
    RateLimitExceededError,
    Tool,
    ToolNotFoundError,
)
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.handler import ToolCallHandler
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.versioning import ToolVersionManager

logger = logging.getLogger(__name__)


class ToolSystem:
    """IToolSystem implementation for Phase 2.

    Composes:
      - ``ToolRegistry``      — tool registration and lookup
      - ``ToolExecutor``      — sandboxed execution
      - ``ToolCallHandler``   — conversation injection lifecycle
      - ``ToolVersionManager``— versioning and migrations

    Args:
        max_workers: Thread-pool size for sync tool execution.
        max_memory_mb: Target memory ceiling (informational).
        register_builtins: If True (default), registers read_file, write_file,
                           list_files, and execute_python.
    """

    def __init__(
        self,
        max_workers: int = 4,
        max_memory_mb: int = 512,
        register_builtins: bool = True,
    ) -> None:
        self.registry = ToolRegistry()
        self.executor = ToolExecutor(
            max_workers=max_workers, max_memory_mb=max_memory_mb
        )
        self.handler = ToolCallHandler(self.registry, self.executor)
        self.versioning = ToolVersionManager(self.registry)

        if register_builtins:
            register_builtin_tools(self.registry)
            logger.info("Built-in tools registered: %s", self.registry.tool_names())

    # ──────────────────────────────────────────────────────────────
    # IToolSystem protocol methods
    # ──────────────────────────────────────────────────────────────

    def register_tool(
        self,
        func: Any = None,
        *,
        name: Optional[str] = None,
        description: str = "",
        tags: Optional[list[str]] = None,
        version: str = "1.0.0",
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ) -> Any:
        """Register a function as an AI-callable tool.

        Can be used as a decorator::

            ts = ToolSystem()

            @ts.register_tool(name="greet", tags=["demo"])
            def greet(name: str) -> str:
                '''Greet someone.'''
                return f"Hello, {name}!"

        Or called directly::

            ts.register_tool(my_func, name="custom")
        """
        return self.registry.register(
            func,
            name=name,
            description=description or None,
            version=version,
            tags=tags,
            timeout_sec=timeout_sec,
            requires_confirmation=requires_confirmation,
        )

    def list_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[ToolDefinition]:
        """List all registered tools, optionally filtered by tag."""
        return self.registry.list_tools(tags)

    def get_openai_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[dict]:
        """Return tools in OpenAI function-calling format."""
        return self.registry.openai_tools(tags)

    async def execute_tool(
        self, name: str, confirm: bool = False, **kwargs: Any
    ) -> Any:
        """Execute a registered tool by name.

        Args:
            name: The tool name.
            confirm: Pass True to auto-confirm tools that require it.
            **kwargs: Arguments for the tool function.

        Returns:
            The tool's output (serialized to JSON-safe types).

        Raises:
            ToolNotFoundError: If the tool is not registered.
            ToolTimeoutError: If the tool exceeds its timeout.
            RateLimitExceededError: If the rate limit is exceeded.
        """
        tool = self.registry.get_required(name)
        result = await self.executor.execute(tool, kwargs, confirm=confirm)
        if not result.success:
            logger.warning("Tool '%s' failed: %s", name, result.error)
        return result

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """Connect to an MCP server for remote tool discovery.

        Phase 2 stub — MCP client integration is deferred to Phase 6/7.
        """
        logger.info(
            "MCP connection '%s' requested (transport=%s). "
            "MCP client integration deferred to Phase 6/7.",
            connection.name,
            connection.transport,
        )

    # ──────────────────────────────────────────────────────────────
    # Convenience: expose handler for Phase 3 (Agent Framework)
    # ──────────────────────────────────────────────────────────────

    async def handle_tool_calls(
        self,
        tool_calls: list[dict],
        conversation: list[dict],
        *,
        confirm_all: bool = False,
    ) -> list[dict]:
        """Process model tool calls and inject results into conversation.

        This delegates to the ToolCallHandler and is the primary entry point
        for the Phase 3 Agent Framework (AC-2.22).
        """
        return await self.handler.handle_tool_calls(
            tool_calls, conversation, confirm_all=confirm_all
        )

    # ──────────────────────────────────────────────────────────────
    # Shutdown
    # ──────────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Release thread-pool resources."""
        self.executor.shutdown()
        logger.info("ToolSystem shutdown complete.")
