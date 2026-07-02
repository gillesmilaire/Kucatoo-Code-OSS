"""
MCP Domain Servers (H7) — Domain-specific intelligence servers.

These are heavier MCP servers that carry domain knowledge and
specialized reasoning capabilities beyond simple tools.

Each domain server:
- Has its own prompt templates and reasoning strategies
- Can have its own small knowledge base
- Operates independently or chained via the workflow scheduler

Architecture:
    Domain servers are opinionated about their domain but agnostic
    about the model being used. The harness injects the model client.
"""

from model_harness.core.interfaces import MCPConnection, MCPTransport


# Pre-configured MCP server connections for domain servers
LEGAL_DOMAIN_CONNECTION = MCPConnection(
    name="legal",
    transport=MCPTransport.STDIO,
    command="python -m mcp_domains.legal",
)

MEDICAL_DOMAIN_CONNECTION = MCPConnection(
    name="medical",
    transport=MCPTransport.STDIO,
    command="python -m mcp_domains.medical",
)

FINANCE_DOMAIN_CONNECTION = MCPConnection(
    name="finance",
    transport=MCPTransport.STDIO,
    command="python -m mcp_domains.finance",
)
