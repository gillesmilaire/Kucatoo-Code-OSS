"""
Model Harness — Unified AI Orchestration Layer.

A middleware layer that wraps raw model APIs with intelligence,
memory, tools, workflows, scheduling, and personalization.

Architecture: Monolithic Core (H0-H5, H8) + MCP Satellites (H6, H7).

Usage:
    from model_harness import ModelHarness

    harness = ModelHarness(
        provider_mesh=KimiMesh(),
        tool_system=SandboxedToolSystem(),
        agent_framework=ReActFramework(),
        memory_systems=TieredMemory(),
    )

    result = await harness.query("Review this code for bugs")
"""

__version__ = "1.0.0"
__author__ = "Model Harness Team"

from model_harness.core.harness import ModelHarness
from model_harness.core.config import HarnessConfig
from model_harness.core.interfaces import (
    IProviderMesh,
    IToolSystem,
    IAgentFramework,
    IMemorySystems,
    IWorkflowScheduler,
    IUserProfiles,
)

__all__ = [
    "ModelHarness",
    "HarnessConfig",
    "IProviderMesh",
    "IToolSystem",
    "IAgentFramework",
    "IMemorySystems",
    "IWorkflowScheduler",
    "IUserProfiles",
]
