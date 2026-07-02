"""
MCP Domain Server: Legal

Provides legal document analysis, contract review, and
jurisdiction-specific reasoning. Use with caution — output
is informational, not legal advice.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def analyze_contract(
    contract_text: str,
    jurisdiction: str = "US",
    focus: str = "risk",
) -> dict:
    """
    Analyze a contract and identify potential issues.

    Args:
        contract_text: The full text of the contract
        jurisdiction: Legal jurisdiction (US, UK, EU, etc.)
        focus: Analysis focus (risk, obligations, termination, all)

    Returns:
        Analysis results with clauses of interest
    """
    findings = []
    text_lower = contract_text.lower()

    # Risk analysis
    if focus in ("risk", "all"):
        risk_markers = [
            ("indemnify", "Indemnification clause — review scope carefully"),
            ("liable", "Liability clause — check limitation language"),
            ("warranty", "Warranty clause — verify scope and exclusions"),
            ("without notice", "Unilateral termination right — assess risk"),
            ("sole discretion", "Discretionary clause — may indicate imbalance"),
            ("penalty", "Penalty clause — check enforceability"),
            ("liquidated damages", "Liquidated damages — verify reasonableness"),
        ]
        for marker, note in risk_markers:
            if marker in text_lower:
                findings.append({
                    "category": "risk",
                    "severity": "medium" if marker in ("sole discretion", "without notice") else "low",
                    "marker": marker,
                    "analysis": note,
                })

    # Obligation analysis
    if focus in ("obligations", "all"):
        obligation_markers = [
            ("shall", "Mandatory obligation"),
            ("must", "Mandatory requirement"),
            ("within", "Time-bound obligation"),
            ("promptly", "Vague timing obligation — clarify"),
            ("reasonable efforts", "Subjective standard — define objectively"),
        ]
        for marker, note in obligation_markers:
            if marker in text_lower:
                count = text_lower.count(marker)
                if count > 3:
                    findings.append({
                        "category": "obligations",
                        "marker": marker,
                        "analysis": f"'{marker}' appears {count} times — {note}",
                    })

    return {
        "jurisdiction": jurisdiction,
        "focus": focus,
        "total_findings": len(findings),
        "findings": findings,
        "summary": f"Found {len(findings)} items to review in {jurisdiction} jurisdiction.",
    }


def summarize_clause(
    clause_text: str,
    style: str = "plain",
) -> dict:
    """
    Summarize a legal clause in plain language.

    Args:
        clause_text: The legal clause text
        style: Output style (plain, executive, detailed)

    Returns:
        Summary of the clause
    """
    # In production, this would use the LLM for actual summarization.
    # This stub provides the tool interface.
    word_count = len(clause_text.split())
    sentences = clause_text.split(".")

    return {
        "original_length": word_count,
        "style": style,
        "key_points": [
            f"Clause contains {word_count} words across ~{len(sentences)} provisions",
            "Review for standard legal boilerplate vs. negotiated terms",
        ],
        "note": "Full summarization requires LLM integration — this is a structural analysis",
    }


async def main():
    """MCP Server entry point."""
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server

        server = Server("legal")

        @server.list_tools()
        async def list_tools():
            return [
                {
                    "name": "analyze_contract",
                    "description": "Analyze a contract for risks, obligations, and key clauses",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "contract_text": {
                                "type": "string",
                                "description": "Full contract text",
                            },
                            "jurisdiction": {
                                "type": "string",
                                "description": "Legal jurisdiction (US, UK, EU)",
                            },
                            "focus": {
                                "type": "string",
                                "description": "Analysis focus: risk, obligations, termination, all",
                            },
                        },
                        "required": ["contract_text"],
                    },
                },
                {
                    "name": "summarize_clause",
                    "description": "Summarize a legal clause in plain language",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "clause_text": {
                                "type": "string",
                                "description": "Legal clause text to summarize",
                            },
                            "style": {
                                "type": "string",
                                "description": "Summary style: plain, executive, detailed",
                            },
                        },
                        "required": ["clause_text"],
                    },
                },
            ]

        @server.call_tool()
        async def call_tool(name: str, arguments: dict) -> list:
            import json
            if name == "analyze_contract":
                result = analyze_contract(**arguments)
            elif name == "summarize_clause":
                result = summarize_clause(**arguments)
            else:
                raise ValueError(f"Unknown tool: {name}")
            return [type("TextContent", (), {
                "type": "text",
                "text": json.dumps(result, indent=2),
            })()]

        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    except ImportError:
        logger.error("MCP SDK not installed.")
        raise


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
