"""
MCP Skill Server: Code Review

Standalone MCP server (H6) that provides code review capabilities.
Can be run independently or connected to the main harness via MCP.

Usage:
    python -m mcp_skills.code_review
"""

from __future__ import annotations

import ast
import logging
from typing import Any

logger = logging.getLogger(__name__)


# ─── Tool Definitions ─────────────────────────────────────────

def review_code(
    code: str,
    language: str = "python",
    focus_areas: list[str] | None = None,
) -> dict:
    """
    Review source code for issues, patterns, and improvements.

    Args:
        code: The source code to review
        language: Programming language (python, javascript, etc.)
        focus_areas: Areas to focus on (security, performance, style, bugs)

    Returns:
        Review results with issues and suggestions
    """
    focus = focus_areas or ["security", "performance", "style", "bugs"]
    issues = []
    suggestions = []

    if language.lower() == "python":
        # AST-based analysis
        issues, suggestions = _analyze_python(code, focus)

    return {
        "language": language,
        "focus_areas": focus,
        "issues_found": len(issues),
        "issues": issues,
        "suggestions": suggestions,
        "quality_score": max(0, 100 - len(issues) * 5),
    }


def _analyze_python(code: str, focus: list[str]) -> tuple[list[dict], list[dict]]:
    """Analyze Python code using the AST module."""
    issues = []
    suggestions = []

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [{
            "severity": "critical",
            "category": "syntax",
            "line": e.lineno,
            "message": f"Syntax error: {e.msg}",
        }], []

    if "style" in focus:
        # Check for common style issues
        for node in ast.walk(tree):
            # Flag single-letter variable names (except common ones)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if (
                    len(node.id) == 1
                    and node.id not in ('i', 'j', 'k', 'x', 'y', 'z', 'n', 'f')
                ):
                    issues.append({
                        "severity": "info",
                        "category": "style",
                        "line": getattr(node, "lineno", 0),
                        "message": f"Consider a more descriptive name than '{node.id}'",
                    })

    if "security" in focus:
        # Check for dangerous patterns
        code_str = code.lower()
        if "eval(" in code_str:
            issues.append({
                "severity": "high",
                "category": "security",
                "line": 0,
                "message": "Use of eval() detected — potential code injection risk",
            })
        if "exec(" in code_str:
            issues.append({
                "severity": "high",
                "category": "security",
                "line": 0,
                "message": "Use of exec() detected — potential code injection risk",
            })
        if "os.system(" in code_str or "subprocess.call" in code_str:
            issues.append({
                "severity": "medium",
                "category": "security",
                "line": 0,
                "message": "Shell command execution detected — validate input carefully",
            })

    if "performance" in focus:
        # Check for inefficient patterns
        if "for " in code_str and ".append(" in code_str:
            suggestions.append({
                "category": "performance",
                "message": "Consider using list comprehension instead of for-loop with append",
            })

    if "bugs" in focus:
        # Check for common bug patterns
        for node in ast.walk(tree):
            if isinstance(node, ast.Try):
                # Flag empty except blocks
                for handler in node.handlers:
                    if (
                        len(handler.body) == 1
                        and isinstance(handler.body[0], ast.Pass)
                    ):
                        issues.append({
                            "severity": "high",
                            "category": "bugs",
                            "line": handler.lineno,
                            "message": "Empty except block — suppresses all errors",
                        })

    return issues, suggestions


def format_code(
    code: str,
    language: str = "python",
    max_line_length: int = 88,
) -> dict:
    """
    Format source code to follow standard conventions.

    Args:
        code: The source code to format
        language: Programming language
        max_line_length: Maximum line length

    Returns:
        Formatted code and diff
    """
    formatted = code
    changes = 0

    if language.lower() == "python":
        try:
            import black
            # Attempt black formatting
            try:
                mode = black.Mode(line_length=max_line_length)
                formatted = black.format_str(code, mode=mode)
                if formatted != code:
                    changes = 1
            except Exception:
                # Fallback: basic whitespace cleanup
                formatted = _basic_format(code)

        except ImportError:
            # No black available, do basic formatting
            formatted = _basic_format(code)
            changes = 1

    return {
        "language": language,
        "formatted": formatted,
        "changes_made": changes,
        "original_length": len(code),
        "formatted_length": len(formatted),
    }


def _basic_format(code: str) -> str:
    """Basic code formatting without external tools."""
    lines = code.split("\n")
    # Strip trailing whitespace
    lines = [l.rstrip() for l in lines]
    # Ensure single trailing newline
    return "\n".join(lines).strip() + "\n"


def lint_code(
    code: str,
    language: str = "python",
) -> dict:
    """
    Run linting checks on source code.

    Args:
        code: The source code to lint
        language: Programming language

    Returns:
        Lint warnings and errors
    """
    warnings = []
    errors = []

    if language.lower() == "python":
        try:
            tree = ast.parse(code)
        except SyntaxError as e:
            return {
                "errors": [{"line": e.lineno, "message": e.msg}],
                "warnings": [],
            }

        for node in ast.walk(tree):
            # Check function length
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if hasattr(node, "end_lineno") and hasattr(node, "lineno"):
                    length = node.end_lineno - node.lineno
                    if length > 50:
                        warnings.append({
                            "line": node.lineno,
                            "message": f"Function '{node.name}' is {length} lines — consider refactoring",
                        })

            # Check nesting depth
            if isinstance(node, ast.If):
                depth = _get_nesting_depth(node)
                if depth > 5:
                    warnings.append({
                        "line": getattr(node, "lineno", 0),
                        "message": f"Nesting depth of {depth} — consider extracting to functions",
                    })

    return {
        "errors": errors,
        "warnings": warnings,
        "total_issues": len(errors) + len(warnings),
    }


def _get_nesting_depth(node: ast.AST) -> int:
    """Calculate nesting depth of an AST node."""
    if not hasattr(node, "body"):
        return 0
    max_depth = 0
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.If, ast.For, ast.While, ast.Try, ast.With)):
            depth = 1 + _get_nesting_depth(child)
            max_depth = max(max_depth, depth)
    return max_depth


# ─── MCP Server Entry Point ───────────────────────────────────

async def main():
    """Entry point for the MCP code review server."""
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server

        server = Server("code_review")

        @server.list_tools()
        async def list_tools():
            return [
                {
                    "name": "review_code",
                    "description": "Review source code for issues, patterns, and improvements",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Source code to review"},
                            "language": {"type": "string", "description": "Programming language"},
                            "focus_areas": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Areas: security, performance, style, bugs",
                            },
                        },
                        "required": ["code"],
                    },
                },
                {
                    "name": "format_code",
                    "description": "Format source code to standard conventions",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Source code to format"},
                            "language": {"type": "string"},
                            "max_line_length": {"type": "integer"},
                        },
                        "required": ["code"],
                    },
                },
                {
                    "name": "lint_code",
                    "description": "Run linting checks on source code",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Source code to lint"},
                            "language": {"type": "string"},
                        },
                        "required": ["code"],
                    },
                },
            ]

        @server.call_tool()
        async def call_tool(name: str, arguments: dict) -> list:
            if name == "review_code":
                result = review_code(**arguments)
            elif name == "format_code":
                result = format_code(**arguments)
            elif name == "lint_code":
                result = lint_code(**arguments)
            else:
                raise ValueError(f"Unknown tool: {name}")

            import json
            return [type("TextContent", (), {
                "type": "text",
                "text": json.dumps(result, indent=2),
            })()]

        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    except ImportError:
        logger.error("MCP SDK not installed. Install with: pip install mcp")
        raise


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
