"""
Team Orchestrator — thin coordinator for role-based multi-agent teams.

Pipeline (decompose → dispatch → gate → integrate):

    planner  → plan JSON (gated when the preset marks "plan")
    coder    → implements each plan step (retry loop target)
    reviewer → VERDICT: APPROVE | REQUEST_CHANGES + FEEDBACK
    tester   → RESULT: PASS | FAIL + evidence
    integrate→ summary + (gated when the preset marks "integrate")

The orchestrator is deliberately THIN: it owns no reasoning loops. Each
stage constructs an existing agent through the injected framework (the
same ``AgentFramework.create_agent`` / ``run_agent`` path the web app and
``factory.py`` use — see ``agents/framework.py``) with the role's mode and
system prompt, runs it once, and parses the role's machine-readable output
contract. All policy lives in data: roles (``teams/roles.py``), presets
(``teams/presets.py``), gates (``teams/gates.py``).

Retry / escalation policy:
  - A reviewer REQUEST_CHANGES or tester FAIL routes the feedback back to
    the coder and re-runs the code → verify stages.
  - The shared retry budget is ``preset.max_retries`` (or the constructor
    override). When it is exhausted the run escalates to the "escalation"
    gate: a human approves the artifact as-is (pipeline continues to any
    remaining verification) or rejects it (run ends ESCALATED).

Agent construction seam: production callers pass an ``AgentFramework``;
tests pass a scripted ``runner`` callable instead. No harness internals are
reimplemented here, and no existing file is edited by this package.
"""

from __future__ import annotations

import inspect
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Optional

from model_harness.teams.gates import (
    ApprovalGate,
    GateDecision,
    GateRequest,
    resolve_gate,
)
from model_harness.teams.presets import TeamPreset, get_preset
from model_harness.teams.roles import ROLES, RoleSpec, resolve_model_for_hint

logger = logging.getLogger(__name__)


class TeamState(str, Enum):
    """Orchestrator state machine.

    Transitions:
        IDLE → PLANNING | CODING (planner-less presets)
        PLANNING → GATING(plan) → CODING | FAILED
        CODING → REVIEWING | TESTING | INTEGRATING | FAILED
        REVIEWING → CODING (retry) | ESCALATING (exhausted) | TESTING | INTEGRATING
        TESTING → CODING (retry) | ESCALATING (exhausted) | INTEGRATING
        ESCALATING → GATING(escalation) → TESTING | INTEGRATING | ESCALATED
        INTEGRATING → GATING(integrate) → COMPLETED
        COMPLETED / FAILED / ESCALATED → (terminal)
    """

    IDLE = "idle"
    PLANNING = "planning"
    CODING = "coding"
    REVIEWING = "reviewing"
    TESTING = "testing"
    GATING = "gating"
    ESCALATING = "escalating"
    INTEGRATING = "integrating"
    COMPLETED = "completed"
    FAILED = "failed"
    ESCALATED = "escalated"


@dataclass
class RoleRunOutput:
    """Normalized output of one role stage, whatever ran it (real agent
    via the framework, or a scripted fake in tests)."""

    output: str
    tokens: int = 0
    cost_usd: float = 0.0
    model_used: str = ""
    notices: list = field(default_factory=list)


# Runner seam: (role, stage_prompt, context) → RoleRunOutput, sync or async.
RoleRunner = Callable[
    [RoleSpec, str, dict],
    Any,
]


@dataclass
class StageRecord:
    """Structured log entry for one stage execution — the teams-level
    analogue of the agents' AgentStep record."""

    stage: str
    role: str
    attempt: int
    status: str  # "completed" | "failed"
    output: str = ""
    parsed: Optional[dict] = None
    feedback: str = ""
    tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    model_used: str = ""
    notices: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "role": self.role,
            "attempt": self.attempt,
            "status": self.status,
            "output": self.output,
            "parsed": self.parsed,
            "feedback": self.feedback,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "model_used": self.model_used,
            "notices": list(self.notices),
        }


# ================================================================
# Output-contract parsing (planner JSON / reviewer verdict / tester result)
# ================================================================

def parse_plan(output: str, fallback_description: str = "") -> list[dict]:
    """Extract the planner's step list from its output.

    Looks for a JSON object with a "steps" list (fenced block or raw).
    Falls back to a single synthetic step so an unstructured planner answer
    never wedges the pipeline.
    """
    steps = _extract_json_object(output)
    if steps and isinstance(steps.get("steps"), list) and steps["steps"]:
        normalized = []
        for i, s in enumerate(steps["steps"], 1):
            if isinstance(s, dict):
                normalized.append({
                    "id": str(s.get("id", f"step-{i}")),
                    "title": str(s.get("title", f"Step {i}")),
                    "description": str(s.get("description", s.get("title", ""))),
                })
            else:
                normalized.append({
                    "id": f"step-{i}",
                    "title": f"Step {i}",
                    "description": str(s),
                })
        return normalized
    return [{
        "id": "step-1",
        "title": "Implement the goal",
        "description": fallback_description or output.strip(),
    }]


def parse_verdict(output: str) -> tuple[bool, str]:
    """Parse the reviewer's verdict contract.

    Returns:
        (approved, feedback). APPROVE → (True, ""). REQUEST_CHANGES /
        REJECT → (False, feedback from the FEEDBACK: section, or the full
        output when no marker is present). Unparseable output is a
        rejection — the safe default for a quality gate.
    """
    text = output.strip()
    upper = text.upper()
    if "VERDICT: APPROVE" in upper or upper.startswith("APPROVE"):
        return True, ""
    feedback = text
    marker = upper.find("FEEDBACK:")
    if marker != -1:
        feedback = text[marker + len("FEEDBACK:"):].strip()
    return False, feedback


def parse_test_result(output: str) -> tuple[bool, str]:
    """Parse the tester's result contract.

    Returns:
        (passed, evidence). Unparseable output counts as FAIL — the tester
        must state its verdict explicitly.
    """
    text = output.strip()
    upper = text.upper()
    if "RESULT: PASS" in upper or upper.startswith("PASS"):
        return True, text
    return False, text


def _extract_json_object(text: str) -> Optional[dict]:
    """Best-effort extraction of the first JSON object in ``text``."""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


# ================================================================
# Orchestrator
# ================================================================

class TeamOrchestrator:
    """Runs a feature task through a role-based team pipeline.

    Args:
        framework: An ``AgentFramework`` (or anything with compatible
            ``create_agent`` / ``run_agent`` methods). Required unless a
            ``runner`` is injected.
        preset: Explicit ``TeamPreset``; wins over ``preset_name``.
        preset_name: Built-in preset name ("feature-team", "review-pair").
        gates: stage name → ``ApprovalGate`` (e.g. {"plan": CallbackGate(...)}).
        default_gate: Explicit fallback gate. Omitted gates fail closed;
            inject ``AutoApproveGate`` for intentional unattended runs.
        runner: Scripted stage runner (tests). When provided, the framework
            is not touched. Contract: ``runner(role, prompt, context)`` →
            ``RoleRunOutput`` (or a plain string), sync or async.
        max_retries: Override the preset's retry budget.
        model_overrides: role name → model_id; wins over preset overrides
            and role model hints.
        roles: Custom role map (defaults to the built-in ``ROLES``).
    """

    def __init__(
        self,
        framework: Any = None,
        *,
        preset: Optional[TeamPreset] = None,
        preset_name: str = "feature-team",
        gates: Optional[dict[str, ApprovalGate]] = None,
        default_gate: Optional[ApprovalGate] = None,
        runner: Optional[RoleRunner] = None,
        max_retries: Optional[int] = None,
        model_overrides: Optional[dict[str, str]] = None,
        roles: Optional[dict[str, RoleSpec]] = None,
    ) -> None:
        self.framework = framework
        self.preset = preset or get_preset(preset_name)
        self.roles = roles or ROLES
        self.preset.validate(self.roles)
        self.gates = gates or {}
        self.default_gate = default_gate
        self.runner = runner or self._framework_runner
        if framework is None and runner is None:
            raise ValueError(
                "TeamOrchestrator needs an AgentFramework or a scripted "
                "runner — pass one of them."
            )
        self.max_retries = (
            max_retries if max_retries is not None else self.preset.max_retries
        )
        self.model_overrides = model_overrides or {}

        # Run observability state (reset per run).
        self.state = TeamState.IDLE
        self.run_id = ""
        self.transitions: list[dict] = []
        self.stage_records: list[StageRecord] = []
        self.gate_records: list[dict] = []

    # ────────────────────────────────────────────────────────────
    # Public API
    # ────────────────────────────────────────────────────────────

    async def run(self, goal: str, *, context: Optional[dict] = None) -> dict:
        """Run the full team pipeline and return the TeamRun report dict."""
        self.run_id = f"team_{uuid.uuid4().hex[:12]}"
        started = datetime.now()
        self.transitions = []
        self.stage_records = []
        self.gate_records = []
        self.state = TeamState.IDLE
        run_context = dict(context or {})

        tokens_by_role: dict[str, int] = {}
        artifacts: dict[str, Any] = {}
        retries_used = 0
        final_summary = ""

        try:
            # ── 1. Decompose ────────────────────────────────────
            if "planner" in self.preset.roles:
                plan = await self._stage_plan(goal, tokens_by_role)
            else:
                plan = parse_plan("", fallback_description=goal)
            artifacts["plan"] = plan

            if "plan" in self.preset.gated_stages:
                decision = await self._gate(
                    stage="plan", role="planner", artifact=plan,
                    summary=f"Approve the plan ({len(plan)} step(s))?",
                )
                if not decision.approved:
                    self._transition(TeamState.FAILED, "plan rejected at gate")
                    return self._report(
                        goal, started, "failed",
                        tokens_by_role, artifacts, retries_used,
                        summary=f"Plan rejected at gate: {decision.feedback}",
                    )

            # ── 2. Dispatch + 3. verify-with-retry loop ─────────
            feedback = ""
            code_artifact = ""
            verdict_ok = False
            tests_ok = "tester" not in self.preset.roles
            escalated_approved = False

            while True:
                code_artifact = await self._stage_code(
                    goal, plan, feedback, tokens_by_role, run_context,
                )
                artifacts["code"] = code_artifact
                verdict_ok = True
                rejection_feedback = ""

                if "reviewer" in self.preset.roles:
                    verdict_ok, review_feedback = await self._stage_review(
                        goal, plan, code_artifact, tokens_by_role, run_context,
                    )
                    artifacts["review"] = {
                        "approved": verdict_ok, "feedback": review_feedback,
                    }
                    if not verdict_ok:
                        rejection_feedback = review_feedback

                if verdict_ok and "tester" in self.preset.roles:
                    tests_ok, test_evidence = await self._stage_test(
                        goal, plan, code_artifact, tokens_by_role, run_context,
                    )
                    artifacts["tests"] = {
                        "passed": tests_ok, "evidence": test_evidence,
                    }
                    if not tests_ok:
                        rejection_feedback = (
                            "Test failures reported by the tester:\n"
                            + test_evidence
                        )

                if verdict_ok and tests_ok:
                    break  # ── accepted → integrate ─────────────

                # Rejection: retry with feedback, bounded by max_retries.
                retries_used += 1
                if retries_used > self.max_retries:
                    decision = await self._gate(
                        stage="escalation",
                        role="",
                        attempt=retries_used - 1,
                        artifact={
                            "goal": goal,
                            "code": code_artifact,
                            "last_feedback": rejection_feedback,
                            "review": artifacts.get("review"),
                            "tests": artifacts.get("tests"),
                        },
                        summary=(
                            f"Retries exhausted ({self.max_retries}). "
                            "Accept the artifact as-is, or reject to end "
                            "the run?"
                        ),
                        metadata={"last_feedback": rejection_feedback},
                    )
                    if decision.approved:
                        escalated_approved = True
                        break
                    self._transition(
                        TeamState.ESCALATED,
                        f"human rejected after {retries_used - 1} retries",
                    )
                    return self._report(
                        goal, started, "escalated",
                        tokens_by_role, artifacts, retries_used,
                        summary=(
                            "Escalated to human gate after retry "
                            f"exhaustion; rejected. {decision.feedback}"
                        ),
                    )
                feedback = rejection_feedback
                logger.info(
                    "Team run %s: retry %d/%d with feedback",
                    self.run_id, retries_used, self.max_retries,
                )

            # ── 4. Integrate ────────────────────────────────────
            self._transition(TeamState.INTEGRATING, "verification passed")
            final_summary = self._build_summary(
                goal, plan, code_artifact, artifacts,
                retries_used, escalated_approved,
            )
            if "integrate" in self.preset.gated_stages:
                decision = await self._gate(
                    stage="integrate", role="",
                    artifact={"summary": final_summary, "code": code_artifact},
                    summary="Approve final integration?",
                )
                if not decision.approved:
                    self._transition(
                        TeamState.FAILED, "integration rejected at gate"
                    )
                    return self._report(
                        goal, started, "failed",
                        tokens_by_role, artifacts, retries_used,
                        summary=f"Integration rejected: {decision.feedback}",
                    )

            self._transition(TeamState.COMPLETED, "pipeline finished")
            return self._report(
                goal, started, "completed",
                tokens_by_role, artifacts, retries_used,
                summary=final_summary,
            )

        except Exception as exc:  # stage failure → structured FAILED report
            logger.exception("Team run %s failed", self.run_id)
            self._transition(TeamState.FAILED, f"unhandled error: {exc}")
            return self._report(
                goal, started, "failed",
                tokens_by_role, artifacts, retries_used,
                summary=f"Run failed: {exc}",
            )

    # ────────────────────────────────────────────────────────────
    # Stages
    # ────────────────────────────────────────────────────────────

    async def _stage_plan(self, goal: str, tokens_by_role: dict) -> list[dict]:
        role = self.roles["planner"]
        self._transition(TeamState.PLANNING, "decomposing goal")
        prompt = (
            "Decompose this feature goal into an implementation plan.\n\n"
            f"GOAL:\n{goal}"
        )
        result = await self._run_role(role, prompt, {})
        plan = parse_plan(result.output, fallback_description=goal)
        self._record_stage(
            "plan", role, attempt=0, result=result,
            parsed={"steps": plan},
        )
        tokens_by_role[role.name] = (
            tokens_by_role.get(role.name, 0) + result.tokens
        )
        return plan

    async def _stage_code(
        self, goal: str, plan: list[dict], feedback: str,
        tokens_by_role: dict, run_context: dict,
    ) -> str:
        role = self.roles["coder"]
        self._transition(
            TeamState.CODING,
            "implementing plan" + (" (retry with feedback)" if feedback else ""),
        )
        accumulated: list[str] = []
        stage_tokens = 0
        stage_cost = 0.0
        stage_notices: list = []
        model_used = ""
        attempt = sum(
            1 for r in self.stage_records if r.stage == "code"
        )
        for step in plan:
            prompt_parts = [
                "Implement the following plan step.",
                f"\nFEATURE GOAL:\n{goal}",
                f"\nPLAN STEP {step['id']}: {step['title']}\n{step['description']}",
            ]
            if accumulated:
                prompt_parts.append(
                    "\nCHANGES ALREADY MADE THIS RUN:\n" + "\n---\n".join(accumulated)
                )
            if feedback:
                prompt_parts.append(
                    "\nFEEDBACK FROM VERIFICATION (address all of it):\n" + feedback
                )
            result = await self._run_role(role, "".join(prompt_parts), run_context)
            accumulated.append(result.output)
            stage_tokens += result.tokens
            stage_cost += result.cost_usd
            stage_notices.extend(result.notices)
            model_used = result.model_used or model_used
            tokens_by_role[role.name] = (
                tokens_by_role.get(role.name, 0) + result.tokens
            )
        combined = "\n\n---\n\n".join(accumulated)
        # One record per code stage; per-step usage is aggregated into it.
        self._record_stage(
            "code", role, attempt=attempt,
            result=RoleRunOutput(
                output=combined,
                tokens=stage_tokens,
                cost_usd=stage_cost,
                model_used=model_used,
                notices=stage_notices,
            ),
        )
        return combined

    async def _stage_review(
        self, goal: str, plan: list[dict], code_artifact: str,
        tokens_by_role: dict, run_context: dict,
    ) -> tuple[bool, str]:
        role = self.roles["reviewer"]
        self._transition(TeamState.REVIEWING, "grading the change report")
        attempt = sum(1 for r in self.stage_records if r.stage == "review")
        prompt = (
            "Review the coder's work against the plan.\n\n"
            f"FEATURE GOAL:\n{goal}\n\n"
            f"PLAN:\n{json.dumps({'steps': plan}, indent=2)}\n\n"
            f"CODE CHANGE REPORT:\n{code_artifact}"
        )
        result = await self._run_role(role, prompt, run_context)
        approved, feedback = parse_verdict(result.output)
        self._record_stage(
            "review", role, attempt=attempt, result=result,
            parsed={"approved": approved}, feedback=feedback,
        )
        tokens_by_role[role.name] = (
            tokens_by_role.get(role.name, 0) + result.tokens
        )
        return approved, feedback

    async def _stage_test(
        self, goal: str, plan: list[dict], code_artifact: str,
        tokens_by_role: dict, run_context: dict,
    ) -> tuple[bool, str]:
        role = self.roles["tester"]
        self._transition(TeamState.TESTING, "verifying the changes")
        attempt = sum(1 for r in self.stage_records if r.stage == "test")
        prompt = (
            "Verify the implemented changes.\n\n"
            f"FEATURE GOAL:\n{goal}\n\n"
            f"PLAN:\n{json.dumps({'steps': plan}, indent=2)}\n\n"
            f"CODE CHANGE REPORT:\n{code_artifact}"
        )
        result = await self._run_role(role, prompt, run_context)
        passed, evidence = parse_test_result(result.output)
        self._record_stage(
            "test", role, attempt=attempt, result=result,
            parsed={"passed": passed}, feedback="" if passed else evidence,
        )
        tokens_by_role[role.name] = (
            tokens_by_role.get(role.name, 0) + result.tokens
        )
        return passed, evidence

    # ────────────────────────────────────────────────────────────
    # Gates
    # ────────────────────────────────────────────────────────────

    async def _gate(
        self, stage: str, role: str, artifact: Any,
        summary: str = "", attempt: int = 0,
        metadata: Optional[dict] = None,
    ) -> GateDecision:
        self._transition(TeamState.GATING, f"awaiting '{stage}' gate")
        request = GateRequest(
            run_id=self.run_id,
            stage=stage,
            role=role,
            artifact=artifact,
            attempt=attempt,
            summary=summary,
            metadata=metadata or {},
        )
        gate = resolve_gate(self.gates, stage, self.default_gate)
        decision = await gate.request_approval(request)
        self.gate_records.append({
            "request": request.to_dict(),
            "decision": decision.to_dict(),
        })
        return decision

    # ────────────────────────────────────────────────────────────
    # Agent construction / model routing
    # ────────────────────────────────────────────────────────────

    async def _run_role(
        self, role: RoleSpec, prompt: str, context: dict,
    ) -> RoleRunOutput:
        result = self.runner(role, prompt, context)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, RoleRunOutput):
            return result
        return RoleRunOutput(output=str(result))

    async def _framework_runner(
        self, role: RoleSpec, prompt: str, context: dict,
    ) -> RoleRunOutput:
        """Default runner: build the role's agent through the injected
        AgentFramework — the same create_agent/run_agent path used by the
        web app — with the role's mode policy and system prompt."""
        model_id = self._model_for_role(role)
        kwargs = {
            "mode": role.mode,
            "system_prompt": role.system_prompt,
            "max_steps": role.max_steps,
        }
        kwargs.update(context.get("agent_kwargs", {}))
        agent = self.framework.create_agent(
            role.agent_type, model_id=model_id, **kwargs,
        )
        result = await self.framework.run_agent(agent, prompt)
        notices = [
            n for step in getattr(result, "steps", []) or []
            for n in getattr(step, "notices", []) or []
        ]
        return RoleRunOutput(
            output=getattr(result, "output", "") or "",
            tokens=getattr(result, "total_tokens", 0),
            cost_usd=getattr(result, "cost_usd", 0.0),
            model_used=getattr(result, "model_used", "") or (model_id or ""),
            notices=notices,
        )

    def _model_for_role(self, role: RoleSpec) -> Optional[str]:
        """Precedence: role.model_id → orchestrator overrides → preset
        overrides → cheap-model routing hint (resolved against the harness
        provider registry) → None (harness default)."""
        if role.model_id:
            return role.model_id
        if role.name in self.model_overrides:
            return self.model_overrides[role.name]
        if role.name in self.preset.model_overrides:
            return self.preset.model_overrides[role.name]
        harness = getattr(self.framework, "harness", None)
        registry = getattr(harness, "registry", None)
        return resolve_model_for_hint(registry, role.model_hint)

    # ────────────────────────────────────────────────────────────
    # Observability
    # ────────────────────────────────────────────────────────────

    def _transition(self, next_state: TeamState, reason: str) -> None:
        prev = self.state
        self.state = next_state
        self.transitions.append({
            "from": prev.value,
            "to": next_state.value,
            "reason": reason,
            "at": datetime.now().isoformat(),
        })
        logger.info(
            "Team run %s: %s → %s (%s)",
            self.run_id or "-", prev.value, next_state.value, reason,
        )

    def _record_stage(
        self, stage: str, role: RoleSpec, attempt: int,
        result: RoleRunOutput, parsed: Optional[dict] = None,
        feedback: str = "",
    ) -> None:
        self.stage_records.append(StageRecord(
            stage=stage,
            role=role.name,
            attempt=attempt,
            status="completed",
            output=result.output,
            parsed=parsed,
            feedback=feedback,
            tokens=result.tokens,
            cost_usd=result.cost_usd,
            model_used=result.model_used,
            notices=list(result.notices),
        ))

    def _build_summary(
        self, goal: str, plan: list[dict], code_artifact: str,
        artifacts: dict, retries_used: int, escalated_approved: bool,
    ) -> str:
        lines = [
            f"Team run {self.run_id} completed for goal: {goal}",
            f"Plan: {len(plan)} step(s) — "
            + "; ".join(s["title"] for s in plan),
            f"Verification retries used: {retries_used}",
        ]
        if escalated_approved:
            lines.append("Accepted via human escalation after retry exhaustion.")
        review = artifacts.get("review")
        if review:
            lines.append(f"Reviewer: {'APPROVE' if review['approved'] else 'overridden rejection'}.")
        tests = artifacts.get("tests")
        if tests:
            lines.append(f"Tester: {'PASS' if tests['passed'] else 'overridden failure'}.")
        return "\n".join(lines)

    def _report(
        self, goal: str, started: datetime, status: str,
        tokens_by_role: dict, artifacts: dict, retries_used: int,
        summary: str,
    ) -> dict:
        """Serializable TeamRun report (the agents' AgentRunResult analogue)."""
        finished = datetime.now()
        return {
            "run_id": self.run_id,
            "goal": goal,
            "preset": self.preset.name,
            "status": status,
            "state": self.state.value,
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "duration_ms": (finished - started).total_seconds() * 1000.0,
            "transitions": list(self.transitions),
            "stages": [r.to_dict() for r in self.stage_records],
            "gates": list(self.gate_records),
            "retries_used": retries_used,
            "max_retries": self.max_retries,
            "tokens_by_role": dict(tokens_by_role),
            "total_tokens": sum(tokens_by_role.values()),
            "total_cost_usd": sum(r.cost_usd for r in self.stage_records),
            "artifacts": artifacts,
            "summary": summary,
        }
