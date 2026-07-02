"""
Convenience factory for creating pre-configured harness instances.

Provides quick-start functions for common deployment patterns.
"""

from __future__ import annotations

from typing import Optional

from model_harness.core.config import (
    HarnessConfig,
    DEFAULT_PROVIDERS,
)
from model_harness.core.interfaces import ModelConfig
from model_harness.core.harness import ModelHarness
from model_harness.core.interfaces import ModelConfig
from model_harness.provider_mesh import ProviderMesh, RoutingStrategy
from model_harness.tool_system import ToolSystem
from model_harness.agent_framework import ReActFramework, AgentStrategy
from model_harness.memory_systems import TieredMemory
from model_harness.workflow_scheduler import DAGScheduler
from model_harness.user_profiles import UserProfileStore

logger = logging.getLogger(__name__)


def _resolve_models(models: list | None) -> list[ModelConfig]:
    """Convert a list of ProviderConfig / dict into ModelConfig objects."""
    if models is None:
        models = DEFAULT_PROVIDERS
    resolved = []
    for m in models:
        if isinstance(m, ModelConfig):
            resolved.append(m)
        elif isinstance(m, dict):
            resolved.append(ModelConfig(**m))
        else:
            # Assume it's a ProviderConfig or compatible dataclass — convert via fields
            resolved.append(ModelConfig(
                model_id=m.model_id,
                provider=m.provider,
                api_base=m.api_base,
                api_key_env=m.api_key_env,
                cost_per_1k_input=getattr(m, "cost_per_1k_input", 0.0),
                cost_per_1k_output=getattr(m, "cost_per_1k_output", 0.0),
                max_context_window=getattr(m, "max_context_window", 128_000),
                supports_tools=getattr(m, "supports_tools", True),
                supports_vision=getattr(m, "supports_vision", False),
                supports_structured_output=getattr(m, "supports_structured_output", False),
                priority=getattr(m, "priority", 10),
                rate_limit_rpm=getattr(m, "rate_limit_rpm", 60),
                tags=getattr(m, "tags", []),
            ))
    return resolved


def create_minimal_harness(
    *,
    models: list | None = None,
    default_strategy: str = RoutingStrategy.LEAST_COST,
    sandbox_enabled: bool = True,
    config: HarnessConfig | None = None,
) -> ModelHarness:
    """
    Create a minimal harness with provider mesh + tool system only.

    Use this for:
    - Simple prompt → response scenarios
    - Direct model access with routing
    - Testing and development

    Example:
        harness = create_minimal_harness()
        response = await harness.query("What is the capital of France?")
    """
    mesh = ProviderMesh(
        models=_resolve_models(models),
        default_strategy=default_strategy,
    )

    tool_system = ToolSystem(sandbox_enabled=sandbox_enabled)

    return ModelHarness(
        provider_mesh=mesh,
        tool_system=tool_system,
        config=config or HarnessConfig(),
    )


def create_agent_harness(
    *,
    models: list | None = None,
    default_strategy: str = RoutingStrategy.LEAST_COST,
    agent_strategy: AgentStrategy = AgentStrategy.REACT,
    max_steps: int = 15,
    enable_planning: bool = True,
    enable_self_correction: bool = True,
    use_memory: bool = True,
    config: HarnessConfig | None = None,
) -> ModelHarness:
    """
    Create a full agent-capable harness with memory.

    Use this for:
    - Autonomous agent tasks
    - Multi-step reasoning with tools
    - Long-running research/analysis tasks

    Example:
        harness = create_agent_harness()
        result = await harness.query(
            "Analyze the performance of this Python code and suggest optimizations",
            use_agent=True,
        )
    """
    mesh = ProviderMesh(
        models=_resolve_models(models),
        default_strategy=default_strategy,
    )

    tool_system = ToolSystem(sandbox_enabled=True)

    memory = TieredMemory(
        stm_enabled=True,
        mtm_enabled=use_memory,
        ltm_enabled=use_memory,
    ) if use_memory else None

    agent = ReActFramework(
        provider_mesh=mesh,
        tool_system=tool_system,
        memory_systems=memory,
        default_strategy=agent_strategy,
        max_steps=max_steps,
        enable_planning=enable_planning,
        enable_self_correction=enable_self_correction,
    )

    return ModelHarness(
        provider_mesh=mesh,
        tool_system=tool_system,
        agent_framework=agent,
        memory_systems=memory,
        config=config or HarnessConfig(),
    )


def create_full_harness(
    *,
    models: list | None = None,
    default_strategy: str = RoutingStrategy.LEAST_COST,
    agent_strategy: AgentStrategy = AgentStrategy.REACT,
    use_memory: bool = True,
    use_workflows: bool = True,
    use_user_profiles: bool = True,
    config: HarnessConfig | None = None,
) -> ModelHarness:
    """
    Create the full production harness with all modules.

    Use this for:
    - Production deployments
    - Full orchestration platform
    - Multi-agent workflows with scheduling

    Example:
        harness = create_full_harness(config=HarnessConfig.from_yaml("config.yaml"))
        response = await harness.query("Run the daily report generation workflow")
    """
    mesh = ProviderMesh(
        models=_resolve_models(models),
        default_strategy=default_strategy,
    )

    tool_system = ToolSystem(sandbox_enabled=True)

    memory = TieredMemory(
        stm_enabled=True,
        mtm_enabled=use_memory,
        ltm_enabled=use_memory,
    ) if use_memory else None

    agent = ReActFramework(
        provider_mesh=mesh,
        tool_system=tool_system,
        memory_systems=memory,
        default_strategy=agent_strategy,
        enable_planning=True,
        enable_self_correction=True,
    )

    workflow_scheduler = DAGScheduler(
        agent_framework=agent,
        tool_system=tool_system,
        memory_systems=memory,
    ) if use_workflows else None

    user_profiles = UserProfileStore() if use_user_profiles else None

    return ModelHarness(
        provider_mesh=mesh,
        tool_system=tool_system,
        agent_framework=agent,
        memory_systems=memory,
        workflow_scheduler=workflow_scheduler,
        user_profiles=user_profiles,
        config=config or HarnessConfig(),
    )


# ─── Async factory (with initialization) ─────────────────────

async def create_and_init(
    factory_fn,
    **kwargs,
) -> ModelHarness:
    """
    Create and initialize a harness in one step.

    Example:
        harness = await create_and_init(create_agent_harness)
        response = await harness.query("Hello!")
    """
    harness = factory_fn(**kwargs)
    await harness.initialize()
    return harness
