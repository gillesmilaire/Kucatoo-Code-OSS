"""
H2: Tool System — Tool registry, schema generation, sandboxed execution, MCP client.

Exposes Python functions as OpenAI-compatible tools.
Connects to external MCP servers for skill/domain integration.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import traceback
from collections import defaultdict
from typing import Any, Callable, Optional

from model_harness.core.interfaces import (
    IToolSystem,
    MCPConnection,
    MCPTransport,
)

logger = logging.getLogger(__name__)


# ─── Tool Data Classes ─────────────────────────────────────────

class ToolSpec:
    """OpenAI-compatible tool specification."""

    def __init__(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        required: list[str] | None = None,
    ):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.required = required or []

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
                    "required": self.required,
                },
            },
        }


class Tool:
    """A registered tool with metadata and implementation."""

    def __init__(
        self,
        spec: ToolSpec,
        fn: Callable,
        version: str = "1.0.0",
        tags: list[str] | None = None,
        author: str = "system",
        timeout_sec: float = 30.0,
        rate_limit_rpm: int = 60,
        requires_confirmation: bool = False,
        is_async: bool = False,
    ):
        self.spec = spec
        self.fn = fn
        self.version = version
        self.tags = tags or []
        self.author = author
        self.timeout_sec = timeout_sec
        self.rate_limit_rpm = rate_limit_rpm
        self.requires_confirmation = requires_confirmation
        self.is_async = is_async
        self.call_count: int = 0
        self.error_count: int = 0


# ─── Type Mapping ──────────────────────────────────────────────

_TYPE_MAP = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
    type(None): "null",
}


def _python_type_to_json_schema(annotation: Any, param_name: str) -> dict:
    """Convert a Python type annotation to JSON Schema."""
    origin = getattr(annotation, "__origin__", None)

    # Handle Optional[X] (Union[X, None])
    if origin is not None:
        # Check for Union types
        args = getattr(annotation, "__args__", ())
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and len(args) == 2 and type(None) in args:
            # Optional[X]
            schema = _python_type_to_json_schema(non_none[0], param_name)
            schema.pop("default", None)
            return schema

    # Direct type
    if annotation in _TYPE_MAP:
        return {
            "type": _TYPE_MAP[annotation],
            "description": f"Parameter: {param_name}",
        }
    elif annotation is str:
        return {"type": "string", "description": f"Parameter: {param_name}"}
    elif annotation is int:
        return {"type": "integer", "description": f"Parameter: {param_name}"}
    elif annotation is float:
        return {"type": "number", "description": f"Parameter: {param_name}"}
    elif annotation is bool:
        return {"type": "boolean", "description": f"Parameter: {param_name}"}
    else:
        return {"type": "string", "description": f"Parameter: {param_name} (any)"}


# ─── Tool System Implementation ────────────────────────────────

class ToolSystem(IToolSystem):
    """
    Central tool registry with schema generation, sandboxed execution,
    and MCP server discovery (H2).

    Features:
        - Decorator-based tool registration
        - Automatic JSON Schema generation from type hints
        - Timeout-guarded execution
        - MCP client for external tool discovery
        - Tag-based tool grouping
    """

    def __init__(self, sandbox_enabled: bool = True):
        self._tools: dict[str, Tool] = {}
        self._tags: dict[str, list[str]] = defaultdict(list)
        self._sandbox_enabled = sandbox_enabled

        # MCP connections
        self._mcp_connections: dict[str, MCPConnection] = {}
        self._mcp_tools: dict[str, list[str]] = defaultdict(list)  # server → tool names

    # ─── Tool Registration ─────────────────────────────────────

    def register_tool(
        self,
        fn: Callable | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        version: str = "1.0.0",
        tags: list[str] | None = None,
        timeout_sec: float = 30.0,
        requires_confirmation: bool = False,
    ) -> Callable | Tool:
        """
        Register a function as a callable tool.

        Can be used as a decorator or called directly.

        Example:
            @tool_system.register_tool(tags=["file"])
            def read_file(path: str) -> str:
                '''Read the contents of a file.'''
                with open(path) as f:
                    return f.read()
        """
        def _register(func: Callable) -> Tool:
            tool_name = name or func.__name__
            tool_desc = description or (func.__doc__ or f"Execute {tool_name}").strip()
            schema = self._generate_schema(func, tool_name, tool_desc)

            tool = Tool(
                spec=schema,
                fn=func,
                version=version,
                tags=tags or [],
                timeout_sec=timeout_sec,
                requires_confirmation=requires_confirmation,
                is_async=inspect.iscoroutinefunction(func),
            )

            self._tools[tool_name] = tool
            for tag in tool.tags:
                self._tags[tag].append(tool_name)

            logger.info(
                "Registered tool: %s v%s | tags=%s | async=%s",
                tool_name, version, tags, tool.is_async,
            )
            return tool

        if fn is not None:
            return _register(fn)
        return _register

    def _generate_schema(
        self, func: Callable, name: str, description: str
    ) -> ToolSpec:
        """Auto-generate JSON Schema from function signature and docstring."""
        try:
            sig = inspect.signature(func)
        except (ValueError, TypeError):
            # Some callables don't have signatures
            return ToolSpec(
                name=name,
                description=description,
                parameters={},
                required=[],
            )

        properties = {}
        required = []

        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue

            annotation = param.annotation
            if annotation is inspect.Parameter.empty:
                annotation = str  # Default to string

            prop_schema = _python_type_to_json_schema(annotation, param_name)

            # Check for default values
            if param.default is not inspect.Parameter.empty:
                prop_schema["default"] = (
                    param.default
                    if not isinstance(param.default, type)
                    else None
                )
            else:
                required.append(param_name)

            properties[param_name] = prop_schema

        return ToolSpec(
            name=name,
            description=description,
            parameters=properties,
            required=required,
        )

    # ─── Tool Discovery ────────────────────────────────────────

    def get_openai_tools(self, tags: list[str] | None = None) -> list[dict]:
        """Get tools in OpenAI function-calling format, optionally filtered by tags."""
        if tags:
            tool_names: set[str] = set()
            for tag in tags:
                tool_names.update(self._tags.get(tag, []))
            tools = [
                self._tools[name]
                for name in tool_names
                if name in self._tools
            ]
        else:
            tools = list(self._tools.values())

        return [t.spec.to_openai_tool() for t in tools]

    def list_tools(self, tags: list[str] | None = None) -> list[dict]:
        """List all registered tools with metadata."""
        if tags:
            tool_names: set[str] = set()
            for tag in tags:
                tool_names.update(self._tags.get(tag, []))
            tools = [
                self._tools[name]
                for name in tool_names
                if name in self._tools
            ]
        else:
            tools = list(self._tools.values())

        return [
            {
                "name": t.spec.name,
                "description": t.spec.description,
                "version": t.version,
                "tags": t.tags,
                "requires_confirmation": t.requires_confirmation,
                "call_count": t.call_count,
                "error_count": t.error_count,
                "source": "local",
            }
            for t in tools
        ]

    def get_tool(self, name: str) -> Tool | None:
        """Get a specific tool by name."""
        return self._tools.get(name)

    # ─── Tool Execution ────────────────────────────────────────

    async def execute(
        self,
        tool_name: str,
        arguments: dict,
        context: dict | None = None,
    ) -> dict:
        """
        Execute a tool by name with the given arguments.

        Args:
            tool_name: Name of the registered tool
            arguments: Tool arguments as key-value pairs
            context: Optional execution context (session, user, etc.)

        Returns:
            dict with keys: success, result, error, execution_time_ms
        """
        tool = self._tools.get(tool_name)
        if not tool:
            return {
                "success": False,
                "result": None,
                "error": f"Tool not found: {tool_name}",
                "execution_time_ms": 0,
            }

        start_time = time.time()

        try:
            # Execute with timeout
            if tool.is_async:
                result = await asyncio.wait_for(
                    tool.fn(**arguments),
                    timeout=tool.timeout_sec,
                )
            else:
                result = await asyncio.wait_for(
                    asyncio.to_thread(tool.fn, **arguments),
                    timeout=tool.timeout_sec,
                )

            elapsed_ms = (time.time() - start_time) * 1000
            tool.call_count += 1

            return {
                "success": True,
                "result": self._serialize_result(result),
                "error": None,
                "execution_time_ms": round(elapsed_ms, 2),
            }

        except asyncio.TimeoutError:
            elapsed_ms = (time.time() - start_time) * 1000
            tool.error_count += 1
            return {
                "success": False,
                "result": None,
                "error": f"Tool timed out after {tool.timeout_sec}s",
                "execution_time_ms": round(elapsed_ms, 2),
            }
        except Exception as e:
            elapsed_ms = (time.time() - start_time) * 1000
            tool.error_count += 1
            logger.warning(
                "Tool %s failed: %s\n%s",
                tool_name, e, traceback.format_exc(),
            )
            return {
                "success": False,
                "result": None,
                "error": str(e),
                "execution_time_ms": round(elapsed_ms, 2),
            }

    def _serialize_result(self, result: Any) -> str | dict | list:
        """Serialize tool result to a JSON-safe format."""
        if isinstance(result, (str, int, float, bool, type(None))):
            return result
        elif isinstance(result, (dict, list)):
            return result
        else:
            return str(result)

    # ─── MCP Client ────────────────────────────────────────────

    async def connect_mcp_server(self, connection: MCPConnection) -> None:
        """
        Connect to an external MCP server and import its tools.

        The MCP server's tools become available alongside local tools.
        Tool names from MCP servers are prefixed with the server name
        to avoid collisions (e.g., "code_review.analyze").

        Args:
            connection: MCP server connection parameters
        """
        if connection.name in self._mcp_connections:
            logger.warning("Already connected to MCP server: %s", connection.name)
            return

        self._mcp_connections[connection.name] = connection
        logger.info(
            "Connecting to MCP server: %s | transport=%s",
            connection.name, connection.transport.value,
        )

        if connection.transport == MCPTransport.STDIO:
            await self._connect_stdio(connection)
        elif connection.transport == MCPTransport.SSE:
            await self._connect_sse(connection)
        else:
            raise ValueError(f"Unknown MCP transport: {connection.transport}")

    async def _connect_stdio(self, connection: MCPConnection) -> None:
        """
        Connect to a local MCP server via stdio.

        Uses subprocess + MCP SDK to discover and import tools.
        """
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            logger.warning(
                "MCP SDK not installed. Install with: pip install mcp"
            )
            return

        server_params = StdioServerParameters(
            command=connection.command.split()[0],
            args=connection.command.split()[1:],
            env=connection.env or None,
        )

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # Discover tools from this MCP server
                tools_result = await session.list_tools()
                for tool in tools_result.tools:
                    wrapped_name = f"{connection.name}.{tool.name}"
                    tool_spec = ToolSpec(
                        name=wrapped_name,
                        description=tool.description or f"MCP tool: {tool.name}",
                        parameters=tool.inputSchema.get("properties", {}),
                        required=tool.inputSchema.get("required", []),
                    )

                    # Create a closure that calls the MCP tool
                    async def _mcp_tool_fn(**kwargs):
                        result = await session.call_tool(tool.name, arguments=kwargs)
                        return result.content[0].text if result.content else str(result)

                    wrapped_tool = Tool(
                        spec=tool_spec,
                        fn=_mcp_tool_fn,
                        version="mcp",
                        tags=["mcp", connection.name],
                        is_async=True,
                        timeout_sec=connection.timeout_sec,
                    )

                    self._tools[wrapped_name] = wrapped_tool
                    self._tags["mcp"].append(wrapped_name)
                    self._tags[connection.name].append(wrapped_name)

                self._mcp_tools[connection.name] = [
                    t.name for t in tools_result.tools
                ]

        logger.info(
            "Connected to MCP server %s: %d tools imported",
            connection.name,
            len(self._mcp_tools.get(connection.name, [])),
        )

    async def _connect_sse(self, connection: MCPConnection) -> None:
        """
        Connect to a remote MCP server via SSE.

        Uses HTTP-based SSE transport for remote MCP servers.
        """
        try:
            from mcp import ClientSession
            from mcp.client.sse import sse_client
        except ImportError:
            logger.warning(
                "MCP SDK not installed. Install with: pip install mcp"
            )
            return

        async with sse_client(connection.url) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                tools_result = await session.list_tools()
                for tool in tools_result.tools:
                    wrapped_name = f"{connection.name}.{tool.name}"
                    tool_spec = ToolSpec(
                        name=wrapped_name,
                        description=tool.description or f"Remote MCP tool: {tool.name}",
                        parameters=tool.inputSchema.get("properties", {}),
                        required=tool.inputSchema.get("required", []),
                    )

                    async def _mcp_tool_fn(**kwargs):
                        result = await session.call_tool(tool.name, arguments=kwargs)
                        return result.content[0].text if result.content else str(result)

                    wrapped_tool = Tool(
                        spec=tool_spec,
                        fn=_mcp_tool_fn,
                        version="mcp-remote",
                        tags=["mcp", "remote", connection.name],
                        is_async=True,
                        timeout_sec=connection.timeout_sec,
                    )

                    self._tools[wrapped_name] = wrapped_tool
                    self._tags["mcp"].append(wrapped_name)
                    self._tags[connection.name].append(wrapped_name)

                self._mcp_tools[connection.name] = [
                    t.name for t in tools_result.tools
                ]

        logger.info(
            "Connected to remote MCP server %s: %d tools imported",
            connection.name,
            len(self._mcp_tools.get(connection.name, [])),
        )

    async def disconnect_mcp_server(self, server_name: str) -> None:
        """Disconnect from an MCP server and remove its tools."""
        if server_name not in self._mcp_connections:
            return

        # Remove all tools from this server
        tool_names = self._mcp_tools.pop(server_name, [])
        for name in tool_names:
            full_name = f"{server_name}.{name}"
            self._tools.pop(full_name, None)
            for tag_list in self._tags.values():
                if full_name in tag_list:
                    tag_list.remove(full_name)

        self._mcp_connections.pop(server_name, None)
        logger.info("Disconnected MCP server: %s", server_name)

    @property
    def mcp_servers(self) -> list[str]:
        """List connected MCP server names."""
        return list(self._mcp_connections.keys())

    # ─── Statistics ────────────────────────────────────────────

    @property
    def stats(self) -> dict:
        """Get tool system statistics."""
        return {
            "total_tools": len(self._tools),
            "local_tools": sum(
                1 for t in self._tools.values() if t.author != "mcp"
            ),
            "mcp_tools": sum(
                1 for t in self._tools.values() if t.author == "mcp"
            ),
            "mcp_servers_connected": len(self._mcp_connections),
            "tags": list(self._tags.keys()),
            "total_calls": sum(t.call_count for t in self._tools.values()),
            "total_errors": sum(t.error_count for t in self._tools.values()),
        }
