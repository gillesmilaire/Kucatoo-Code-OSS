"""
Team Presets — declarative team topologies.

A preset is pure configuration: which roles run, in what order, how many
review/test retry loops are allowed, which stage outputs require a human
gate, and any per-role model overrides. New topologies are added by adding
a ``TeamPreset`` entry — no orchestrator code changes.

Built-ins:
  - "feature-team": planner → coder → reviewer → tester, with a human gate
    on the plan and the always-on escalation gate after retry exhaustion.
  - "review-pair":  coder → reviewer only (no planner — the goal is the
    plan; no tester), reviewer verdict drives the retry loop.

Stage names used by ``gated_stages`` are the pipeline stage identifiers:
"plan", "code", "review", "test", "integrate". The "escalation" gate is
structural (it *is* the retry-exhaustion path) and is always consulted,
though an AutoApproveGate may satisfy it for unattended runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from model_harness.teams.roles import ROLES


@dataclass
class TeamPreset:
    """Declarative team topology.

    Attributes:
        name: Preset identifier.
        roles: Role names (keys of ``teams.roles.ROLES`` or a custom role
            map) in pipeline order. "planner" first is optional; without it
            the goal itself is treated as a single-step plan. "reviewer" /
            "tester" are the verification stages; their rejections drive
            the retry-with-feedback loop.
        max_retries: Shared budget of verification-rejection loops
            (reviewer REQUEST_CHANGES or tester FAIL) before escalation.
        gated_stages: Stage names whose artifacts need gate approval
            before the pipeline proceeds.
        model_overrides: role name → model_id; wins over role model hints.
        description: Human-readable summary.
    """

    name: str
    roles: list[str]
    max_retries: int = 2
    gated_stages: list[str] = field(default_factory=list)
    model_overrides: dict[str, str] = field(default_factory=dict)
    description: str = ""

    def validate(self, known_roles: Optional[dict] = None) -> None:
        """Check the preset references known roles.

        Raises:
            ValueError: On unknown role names.
        """
        known = known_roles or ROLES
        unknown = [r for r in self.roles if r not in known]
        if unknown:
            raise ValueError(
                f"Preset '{self.name}' references unknown roles: {unknown}. "
                f"Known: {sorted(known)}"
            )
        if not self.roles:
            raise ValueError(f"Preset '{self.name}' has no roles.")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "roles": list(self.roles),
            "max_retries": self.max_retries,
            "gated_stages": list(self.gated_stages),
            "model_overrides": dict(self.model_overrides),
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "TeamPreset":
        return cls(
            name=d["name"],
            roles=list(d.get("roles", [])),
            max_retries=d.get("max_retries", 2),
            gated_stages=list(d.get("gated_stages", [])),
            model_overrides=dict(d.get("model_overrides", {})),
            description=d.get("description", ""),
        )


PRESETS: dict[str, TeamPreset] = {
    "feature-team": TeamPreset(
        name="feature-team",
        roles=["planner", "coder", "reviewer", "tester"],
        max_retries=2,
        gated_stages=["plan"],
        description=(
            "Full feature pipeline: planner decomposes the goal, coder "
            "implements step by step, reviewer grades with a retry loop, "
            "tester verifies, then integrate + summarize. Plan requires "
            "gate approval; retry exhaustion escalates to a human gate."
        ),
    ),
    "review-pair": TeamPreset(
        name="review-pair",
        roles=["coder", "reviewer"],
        max_retries=2,
        gated_stages=[],
        description=(
            "Minimal pair: coder implements the goal directly (no planner, "
            "no tester), reviewer approves or bounces it back with "
            "feedback; exhaustion escalates."
        ),
    ),
}


def get_preset(name: str) -> TeamPreset:
    """Look up a built-in preset by name.

    Raises:
        KeyError: If the preset name is unknown.
    """
    if name not in PRESETS:
        raise KeyError(
            f"Unknown team preset: '{name}'. Available: {sorted(PRESETS)}"
        )
    preset = PRESETS[name]
    preset.validate()
    return preset


def load_preset(config: dict) -> TeamPreset:
    """Build and validate a preset from a declarative config dict.

    Accepts the same shape as :meth:`TeamPreset.to_dict`, so callers can
    keep team topologies in YAML/JSON next to the agent config. A config
    may also name a built-in via ``{"extends": "feature-team", ...}`` and
    override individual fields.
    """
    config = dict(config)
    base_name = config.pop("extends", None)
    if base_name:
        merged = get_preset(base_name).to_dict()
        merged.update({k: v for k, v in config.items() if v is not None})
        config = merged
    preset = TeamPreset.from_dict(config)
    preset.validate()
    return preset
