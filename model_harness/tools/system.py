"""
Tool System — the Phase 2 facade that implements IToolSystem.

Composes:
  - ToolRegistry (registration + schema export)
  - ToolExecutor (sandboxed execution)
  - ToolCallHandler (conversation injection)
  - ToolVersionManager (versioning + migration)
  - Built-in tools (read_file, write_file, list_files, web_search, execute_python)

This class plugs into the harness via ``harness.use(ToolSystem())``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from model_harness.core.interfaces import IToolSystem, MCPConnection, ToolDefinition
from model_harness.tools.builtin import register_builtin_tools
from model_harness.tools.dtos import (
    ConfirmationRequiredError,
    RateLimitExceededError,
    Tool,
    ToolExecutionError,
    ToolExecutionResult,
    ToolNotFoundError,
    ToolTimeoutError,
    ToolValidationError,
)
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.handler import ToolCallHandler
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.versioning import ToolVersionManager

logger = logging.getLogger(__name__)


class ToolSystem(IToolSystem):
    """Phase 2 Tool System facade.

    Implements the IToolSystem protocol, composing the registry,
    executor, handler, and version manager into a single interface
    that plugs into ModelHarness.

    Usage::

        ts = ToolSystem()
        harness.use(ts)

        # Register custom tools
        @ts.register(tags=["custom"])
        def my_tool(x: str) -> str:
            '''Echo input.'''
            return x

        # Execute
        result = await ts.execute_tool("my_tool", x="hello")
    """

    def __init__(
        self,
        *,
        workspace_root: Optional[Path] = None,
        max_workers: int = 4,
        max_memory_mb: int = 512,
        register_builtins: bool = True,
    ) -> None:
        self.registry = ToolRegistry()
        self.executor = ToolExecutor(
            max_workers=max_workers, max_memory_mb=max_memory_mb
        )
        self.handler = ToolCallHandler(self.registry, self.executor)
        self.version_manager = ToolVersionManager(self.registry)

        if register_builtins:
            register_builtin_tools(self.registry, workspace_root=workspace_root)

        logger.info("ToolSystem initialized with %d tools", len(self.registry))

    # ──────────────────────────────────────────────────────────────
    # IToolSystem protocol implementation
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

            @ts.register_tool(tags=["io"])
            def my_tool(data: str) -> str:
                ...

        Or directly::

            ts.register_tool(my_func, name="custom")
        """
        return self.registry.register(
            fn=func,
            name=name,
            description=description if description else None,
            tags=tags,
            version=version,
            timeout_sec=timeout_sec,
            requires_confirmation=requires_confirmation,
        )

    def list_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[ToolDefinition]:
        """List all registered tools, optionally filtered by tags."""
        return self.registry.list_tools(tags)

    def get_openai_tools(
        self, tags: Optional[list[str]] = None
    ) -> list[dict]:
        """Return tools in OpenAI function-calling format."""
        return self.registry.openai_tools(tags)

    async def execute_tool(
        self, name: str, **kwargs: Any
    ) -> ToolExecutionResult:
        """Execute a registered tool by name.

        Args:
            name: Tool name.
            **kwargs: Arguments passed to the tool function.
                Pass ``confirm=True`` to auto-confirm tools requiring
                confirmation.

        Returns:
            ToolExecutionResult with output or error details.
        """
        # Extract special kwargs
        confirm = kwargs.pop("confirm", False)

        tool = self.registry.get(name)
        if not tool:
            raise ToolNotFoundError(name)

        return await self.executor.execute(tool, kwargs, confirm=confirm)

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """Connect to an MCP server for remote tool discovery.

        Note: Full MCP client support is planned for a later phase.
        Currently logs the connection attempt.
        """
        logger.info(
            "MCP connect requested: %s (transport=%s) — "
            "full MCP client support pending",
            connection.name,
            connection.transport.value
            if hasattr(connection.transport, "value")
            else connection.transport,
        )

    # ──────────────────────────────────────────────────────────────
    # Convenience aliases / shortcuts
    # ──────────────────────────────────────────────────────────────

    @property
    def register(self):
        """Alias for register_tool (decorator-friendly)."""
        return self.register_tool

    @property
    def tools(self) -> list[str]:
        """Return all registered tool names."""
        return self.registry.tool_names()

    def get_tool(
        self, name: str, version: Optional[str] = None
    ) -> Optional[Tool]:
        """Direct registry access."""
        return self.registry.get(name, version)

    async def handle_tool_calls(
        self,
        tool_calls: list[dict],
        conversation: list[dict],
        *,
        confirm_all: bool = False,
    ) -> list[dict]:
        """Delegate to ToolCallHandler."""
        return await self.handler.handle_tool_calls(
            tool_calls, conversation, confirm_all=confirm_all
        )

    def shutdown(self) -> None:
        """Release executor resources."""
        self.executor.shutdown()
        logger.info("ToolSystem shut down.")
