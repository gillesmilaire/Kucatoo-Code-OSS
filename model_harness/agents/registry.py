"""
Agent Registry & Factory (Phase 3).

Provides:
  - AgentRegistry: Registers agent types and creates instances
  - Built-in registrations: react, planner, reflective

Covers AC-3.16.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, TYPE_CHECKING

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentStatus, AgentState
from model_harness.agents.planner import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent

if TYPE_CHECKING:
    from model_harness.core.harness import ModelHarness
    from model_harness.tools.registry import ToolRegistry
    from model_harness.tools.executor import ToolExecutor

logger = logging.getLogger(__name__)


class AgentRegistry:
    """Registry of available agent types (AC-3.16).

    Usage::

        registry = AgentRegistry()
        agent = registry.create(
            agent_type="reactive",
            harness=harness,
            tool_registry=registry,
            tool_executor=executor,
        )
    """

    def __init__(self) -> None:
        self._agents: dict[str, type[BaseAgent]] = {}

    def register(self, name: str, agent_class: type[BaseAgent]) -> None:
        """Register an agent type.

        Args:
            name: Name to register the agent under.
            agent_class: The agent class (must subclass BaseAgent).
        """
        if not issubclass(agent_class, BaseAgent):
            raise TypeError(
                f"Agent class must subclass BaseAgent, got {agent_class}"
            )
        self._agents[name] = agent_class
        logger.debug("Registered agent type '%s' -> %s", name, agent_class.__name__)

    def list_types(self) -> list[str]:
        """Return all registered agent type names."""
        return list(self._agents.keys())

    def get(self, name: str) -> type[BaseAgent]:
        """Return the agent class for a registered type.

        Raises:
            KeyError: If the agent type is not registered.
        """
        if name not in self._agents:
            raise KeyError(
                f"Unknown agent type: '{name}'. "
                f"Available: {self.list_types()}"
            )
        return self._agents[name]

    def create(
        self,
        agent_type: str,
        harness: ModelHarness,
        tool_registry: ToolRegistry,
        tool_executor: ToolExecutor,
        **kwargs: Any,
    ) -> BaseAgent:
        """Create an agent instance.

        Args:
            agent_type: Registered agent type name.
            harness: ModelHarness instance.
            tool_registry: ToolRegistry from Phase 2.
            tool_executor: ToolExecutor from Phase 2.
            **kwargs: Additional kwargs passed to the agent constructor.

        Returns:
            A new agent instance.

        Raises:
            KeyError: If the agent type is not registered.
        """
        agent_class = self.get(agent_type)
        return agent_class(
            harness=harness,
            tool_registry=tool_registry,
            tool_executor=tool_executor,
            **kwargs,
        )


# ================================================================
# Global Registry with Built-in Agents
# ================================================================

def create_default_registry() -> AgentRegistry:
    """Create an AgentRegistry pre-loaded with all built-in agent types."""
    registry = AgentRegistry()
    registry.register("react", ReActAgent)
    registry.register("planner", PlanningAgent)
    registry.register("reflective", ReflectiveAgent)
    return registry


# Module-level default registry (AC-3.16)
default_registry = create_default_registry()
