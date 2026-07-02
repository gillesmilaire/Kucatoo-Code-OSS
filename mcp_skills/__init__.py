"""
MCP Skill Servers (H6) — Independent services providing specialized capabilities.

Each module in this package is a standalone MCP server that can be:
1. Run directly: `python -m mcp_skills.code_review`
2. Connected via stdio: MCP client spawns as subprocess
3. Deployed as SSE endpoint: Wrapped in FastAPI for remote access

Architecture:
    Each skill server is independent, stateless, and testable in isolation.
    The main harness discovers and imports their tools via the MCP client.
"""

from model_harness.core.interfaces import MCPConnection, MCPTransport

# Pre-configured MCP server connections for the harness
CODE_REVIEW_CONNECTION = MCPConnection(
    name="code_review",
    transport=MCPTransport.STDIO,
    command="python -m mcp_skills.code_review",
)
