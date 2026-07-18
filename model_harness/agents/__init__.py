"""
Agent Framework (Phase 3) — Public API exports.

Importable as: from model_harness.agents import ReActAgent, ReflectiveAgent, ...
"""

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import (
    AgentConfig,
    AgentRunResult,
    AgentState,
    AgentStatus,
    AgentStep,
    LoopDetector,
)
from model_harness.agents.framework import AgentFramework
from model_harness.agents.modes import AgentMode, ModePolicy, POLICIES, parse_mode
from model_harness.agents.planning import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.agents.registry import (
    AgentRegistry,
    create_default_registry,
)

__all__ = [
    # Core classes
    "BaseAgent",
    "ReActAgent",
    "PlanningAgent",
    "ReflectiveAgent",
    # Framework
    "AgentFramework",
    "AgentRegistry",
    "create_default_registry",
    # DTOs
    "AgentStatus",
    "AgentStep",
    "AgentState",
    "AgentConfig",
    "AgentRunResult",
    "LoopDetector",
    # Modes
    "AgentMode",
    "ModePolicy",
    "POLICIES",
    "parse_mode",
]
