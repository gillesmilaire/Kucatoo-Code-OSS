"""
MCP client — manages one MCP server connection.

``MCPClient`` is the async facade the harness uses: connect/handshake,
discover tools, call tools, read resources, health check, close. It
wraps the blocking :class:`StdioTransport` in ``asyncio.to_thread`` so
it can be awaited from any running event loop without blocking it.

Fail-open convention (same as model_harness/skilldag): a server that is
missing, crashed, or slow never takes the harness down — connect/call
raise the typed MCPError subclasses from protocol.py, and the bridge
layer (model_harness.mcp.bridge) catches them, logs, and degrades.
``health()`` never raises at all.

Usage::

    client = MCPClient("codekit", command="python",
                       args=["-m", "mcp_domains.codekit"])
    await client.connect()
    tools = await client.list_tools()
    result = await client.call_tool("detect_domain", {"query": "..."})
    await client.close()
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from model_harness.mcp.protocol import (
    M_INITIALIZE,
    M_PING,
    M_RESOURCES_LIST,
    M_RESOURCES_READ,
    M_TOOLS_CALL,
    M_TOOLS_LIST,
    METHOD_NOT_FOUND,
    N_INITIALIZED,
    MCPNotConnectedError,
    MCPResource,
    MCPResponseError,
    MCPTool,
    MCPToolResult,
    initialize_params,
)
from model_harness.mcp.transports import StdioTransport

logger = logging.getLogger(__name__)

# Health probes get a short timeout regardless of the request timeout.
_HEALTH_TIMEOUT = 2.0


class MCPClient:
    """Async client for a single MCP server (stdio transport).

    Args:
        name:        Server label (used in logs and tool-name prefixes).
        command:     Executable to spawn (resolved via PATH if relative).
        args:        Command-line arguments for the server.
        env:         Extra environment variables for the subprocess
                     (merged over the inherited environment).
        timeout_sec: Default per-request timeout.
        transport:   Optional pre-built transport (dependency injection
                     for tests / future SSE transports). When given,
                     command/args/env are ignored.
    """

    def __init__(
        self,
        name: str,
        command: str = "",
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        timeout_sec: float = 30.0,
        transport: Optional[StdioTransport] = None,
    ):
        self.name = name
        self.timeout_sec = float(timeout_sec)
        self._transport = transport or StdioTransport(
            server_name=name,
            command=command,
            args=args,
            env=env,
            request_timeout=timeout_sec,
        )
        self._connected = False
        self.server_info: Dict[str, Any] = {}
        self.server_capabilities: Dict[str, Any] = {}

    # ----- introspection --------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected and self._transport.is_running

    @property
    def stderr_tail(self) -> List[str]:
        return self._transport.stderr_tail

    # ----- lifecycle ------------------------------------------------------

    async def connect(self) -> None:
        """Spawn the server and run the initialize/initialized handshake.

        Raises MCPError subclasses on failure (caller decides how to
        degrade — see the bridge for the fail-open wrapper).
        """
        await asyncio.to_thread(self._transport.start)
        result = await asyncio.to_thread(
            self._transport.send_request,
            M_INITIALIZE,
            initialize_params(),
        )
        if isinstance(result, dict):
            self.server_info = result.get("serverInfo") or {}
            self.server_capabilities = result.get("capabilities") or {}
        await asyncio.to_thread(
            self._transport.send_notification, N_INITIALIZED, {}
        )
        self._connected = True
        logger.info(
            "MCP server '%s' connected (%s)",
            self.name,
            self.server_info.get("name", "unknown"),
        )

    async def close(self) -> None:
        """Shut down the server process. Never raises."""
        self._connected = False
        try:
            await asyncio.to_thread(self._transport.close)
        except Exception as exc:  # defensive — close should not fail
            logger.debug("MCP server '%s' close error: %s", self.name, exc)

    async def health(self) -> bool:
        """True when the server answers ``ping``. Never raises."""
        if not self.connected:
            return False
        try:
            await asyncio.to_thread(
                self._transport.send_request,
                M_PING,
                None,
                timeout=_HEALTH_TIMEOUT,
            )
            return True
        except Exception:
            return False

    # ----- tools ----------------------------------------------------------

    async def list_tools(self) -> List[MCPTool]:
        """Discover the server's tools via ``tools/list``.

        Returns [] when the server does not implement the tools surface
        (method-not-found), rather than failing.
        """
        result = await self._request(M_TOOLS_LIST, {})
        tools = result.get("tools") if isinstance(result, dict) else None
        return [MCPTool.from_dict(t) for t in (tools or [])]

    async def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
    ) -> MCPToolResult:
        """Invoke a tool via ``tools/call``.

        Protocol errors raise MCPResponseError; tool-level failures come
        back as ``MCPToolResult(is_error=True)`` per the MCP spec.
        """
        result = await self._request(
            M_TOOLS_CALL,
            {"name": name, "arguments": dict(arguments or {})},
        )
        return MCPToolResult.from_dict(result)

    # ----- resources ------------------------------------------------------

    async def list_resources(self) -> List[MCPResource]:
        """Discover the server's resources via ``resources/list``.

        Returns [] when the server does not implement the resources
        surface (method-not-found), rather than failing.
        """
        result = await self._request(M_RESOURCES_LIST, {})
        resources = result.get("resources") if isinstance(result, dict) else None
        return [MCPResource.from_dict(r) for r in (resources or [])]

    async def read_resource(self, uri: str) -> str:
        """Read a resource's text via ``resources/read``.

        Binary (blob) contents are skipped; returns "" when the resource
        has no text content.
        """
        result = await self._request(M_RESOURCES_READ, {"uri": uri})
        contents = result.get("contents") if isinstance(result, dict) else None
        parts = [
            str(c["text"])
            for c in (contents or [])
            if isinstance(c, dict) and isinstance(c.get("text"), str)
        ]
        return "\n".join(parts)

    # ----- internals ------------------------------------------------------

    async def _request(self, method: str, params: Any) -> Any:
        if not self.connected:
            raise MCPNotConnectedError(
                f"[{self.name}] client not connected"
            )
        try:
            return await asyncio.to_thread(
                self._transport.send_request, method, params
            )
        except MCPResponseError as exc:
            # Servers without a tools/resources surface answer
            # method-not-found — degrade to "empty" for list methods.
            if exc.code == METHOD_NOT_FOUND and method in (
                M_TOOLS_LIST,
                M_RESOURCES_LIST,
            ):
                logger.debug(
                    "MCP server '%s' does not implement %s",
                    self.name, method,
                )
                return {}
            raise


__all__ = ["MCPClient"]
