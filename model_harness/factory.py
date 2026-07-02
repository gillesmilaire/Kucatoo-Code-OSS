"""
Factory functions for quick-start harness creation.

These functions pre-wire common module combinations so users
don't need to manually compose every phase module.

Usage:
    from model_harness.factory import create_minimal_harness
    harness = create_minimal_harness()
"""

from __future__ import annotations

from typing import Optional

from model_harness.core.config import (
    DEFAULT_PROVIDERS,
    HarnessConfig,
    ProviderConfig,
)
from model_harness.core.harness import ModelHarness


def create_minimal_harness(
    models: Optional[list[ProviderConfig]] = None,
    config: Optional[HarnessConfig] = None,
) -> ModelHarness:
    """Create a harness with just provider configs registered.

    No modules are plugged in. This is the lightest-weight setup.

    Args:
        models:  Override the default provider list. If None, uses DEFAULT_PROVIDERS.
        config:  Override the entire harness config. If None, builds from models.

    Returns:
        A ModelHarness instance ready for module composition.
    """
    if config:
        return ModelHarness(config=config)
    return ModelHarness(providers=models)


def create_agent_harness(
    models: Optional[list[ProviderConfig]] = None,
    use_memory: bool = False,
) -> ModelHarness:
    """Create a harness pre-wired for agent queries.

    NOTE: This is a placeholder for Phase 2+. In Phase 0, it simply
    creates a harness and notes that tools/agent modules will be
    plugged in once those phases are implemented.

    Args:
        models:      Override the default provider list.
        use_memory:  If True, will plug in memory systems (Phase 4).

    Returns:
        A ModelHarness instance.
    """
    harness = ModelHarness(providers=models)
    # Future: harness.use(ToolSystem())
    # Future: harness.use(ReActFramework(...))
    # Future: if use_memory: harness.use(TieredMemory(...))
    return harness


def create_full_harness(
    models: Optional[list[ProviderConfig]] = None,
    use_workflows: bool = False,
    use_user_profiles: bool = False,
) -> ModelHarness:
    """Create a harness with all available modules plugged in.

    NOTE: This is a placeholder for Phase 5+. In Phase 0, it creates
    a harness and notes which modules will be available once all
    phases are implemented.

    Args:
        models:            Override the default provider list.
        use_workflows:     If True, will plug in workflow scheduler (Phase 5).
        use_user_profiles: If True, will plug in user profiles (Phase 8).

    Returns:
        A ModelHarness instance.
    """
    harness = ModelHarness(providers=models)
    # Future: harness.use(ProviderMesh(...))
    # Future: harness.use(ToolSystem())
    # Future: harness.use(ReActFramework(...))
    # Future: harness.use(TieredMemory(...))
    # Future: if use_workflows: harness.use(DAGScheduler(...))
    # Future: if use_user_profiles: harness.use(UserProfileStore(...))
    return harness
