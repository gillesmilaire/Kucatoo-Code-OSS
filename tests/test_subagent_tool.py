"""
Subagent seam + ``task`` tool (§3.2 of the 2026-08-15 opportunities
plan) — Test Suite.

Covers:
  - clamp_mode: a child is never more permissive than its parent
  - register_subagent_tool: registration, config gate, missing-deps
    fail-open, idempotent re-register, schema
  - SubagentRunner guards: happy path + result shape, depth-1 nesting
    cap, empty goal, mode clamp at spawn, token-budget passdown
    (remainder) and exhaustion, missing framework
  - Parent-context ContextVar: set/reset around _execute_tool_call
  - End-to-end through a real ToolSystem: `task` dispatch with a parent
    context, and the clear error without one

All tests run OFFLINE (stub agent framework, fake parent agents).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from model_harness.agents.base import BaseAgent
from model_harness.agents.modes import AgentMode
from model_harness.agents.subagent import (
    SubagentRunner,
    TASK_TOOL_NAME,
    clamp_mode,
    current_parent_agent,
    register_subagent_tool,
)
from model_harness.agents.dtos import AgentRunResult, AgentStatus, AgentStep
from model_harness.tools.system import ToolSystem


# ================================================================
# Stubs
# ================================================================


class StubChildAgent:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class StubFramework:
    """Records spawn kwargs; returns a scripted run result."""

    def __init__(self, output="child answer", status=AgentStatus.COMPLETED,
                 tokens=123):
        self.output = output
        self.status = status
        self.tokens = tokens
        self.created: list[dict] = []
        self.goals: list[str] = []

    def create_agent(self, **kwargs) -> StubChildAgent:
        self.created.append(kwargs)
        return StubChildAgent(**kwargs)

    async def run_agent(self, agent, goal) -> AgentRunResult:
        self.goals.append(goal)
        step = AgentStep(step_number=1, output=self.output,
                         status=self.status)
        return AgentRunResult(
            agent_id="child", goal=goal, output=self.output,
            status=self.status, steps=[step], total_tokens=self.tokens,
        )


class StubState:
    def __init__(self, total_tokens=0):
        self.total_tokens = total_tokens


class StubParent:
    def __init__(self, mode=AgentMode.WRITE_TEST, budget=0, used=0,
                 harness=None, depth=0, auto_confirm=False):
        self.mode = mode
        self.max_token_budget = budget
        self.state = StubState(used)
        self.harness = harness
        self._subagent_depth = depth
        self.auto_confirm_tools = auto_confirm


# ================================================================
# clamp_mode
# ================================================================


class TestClampMode:
    def test_child_never_exceeds_parent(self):
        assert clamp_mode(AgentMode.EXPLORE, AgentMode.WRITE_NO_TEST) \
            is AgentMode.EXPLORE
        assert clamp_mode(AgentMode.PLAN, AgentMode.WRITE_NO_TEST) \
            is AgentMode.PLAN
        assert clamp_mode(AgentMode.WRITE_TEST, AgentMode.WRITE_NO_TEST) \
            is AgentMode.WRITE_TEST

    def test_equal_or_stricter_request_wins(self):
        assert clamp_mode(AgentMode.WRITE_NO_TEST, AgentMode.EXPLORE) \
            is AgentMode.EXPLORE
        assert clamp_mode(AgentMode.WRITE_TEST, AgentMode.WRITE_TEST) \
            is AgentMode.WRITE_TEST

    def test_unknown_requested_defaults_to_write_test(self):
        assert clamp_mode(AgentMode.WRITE_NO_TEST, None) \
            is AgentMode.WRITE_TEST
        assert clamp_mode(AgentMode.EXPLORE, "bogus") is AgentMode.EXPLORE


# ================================================================
# Registration
# ================================================================


@pytest.fixture
def tool_system(tmp_path) -> ToolSystem:
    return ToolSystem(workspace_root=tmp_path)


class TestRegistration:
    def test_registers(self, tool_system):
        assert register_subagent_tool(tool_system, StubFramework()) \
            == TASK_TOOL_NAME
        tool = tool_system.registry.get(TASK_TOOL_NAME)
        assert "goal" in tool.spec.parameters
        assert tool.spec.required == ["goal"]

    def test_disabled_gate(self, tool_system):
        assert register_subagent_tool(
            tool_system, StubFramework(), enabled=False
        ) is None
        assert TASK_TOOL_NAME not in tool_system.registry

    def test_missing_deps_fail_open(self, tool_system):
        assert register_subagent_tool(None, StubFramework()) is None
        assert register_subagent_tool(tool_system, None) is None

    def test_re_register_idempotent(self, tool_system):
        fw = StubFramework()
        register_subagent_tool(tool_system, fw)
        register_subagent_tool(tool_system, fw)
        names = [n for n in tool_system.registry.tool_names()
                 if n == TASK_TOOL_NAME]
        assert names == [TASK_TOOL_NAME]


# ================================================================
# SubagentRunner guards
# ================================================================


class TestRunnerGuards:
    async def test_happy_path_result_shape(self):
        fw = StubFramework(output="scanned 12 routes")
        parent = StubParent(harness=None)
        runner = SubagentRunner(fw)
        result = await runner.run(parent, "audit the routes")
        assert result["output"] == "scanned 12 routes"
        assert result["status"] == "completed"
        assert result["steps"] == 1
        assert result["tokens"] == 123
        assert fw.goals == ["audit the routes"]

    async def test_depth_one_nesting_cap(self):
        runner = SubagentRunner(StubFramework())
        child_parent = StubParent(depth=1)  # already a child
        with pytest.raises(ValueError, match="nesting"):
            await runner.run(child_parent, "grandchild goal")

    async def test_empty_goal_rejected(self):
        with pytest.raises(ValueError, match="goal is required"):
            await SubagentRunner(StubFramework()).run(StubParent(), "  ")

    async def test_mode_clamped_at_spawn(self):
        fw = StubFramework()
        parent = StubParent(mode=AgentMode.EXPLORE)
        await SubagentRunner(fw).run(
            parent, "g", mode=AgentMode.WRITE_NO_TEST
        )
        assert fw.created[0]["mode"] is AgentMode.EXPLORE

    async def test_step_budget_capped(self):
        fw = StubFramework()
        await SubagentRunner(fw).run(StubParent(), "g", max_steps=99)
        assert fw.created[0]["max_steps"] == 30  # MAX_CHILD_MAX_STEPS

    async def test_budget_passdown_remainder(self):
        fw = StubFramework()
        parent = StubParent(budget=10_000, used=3_000)
        await SubagentRunner(fw).run(parent, "g")
        assert fw.created[0]["max_token_budget"] == 7_000

    async def test_budget_exhausted_rejects(self):
        parent = StubParent(budget=10_000, used=10_000)
        with pytest.raises(ValueError, match="exhausted"):
            await SubagentRunner(StubFramework()).run(parent, "g")

    async def test_unlimited_parent_passes_unlimited(self):
        fw = StubFramework()
        await SubagentRunner(fw).run(StubParent(budget=0), "g")
        assert fw.created[0]["max_token_budget"] == 0

    async def test_approval_inherited(self):
        fw = StubFramework()
        await SubagentRunner(fw).run(StubParent(auto_confirm=True), "g")
        assert fw.created[0]["auto_confirm_tools"] is True

    async def test_no_framework_anywhere_rejected(self):
        parent = StubParent(harness=None)
        with pytest.raises(ValueError, match="framework"):
            await SubagentRunner(None).run(parent, "g")


# ================================================================
# Parent-context ContextVar + end-to-end via ToolSystem
# ================================================================


class _RecordingToolSystem:
    """Wraps the real ToolSystem to observe the parent contextvar."""

    def __init__(self, ts: ToolSystem):
        self._ts = ts
        self.registry = ts.registry
        self.seen_parent = None
        self.seen_after = None

    async def execute_tool(self, name, **kwargs):
        self.seen_parent = current_parent_agent.get()
        result = await self._ts.execute_tool(name, **kwargs)
        self.seen_after = current_parent_agent.get()
        return result


class TestParentContext:
    async def test_execute_tool_call_sets_and_resets_parent(self, tmp_path):
        ts = ToolSystem(workspace_root=tmp_path)
        register_subagent_tool(ts, StubFramework(output="ok"))
        recording = _RecordingToolSystem(ts)

        from model_harness.agents.react import ReActAgent
        from tests.test_agent_memory import StubHarness, FakeAdapter

        agent = ReActAgent(harness=StubHarness(), tool_system=recording)
        agent._init_state("delegate something")

        ok, output, err = await agent._execute_tool_call(
            TASK_TOOL_NAME, {"goal": "child job"}
        )
        assert ok, err
        # Summary line + the child's answer (goal routing is verified
        # by the runner tests via framework.goals).
        assert "subagent react" in str(output)
        assert "ok" in str(output)
        # The contextvar was visible inside the call and cleared after
        # the call returned (the recording wrapper runs inside the set
        # scope, so the reset is observable only from the caller).
        assert recording.seen_parent is agent
        assert current_parent_agent.get() is None

    async def test_task_without_parent_clear_error(self, tmp_path):
        ts = ToolSystem(workspace_root=tmp_path)
        register_subagent_tool(ts, StubFramework())
        result = await ts.execute_tool(
            TASK_TOOL_NAME, goal="orphan goal"
        )
        assert not result.success
        assert "parent" in result.error


# ================================================================
# Child-output fidelity (2026-08-15 live finding): a reflective-complete
# child leaves step.output empty, so run output is the "Goal achieved in
# N steps" fallback — the parent must receive the child's ACTUAL answer
# (final think content), not the fallback.
# ================================================================


class TestChildOutputFidelity:
    def _result(self, output, steps):
        return AgentRunResult(
            agent_id="c", goal="g", output=output,
            status=AgentStatus.COMPLETED, steps=steps,
        )

    def test_thought_answer_used_when_output_is_fallback(self):
        from model_harness.agents.subagent import _resolve_child_output
        step = AgentStep(
            step_number=1,
            thought=("Mocha Moon Cakes is the name.\n\n"
                     "[Reflection: success]\n[Reasoning: done]"),
            output="",
        )
        out = _resolve_child_output(self._result(
            "Goal achieved in 1 steps", [step]
        ))
        assert out == "Mocha Moon Cakes is the name."

    def test_last_real_step_output_wins_over_fallback(self):
        from model_harness.agents.subagent import _resolve_child_output
        steps = [
            AgentStep(step_number=1, output="earlier answer"),
            AgentStep(step_number=2, output=""),
        ]
        out = _resolve_child_output(self._result(
            "Goal achieved in 2 steps", steps
        ))
        assert out == "earlier answer"

    def test_real_output_passes_through(self):
        from model_harness.agents.subagent import _resolve_child_output
        out = _resolve_child_output(self._result(
            "Mocha Moon Cakes!", [AgentStep(step_number=1, output="x")]
        ))
        assert out == "Mocha Moon Cakes!"

    async def test_runner_returns_child_answer_not_fallback(self):
        """End-to-end: the tool summary carries the child's actual
        answer when the child completes via the empty-output path."""
        from model_harness.agents.subagent import _resolve_child_output  # noqa: F401
        from model_harness.agents.dtos import AgentStatus as AS

        class FallbackFramework(StubFramework):
            async def run_agent(self, agent, goal):
                step = AgentStep(
                    step_number=1,
                    thought="Mocha Moon Cakes — one sentence answer.",
                    output="",
                )
                return AgentRunResult(
                    agent_id="c", goal=goal,
                    output="Goal achieved in 1 steps",
                    status=AS.COMPLETED, steps=[step], total_tokens=50,
                )

        result = await SubagentRunner(FallbackFramework()).run(
            StubParent(), "name a bakery"
        )
        assert result["output"] == "Mocha Moon Cakes — one sentence answer."


class TestLeanChildContext:
    async def test_child_spawned_with_lean_sections(self):
        """Children skip memory recall, skills catalog, and domain RAG —
        latency + token mitigation (2026-08-15)."""
        fw = StubFramework()
        await SubagentRunner(fw).run(StubParent(), "g")
        kw = fw.created[0]
        assert kw["memory_recall_enabled"] is False
        assert kw["skills_catalog_enabled"] is False
        assert kw["domain_context_enabled"] is False

    async def test_per_run_override_beats_enabled_harness(self, tmp_path):
        """ctx.skills_catalog_enabled=False hides the section even when
        the harness config is ON."""
        from model_harness.agents.prompt_sections import (
            RunContext, SkillsCatalogSection, DomainContextSection,
        )
        from tests.test_prompt_sections import (
            FakeDomainKit, FakeSkillLibrary, StubHarness, _state,
        )
        lib = FakeSkillLibrary()
        harness = StubHarness(
            skill_library=lib,
            domain_kit=FakeDomainKit("coding", 0.9, "ctx"),
        )
        ctx = RunContext(
            harness=harness, state=_state(),
            skills_catalog_enabled=False, domain_context_enabled=False,
        )
        assert await SkillsCatalogSection().build_section(ctx) is None
        assert await DomainContextSection().build_section(ctx) is None

