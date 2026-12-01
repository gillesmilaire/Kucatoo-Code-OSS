"""
Teams (role-based multi-agent orchestration) — Test Suite

Covers:
  - Full feature-team pipeline on scripted fake agents
    (plan → code → review-approve → test-pass → integrate)
  - Reviewer REQUEST_CHANGES → retry-with-feedback loop → approve
  - Tester FAIL → feedback routed back to the coder
  - Retry exhaustion → escalation gate (human approve → continue;
    human reject → ESCALATED terminal state)
  - Gate callbacks invoked with the right artifact (plan gate gets the
    parsed plan; escalation gate gets code + last feedback)
  - Preset config loading (built-ins, extends, validation errors)
  - Role definitions (mode scoping, cheap-model routing hint)
  - Output-contract parsing helpers
  - TeamRun report shape (serializable)
  - Offline wiring through a REAL AgentFramework + FakeAdapter (same
    conventions as test_compaction.py / test_agent_memory.py), proving
    the default runner path works without network access

All tests run OFFLINE. No API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_teams.py -q
"""

from __future__ import annotations

import json
from typing import Optional

import pytest

from model_harness.agents.framework import AgentFramework
from model_harness.agents.modes import AgentMode
from model_harness.core.config import ProviderConfig
from model_harness.teams import (
    ROLES,
    AutoApproveGate,
    CallbackGate,
    GateDecision,
    RoleRunOutput,
    TeamOrchestrator,
    TeamPreset,
    TeamState,
    get_preset,
    get_role,
    load_preset,
    parse_plan,
    parse_test_result,
    parse_verdict,
    resolve_model_for_hint,
)


# ================================================================
# Fixtures / stubs (test_compaction.py / test_agent_memory.py conventions)
# ================================================================


def _provider(model_id: str, cost_in: float = 0.001,
              cost_out: float = 0.002) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=cost_in,
        cost_per_1k_output=cost_out,
        max_context_window=128_000,
    )


class StubHarness:
    """Minimal harness stub with a model registry (dict of ProviderConfig)."""

    def __init__(self, model_id: str = "test-model",
                 registry: Optional[dict] = None) -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry: dict[str, ProviderConfig] = registry or {
            model_id: _provider(model_id)
        }
        self.memory_systems = None


class FakeAdapter:
    """Offline adapter: pops scripted responses, defaults to FINAL_ANSWER."""

    def __init__(self, responses: Optional[list[str]] = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        messages = messages or []
        self.calls.append(messages)
        content = (
            self._responses.pop(0) if self._responses else "FINAL_ANSWER: done"
        )
        return {
            "content": content,
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        }


class ScriptedRunner:
    """Scripted per-role runner — the orchestrator's test seam.

    Maps role name → list of outputs (popped in call order) and records
    every (role, prompt) call so tests can assert feedback routing.
    """

    def __init__(self, script: dict[str, list[str]]) -> None:
        self._script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, role, prompt: str, context: dict) -> RoleRunOutput:
        self.calls.append((role.name, prompt))
        outputs = self._script.get(role.name) or [""]
        output = outputs.pop(0) if outputs else ""
        return RoleRunOutput(
            output=output,
            tokens=15,
            cost_usd=0.0001,
            model_used=f"fake-{role.name}-model",
        )

    def prompts_for(self, role_name: str) -> list[str]:
        return [p for r, p in self.calls if r == role_name]


PLAN_JSON = json.dumps({
    "steps": [
        {"id": "step-1", "title": "Add parser",
         "description": "Implement the CSV parser module."},
        {"id": "step-2", "title": "Wire CLI",
         "description": "Expose the parser via the CLI entry point."},
    ]
})

HAPPY_SCRIPT = {
    "planner": [PLAN_JSON],
    "coder": ["Implemented the parser.", "Wired the CLI."],
    "reviewer": ["VERDICT: APPROVE\nLooks good."],
    "tester": ["RESULT: PASS\n2 tests green."],
}


def _orchestrator(script, **kwargs) -> tuple[TeamOrchestrator, ScriptedRunner]:
    runner = ScriptedRunner(script)
    if "default_gate" not in kwargs:
        kwargs["default_gate"] = AutoApproveGate()
    orch = TeamOrchestrator(runner=runner, **kwargs)
    return orch, runner


# ================================================================
# (a) Full pipeline
# ================================================================


class TestFullPipeline:
    async def test_feature_team_happy_path(self):
        orch, runner = _orchestrator(HAPPY_SCRIPT, preset_name="feature-team")
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "completed"
        assert report["state"] == TeamState.COMPLETED.value
        # Stage order: plan → code (2 steps in one stage) → review → test
        assert [s["stage"] for s in report["stages"]] == [
            "plan", "code", "review", "test",
        ]
        # Plan parsed into structured steps
        plan = report["artifacts"]["plan"]
        assert [s["id"] for s in plan] == ["step-1", "step-2"]
        # Coder ran once per plan step
        assert len(runner.prompts_for("coder")) == 2
        # Reviewer approved, tester passed
        assert report["artifacts"]["review"]["approved"] is True
        assert report["artifacts"]["tests"]["passed"] is True
        # Token usage tracked per role
        assert report["tokens_by_role"]["planner"] == 15
        assert report["tokens_by_role"]["coder"] == 30  # two plan steps
        assert report["tokens_by_role"]["reviewer"] == 15
        assert report["total_tokens"] == 75
        # Retries unused; summary present
        assert report["retries_used"] == 0
        assert "Add parser" in report["summary"]

    async def test_review_pair_preset_skips_planner_and_tester(self):
        orch, runner = _orchestrator(HAPPY_SCRIPT, preset_name="review-pair")
        report = await orch.run("Tidy the parser module")

        assert report["status"] == "completed"
        assert [s["stage"] for s in report["stages"]] == ["code", "review"]
        # No planner → single fallback step carrying the goal
        plan = report["artifacts"]["plan"]
        assert len(plan) == 1
        assert plan[0]["description"] == "Tidy the parser module"

    async def test_transitions_trace_state_machine(self):
        orch, _ = _orchestrator(HAPPY_SCRIPT)
        report = await orch.run("goal")
        pairs = [(t["from"], t["to"]) for t in report["transitions"]]
        assert pairs[0] == ("idle", "planning")
        # feature-team gates the plan before coding
        assert ("planning", "gating") in pairs
        assert ("gating", "coding") in pairs
        assert ("coding", "reviewing") in pairs
        assert ("reviewing", "testing") in pairs
        assert ("testing", "integrating") in pairs
        assert pairs[-1] == ("integrating", "completed")


# ================================================================
# (b) Retry-with-feedback loop
# ================================================================


class TestRetryLoop:
    async def test_reviewer_rejects_then_approves(self):
        script = dict(HAPPY_SCRIPT)
        script["reviewer"] = [
            "VERDICT: REQUEST_CHANGES\nFEEDBACK: add docstrings to parse()",
            "VERDICT: APPROVE",
        ]
        script["coder"] = [
            "Implemented the parser.", "Wired the CLI.",   # first pass
            "Added docstrings.", "Re-wired the CLI.",      # retry pass
        ]
        orch, runner = _orchestrator(script)
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "completed"
        assert report["retries_used"] == 1
        # The retry prompt carried the reviewer feedback back to the coder
        retry_prompt = runner.prompts_for("coder")[2]
        assert "add docstrings to parse()" in retry_prompt
        # Two code stages and two review stages recorded
        stages = [s["stage"] for s in report["stages"]]
        assert stages.count("code") == 2
        assert stages.count("review") == 2
        # The rejected review record keeps its feedback
        rejected = [
            s for s in report["stages"]
            if s["stage"] == "review" and s["parsed"]["approved"] is False
        ]
        assert rejected and "docstrings" in rejected[0]["feedback"]

    async def test_tester_fail_routes_back_to_coder(self):
        script = dict(HAPPY_SCRIPT)
        script["tester"] = [
            "RESULT: FAIL\nparser crashes on empty input",
            "RESULT: PASS",
        ]
        # Reviewer must approve both passes (its script is popped per call).
        script["reviewer"] = ["VERDICT: APPROVE", "VERDICT: APPROVE"]
        script["coder"] = [
            "Implemented the parser.", "Wired the CLI.",
            "Fixed empty-input crash.", "Re-wired the CLI.",
        ]
        orch, runner = _orchestrator(script)
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "completed"
        assert report["retries_used"] == 1
        retry_prompt = runner.prompts_for("coder")[2]
        assert "empty input" in retry_prompt
        # The failed test record retains the evidence
        failed = [
            s for s in report["stages"]
            if s["stage"] == "test" and s["parsed"]["passed"] is False
        ]
        assert failed and "crashes" in failed[0]["feedback"]


# ================================================================
# (c) Escalation on retry exhaustion
# ================================================================


class TestEscalation:
    def _always_rejecting(self) -> dict:
        script = dict(HAPPY_SCRIPT)
        # Enough rejections/coder outputs for max_retries=1 (2 passes).
        script["reviewer"] = [
            "VERDICT: REQUEST_CHANGES\nFEEDBACK: still wrong",
            "VERDICT: REQUEST_CHANGES\nFEEDBACK: still wrong",
        ]
        script["coder"] = ["v1"] * 2 + ["v2"] * 2
        return script

    async def test_exhaustion_escalates_and_human_approves(self):
        seen = []

        async def human_gate(request):
            seen.append(request)
            return GateDecision(approved=True, decided_by="human")

        orch, _ = _orchestrator(
            self._always_rejecting(),
            max_retries=1,
            gates={"escalation": CallbackGate(human_gate)},
        )
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "completed"
        assert report["retries_used"] == 2  # 1 retry + the exhausted pass
        # Escalation gate received the code artifact and the last feedback
        assert len(seen) == 1
        request = seen[0]
        assert request.stage == "escalation"
        assert request.artifact["code"]
        assert "still wrong" in request.artifact["last_feedback"]
        assert "overridden" in report["summary"] or "escalation" in report["summary"]

    async def test_exhaustion_escalation_rejected_ends_run(self):
        async def human_gate(request):
            return GateDecision(
                approved=False, feedback="Start over.", decided_by="human",
            )

        orch, _ = _orchestrator(
            self._always_rejecting(),
            max_retries=1,
            gates={"escalation": CallbackGate(human_gate)},
        )
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "escalated"
        assert report["state"] == TeamState.ESCALATED.value
        assert "Start over." in report["summary"]
        # Terminal transition is into ESCALATED
        assert report["transitions"][-1]["to"] == "escalated"


# ================================================================
# (d) Gates
# ================================================================


class TestGates:
    async def test_plan_gate_invoked_with_parsed_plan(self):
        seen = []

        def sync_gate(request):  # sync callback also supported
            seen.append(request)
            return True

        orch, _ = _orchestrator(
            HAPPY_SCRIPT, gates={"plan": CallbackGate(sync_gate)},
        )
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "completed"
        assert len(seen) == 1
        request = seen[0]
        assert request.stage == "plan"
        assert request.role == "planner"
        assert [s["id"] for s in request.artifact] == ["step-1", "step-2"]
        # Gate invocation recorded on the report
        assert report["gates"][0]["decision"]["approved"] is True
        assert report["gates"][0]["request"]["stage"] == "plan"

    async def test_plan_gate_rejection_fails_run_before_coding(self):
        orch, runner = _orchestrator(
            HAPPY_SCRIPT, gates={"plan": CallbackGate(lambda req: False)},
        )
        report = await orch.run("Add a CSV parser")

        assert report["status"] == "failed"
        assert runner.prompts_for("coder") == []
        assert report["transitions"][-1]["to"] == "failed"

    async def test_auto_approve_gate_marks_decided_by_auto(self):
        decision = await AutoApproveGate().request_approval(
            # Any request; AutoApproveGate never inspects it.
            __import__("model_harness.teams.gates", fromlist=["GateRequest"])
            .GateRequest(run_id="r", stage="plan", role="planner", artifact={})
        )
        assert decision.approved is True
        assert decision.decided_by == "auto"

    async def test_callback_gate_bool_result_becomes_decision(self):
        gate = CallbackGate(lambda req: False, decided_by="human")
        from model_harness.teams.gates import GateRequest
        decision = await gate.request_approval(
            GateRequest(run_id="r", stage="integrate", role="", artifact={})
        )
        assert decision.approved is False
        assert decision.decided_by == "human"

    async def test_no_gate_configured_fails_closed(self):
        runner = ScriptedRunner(HAPPY_SCRIPT)
        orch = TeamOrchestrator(runner=runner)
        report = await orch.run("goal")
        assert report["status"] == "failed"
        assert runner.prompts_for("coder") == []
        plan_gates = [
            g for g in report["gates"] if g["request"]["stage"] == "plan"
        ]
        assert plan_gates[0]["decision"]["approved"] is False
        assert plan_gates[0]["decision"]["decided_by"] == "missing"


# ================================================================
# (e) Presets
# ================================================================


class TestPresets:
    def test_builtin_presets(self):
        ft = get_preset("feature-team")
        assert ft.roles == ["planner", "coder", "reviewer", "tester"]
        assert "plan" in ft.gated_stages
        rp = get_preset("review-pair")
        assert rp.roles == ["coder", "reviewer"]

    def test_unknown_preset_raises(self):
        with pytest.raises(KeyError):
            get_preset("nope")

    def test_load_preset_from_declarative_config(self):
        preset = load_preset({
            "name": "code-only",
            "roles": ["coder"],
            "max_retries": 0,
        })
        assert preset.name == "code-only"
        assert preset.max_retries == 0

    def test_load_preset_extends_builtin(self):
        preset = load_preset({
            "extends": "feature-team",
            "name": "feature-team-strict",
            "max_retries": 5,
            "gated_stages": ["plan", "integrate"],
        })
        assert preset.roles == ["planner", "coder", "reviewer", "tester"]
        assert preset.max_retries == 5
        assert "integrate" in preset.gated_stages

    def test_preset_with_unknown_role_rejected(self):
        with pytest.raises(ValueError):
            load_preset({"name": "bad", "roles": ["coder", "wizard"]})

    def test_preset_roundtrip(self):
        preset = get_preset("feature-team")
        restored = TeamPreset.from_dict(preset.to_dict())
        assert restored.roles == preset.roles
        assert restored.max_retries == preset.max_retries


# ================================================================
# (f) Roles
# ================================================================


class TestRoles:
    def test_builtin_roles_present(self):
        assert set(ROLES) == {"planner", "coder", "reviewer", "tester"}

    def test_mode_scoping_maps_onto_agent_mode_policies(self):
        assert get_role("planner").mode == AgentMode.PLAN
        assert get_role("reviewer").mode == AgentMode.EXPLORE  # read-only
        assert get_role("coder").mode == AgentMode.WRITE_NO_TEST
        assert get_role("tester").mode == AgentMode.WRITE_TEST

    def test_agent_types_are_registered_names(self):
        # Must match AgentRegistry's built-ins: react / planner / reflective.
        for role in ROLES.values():
            assert role.agent_type in ("react", "planner", "reflective")

    def test_reviewer_hinted_to_cheap_model(self):
        assert get_role("reviewer").model_hint == "cheap"

    def test_cheap_hint_picks_cheapest_provider(self):
        registry = {
            "pricey": _provider("pricey", 0.004, 0.012),
            "cheap": _provider("cheap", 0.0005, 0.001),
        }
        assert resolve_model_for_hint(registry, "cheap") == "cheap"
        assert resolve_model_for_hint(registry, "default") is None
        assert resolve_model_for_hint({}, "cheap") is None

    def test_unknown_role_raises(self):
        with pytest.raises(KeyError):
            get_role("wizard")


# ================================================================
# (g) Output-contract parsing
# ================================================================


class TestParsing:
    def test_parse_plan_raw_json(self):
        steps = parse_plan(PLAN_JSON)
        assert [s["id"] for s in steps] == ["step-1", "step-2"]

    def test_parse_plan_fenced_json(self):
        steps = parse_plan(f"Here is the plan:\n```json\n{PLAN_JSON}\n```\nDone.")
        assert len(steps) == 2

    def test_parse_plan_fallback_single_step(self):
        steps = parse_plan("I think we should just do the thing.",
                           fallback_description="do the thing")
        assert len(steps) == 1
        assert steps[0]["id"] == "step-1"

    def test_parse_verdict(self):
        assert parse_verdict("VERDICT: APPROVE\nnice") == (True, "")
        approved, feedback = parse_verdict(
            "VERDICT: REQUEST_CHANGES\nFEEDBACK: fix the bug"
        )
        assert approved is False
        assert feedback == "fix the bug"
        # Unparseable output is a rejection (safe default for a quality gate)
        assert parse_verdict("hmm, unclear")[0] is False

    def test_parse_test_result(self):
        assert parse_test_result("RESULT: PASS\nall green")[0] is True
        passed, evidence = parse_test_result("RESULT: FAIL\n1 error")
        assert passed is False
        assert "1 error" in evidence
        assert parse_test_result("no verdict here")[0] is False


# ================================================================
# (h) Report shape
# ================================================================


class TestReportShape:
    async def test_report_is_serializable_and_complete(self):
        orch, _ = _orchestrator(HAPPY_SCRIPT)
        report = await orch.run("Add a CSV parser")

        expected_keys = {
            "run_id", "goal", "preset", "status", "state",
            "started_at", "finished_at", "duration_ms",
            "transitions", "stages", "gates",
            "retries_used", "max_retries",
            "tokens_by_role", "total_tokens", "total_cost_usd",
            "artifacts", "summary",
        }
        assert expected_keys <= set(report)
        # JSON-serializable end to end
        json.dumps(report)
        # Stage records carry the agents' step-record style fields
        stage = report["stages"][0]
        for key in ("stage", "role", "attempt", "status", "output",
                    "tokens", "cost_usd", "duration_ms", "model_used",
                    "notices"):
            assert key in stage
        # Transitions carry from/to/reason/timestamp
        transition = report["transitions"][0]
        assert set(transition) == {"from", "to", "reason", "at"}

    async def test_report_records_model_per_stage(self):
        orch, _ = _orchestrator(HAPPY_SCRIPT)
        report = await orch.run("goal")
        by_stage = {s["stage"]: s["model_used"] for s in report["stages"]}
        assert by_stage["review"] == "fake-reviewer-model"


# ================================================================
# (i) Offline wiring through a REAL AgentFramework + FakeAdapter
# ================================================================


class TestFrameworkWiring:
    """Proves the orchestrator's default runner path (framework.create_agent
    + run_agent) works with the existing agent framework — offline, with
    FakeAdapter injected per created agent, following test_compaction.py."""

    def _framework(self) -> AgentFramework:
        registry = {
            "test-model": _provider("test-model", 0.002, 0.006),
            "cheap-model": _provider("cheap-model", 0.0001, 0.0002),
        }
        return AgentFramework(
            harness=StubHarness(registry=registry), tool_system=None,
        )

    def _patch_adapters(self, framework: AgentFramework,
                        responses_by_type: dict[str, list[str]]) -> None:
        original = framework.create_agent

        def create_agent(agent_type="reflective", model_id=None, **kwargs):
            agent = original(agent_type, model_id=model_id, **kwargs)
            fake = FakeAdapter(responses=list(
                responses_by_type.get(agent_type, [])
            ))
            agent._get_adapter = lambda mid: fake  # type: ignore[assignment]
            return agent

        framework.create_agent = create_agent  # type: ignore[assignment]

    async def test_review_pair_through_real_framework(self):
        framework = self._framework()
        self._patch_adapters(framework, {
            "react": ["FINAL_ANSWER: explained the difference"],
            "reflective": ["FINAL_ANSWER: VERDICT: APPROVE"],
        })
        orch = TeamOrchestrator(framework, preset_name="review-pair")
        report = await orch.run(
            "Explain the difference between lists and tuples"
        )

        assert report["status"] == "completed"
        assert [s["stage"] for s in report["stages"]] == ["code", "review"]
        assert report["artifacts"]["review"]["approved"] is True

    async def test_cheap_model_routing_reaches_agent_creation(self):
        framework = self._framework()
        created_models: dict[str, str] = {}
        original = framework.create_agent

        def create_agent(agent_type="reflective", model_id=None, **kwargs):
            agent = original(agent_type, model_id=model_id, **kwargs)
            created_models[agent_type] = agent.model_id
            fake = FakeAdapter(responses=["FINAL_ANSWER: VERDICT: APPROVE"])
            agent._get_adapter = lambda mid: fake  # type: ignore[assignment]
            return agent

        framework.create_agent = create_agent  # type: ignore[assignment]

        orch = TeamOrchestrator(
            framework,
            preset=load_preset({"name": "review-only", "roles": ["reviewer"],
                                "max_retries": 0}),
        )
        # review-pair minus coder: reviewer approves an empty artifact.
        report = await orch.run("Review the current state of the docs")
        assert report["status"] == "completed"
        # reviewer's "cheap" hint resolved against the registry
        assert created_models["reflective"] == "cheap-model"

    async def test_orchestrator_requires_framework_or_runner(self):
        with pytest.raises(ValueError):
            TeamOrchestrator()
