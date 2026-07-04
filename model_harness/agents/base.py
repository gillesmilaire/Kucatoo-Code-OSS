"""
Base Agent (Phase 3) — Abstract base class for all agent types.

Provides:
  - Shared message-building logic for the agent loop
  - Tool-call formatting helpers
  - System-prompt management
  - State lifecycle (create, persist, restore)
  - Token budget tracking (AC-3.17)
  - Cost tracking (AC-3.19)
  - Tool-execution abstraction via Phase 2 ToolSystem

Dependencies (constructor injection — AC-3.20):
  - harness: ModelHarness instance (for model queries)
  - tool_system: ToolSystem from Phase 2 (for tool registry + executor)
  - model_id: Which model to use for reasoning
"""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Optional

from model_harness.agents.dtos import (
    AgentConfig,
    AgentRunResult,
    AgentState,
    AgentStatus,
    AgentStep,
    LoopDetector,
)

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """Abstract base class for all agents.

    Subclasses must implement:
      - _default_system_prompt() -> str
      - run(goal, **kwargs) -> AsyncIterator[AgentStep]

    The base class provides shared utilities for message building,
    tool execution, and state management.
    """

    def __init__(
        self,
        harness: Any,
        tool_system: Any = None,
        *,
        model_id: Optional[str] = None,
        max_steps: int = 10,
        max_retries: int = 3,
        max_token_budget: int = 0,
        system_prompt: Optional[str] = None,
        enable_loop_detection: bool = True,
        loop_threshold: int = 3,
    ):
        self.harness = harness
        self.tool_system = tool_system
        self.model_id = model_id or getattr(
            harness.config, "default_model", None
        )
        self.max_steps = max_steps
        self.max_retries = max_retries
        self.max_token_budget = max_token_budget
        self._system_prompt_override = system_prompt
        self.enable_loop_detection = enable_loop_detection
        self.loop_threshold = loop_threshold
        self.state: Optional[AgentState] = None
        self._loop_detector = LoopDetector(threshold=loop_threshold)

    # ──────────────────────────────────────────────────────────────
    # Abstract interface
    # ──────────────────────────────────────────────────────────────

    @abstractmethod
    def _default_system_prompt(self) -> str:
        """Return the default system prompt for this agent type."""
        ...

    @abstractmethod
    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the agent loop for a given goal.

        Yields AgentStep objects as each step completes.
        Must be consumed as an async iterator.
        """
        ...  # pragma: no cover

    # ──────────────────────────────────────────────────────────────
    # System prompt management
    # ──────────────────────────────────────────────────────────────

    @property
    def system_prompt(self) -> str:
        """Get the active system prompt (override or default)."""
        if self._system_prompt_override:
            return self._system_prompt_override
        return self._default_system_prompt()

    def _get_tool_descriptions(self) -> str:
        """Get formatted descriptions of available tools."""
        if not self.tool_system:
            return "(no tools available)"
        try:
            tools = self.tool_system.get_openai_tools()
            if not tools:
                return "(no tools available)"
            lines = []
            for t in tools:
                fn = t.get("function", {})
                name = fn.get("name", "unknown")
                desc = fn.get("description", "")
                lines.append(f"  - {name}: {desc}")
            return "\n".join(lines)
        except Exception as e:
            logger.debug("Failed to get tool descriptions: %s", e)
            return "(error loading tools)"

    # ──────────────────────────────────────────────────────────────
    # State management
    # ──────────────────────────────────────────────────────────────

    def _init_state(self, goal: str, agent_type: str = "base") -> AgentState:
        """Initialize agent state for a new run."""
        self.state = AgentState(goal=goal, agent_type=agent_type)
        return self.state

    def serialize_state(self) -> Optional[str]:
        """Serialize current state to JSON (AC-3.8).

        Returns None if no state exists.
        """
        if self.state is None:
            return None
        return self.state.to_json()

    def restore_state(self, json_str: str) -> AgentState:
        """Restore agent state from JSON (AC-3.9).

        Raises:
            ValueError: If JSON is corrupted or invalid.
        """
        self.state = AgentState.from_json(json_str)
        return self.state

    # ──────────────────────────────────────────────────────────────
    # Model communication
    # ──────────────────────────────────────────────────────────────

    async def _think(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        model_id: Optional[str] = None,
    ) -> dict:
        """Send messages to the model and get a response.

        Uses the harness's provider mesh or direct adapter to query the model.
        Returns a dict with keys: content, tool_calls, token_usage.

        This is the core "think" action — it queries the AI model and
        parses the response for content and any tool calls.

        Args:
            messages: Chat messages array (system, user, assistant, tool).
            tools: Optional list of tools in OpenAI format for function calling.
            model_id: Override the model for this call.

        Returns:
            Dict with keys:
                - content: str (the model's text response)
                - tool_calls: list[dict] (parsed tool call requests)
                - token_usage: dict (prompt_tokens, completion_tokens, total_tokens)
        """
        active_model = model_id or self.model_id

        # Build system message if not present
        if messages and messages[0].get("role") != "system":
            messages = [{"role": "system", "content": self.system_prompt}] + messages

        # Try to use the mesh's adapter directly for tool-calling support
        try:
            result = await self._query_with_tools(
                active_model, messages, tools
            )
            return result
        except Exception as e:
            logger.warning("Tool-aware query failed, falling back: %s", e)
            # Fallback: use harness.query_stream
            return await self._query_fallback(active_model, messages, tools)

    async def _query_with_tools(
        self,
        model_id: str,
        messages: list[dict],
        tools: Optional[list[dict]],
    ) -> dict:
        """Query the model with tool-calling support via the adapter.

        Uses OpenAI-compatible chat.completions.create with tools param.
        """
        # Get adapter from mesh
        adapter = self._get_adapter(model_id)

        # Build kwargs
        kwargs: dict[str, Any] = {}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        # Determine temperature
        cfg = self.harness.registry.get(model_id)
        temperature = getattr(cfg, "temperature", 0.2) if cfg else 0.2
        kwargs["temperature"] = temperature

        response = await adapter.chat_complete(
            messages=messages,
            **kwargs,
        )

        # Parse response
        content = response.get("content", "")
        tool_calls = response.get("tool_calls", [])
        usage = response.get("token_usage", {})

        return {
            "content": content,
            "tool_calls": tool_calls,
            "token_usage": usage,
        }

    async def _query_fallback(
        self,
        model_id: str,
        messages: list[dict],
        tools: Optional[list[dict]],
    ) -> dict:
        """Fallback query method using harness streaming.

        This doesn't support native tool-calling but can still produce text.
        """
        # Build a prompt from messages
        prompt_parts = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                prompt_parts.append(f"[SYSTEM]: {content}")
            elif role == "assistant":
                prompt_parts.append(f"[ASSISTANT]: {content}")
            elif role == "tool":
                prompt_parts.append(f"[TOOL RESULT]: {content}")
            else:
                prompt_parts.append(content)

        prompt = "\n\n".join(prompt_parts)

        chunks: list[str] = []
        async for chunk in self.harness.query_stream(
            prompt,
            model_id=model_id,
        ):
            chunks.append(chunk)

        full_text = "".join(chunks)
        token_estimate = max(1, len(full_text) // 4)

        return {
            "content": full_text,
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": max(1, len(prompt) // 4),
                "completion_tokens": token_estimate,
                "total_tokens": max(1, len(prompt) // 4) + token_estimate,
            },
        }

    def _get_adapter(self, model_id: str) -> Any:
        """Get the adapter for a model, creating one if needed.

        Looks for an existing adapter in the mesh, or creates a new one.
        """
        # Check if the mesh has an adapter
        if hasattr(self.harness, "provider_mesh") and self.harness.provider_mesh:
            mesh = self.harness.provider_mesh
            if model_id in mesh._adapters:
                return mesh._adapters[model_id]

        # Create adapter directly from config
        from model_harness.mesh.adapter import OpenAIAdapter

        cfg = self.harness.registry.get(model_id)
        if cfg is None:
            raise ValueError(f"Unknown model: {model_id}")

        adapter = OpenAIAdapter(cfg)
        return adapter

    # ──────────────────────────────────────────────────────────────
    # Tool execution
    # ──────────────────────────────────────────────────────────────

    async def _execute_tool_call(
        self,
        tool_name: str,
        arguments: dict,
    ) -> tuple[bool, Any, Optional[str]]:
        """Execute a tool call via the Phase 2 ToolSystem.

        Returns:
            Tuple of (success, output, error_message).
        """
        if not self.tool_system:
            return False, None, "No tool system available"

        try:
            result = await self.tool_system.execute_tool(tool_name, **arguments)
            if result.success:
                return True, result.output, None
            else:
                return False, None, result.error or "Tool execution failed"
        except Exception as e:
            return False, None, f"{type(e).__name__}: {e}"

    def _parse_tool_calls(self, tool_calls_raw: list[dict]) -> list[dict]:
        """Parse raw tool calls from model response into standard format.

        Handles various formats from different providers:
            OpenAI format: [{"id": ..., "function": {"name": ..., "arguments": "..."}, "type": "function"}]
        """
        parsed = []
        for tc in tool_calls_raw:
            fn = tc.get("function", {})
            name = fn.get("name", tc.get("name", ""))
            args_str = fn.get("arguments", tc.get("arguments", "{}"))

            # Parse arguments (may be JSON string or dict)
            if isinstance(args_str, str):
                try:
                    args = json.loads(args_str)
                except json.JSONDecodeError:
                    args = {"_raw": args_str}
            elif isinstance(args_str, dict):
                args = args_str
            else:
                args = {}

            parsed.append({
                "id": tc.get("id", ""),
                "name": name,
                "arguments": args,
            })
        return parsed

    def _format_tool_calls_for_history(self, step: AgentStep) -> Optional[list[dict]]:
        """Format a step's tool call for conversation history.

        Returns OpenAI-format tool_calls or None.
        """
        if not step.action:
            return None
        return [{
            "id": f"call_{step.step_number}",
            "type": "function",
            "function": {
                "name": step.action,
                "arguments": json.dumps(step.action_input or {}, ensure_ascii=False),
            },
        }]

    # ──────────────────────────────────────────────────────────────
    # Budget tracking
    # ──────────────────────────────────────────────────────────────

    def _check_budget(self, token_usage: dict) -> bool:
        """Check if token budget is exceeded (AC-3.17).

        Returns:
            True if budget is exceeded.
        """
        if self.max_token_budget <= 0:
            return False
        if self.state:
            total = self.state.total_tokens + token_usage.get("total_tokens", 0)
            return total > self.max_token_budget
        return False

    def _estimate_cost(self, token_usage: dict, model_id: str) -> float:
        """Estimate cost for a step (AC-3.19).

        Uses the model config's cost per 1K tokens.
        """
        cfg = self.harness.registry.get(model_id)
        if not cfg:
            return 0.0

        prompt_tokens = token_usage.get("prompt_tokens", 0)
        completion_tokens = token_usage.get("completion_tokens", 0)

        cost = (
            (prompt_tokens / 1000.0) * cfg.cost_per_1k_input
            + (completion_tokens / 1000.0) * cfg.cost_per_1k_output
        )
        return round(cost, 6)

    # ──────────────────────────────────────────────────────────────
    # Result aggregation
    # ──────────────────────────────────────────────────────────────

    def _build_run_result(
        self,
        steps: list[AgentStep],
        elapsed_ms: float,
        model_id: str,
    ) -> AgentRunResult:
        """Build an AgentRunResult from collected steps."""
        total_tokens = sum(s.token_usage.get("total_tokens", 0) for s in steps)
        total_cost = sum(
            self._estimate_cost(s.token_usage, model_id) for s in steps
        )

        # Determine final output
        output = ""
        status = AgentStatus.FAILED
        for step in reversed(steps):
            if step.output:
                output = step.output
                status = step.status
                break

        # Collect tool calls
        tool_calls = [
            {
                "step": s.step_number,
                "tool": s.action,
                "input": s.action_input,
                "observation": s.observation,
            }
            for s in steps
            if s.action
        ]

        return AgentRunResult(
            agent_id=self.state.agent_id if self.state else "",
            goal=self.state.goal if self.state else "",
            output=output,
            status=status,
            steps=steps,
            total_tokens=total_tokens,
            total_duration_ms=elapsed_ms,
            cost_usd=total_cost,
            model_used=model_id,
            tool_calls_made=tool_calls,
            state=self.state,
        )
