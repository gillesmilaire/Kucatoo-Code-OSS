"""
Team Roles — role definitions for role-based multi-agent teams.

Each role is a *specialization* of the existing agent types (react /
planner / reflective — see ``model_harness/agents/registry.py``), not a new
agent loop. A role pins four things:

  1. ``agent_type``     — which registered agent class runs the role.
  2. ``mode``           — capability policy from ``agents/modes.py``
                          (planner=PLAN, reviewer=EXPLORE read-only,
                          coder/tester=write modes). The ToolExecutor
                          enforces read-only modes; the mode's prompt
                          addendum is appended by BaseAgent.
  3. ``system_prompt``  — the role's specialization text.
  4. I/O contract       — which artifact the role consumes and which
                          machine-parseable artifact it must produce, so the
                          thin orchestrator can chain stages without
                          understanding the content:

      planner  goal (str)              → plan JSON (``{"steps": [...]}``)
      coder    plan step + feedback    → code-change report (str)
      reviewer code changes            → ``VERDICT: APPROVE|REQUEST_CHANGES``
      tester   code changes            → ``RESULT: PASS|FAIL``

Model routing: ``model_hint`` is a *cheap-model routing hint* resolved
against the harness provider registry (same convention as the compaction
summarizer's cheapest-model pick in ``agents/base.py``). An explicit
``model_id`` (here, in the preset, or in orchestrator overrides) always
wins over the hint.

This module is read-only against the rest of the codebase: it imports only
``agents/modes.py`` (stdlib-level) and never edits existing files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from model_harness.agents.modes import AgentMode


class RoleName(str, Enum):
    """Canonical team role identifiers."""

    PLANNER = "planner"
    CODER = "coder"
    REVIEWER = "reviewer"
    TESTER = "tester"


@dataclass
class RoleSpec:
    """Declarative role definition consumed by the team orchestrator.

    Attributes:
        name: Role identifier ("planner" / "coder" / ...). Custom roles may
            use any string; presets reference roles by this name.
        agent_type: Registered agent type in ``AgentRegistry`` ("react",
            "planner", "reflective").
        mode: Capability policy (``agents/modes.py``). Read-only modes are
            enforced by the ToolExecutor at tool-call time.
        system_prompt: Role specialization, injected as the agent's
            system-prompt override (BaseAgent prepends the mode addendum).
        input_contract: Human-readable description of the artifact consumed.
        output_contract: Human-readable description of the artifact produced.
        output_format: Machine-parseable marker contract the orchestrator
            relies on (plan JSON / VERDICT / RESULT).
        model_hint: Cheap-model routing hint — "cheap" (cheapest configured
            provider), "default" (harness default), or "strong" (harness
            default; reserved for callers that distinguish tiers).
        model_id: Explicit model override; wins over ``model_hint``.
        max_steps: Agent loop step budget for this role.
    """

    name: str
    agent_type: str
    mode: AgentMode
    system_prompt: str
    input_contract: str
    output_contract: str
    output_format: str
    model_hint: str = "default"
    model_id: Optional[str] = None
    max_steps: int = 10

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "agent_type": self.agent_type,
            "mode": self.mode.value,
            "system_prompt": self.system_prompt,
            "input_contract": self.input_contract,
            "output_contract": self.output_contract,
            "output_format": self.output_format,
            "model_hint": self.model_hint,
            "model_id": self.model_id,
            "max_steps": self.max_steps,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RoleSpec":
        return cls(
            name=d["name"],
            agent_type=d.get("agent_type", "react"),
            mode=AgentMode(d.get("mode", AgentMode.WRITE_TEST.value)),
            system_prompt=d.get("system_prompt", ""),
            input_contract=d.get("input_contract", ""),
            output_contract=d.get("output_contract", ""),
            output_format=d.get("output_format", ""),
            model_hint=d.get("model_hint", "default"),
            model_id=d.get("model_id"),
            max_steps=d.get("max_steps", 10),
        )


# ================================================================
# Built-in role definitions
# ================================================================

PLANNER = RoleSpec(
    name=RoleName.PLANNER.value,
    agent_type="planner",
    mode=AgentMode.PLAN,
    system_prompt=(
        "You are the PLANNER on a feature team. Decompose the feature goal "
        "into a small, ordered list of implementation steps a coder can "
        "execute one at a time. Investigate with read-only tools first; "
        "never modify anything. Your final answer MUST be a single JSON "
        'object of the form {"steps": [{"id": "step-1", "title": "...", '
        '"description": "..."}]} and nothing else — the orchestrator parses '
        "it mechanically."
    ),
    input_contract="Feature goal (natural language string).",
    output_contract='Plan JSON: {"steps": [{"id", "title", "description"}]}.',
    output_format="FINAL_ANSWER containing a JSON object with a 'steps' list.",
    model_hint="default",
    max_steps=8,
)

CODER = RoleSpec(
    name=RoleName.CODER.value,
    agent_type="react",
    mode=AgentMode.WRITE_NO_TEST,
    system_prompt=(
        "You are the CODER on a feature team. Implement exactly the plan "
        "step you are given — no more, no less. Write clean, minimal code "
        "and explain each file you create or modify. Do NOT run tests or "
        "builds; the tester role verifies your work. When you receive "
        "reviewer/tester feedback, treat it as the authoritative list of "
        "changes to make. Finish with a concise change report: files "
        "touched and what changed in each."
    ),
    input_contract="One plan step (+ accumulated change report + reviewer/tester feedback on retries).",
    output_contract="Code-change report (files touched, what changed).",
    output_format="Free-text change report; consumed by reviewer and tester.",
    model_hint="default",
    max_steps=12,
)

REVIEWER = RoleSpec(
    name=RoleName.REVIEWER.value,
    agent_type="reflective",
    mode=AgentMode.EXPLORE,
    system_prompt=(
        "You are the REVIEWER on a feature team. Grade the coder's change "
        "report against the plan: correctness, completeness, scope "
        "discipline, and obvious defects. You are read-only — inspect, "
        "never modify. Your final answer MUST start with exactly one of "
        "'VERDICT: APPROVE' or 'VERDICT: REQUEST_CHANGES'. When requesting "
        "changes, add a 'FEEDBACK:' section with a concrete, actionable "
        "list the coder can apply directly."
    ),
    input_contract="Plan JSON + the coder's accumulated change report.",
    output_contract="Review verdict with optional feedback.",
    output_format="VERDICT: APPROVE | VERDICT: REQUEST_CHANGES (+ FEEDBACK: ...).",
    model_hint="cheap",  # grading is cheaper than generating — route down
    max_steps=8,
)

TESTER = RoleSpec(
    name=RoleName.TESTER.value,
    agent_type="react",
    mode=AgentMode.WRITE_TEST,
    system_prompt=(
        "You are the TESTER on a feature team. Verify the implemented "
        "changes actually work: run the relevant tests, validators, or "
        "build commands, and write a minimal test if coverage is missing "
        "for the new behavior. Your final answer MUST start with exactly "
        "one of 'RESULT: PASS' or 'RESULT: FAIL', followed by the evidence "
        "(commands run, outcomes, failures)."
    ),
    input_contract="Plan JSON + the coder's accumulated change report.",
    output_contract="Test verdict with evidence.",
    output_format="RESULT: PASS | RESULT: FAIL (+ evidence).",
    model_hint="cheap",
    max_steps=12,
)


ROLES: dict[str, RoleSpec] = {
    r.name: r for r in (PLANNER, CODER, REVIEWER, TESTER)
}


def get_role(name: str) -> RoleSpec:
    """Look up a built-in role by name.

    Raises:
        KeyError: If the role name is unknown.
    """
    if name not in ROLES:
        raise KeyError(
            f"Unknown team role: '{name}'. Available: {sorted(ROLES)}"
        )
    return ROLES[name]


def resolve_model_for_hint(
    registry: Optional[dict],
    hint: str,
) -> Optional[str]:
    """Resolve a model routing hint against the provider registry.

    Follows the cheapest-model convention used by the compaction
    summarizer (``agents/base.py:_resolve_compaction_model_id``): "cheap"
    picks the configured provider with the lowest combined per-1k input +
    output cost. "default"/"strong" return None, meaning *defer to the
    harness default model* — the teams layer does not assume a tier
    taxonomy the registry doesn't have.

    Args:
        registry: ``harness.registry`` — dict of model_id → ProviderConfig.
        hint: "cheap" | "default" | "strong".

    Returns:
        A model_id, or None to defer to the harness/agent default.
    """
    if hint != "cheap" or not registry:
        return None
    best_id, best_cost = None, None
    for model_id, cfg in registry.items():
        cost = (
            getattr(cfg, "cost_per_1k_input", 0.0)
            + getattr(cfg, "cost_per_1k_output", 0.0)
        )
        if best_cost is None or cost < best_cost:
            best_id, best_cost = model_id, cost
    return best_id
