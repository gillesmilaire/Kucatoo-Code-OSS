"""
Teams (role-based multi-agent orchestration) — Public API exports.

New self-contained package built *on top of* the existing agents /
workflow layers without editing them:

  - ``teams.roles``         — planner / coder / reviewer / tester role specs
  - ``teams.gates``         — HITL approval-gate abstraction + auto/callback gates
  - ``teams.presets``       — declarative team topologies ("feature-team",
                              "review-pair")
  - ``teams.orchestrator``  — thin decompose → dispatch → gate → integrate
                              state machine with retry/escalation

Production wiring (constructor injection, no factory edits required)::

    from model_harness.agents import AgentFramework
    from model_harness.teams import TeamOrchestrator

    framework = harness.agent_framework          # already wired by factory
    orchestrator = TeamOrchestrator(framework, preset_name="feature-team")
    report = await orchestrator.run("Add CSV export to the recipe list")
"""

from model_harness.teams.gates import (
    ApprovalGate,
    AutoApproveGate,
    CallbackGate,
    GateDecision,
    GateRequest,
    resolve_gate,
)
from model_harness.teams.orchestrator import (
    RoleRunOutput,
    StageRecord,
    TeamOrchestrator,
    TeamState,
    parse_plan,
    parse_test_result,
    parse_verdict,
)
from model_harness.teams.presets import (
    PRESETS,
    TeamPreset,
    get_preset,
    load_preset,
)
from model_harness.teams.roles import (
    ROLES,
    RoleName,
    RoleSpec,
    get_role,
    resolve_model_for_hint,
)

__all__ = [
    # Roles
    "RoleName",
    "RoleSpec",
    "ROLES",
    "get_role",
    "resolve_model_for_hint",
    # Gates
    "ApprovalGate",
    "AutoApproveGate",
    "CallbackGate",
    "GateRequest",
    "GateDecision",
    "resolve_gate",
    # Presets
    "TeamPreset",
    "PRESETS",
    "get_preset",
    "load_preset",
    # Orchestrator
    "TeamOrchestrator",
    "TeamState",
    "RoleRunOutput",
    "StageRecord",
    "parse_plan",
    "parse_verdict",
    "parse_test_result",
]
