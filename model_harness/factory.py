"""
Factory functions for quick-start harness creation.

These factories wrap common compositions of modules so users don't need
to manually wire every dependency.
"""

from __future__ import annotations

from typing import Optional

from model_harness.core.config import (
    HarnessConfig,
    ProviderConfig,
    DEFAULT_PROVIDERS,
    DEFAULT_PROVIDER,
)
from model_harness.core.harness import ModelHarness


def create_minimal_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
) -> ModelHarness:
    """Create a minimal harness with model registry only.

    No provider mesh, agent, or other modules are plugged in.
    The harness can still query models once a provider mesh is added.

    Args:
        config: Optional HarnessConfig. If None, a default is used.
        models: Optional list of provider configs. If None, uses DEFAULT_PROVIDERS.

    Returns:
        A ModelHarness instance ready for further configuration.
    """
    if config is None:
        config = HarnessConfig(providers=models or list(DEFAULT_PROVIDERS))
    elif models is not None:
        config.providers = models

    harness = ModelHarness(config=config)
    return harness


def create_agent_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
    use_memory: bool = False,
) -> ModelHarness:
    """Create a harness with agent capabilities.

    Note: In Phase 0, this creates the same harness as create_minimal_harness
    because actual provider mesh and agent framework implementations come in
    later phases. This factory is a placeholder for future phases.

    Args:
        config: Optional HarnessConfig.
        models: Optional list of provider configs.
        use_memory: If True, will wire memory systems (Phase 4).

    Returns:
        A ModelHarness instance.
    """
    return create_minimal_harness(config=config, models=models)


def create_full_harness(
    config: Optional[HarnessConfig] = None,
    models: Optional[list[ProviderConfig]] = None,
    use_workflows: bool = False,
    use_user_profiles: bool = False,
) -> ModelHarness:
    """Create a full-featured harness with all available modules.

    Note: In Phase 0, this creates the same harness as create_minimal_harness
    because actual implementations come in later phases. This factory is a
    placeholder.

    Args:
        config: Optional HarnessConfig.
        models: Optional list of provider configs.
        use_workflows: If True, will wire workflow scheduler (Phase 5).
        use_user_profiles: If True, will wire user profiles (Phase 8).

    Returns:
        A ModelHarness instance.
    """
    return create_minimal_harness(config=config, models=models)
