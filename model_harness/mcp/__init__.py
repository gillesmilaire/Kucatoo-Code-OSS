"""
MCP (Model Context Protocol) client package.

Implements the harness side of the locked architecture in MCP-Arc.md:
the in-process core connects *outward* to MCP satellite servers (H6
skill servers, H7 domain resource servers) as an MCP client.

  - ``protocol``   — JSON-RPC 2.0 messages, MCP method names, DTOs, errors
  - ``transports`` — stdio transport (newline-delimited JSON-RPC over
                     subprocess pipes); SSE/HTTP deferred
  - ``client``     — MCPClient: handshake, tools, resources, health
  - ``bridge``     — fail-open registration of MCP tools into the
                     Phase 2 ToolRegistry as proxied tools
"""

from model_harness.mcp.client import MCPClient
from model_harness.mcp.protocol import (
    MCPError,
    MCPNotConnectedError,
    MCPConnectionError,
    MCPCrashError,
    MCPTimeoutError,
    MCPResponseError,
    MCPTool,
    MCPResource,
    MCPToolResult,
)
from model_harness.mcp.transports import StdioTransport

__all__ = [
    "MCPClient",
    "StdioTransport",
    "MCPError",
    "MCPNotConnectedError",
    "MCPConnectionError",
    "MCPCrashError",
    "MCPTimeoutError",
    "MCPResponseError",
    "MCPTool",
    "MCPResource",
    "MCPToolResult",
]
