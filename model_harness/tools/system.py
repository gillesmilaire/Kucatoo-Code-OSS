"""
Tool System — the Phase 2 facade that implements IToolSystem.

Composes:
  - ToolRegistry (registration + schema export)
  - ToolExecutor (sandboxed execution)
  - ToolCallHandler (conversation injection)
  - ToolVersionManager (versioning + migration)
  - Built-in tools (read_file, write_file, list_files, web_search, execute_python)
  - Read-only reference tools (list/read/search plus consented website crawl)
  - Ported tools (file ops, editing, git, execution, validation, search —
    see ``model_harness.tools.ported``)

This class plugs into the harness via ``harness.use(ToolSystem())``.
"""

from __future__ import annotations

import logging
import shlex
import functools
from pathlib import Path
from typing import Any, Optional

from model_harness.agents.modes import AgentMode
from model_harness.core.interfaces import IToolSystem, MCPConnection, ToolDefinition
from model_harness.tools.builtin import register_builtin_tools
from model_harness.tools.dtos import Tool, ToolExecutionResult, ToolNotFoundError
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.handler import ToolCallHandler
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.versioning import ToolVersionManager

logger = logging.getLogger(__name__)


def reference_list(reference_id: str, path: str = "") -> str:
    """List bounded content in an enabled, in-scope read-only reference."""
    import json

    from model_harness import references
    from model_harness.tools.ported import common as ported_common

    result = references.list_content(
        reference_id, path=path,
        active_workspace=ported_common.get_workspace_root())
    return json.dumps(result, ensure_ascii=False, default=str)


def reference_read(
    reference_id: str,
    path: Optional[str] = None,
    url: Optional[str] = None,
) -> str:
    """Read one bounded file or URL from a reference without re-rooting."""
    import json

    from model_harness import references
    from model_harness.tools.ported import common as ported_common

    result = references.read_content(
        reference_id, path=path, url=url,
        active_workspace=ported_common.get_workspace_root())
    return json.dumps(result, ensure_ascii=False, default=str)


def reference_search(
    reference_id: str, query: str, path: str = ""
) -> str:
    """Search an enabled reference using its bounded literal-text search."""
    import json

    from model_harness import references
    from model_harness.tools.ported import common as ported_common

    result = references.search_content(
        reference_id, query=query, path=path,
        active_workspace=ported_common.get_workspace_root())
    return json.dumps(result, ensure_ascii=False, default=str)


def reference_crawl(
    reference_id: str, max_pages: int = 10, max_depth: int = 2,
) -> str:
    """Check robots, obtain human consent, then crawl a bounded web reference."""
    import json

    from model_harness import references
    from model_harness.tools.ported import common as ported_common

    result = references.crawl_content(
        reference_id, active_workspace=ported_common.get_workspace_root(),
        max_pages=max_pages, max_depth=max_depth)
    return json.dumps(result, ensure_ascii=False, default=str)


def register_reference_tools(
        registry: ToolRegistry, *, extra_tags: Optional[list[str]] = None,
        provenance_hook: Optional[Any] = None,
        catalog_only: bool = False) -> None:
    """Register read-only references, optionally catalog-bound and provenance-first.

    The ordinary registration path is unchanged.  With a production provenance
    hook, the hook must commit before the serialized content is returned.
    """
    tags = ["references", *(extra_tags or [])]

    def instrument(fn: Any, action: str) -> Any:
        if provenance_hook is None and not catalog_only:
            return fn

        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            from model_harness import references

            reference_id = kwargs.get("reference_id")
            if reference_id is None and args:
                reference_id = args[0]
            projection = references.catalog_projection(
                str(reference_id or ""), reviewed_only=catalog_only)
            result = fn(*args, **kwargs)
            if provenance_hook is not None:
                provenance_hook({
                    **projection, "action": action,
                    "operation": fn.__name__, "outcome": "success",
                })
            return result

        return guarded

    for name, fn, action, description in (
        (reference_list.__name__, reference_list, "list",
         "List files or pages in an enabled, in-scope read-only reference."),
        (reference_read.__name__, reference_read, "read",
         "Read a bounded file or URL from an enabled reference; never writes."),
        (reference_search.__name__, reference_search, "search",
         "Search bounded reference content with literal text."),
        (reference_crawl.__name__, reference_crawl, "crawl",
         "Check robots.txt and obtain human consent before a bounded website crawl."),
    ):
        registry.register(
            instrument(fn, action), name=name, description=description, tags=tags,
            timeout_sec=120.0 if name == reference_crawl.__name__ else 30.0,
            requires_confirmation=False, read_only=True)


# Backwards-compatible private name used by the ordinary ToolSystem.
_register_reference_tools = register_reference_tools


class ToolSystem(IToolSystem):
    """Phase 2 Tool System facade.

    Implements the IToolSystem protocol, composing the registry,
    executor, handler, and version manager into a single interface
    that plugs into ModelHarness. An optional ``policy_hook`` (e.g. from
    ``model_harness.guards.make_tool_policy_hook``) is forwarded to the
    executor to veto non-compliant tool calls.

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
        register_ported: Optional[bool] = None,
        policy_hook: Optional[Any] = None,
    ) -> None:
        self.registry = ToolRegistry()
        self.executor = ToolExecutor(
            max_workers=max_workers,
            max_memory_mb=max_memory_mb,
            policy_hook=policy_hook,
        )
        self.handler = ToolCallHandler(self.registry, self.executor)
        self.version_manager = ToolVersionManager(self.registry)

        if register_builtins:
            register_builtin_tools(self.registry, workspace_root=workspace_root)
            _register_reference_tools(self.registry)
        # register_ported defaults to follow register_builtins: callers who
        # ask for a bare registry (register_builtins=False) get no
        # pre-registered tools at all unless they opt in explicitly.
        if register_ported is None:
            register_ported = register_builtins
        if register_ported:
            from model_harness.tools.ported import register_ported_tools
            register_ported_tools(self.registry, workspace_root=workspace_root)

        logger.info("ToolSystem initialized with %d tools", len(self.registry))

        # Connected MCP clients, keyed by server name (see
        # connect_mcp_server / connect_mcp_servers below).
        self._mcp_clients: dict[str, Any] = {}

    # ───────────────────────────────────────────────────────────────────
    # IToolSystem protocol implementation
    # ───────────────────────────────────────────────────────────────────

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
        read_only: bool = False,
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
            read_only=read_only,
        )

    def list_tools(
        self, tags: Optional[list[str]] = None,
        allowed_tools: Optional[Any] = None,
    ) -> list[ToolDefinition]:
        """List registered tools, optionally filtered by tags and exact names."""
        tools = self.registry.list_tools(tags)
        if allowed_tools is None:
            return tools
        allowed = frozenset(allowed_tools)
        return [tool for tool in tools if tool.name in allowed]

    def get_openai_tools(
        self, tags: Optional[list[str]] = None,
        allowed_tools: Optional[Any] = None,
    ) -> list[dict]:
        """Return OpenAI schemas filtered by an optional exact allowlist."""
        tools = self.registry.openai_tools(tags)
        if allowed_tools is None:
            return tools
        allowed = frozenset(allowed_tools)
        return [
            tool for tool in tools
            if tool.get("function", {}).get("name") in allowed
        ]

    async def execute_tool(
        self,
        name: str,
        *,
        confirm: bool = False,
        mode: Optional[AgentMode] = None,
        allowed_tools: Optional[Any] = None,
        production: bool = False,
        production_grant: Optional[str] = None,
        principal: str = "",
        session_id: Optional[str] = None,
        run_id: str = "",
        **kwargs: Any,
    ) -> ToolExecutionResult:
        """Execute a registered tool, enforcing optional exact capabilities."""
        tool = self.registry.get(name)
        if not tool:
            raise ToolNotFoundError(name)
        if allowed_tools is not None and name not in frozenset(allowed_tools):
            return ToolExecutionResult(
                tool_name=name,
                success=False,
                error=f"Tool '{name}' is not allowed for this run",
            )

        return await self.executor.execute(
            tool, kwargs, confirm=confirm, mode=mode,
            production=production, production_grant=production_grant,
            principal=principal, session_id=session_id, run_id=run_id,
        )

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """Connect to an MCP server and bridge its tools into the registry.

        Spawns the server (stdio transport), runs the MCP handshake,
        discovers tools via ``tools/list``, and registers each one as a
        proxied tool named ``"{server}__{tool}"`` whose execution is
        forwarded via ``tools/call`` (see model_harness/mcp/).

        Fail-open (project convention): a missing/crashed server logs a
        warning and returns without raising. Only the stdio transport is
        implemented; SSE/HTTP connections are logged and skipped.

        ``connection.command`` is split shell-style into command + args
        (the legacy MCPConnection DTO has no separate args field; the
        YAML ``mcp_servers:`` path via connect_mcp_servers() keeps them
        separate and is preferred).
        """
        transport = (
            connection.transport.value
            if hasattr(connection.transport, "value")
            else str(connection.transport)
        )
        if transport != "stdio":
            logger.warning(
                "MCP connect '%s': transport %r not implemented yet "
                "(stdio only) — skipping",
                connection.name, transport,
            )
            return

        from model_harness.core.config import MCPServerConfig
        from model_harness.mcp.bridge import connect_and_register

        parts = shlex.split(connection.command or "")
        if not parts:
            logger.warning(
                "MCP connect '%s': empty command — skipping", connection.name,
            )
            return

        server = MCPServerConfig(
            name=connection.name,
            command=parts[0],
            args=parts[1:],
            timeout_sec=connection.timeout_sec,
        )
        result = await connect_and_register(self.registry, server)
        if result.connected and result.client is not None:
            self._mcp_clients[connection.name] = result.client

    async def connect_mcp_servers(self, config: Any = None) -> list[Any]:
        """Connect all configured MCP servers (HarnessConfig + env).

        Bridges every enabled entry of ``config.mcp_servers`` plus any
        servers defined in the ``HARNESS_MCP_SERVERS`` env var (JSON
        array) into this tool registry. Each server is fail-open —
        one bad server never blocks the others.

        Args:
            config: HarnessConfig (or any object with ``mcp_servers``).
                    None means "env var only".

        Returns:
            List of MCPBridgeResult (connected flags, tool names, errors).
        """
        from model_harness.mcp.bridge import (
            connect_and_register,
            load_mcp_servers_from_env,
        )

        servers = list(getattr(config, "mcp_servers", None) or [])
        servers.extend(load_mcp_servers_from_env())

        results = []
        for server in servers:
            result = await connect_and_register(self.registry, server)
            results.append(result)
            if result.connected and result.client is not None:
                self._mcp_clients[result.server_name] = result.client
        return results

    async def close_mcp_servers(self) -> None:
        """Shut down all connected MCP servers. Never raises."""
        for name, client in list(self._mcp_clients.items()):
            try:
                await client.close()
            except Exception as exc:
                logger.debug("MCP server '%s' close error: %s", name, exc)
        self._mcp_clients.clear()

    # ───────────────────────────────────────────────────────────────────
    # Convenience aliases / shortcuts
    # ───────────────────────────────────────────────────────────────────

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
        allowed_tools: Optional[Any] = None,
    ) -> list[dict]:
        """Delegate to ToolCallHandler with an optional exact allowlist."""
        return await self.handler.handle_tool_calls(
            tool_calls, conversation, confirm_all=confirm_all,
            allowed_tools=allowed_tools,
        )
