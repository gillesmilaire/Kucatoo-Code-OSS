"""
Tool Call Handler — processes model tool calls and injects results
back into the conversation.

Implements the full tool-call lifecycle:
    parse → validate → execute → inject

Designed to work with the Phase 3 Agent Framework (AC-2.22).
"""

from __future__ import annotations

import json
import logging

from model_harness.tools.dtos import ToolExecutionResult
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ToolCallHandler:
    """Handles the full tool call lifecycle: parse → execute → inject.

    Args:
        registry: The ToolRegistry to look up tools.
        executor: The ToolExecutor to run them.
    """

    def __init__(self, registry: ToolRegistry, executor: ToolExecutor) -> None:
        self.registry = registry
        self.executor = executor

    async def handle_tool_calls(
        self,
        tool_calls: list[dict],
        conversation: list[dict],
        *,
        confirm_all: bool = False,
        allowed_tools=None,
    ) -> list[dict]:
        """Process all tool calls and inject results into the conversation.

        The conversation list is modified in-place (appended to).

        Args:
            tool_calls: List of OpenAI-format tool call dicts:
                ``[{"id": "...", "type": "function", "function": {"name": "...", "arguments": "..."}}]``
            conversation: The conversation message list (modified in-place).
            confirm_all: If True, auto-confirm all tools requiring confirmation.

        Returns:
            The updated conversation list.
        """
        if not tool_calls:
            return conversation
        allowed = None if allowed_tools is None else frozenset(allowed_tools)

        # Add assistant message with tool calls
        assistant_msg = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": tc.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": tc.get("function", {}).get("name", ""),
                        "arguments": tc.get("function", {}).get("arguments", ""),
                    },
                }
                for tc in tool_calls
            ],
        }
        conversation.append(assistant_msg)

        # Execute each tool call
        for tc in tool_calls:
            name = tc.get("function", {}).get("name", "")
            raw_args = tc.get("function", {}).get("arguments", "{}")

            # Parse arguments (JSON string from model)
            try:
                arguments = (
                    json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                )
            except json.JSONDecodeError as e:
                logger.warning(
                    "Failed to parse arguments for tool '%s': %s", name, e
                )
                arguments = {}

            # Lookup tool; an explicit [] therefore executes none.
            tool = self.registry.get(name)
            if allowed is not None and name not in allowed:
                result = ToolExecutionResult(
                    tool_name=name,
                    success=False,
                    error=f"Tool '{name}' is not allowed for this run",
                )
            elif not tool:
                result = ToolExecutionResult(
                    tool_name=name,
                    success=False,
                    error=f"Unknown tool: '{name}'",
                )
            else:
                result = await self.executor.execute(
                    tool, arguments, confirm=confirm_all
                )

            # Inject tool result message
            tool_msg = {
                "role": "tool",
                "tool_call_id": tc.get("id", ""),
                "content": json.dumps(result.to_dict(), ensure_ascii=False),
            }
            conversation.append(tool_msg)

        return conversation
