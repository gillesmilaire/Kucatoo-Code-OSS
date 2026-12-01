"""
Agent Framework (Phase 3) — The IAgentFramework facade.

This is the Phase 3 equivalent of Phase 2's ToolSystem facade.
It composes the agent registry, configuration loader, and lifecycle
management into a single interface that plugs into ModelHarness
via harness.use(AgentFramework()).

Public API:
  - create_agent(type, model_id=...) → BaseAgent
  - run_agent(agent, goal) → AgentRunResult
  - run_agent_async(agent, goal) → AsyncIterator[AgentStep]
  - register_agent_type(name, cls) → register custom agents
  - load_config(yaml_path) → load agent config YAML
  - save_state(agent) / load_state(agent, json) → persistence
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import (
    AgentConfig,
    AgentRunResult,
    AgentState,
    AgentStep,
)
from model_harness.agents.modes import AgentMode
from model_harness.core.interfaces import Message, MessageRole, QueryResponse
from model_harness.agents.registry import (
    AgentRegistry,
    create_default_registry,
)

logger = logging.getLogger(__name__)


def _agent_result_to_query_response(result: AgentRunResult) -> QueryResponse:
    """Map an AgentRunResult to the Phase 0 QueryResponse contract.

    The agent tracks only a cumulative ``total_tokens`` across its steps (no
    prompt/completion split), so we decompose: completion tokens are
    estimated from the final output text, and the remainder is attributed to
    prompt. ``estimated=True`` flags this as an agent-side approximation so
    the UI distinguishes it from a provider's authoritative usage.
    """
    from model_harness.memory.dtos import estimate_tokens

    output = result.output or ""
    completion_tokens = estimate_tokens(output)
    total = result.total_tokens
    prompt_tokens = max(0, total - completion_tokens)
    # If the agent never accumulated real tokens, estimate from the goal too.
    estimated = total == 0
    if estimated:
        prompt_tokens = estimate_tokens(result.goal or "")
    return QueryResponse(
        message=Message(role=MessageRole.ASSISTANT, content=output),
        model_used=result.model_used or "",
        cost_usd=result.cost_usd,
        tokens={
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": prompt_tokens + completion_tokens,
        },
        elapsed_sec=result.total_duration_ms / 1000.0,
        tool_calls_made=list(result.tool_calls_made),
        estimated=estimated,
    )


class AgentFramework:
    """Phase 3 Agent Framework facade.

    Composes the agent registry with configuration management and
    provides a simplified API for creating and running agents.

    Usage:
        # Setup
        framework = AgentFramework(harness=harness, tool_system=tool_system)
        harness.use(framework)

        # Create and run an agent
        agent = framework.create_agent("reflective", model_id="deepseek-flash")
        result = await framework.run_agent(agent, "Find the weather in Paris")

        # Or stream steps
        async for step in framework.run_agent_streaming(agent, goal):
            print(f"Step {step.step_number}: {step.status.value}")
    """

    def __init__(
        self,
        harness: Any = None,
        tool_system: Any = None,
        registry: Optional[AgentRegistry] = None,
    ) -> None:
        self.harness = harness
        self.tool_system = tool_system
        self.registry = registry or create_default_registry()
        self._configs: dict[str, AgentConfig] = {}
        self._active_agents: dict[str, BaseAgent] = {}
        # Default agent type used by run() when none is specified. May be
        # overridden by load_config().
        self.default_agent_type = "reflective"

        logger.info(
            "AgentFramework initialized with %d agent types: %s",
            len(self.registry.list_types()),
            self.registry.list_types(),
        )

    # ────────────────────────────────────────────────────────────
    # Agent creation
    # ────────────────────────────────────────────────────────────

    def create_agent(
        self,
        agent_type: str = "reflective",
        model_id: Optional[str] = None,
        **kwargs: Any,
    ) -> BaseAgent:
        """Create an agent instance.

        Args:
            agent_type: Registered agent type ("react", "planner", "reflective").
            model_id: Override model.
            **kwargs: Additional agent constructor args.

        Returns:
            A BaseAgent instance ready to run.
        """
        # Merge with stored config if available
        config = self._configs.get(agent_type)
        if config:
            if model_id is None:
                model_id = config.model_id
            for key in (
                "max_steps", "max_retries", "max_token_budget",
                "auto_confirm_tools", "mode", "tools",
                "compaction_enabled", "compaction_threshold",
                "compaction_keep_recent", "compaction_model_id",
                "memory_recall_enabled", "memory_write_enabled",
                "memory_recall_top_k", "max_time_sec",
            ):
                if (key not in kwargs or (key == "tools" and kwargs[key] is None)) and hasattr(config, key):
                    val = getattr(config, key)
                    # False and [] are meaningful capability settings.
                    if val is not None:
                        kwargs[key] = val

        # An explicit per-call system is authoritative, including an explicit
        # None. AGENT skills use this to retain the caller's actual tool gate.
        tool_system = kwargs.pop("tool_system", self.tool_system)

        agent = self.registry.create(
            agent_type=agent_type,
            harness=self.harness,
            tool_system=tool_system,
            model_id=model_id,
            **kwargs,
        )
        if agent_type == "production_ops":
            agent._production_ops_profile = True
            # Prompt providers receive AgentState, so preserve the actual
            # profile there instead of advertising the reflective base type.
            agent.loop_agent_type = "production_ops"
            library = getattr(tool_system, "skill_library", None)
            if library is not None:
                agent.skill_library = library
                if agent.state is not None:
                    agent.state.skill_library = library
                agent.provenance_hook = tool_system.skill_provenance_hook

        # Track active agent
        if agent.state:
            self._active_agents[agent.state.agent_id] = agent
        else:
            # Will be tracked after first run
            pass

        return agent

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
        """Execute an agent reasoning loop and return a QueryResponse.

        This satisfies the ``IAgentFramework`` Protocol (review finding H5),
        so the framework can be used through ``harness.use(framework)`` and
        ``harness.query(use_agent=True)`` — previously that path raised
        ``AttributeError`` because the method was absent.

        Args:
            prompt: The user goal/prompt for the agent.
            model_id: Override the model for this run.
            tools: Exact per-run tool allowlist. None inherits agent config;
                an explicit [] exposes and executes no tools.
            max_steps: Max reasoning steps.
            agent_type: Registered agent type to use (defaults to
                ``self.default_agent_type``).

        Returns:
            A QueryResponse built from the agent's AgentRunResult.
        """
        chosen_type = agent_type or self.default_agent_type
        agent = self.create_agent(
            chosen_type,
            model_id=model_id,
            tools=tools,
            max_steps=max_steps,
            **kwargs,
        )
        result = await self.run_agent(agent, prompt)

        return _agent_result_to_query_response(result)

    def register_agent_type(
        self,
        name: str,
        agent_class: type[BaseAgent],
        default_config: Optional[AgentConfig] = None,
    ) -> None:
        """Register a custom agent type.

        Args:
            name: Agent type name.
            agent_class: Must subclass BaseAgent.
            default_config: Optional default configuration.
        """
        self.registry.register(name, agent_class, default_config)

    def list_agent_types(self) -> list[str]:
        """Return all registered agent types."""
        return self.registry.list_types()

    # ────────────────────────────────────────────────────────────
    # Agent execution
    # ────────────────────────────────────────────────────────────

    async def run_agent(
        self,
        agent: BaseAgent,
        goal: str,
        **kwargs: Any,
    ) -> AgentRunResult:
        """Run an agent and collect all steps into a result.

        This consumes the async iterator and builds an AgentRunResult.

        Args:
            agent: The agent to run.
            goal: The goal/task description.
            **kwargs: Additional arguments passed to agent.run().

        Returns:
            AgentRunResult with all steps collected.
        """
        import time
        import copy

        if getattr(agent, "_production_ops_profile", False):
            from model_harness.web.production_tools import default_tool_names

            if not default_tool_names():
                raise PermissionError("production_ops is disabled")

        steps: list[AgentStep] = []
        start = time.time()

        async for step in agent.run(goal, **kwargs):
            # Shallow-copy: agent may yield the same step object multiple
            # times with different statuses (e.g. ACTING then OBSERVING).
            # Without a copy, all references would show the final status.
            steps.append(copy.copy(step))

        elapsed_ms = (time.time() - start) * 1000

        # Deduplicate: keep last occurrence per step_number (the one
        # with the final status — OBSERVING or COMPLETED).
        seen: dict[int, AgentStep] = {}
        for s in steps:
            seen[s.step_number] = s
        deduped = sorted(seen.values(), key=lambda s: s.step_number)

        result = agent._build_run_result(deduped, elapsed_ms, agent.model_id)

        # Track active agent
        if agent.state:
            self._active_agents[agent.state.agent_id] = agent

        logger.info(
            "Agent run completed: goal='%s...', steps=%d, status=%s, "
            "tokens=%d, cost=$%.4f",
            goal[:50],
            len(steps),
            result.status.value,
            result.total_tokens,
            result.cost_usd,
        )

        return result

    async def run_agent_streaming(
        self,
        agent: BaseAgent,
        goal: str,
        **kwargs: Any,
    ) -> AsyncIterator[AgentStep]:
        """Run an agent in streaming mode.

        Yields each step as it completes. The consumer processes steps
        incrementally.

        Args:
            agent: The agent to run.
            goal: The goal/task description.
            **kwargs: Additional arguments passed to agent.run().

        Yields:
            AgentStep objects as they complete.
        """
        if getattr(agent, "_production_ops_profile", False):
            from model_harness.web.production_tools import default_tool_names

            if not default_tool_names():
                raise PermissionError("production_ops is disabled")

        async for step in agent.run(goal, **kwargs):
            yield step

    # ────────────────────────────────────────────────────────────
    # State persistence (AC-3.8, AC-3.9, AC-3.10)
    # ────────────────────────────────────────────────────────────

    def save_state(self, agent: BaseAgent) -> Optional[str]:
        """Serialize agent state to JSON (AC-3.8).

        Args:
            agent: The agent whose state to save.

        Returns:
            JSON string of agent state, or None if no state.
        """
        return agent.serialize_state()

    def load_state(
        self,
        agent: BaseAgent,
        json_str: str,
    ) -> AgentState:
        """Restore agent state from JSON (AC-3.9).

        Args:
            agent: The agent to restore state into.
            json_str: JSON string from save_state().

        Returns:
            The restored AgentState.

        Raises:
            ValueError: If the JSON is corrupted (AC-3.10).
        """
        return agent.restore_state(json_str)

    def save_state_to_file(
        self,
        agent: BaseAgent,
        filepath: str,
    ) -> None:
        """Save agent state to a file.

        Args:
            agent: The agent whose state to save.
            filepath: Path to the output file.
        """
        state_json = self.save_state(agent)
        if state_json is None:
            raise ValueError("Agent has no state to save")

        path = Path(filepath)
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "w", encoding="utf-8") as f:
            f.write(state_json)

        logger.info("Agent state saved to %s", filepath)

    def load_state_from_file(
        self,
        agent: BaseAgent,
        filepath: str,
    ) -> AgentState:
        """Load agent state from a file.

        AC-3.10: Corrupted state file → detect, log error, start fresh.

        Args:
            agent: The agent to restore state into.
            filepath: Path to the saved state file.

        Returns:
            The restored AgentState.

        Raises:
            ValueError: If the file is corrupted and cannot be parsed.
        """
        import json

        path = Path(filepath)
        if not path.exists():
            raise FileNotFoundError(f"State file not found: {filepath}")

        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()

            return self.load_state(agent, content)

        except (json.JSONDecodeError, ValueError) as e:
            logger.error(
                "Corrupted state file '%s': %s — starting fresh", filepath, e
            )
            raise ValueError(
                f"Corrupted state file '{filepath}': {e}. "
                f"Start a new agent run."
            ) from e

    # ────────────────────────────────────────────────────────────
    # Configuration
    # ────────────────────────────────────────────────────────────

    def load_config(self, config_path: str) -> None:
        """Load agent configuration from a YAML file (Section 4.1).

        Expected YAML structure:
            agents:
              default_agent: "reflective"
              react:
                type: "react"
                model_id: "deepseek-flash"
                max_steps: 15
                tools: ["read_file", "write_file"]
              reflective:
                type: "reflective"
                model_id: "deepseek-flash"
                max_steps: 10

        Args:
            config_path: Path to the YAML config file.
        """
        import yaml

        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        agents_section = data.get("agents", data)

        for name, cfg_dict in agents_section.items():
            if name == "default_agent":
                continue

            if isinstance(cfg_dict, dict):
                agent_type = cfg_dict.get("type", name)
                config = AgentConfig.from_dict(cfg_dict)
                self._configs[agent_type] = config
                logger.debug(
                    "Loaded config for agent '%s': model=%s, max_steps=%s",
                    name, config.model_id, config.max_steps,
                )

        self.default_agent_type = agents_section.get("default_agent", "reflective")
        logger.info(
            "Loaded agent config from %s: %d configs, default=%s",
            config_path,
            len(self._configs),
            self.default_agent_type,
        )

    # ────────────────────────────────────────────────────────────
    # Status helpers
    # ────────────────────────────────────────────────────────────

    def get_active_agents(self) -> dict[str, BaseAgent]:
        """Return dict of currently tracked active agents."""
        return dict(self._active_agents)

    def get_agent_state(self, agent_id: str) -> Optional[AgentState]:
        """Get the state of a tracked agent by ID."""
        agent = self._active_agents.get(agent_id)
        if agent:
            return agent.state
        return None
