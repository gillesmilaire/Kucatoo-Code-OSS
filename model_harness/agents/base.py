"""
Base Agent ABC and shared infrastructure (Phase 3).

Provides:
  - BaseAgent:    Abstract base class implementing the agent lifecycle
  - LoopDetector: Detects circular reasoning (same action+input repeated)
  - TokenBudget:  Tracks cumulative token usage against a budget cap
"""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Optional, TYPE_CHECKING

from model_harness.agents.dtos import (
    AgentState,
    AgentStatus,
    AgentStep,
    ModelResponse,
)

if TYPE_CHECKING:
    from model_harness.core.harness import ModelHarness
    from model_harness.tools.handler import ToolCallHandler
    from model_harness.tools.registry import ToolRegistry
    from model_harness.tools.executor import ToolExecutor

logger = logging.getLogger(__name__)


# ================================================================
# Circular-Reasoning Detector (AC-3.12)
# ================================================================

class LoopDetector:
    """Detects when an agent is stuck repeating the same action.

    Tracks (action_name, args_hash) pairs. When the same pair repeats
    ``threshold`` times consecutively, reports a loop.
    """

    def __init__(self, threshold: int = 3) -> None:
        self.threshold = threshold
        self._history: list[tuple[str, str]] = []

    def observe(self, action: str, args: dict) -> bool:
        """Record an observation and return True if a loop is detected.

        A loop is detected when the same (action, args) appears
        ``threshold`` times **consecutively**.
        """
        args_hash = json.dumps(args, sort_keys=True)
        key = (action, args_hash)
        self._history.append(key)

        if len(self._history) < self.threshold:
            return False

        # Check last N entries are all the same
        recent = self._history[-self.threshold:]
        return all(k == key for k in recent)

    def reset(self) -> None:
        self._history.clear()


# ================================================================
# Token Budget Tracker (AC-3.17, AC-3.19)
# ================================================================

class TokenBudget:
    """Tracks cumulative token usage against an optional budget cap.

    AC-3.17: Stops when cumulative usage exceeds budget.
    AC-3.19: Tracks cost per agent run.
    """

    def __init__(
        self,
        max_tokens: Optional[int] = None,
        cost_per_1k_input: float = 0.001,
        cost_per_1k_output: float = 0.002,
    ) -> None:
        self.max_tokens = max_tokens
        self.cost_per_1k_input = cost_per_1k_input
        self.cost_per_1k_output = cost_per_1k_output
        self.total_tokens: int = 0
        self.total_cost: float = 0.0
        self.exceeded: bool = False

    def record(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Record token usage from a model response."""
        self.total_tokens += prompt_tokens + completion_tokens
        self.total_cost += (
            (prompt_tokens / 1000.0) * self.cost_per_1k_input
            + (completion_tokens / 1000.0) * self.cost_per_1k_output
        )
        if self.max_tokens and self.total_tokens >= self.max_tokens:
            self.exceeded = True

    @property
    def remaining(self) -> Optional[int]:
        """Remaining tokens, or None if no budget set."""
        if self.max_tokens is None:
            return None
        return max(0, self.max_tokens - self.total_tokens)


# ================================================================
# Base Agent (AC-3.14, AC-3.15, AC-3.20, AC-3.21)
# ================================================================

class BaseAgent(ABC):
    """Abstract base class for all agents.

    Provides shared infrastructure:
      - State management via AgentState
      - Model interaction via the harness provider mesh
      - Tool execution via ToolRegistry + ToolExecutor
      - Token budget tracking (AC-3.17)
      - Loop detection (AC-3.12)
      - Memory write hooks for Phase 4 (AC-3.21)
      - Confirmation-gated pauses (AC-3.18)

    Subclasses must implement:
      - ``_default_system_prompt()``
      - ``run()`` — the main reasoning loop (AsyncIterator[AgentStep])
    """

    def __init__(
        self,
        harness: ModelHarness,
        tool_registry: ToolRegistry,
        tool_executor: ToolExecutor,
        *,
        system_prompt: Optional[str] = None,
        max_steps: int = 10,
        model_id: Optional[str] = None,
        max_token_budget: Optional[int] = None,
        max_retries: int = 3,
        memory_manager: Optional[Any] = None,
        cost_per_1k_input: float = 0.001,
        cost_per_1k_output: float = 0.002,
    ) -> None:
        self.harness = harness
        self.tools = tool_registry
        self.executor = tool_executor
        self.system_prompt = system_prompt or self._default_system_prompt()
        self.max_steps = max_steps
        self.model_id = model_id
        self.max_retries = max_retries
        self.memory_manager = memory_manager  # Phase 4 integration (AC-3.21)

        self.state: Optional[AgentState] = None
        self.budget = TokenBudget(
            max_tokens=max_token_budget,
            cost_per_1k_input=cost_per_1k_input,
            cost_per_1k_output=cost_per_1k_output,
        )
        self.loop_detector = LoopDetector(threshold=3)

        # Confirmation gate (AC-3.18)
        self._paused_for_confirmation: bool = False
        self._confirm_callback: Optional[Any] = None

    # ------------------------------------------------------------------
    # Abstract methods
    # ------------------------------------------------------------------

    @abstractmethod
    def _default_system_prompt(self) -> str:
        """Return the default system prompt for this agent type."""
        ...

    @abstractmethod
    async def run(self, goal: str, **kwargs: Any) -> AsyncIterator[AgentStep]:
        """Execute the agent loop for a given goal.

        Yields AgentStep objects as each step completes (AC-3.14).
        """
        ...

    # ------------------------------------------------------------------
    # Model interaction
    # ------------------------------------------------------------------

    async def _think(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
    ) -> ModelResponse:
        """Send messages to the model and get a response.

        Uses the harness provider mesh's query_complete for full metadata
        including token usage.

        Returns a ModelResponse with content and optional tool_calls.
        """
        # Build a combined prompt from messages for the provider mesh
        # The provider mesh's query() accepts a prompt string; we pass
        # messages via the adapter's stream_completion kwargs.
        response = ModelResponse()

        if self.harness.provider_mesh is not None:
            try:
                # Use the mesh's underlying adapter for rich message support
                mesh = self.harness.provider_mesh
                cfg = None
                if self.model_id:
                    cfg = self.harness.registry.get(self.model_id)
                elif hasattr(mesh, "harness"):
                    cfg = mesh.harness.registry.get(
                        self.harness.config.default_model
                    )

                if cfg and hasattr(mesh, "_get_adapter"):
                    adapter = mesh._get_adapter(cfg.model_id)
                    result = await adapter.complete(
                        prompt="",  # We pass full messages
                        messages_override=messages,
                        tools_override=tools,
                    )
                    response.content = result.get("content", "")
                    response.prompt_tokens = result.get("prompt_tokens", 0)
                    response.completion_tokens = result.get("completion_tokens", 0)
                    response.model_used = result.get("model", cfg.model_id)
                    response.tool_calls = result.get("tool_calls", [])
                else:
                    # Fallback: use query_complete
                    qr = await mesh.query_complete(
                        prompt=messages[-1]["content"] if messages else "",
                        model_id=self.model_id,
                    )
                    response.content = qr.message.content
                    response.model_used = qr.model_used
                    response.prompt_tokens = qr.tokens.get("prompt", 0)
                    response.completion_tokens = qr.tokens.get("completion", 0)
            except Exception as e:
                logger.error("Model call failed: %s", e)
                response.content = f"Error: {type(e).__name__}: {e}"

        # Track budget (AC-3.17)
        self.budget.record(
            response.prompt_tokens, response.completion_tokens
        )

        return response

    def _parse_final_answer(self, text: str) -> Optional[str]:
        """Check if text contains FINAL_ANSWER and extract it."""
        if "FINAL_ANSWER:" in text:
            return text.split("FINAL_ANSWER:")[-1].strip()
        return None

    def _format_tool_calls(self, step: AgentStep) -> list[dict]:
        """Format a step's action as OpenAI tool_call dict."""
        if not step.action:
            return []
        return [{
            "id": f"call_{step.step_number}",
            "type": "function",
            "function": {
                "name": step.action,
                "arguments": json.dumps(step.action_input or {}),
            },
        }]

    def _format_tool_descriptions(self) -> str:
        """Format available tools as a human-readable description string."""
        try:
            tools = self.tools.openai_tools()
            if not tools:
                return "(no tools available)"
            lines = []
            for t in tools:
                func = t["function"]
                lines.append(
                    f"  - {func['name']}: {func['description']}"
                )
            return "\n".join(lines)
        except Exception:
            return "(error listing tools)"

    # ------------------------------------------------------------------
    # Memory hooks (AC-3.21)
    # ------------------------------------------------------------------

    def _write_memory(self, key: str, value: Any) -> None:
        """Write to the memory manager if one is injected.

        Gracefully degrades when memory_manager is None (AC-3.21).
        """
        if self.memory_manager is None:
            return
        try:
            # Phase 4 interface: mtm_set(session_id, key, value)
            if hasattr(self.memory_manager, "mtm_set"):
                # Fire-and-forget; this is sync for compatibility
                self.memory_manager.mtm_set(
                    self.state.agent_id if self.state else "default",
                    key,
                    value,
                )
        except Exception as e:
            logger.debug("Memory write failed (graceful skip): %s", e)

    # ------------------------------------------------------------------
    # Confirmation gate (AC-3.18)
    # ------------------------------------------------------------------

    def _check_confirmation_needed(self, action: str, action_input: dict) -> bool:
        """Check if the action requires confirmation (AC-3.18)."""
        tool = self.tools.get(action)
        if tool is None:
            return False
        return getattr(tool, "requires_confirmation", False)

    # ------------------------------------------------------------------
    # Convenience: state machine transitions (AC-3.15)
    # ------------------------------------------------------------------

    def _begin_state(self, goal: str) -> AgentState:
        """Create a fresh AgentState for a new run."""
        self.state = AgentState(goal=goal)
        self.state.transition_to(AgentStatus.THINKING)
        self.loop_detector.reset()
        return self.state

    def _finalize_state(
        self, completed: bool, output: str = ""
    ) -> None:
        """Set final state based on completion."""
        if self.state is None:
            return
        target = AgentStatus.COMPLETED if completed else AgentStatus.FAILED
        self.state.status = target
        self.state.total_tokens = self.budget.total_tokens
        self.state.total_cost = self.budget.total_cost
        self.state.budget_exceeded = self.budget.exceeded
        if output:
            self.state.context["final_output"] = output
