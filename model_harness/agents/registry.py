"""
Agent Registry (Phase 3) — Registry and factory for agent types.

Provides:
  - AgentRegistry: Registers agent classes and creates instances
  - Built-in agent registrations (react, planner, reflective)
  - Factory method with configuration support

The registry follows the same pattern as Phase 2's ToolRegistry:
register classes by name, create instances with DI.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentConfig
from model_harness.agents.planning import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent

logger = logging.getLogger(__name__)


class AgentRegistry:
    """Registry of available agent types.

    Usage:
        registry = AgentRegistry()
        agent = registry.create(
            "reflective",
            harness=harness,
            tool_system=tool_system,
            model_id="deepseek-v4-pro",
        )
    """

    def __init__(self) -> None:
        self._agents: dict[str, type[BaseAgent]] = {}
        self._configs: dict[str, AgentConfig] = {}

    def register(
        self,
        name: str,
        agent_class: type[BaseAgent],
        default_config: Optional[AgentConfig] = None,
    ) -> None:
        """Register an agent class under a given name.

        Args:
            name: Agent type identifier (e.g., "react").
            agent_class: The agent class (must subclass BaseAgent).
            default_config: Optional default configuration.
        """
        if not issubclass(agent_class, BaseAgent):
            raise TypeError(
                f"Agent class '{agent_class.__name__}' must subclass BaseAgent"
            )
        self._agents[name] = agent_class
        if default_config:
            self._configs[name] = default_config
        logger.debug(
            "Registered agent type '%s' → %s", name, agent_class.__name__
        )

    def create(
        self,
        agent_type: str,
        harness: Any,
        tool_system: Any = None,
        **kwargs: Any,
    ) -> BaseAgent:
        """Create an agent instance.

        Args:
            agent_type: Registered agent type name.
            harness: ModelHarness instance.
            tool_system: ToolSystem from Phase 2.
            **kwargs: Additional arguments passed to the agent constructor.

        Returns:
            An instantiated BaseAgent subclass.

        Raises:
            KeyError: If agent_type is not registered.
        """
        agent_class = self._agents.get(agent_type)
        if agent_class is None:
            available = list(self._agents.keys())
            raise KeyError(
                f"Unknown agent type: '{agent_type}'. "
                f"Available types: {available}"
            )

        # Merge default config with kwargs
        merged_kwargs = {}
        default_cfg = self._configs.get(agent_type)
        if default_cfg:
            merged_kwargs.update({
                "model_id": default_cfg.model_id,
                "max_steps": default_cfg.max_steps,
                "max_retries": default_cfg.max_retries,
                "max_token_budget": default_cfg.max_token_budget,
                "system_prompt": default_cfg.system_prompt,
                "enable_loop_detection": default_cfg.enable_loop_detection,
                "loop_threshold": default_cfg.loop_threshold,
                "mode": default_cfg.mode,
                "compaction_enabled": default_cfg.compaction_enabled,
                "compaction_threshold": default_cfg.compaction_threshold,
                "compaction_keep_recent": default_cfg.compaction_keep_recent,
                "compaction_model_id": default_cfg.compaction_model_id,
                "memory_recall_enabled": default_cfg.memory_recall_enabled,
                "memory_write_enabled": default_cfg.memory_write_enabled,
                "memory_recall_top_k": default_cfg.memory_recall_top_k,
                "max_time_sec": default_cfg.max_time_sec,
            })

        # Override with explicit kwargs
        merged_kwargs.update(kwargs)

        # Remove None values to let agent use defaults
        merged_kwargs = {
            k: v for k, v in merged_kwargs.items() if v is not None
        }

        agent = agent_class(
            harness=harness,
            tool_system=tool_system,
            **merged_kwargs,
        )

        logger.info(
            "Created agent '%s' (%s) with model=%s, max_steps=%s",
            agent_type,
            agent_class.__name__,
            agent.model_id,
            agent.max_steps,
        )
        return agent

    def list_types(self) -> list[str]:
        """Return all registered agent type names (AC-3.16)."""
        return list(self._agents.keys())

    def get_class(self, name: str) -> Optional[type[BaseAgent]]:
        """Get the agent class for a type name."""
        return self._agents.get(name)

    def is_registered(self, name: str) -> bool:
        """Check if an agent type is registered."""
        return name in self._agents


# ================================================================
# Default Registry Instance with Built-in Agents
# ================================================================

def create_default_registry() -> AgentRegistry:
    """Create and populate the default agent registry.

    Registers:
      - "react": Standard ReAct agent
      - "planner": Planning agent (plan → execute)
      - "reflective": ReAct with self-reflection
    """
    registry = AgentRegistry()
    registry.register("react", ReActAgent)
    registry.register("planner", PlanningAgent)
    registry.register("reflective", ReflectiveAgent)
    return registry
