"""
MCP (Model Context Protocol) wire protocol — JSON-RPC 2.0 message types.

This module is transport-agnostic: it defines the message builders, the
MCP method names, the DTOs decoded from server responses, and the error
hierarchy. The stdio framing lives in :mod:`model_harness.mcp.transports`;
the high-level handshake/tool API in :mod:`model_harness.mcp.client`.

Covered MCP surface (enough for tool use + domain knowledge satellites):
  - lifecycle:  ``initialize`` / ``notifications/initialized``
  - tools:      ``tools/list`` / ``tools/call``
  - resources:  ``resources/list`` / ``resources/read``
  - health:     ``ping``

Reference: https://modelcontextprotocol.io (protocol revision 2024-11-05).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional

# ---------------------------------------------------------------------------
# Protocol constants
# ---------------------------------------------------------------------------

JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "model-harness"
CLIENT_VERSION = "1.0.0"

# Method names
M_INITIALIZE = "initialize"
N_INITIALIZED = "notifications/initialized"
M_PING = "ping"
M_TOOLS_LIST = "tools/list"
M_TOOLS_CALL = "tools/call"
M_RESOURCES_LIST = "resources/list"
M_RESOURCES_READ = "resources/read"

# JSON-RPC 2.0 error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


class MCPError(Exception):
    """Base class for MCP client errors."""


class MCPNotConnectedError(MCPError):
    """Raised when a request is issued before connect() succeeds."""


class MCPConnectionError(MCPError):
    """Raised when the server subprocess cannot be spawned."""


class MCPCrashError(MCPError):
    """Raised on pending requests when the server process exits."""


class MCPTimeoutError(MCPError):
    """Raised when a request exceeds its timeout."""


class MCPResponseError(MCPError):
    """Raised when the server returns a JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"MCP error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


# ---------------------------------------------------------------------------
# Message builders
# ---------------------------------------------------------------------------


def make_request(rid: int, method: str, params: Any = None) -> dict:
    """Build a JSON-RPC 2.0 request message."""
    msg: dict = {"jsonrpc": JSONRPC_VERSION, "id": rid, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def make_notification(method: str, params: Any = None) -> dict:
    """Build a JSON-RPC 2.0 notification message (no id)."""
    msg: dict = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def initialize_params() -> dict:
    """Build the ``initialize`` request params for this harness client."""
    return {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
    }


# ---------------------------------------------------------------------------
# DTOs decoded from server responses
# ---------------------------------------------------------------------------


@dataclass
class MCPTool:
    """A tool descriptor from ``tools/list``."""
    name: str
    description: str = ""
    input_schema: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "MCPTool":
        schema = d.get("inputSchema")
        return cls(
            name=str(d.get("name", "")),
            description=str(d.get("description", "") or ""),
            input_schema=schema if isinstance(schema, dict) else {},
        )


@dataclass
class MCPResource:
    """A resource descriptor from ``resources/list``."""
    uri: str
    name: str = ""
    description: str = ""
    mime_type: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "MCPResource":
        return cls(
            uri=str(d.get("uri", "")),
            name=str(d.get("name", "") or ""),
            description=str(d.get("description", "") or ""),
            mime_type=str(d.get("mimeType", "") or ""),
        )


@dataclass
class MCPToolResult:
    """The result payload of a ``tools/call`` response.

    ``content`` is the MCP content list (items like
    ``{"type": "text", "text": "..."}``); ``is_error`` mirrors the
    server's ``isError`` flag (tool-level failure, as opposed to a
    JSON-RPC protocol error which raises MCPResponseError instead).
    """
    content: List[dict] = field(default_factory=list)
    is_error: bool = False
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Any) -> "MCPToolResult":
        if not isinstance(d, dict):
            return cls(raw={"result": d})
        content = d.get("content")
        return cls(
            content=[c for c in (content or []) if isinstance(c, dict)],
            is_error=bool(d.get("isError", False)),
            raw=d,
        )

    def text_content(self) -> str:
        """Join all text content items; fall back to str(raw)."""
        parts = [
            str(c.get("text", ""))
            for c in self.content
            if c.get("type") == "text"
        ]
        if parts:
            return "\n".join(parts)
        if self.content:
            return str(self.content)
        return str(self.raw) if self.raw else ""


__all__ = [
    "MCP_PROTOCOL_VERSION",
    "MCPError",
    "MCPNotConnectedError",
    "MCPConnectionError",
    "MCPCrashError",
    "MCPTimeoutError",
    "MCPResponseError",
    "MCPTool",
    "MCPResource",
    "MCPToolResult",
    "make_request",
    "make_notification",
    "initialize_params",
]
