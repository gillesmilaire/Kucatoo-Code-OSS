"""
Tool-registry bridge for MCP servers.

Connects an MCP server (per MCP-Arc.md: H6 skills / H7 domain
satellites) and registers each discovered tool into the existing Phase 2
ToolRegistry as a proxied tool:

  - schema comes from the server's own ``tools/list`` ``inputSchema``
    (full JSON Schema fidelity — no Python-signature round-trip)
  - execution is forwarded via ``tools/call``; tool-level failures
    (``isError: true``) raise ToolExecutionError so the executor wraps
    them into a normal failed ToolExecutionResult

Registered tool names are ``"{server}__{tool}"`` (sanitized to the
OpenAI function-name charset) to avoid collisions with built-in tools.

Everything here is fail-open (project convention): a missing/crashed
server logs a warning and yields an ``MCPBridgeResult`` with
``connected=False`` — it never raises into the harness.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import List, Optional

from model_harness.core.config import MCPServerConfig
from model_harness.mcp.client import MCPClient
from model_harness.mcp.protocol import MCPTool
from model_harness.tools.dtos import ToolExecutionError, ToolSpec
from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# Env var holding a JSON array of server configs — the env-based
# alternative to the YAML ``mcp_servers:`` list (see .env.example).
ENV_MCP_SERVERS = "HARNESS_MCP_SERVERS"


@dataclass
class MCPBridgeResult:
    """Outcome of bridging one MCP server into the tool registry."""
    server_name: str
    connected: bool = False
    tools_registered: List[str] = field(default_factory=list)
    tools: List[MCPTool] = field(default_factory=list)
    client: Optional[MCPClient] = None
    error: Optional[str] = None


def sanitize_tool_name(server_name: str, tool_name: str) -> str:
    """Build the registry name for an MCP tool: ``"{server}__{tool}"``.

    Sanitized to the OpenAI function-name charset (``[a-zA-Z0-9_-]``).
    """
    raw = f"{server_name}__{tool_name}"
    return re.sub(r"[^a-zA-Z0-9_-]", "_", raw)


def register_client_tools(
    registry: ToolRegistry,
    client: MCPClient,
    tools: List[MCPTool],
) -> List[str]:
    """Register an already-connected client's tools into the registry.

    Returns the list of registered (prefixed) tool names.
    """
    registered: List[str] = []
    for mcp_tool in tools:
        tool_name = sanitize_tool_name(client.name, mcp_tool.name)
        proxy = _make_proxy(client, mcp_tool.name, tool_name)
        tool = registry.register(
            fn=proxy,
            name=tool_name,
            description=mcp_tool.description or None,
            tags=["mcp", f"mcp:{client.name}"],
            timeout_sec=client.timeout_sec,
        )
        # Replace the signature-derived schema with the server's own
        # inputSchema (the registry stores this same Tool instance).
        tool.spec = _spec_from_mcp_tool(tool_name, mcp_tool)
        registered.append(tool_name)
    return registered


async def connect_and_register(
    registry: ToolRegistry,
    server: MCPServerConfig,
    *,
    client: Optional[MCPClient] = None,
) -> MCPBridgeResult:
    """Connect to one MCP server and bridge its tools into the registry.

    Fail-open: any failure (missing command, handshake error, timeout)
    is logged and reported in the result — never raised. On failure the
    partially-started client is closed.
    """
    name = getattr(server, "name", "") or "mcp"
    result = MCPBridgeResult(server_name=name)

    if not getattr(server, "enabled", True):
        result.error = "disabled"
        logger.info("MCP server '%s' disabled — skipping", name)
        return result

    try:
        if client is None:
            transport_kind = str(
                getattr(server, "transport", "stdio") or "stdio"
            ).lower()
            if transport_kind in ("sse", "http", "https", "streamable-http"):
                # Remote server (§3.3): HTTP+SSE transport, no subprocess.
                from model_harness.mcp.sse_transport import SSETransport

                client = MCPClient(
                    name=name,
                    timeout_sec=float(getattr(server, "timeout_sec", 30.0)),
                    transport=SSETransport(
                        server_name=name,
                        url=str(getattr(server, "url", "") or ""),
                        request_timeout=float(
                            getattr(server, "timeout_sec", 30.0)
                        ),
                        headers=dict(
                            getattr(server, "headers", {}) or {}
                        ),
                    ),
                )
            else:
                client = MCPClient(
                    name=name,
                    command=getattr(server, "command", ""),
                    args=list(getattr(server, "args", []) or []),
                    env=dict(getattr(server, "env", {}) or {}),
                    timeout_sec=float(getattr(server, "timeout_sec", 30.0)),
                )
        await client.connect()
        tools = await client.list_tools()
        result.tools_registered = register_client_tools(registry, client, tools)
        result.tools = tools
        result.client = client
        result.connected = True
        logger.info(
            "MCP server '%s': registered %d tool(s): %s",
            name, len(result.tools_registered), result.tools_registered,
        )
    except Exception as exc:
        result.error = str(exc)
        logger.warning(
            "MCP server '%s' unavailable (fail-open): %s", name, exc,
        )
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass
    return result


def load_mcp_servers_from_env(env_var: str = ENV_MCP_SERVERS) -> List[MCPServerConfig]:
    """Parse MCP server configs from an env var (JSON array).

    Never raises — malformed values log a warning and yield [].
    """
    raw = (os.environ.get(env_var) or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        logger.warning("%s is not valid JSON (%s) — ignored", env_var, exc)
        return []
    if not isinstance(data, list):
        logger.warning("%s must be a JSON array — ignored", env_var)
        return []
    servers: List[MCPServerConfig] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        try:
            servers.append(MCPServerConfig.from_dict(entry))
        except Exception as exc:
            logger.warning("Invalid MCP server entry %r: %s", entry, exc)
    return servers


def _spec_from_mcp_tool(tool_name: str, mcp_tool: MCPTool) -> ToolSpec:
    """Build a ToolSpec directly from the MCP tool's inputSchema."""
    schema = mcp_tool.input_schema or {}
    properties = schema.get("properties")
    required = schema.get("required")
    return ToolSpec(
        name=tool_name,
        description=mcp_tool.description or f"Execute {tool_name}",
        parameters=dict(properties) if isinstance(properties, dict) else {},
        required=[str(r) for r in required] if isinstance(required, list) else [],
    )


def _make_proxy(client: MCPClient, remote_name: str, tool_name: str):
    """Build the async proxy function forwarded to ``tools/call``."""

    async def _mcp_proxy(**kwargs):
        """Proxied MCP tool — execution forwarded to the MCP server."""
        result = await client.call_tool(remote_name, kwargs)
        if result.is_error:
            raise ToolExecutionError(tool_name, result.text_content())
        return result.text_content()

    return _mcp_proxy


__all__ = [
    "ENV_MCP_SERVERS",
    "MCPBridgeResult",
    "sanitize_tool_name",
    "register_client_tools",
    "connect_and_register",
    "load_mcp_servers_from_env",
]
