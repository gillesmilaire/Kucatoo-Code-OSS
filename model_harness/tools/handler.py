"""
Tool Call Handler — full lifecycle for model tool calls.

The handler processes the OpenAI streaming/chat response, extracts
tool calls, executes them via the executor, and injects results
back into the conversation as ``role=tool`` messages.

Lifecycle:
    1. Parse model response → extract tool_call objects
    2. Execute each tool (parallel if possible)
    3. Inject result messages into conversation
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from model_harness.tools.dtos import (
    Tool,
    ToolExecutionResult,
    ToolNotFoundError,
)
from model_harness.tools.executor import ToolExecutor
from model_harness.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ToolCallHandler:
    """Handles the full tool-call lifecycle: parse → execute → inject.

    Args:
        registry: The ToolRegistry to look up tools.
        executor: The ToolExecutor to run tools.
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
    ) -> list[dict]:
        """Process all tool calls from a model response and inject results.

        Args:
            tool_calls: List of OpenAI-format tool_call dicts:
                ``{"id": "...", "type": "function", "function": {"name": ..., "arguments": "..."}}``
            conversation: The conversation message list to append to.
            confirm_all: If True, auto-confirm all tools that require
                         confirmation.

        Returns:
            The updated conversation list (same list, modified in-place).
        """
        if not tool_calls:
            return conversation

        # Add assistant message with tool calls
        assistant_msg = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": tc.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": tc["function"]["name"],
                        "arguments": tc["function"].get("arguments", ""),
                    },
                }
                for tc in tool_calls
            ],
        }
        conversation.append(assistant_msg)

        # Execute each tool call
        for tc in tool_calls:
            name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments", "")

            # Parse arguments (may be JSON string or dict)
            try:
                if isinstance(raw_args, str):
                    arguments = json.loads(raw_args) if raw_args.strip() else {}
                else:
                    arguments = raw_args
            except json.JSONDecodeError as e:
                arguments = {}
                logger.warning(
                    "Tool '%s': failed to parse arguments JSON: %s", name, e
                )
                self._inject_tool_result(
                    conversation, tc.get("id", ""), name,
                    ToolExecutionResult(
                        tool_name=name,
                        success=False,
                        error=f"Failed to parse arguments JSON: {e}",
                    ),
                )
                continue

            # Look up tool
            tool = self.registry.get(name)
            if tool is None:
                self._inject_tool_result(
                    conversation, tc.get("id", ""), name,
                    ToolExecutionResult(
                        tool_name=name,
                        success=False,
                        error=f"Unknown tool: '{name}'",
                    ),
                )
                continue

            # Execute
            result = await self.executor.execute(
                tool, arguments, confirm=confirm_all
            )
            self._inject_tool_result(
                conversation, tc.get("id", ""), name, result
            )

        return conversation

    # ──────────────────────────────────────────────────────────────
    # Internal helpers
    # ──────────────────────────────────────────────────────────────

    @staticmethod
    def _inject_tool_result(
        conversation: list[dict],
        call_id: str,
        tool_name: str,
        result: ToolExecutionResult,
    ) -> None:
        """Append a ``role=tool`` message to the conversation."""
        content = json.dumps(result.to_dict(), ensure_ascii=False)
        conversation.append({
            "role": "tool",
            "tool_call_id": call_id,
            "name": tool_name,
            "content": content,
        })
        logger.debug(
            "Injected tool result for '%s' (call_id=%s): success=%s",
            tool_name, call_id, result.success,
        )
