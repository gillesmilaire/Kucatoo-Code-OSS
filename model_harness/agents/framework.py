"""
Agent Framework Facade (Phase 3).

The AgentFramework is the top-level facade that implements the
IAgentFramework protocol. It composes the agent registry, tool system,
and harness to provide a single ``run()`` entry point.

This class plugs into the harness via ``harness.use(AgentFramework())``.
"""

from __future__ import annotations

import logging
import time
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentState, AgentStatus, AgentStep, ModelResponse
from model_harness.agents.registry import AgentRegistry, create_default_registry
from model_harness.core.interfaces import (
    IAgentFramework,
    Message,
    MessageRole,
    QueryResponse,
)

logger = logging.getLogger(__name__)


class AgentFramework:
    """Phase 3 Agent Framework facade.

    Implements the IAgentFramework protocol, composing the agent registry,
    tool system, and harness into a single interface.

    Usage::

        af = AgentFramework()
        harness.use(af)

        # Run an agent
        response = await harness.query(
            "Find the weather in Paris",
            use_agent=True,
            agent_max_steps=10,
        )
    """

    def __init__(
        self,
        registry: Optional[AgentRegistry] = None,
        default_agent_type: str = "react",
        default_max_steps: int = 10,
    ) -> None:
        self.registry = registry or create_default_registry()
        self.default_agent_type = default_agent_type
        self.default_max_steps = default_max_steps
        self._last_agent: Optional[BaseAgent] = None
        self._last_state: Optional[AgentState] = None

    # ------------------------------------------------------------------
    # IAgentFramework Protocol Implementation
    # ------------------------------------------------------------------

    async def run(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        tools: Optional[list[str]] = None,
        max_steps: int = 15,
        agent_type: Optional[str] = None,
        **kwargs: Any,
    ) -> QueryResponse:
        """Execute an agent reasoning loop.

        Args:
            prompt: The goal/task for the agent.
            model_id: Model to use for reasoning.
            tools: Optional list of tool names to make available.
            max_steps: Maximum reasoning steps.
            agent_type: Agent type ("react", "planner", "reflective").
            **kwargs: Additional agent configuration.

        Returns:
            QueryResponse with the agent's final output.
        """
        start_time = time.time()
        agent_type = agent_type or self.default_agent_type
        max_steps = max_steps or self.default_max_steps

        # Resolve harness and tool system from kwargs or fallback
        harness = kwargs.pop("harness", None)
        tool_registry = kwargs.pop("tool_registry", None)
        tool_executor = kwargs.pop("tool_executor", None)

        if harness is None:
            raise ValueError(
                "AgentFramework.run() requires a 'harness' kwarg. "
                "Pass harness=harness_instance."
            )

        if tool_registry is None or tool_executor is None:
            # Try to get from harness.tool_system
            ts = getattr(harness, "tool_system", None)
            if ts is not None:
                tool_registry = tool_registry or ts.registry
                tool_executor = tool_executor or ts.executor
            else:
                from model_harness.tools.registry import ToolRegistry
                from model_harness.tools.executor import ToolExecutor
                tool_registry = tool_registry or ToolRegistry()
                tool_executor = tool_executor or ToolExecutor()

        # Create agent
        agent = self.registry.create(
            agent_type=agent_type,
            harness=harness,
            tool_registry=tool_registry,
            tool_executor=tool_executor,
            max_steps=max_steps,
            model_id=model_id,
            **kwargs,
        )
        self._last_agent = agent

        # Run agent and collect final output
        final_output = ""
        final_status = AgentStatus.FAILED
        steps_collected: list[AgentStep] = []

        async for step in agent.run(prompt, model_id=model_id):
            steps_collected.append(step)
            if step.output:
                final_output = step.output
            if step.status == AgentStatus.COMPLETED:
                final_status = AgentStatus.COMPLETED

        self._last_state = agent.state

        elapsed = time.time() - start_time

        return QueryResponse(
            message=Message(
                role=MessageRole.ASSISTANT,
                content=final_output or "Agent completed without output.",
            ),
            model_used=model_id or "",
            cost_usd=agent.budget.total_cost,
            tokens={
                "prompt": sum(
                    s.token_usage.get("prompt", 0) for s in steps_collected
                ),
                "completion": sum(
                    s.token_usage.get("completion", 0) for s in steps_collected
                ),
                "total": sum(
                    s.token_usage.get("total", 0) for s in steps_collected
                ),
            },
            elapsed_sec=elapsed,
            tool_calls_made=[
                {"name": s.action, "input": s.action_input}
                for s in steps_collected
                if s.action
            ],
            estimated=False,
        )

    # ------------------------------------------------------------------
    # Streaming interface (for SSE/Flask)
    # ------------------------------------------------------------------

    async def run_stream(
        self,
        prompt: str,
        *,
        model_id: Optional[str] = None,
        tools: Optional[list[str]] = None,
        max_steps: int = 15,
        agent_type: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[AgentStep]:
        """Execute an agent and yield steps as they complete.

        This is the streaming interface suitable for SSE endpoints.
        """
        agent_type = agent_type or self.default_agent_type

        harness = kwargs.pop("harness", None)
        tool_registry = kwargs.pop("tool_registry", None)
        tool_executor = kwargs.pop("tool_executor", None)

        if harness is None:
            raise ValueError("run_stream() requires harness kwarg.")

        if tool_registry is None or tool_executor is None:
            ts = getattr(harness, "tool_system", None)
            if ts is not None:
                tool_registry = tool_registry or ts.registry
                tool_executor = tool_executor or ts.executor
            else:
                from model_harness.tools.registry import ToolRegistry
                from model_harness.tools.executor import ToolExecutor
                tool_registry = tool_registry or ToolRegistry()
                tool_executor = tool_executor or ToolExecutor()

        agent = self.registry.create(
            agent_type=agent_type,
            harness=harness,
            tool_registry=tool_registry,
            tool_executor=tool_executor,
            max_steps=max_steps,
            model_id=model_id,
            **kwargs,
        )
        self._last_agent = agent

        async for step in agent.run(prompt, model_id=model_id):
            yield step

        self._last_state = agent.state

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    @property
    def last_agent(self) -> Optional[BaseAgent]:
        """Return the last agent instance used."""
        return self._last_agent

    @property
    def last_state(self) -> Optional[AgentState]:
        """Return the state of the last agent run."""
        return self._last_state

    def list_agent_types(self) -> list[str]:
        """Return available agent types."""
        return self.registry.list_types()
