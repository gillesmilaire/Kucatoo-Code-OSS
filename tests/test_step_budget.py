"""
Step-budget scope checkpoint + environment context — Test Suite

Covers the two agent-loop improvements added after the trace analysis:

  1. ``BaseAgent._step_budget_notices`` — a 50% scope checkpoint for
     runs with ``max_steps >= 10`` (forces a scope reassessment before
     the budget is half gone) plus the pre-existing 70%/90% wrap-up
     warnings for runs with ``max_steps >= 15``.
  2. Wiring: the ReAct and Reflective loops actually inject the
     ``[CHECKPOINT]`` message at the 50% step.
  3. ``BaseAgent._environment_context`` — "lazy recon": Python version,
     workspace root, package manifests and package managers are stated
     in the system prompt so agents don't burn steps probing them.

All tests run OFFLINE using mock adapters and mock tool systems
(same infrastructure style as tests/test_react_termination.py).

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_step_budget.py -v
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional
from unittest.mock import MagicMock

import pytest

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentStatus
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.core.config import ProviderConfig


# ================================================================
# Mock Infrastructure (mirrors tests/test_react_termination.py style)
# ================================================================


class MockToolResult:
    """Simulates ToolExecutionResult from Phase 2."""

    def __init__(
        self,
        success: bool = True,
        output: Any = None,
        error: Optional[str] = None,
    ):
        self.success = success
        self.output = output
        self.error = error


class RecordingAdapter:
    """Adapter that records every message list it is called with.

    ``responder(call_count, messages)`` returns the response dict, so
    tests can program behaviour based on what the agent sent (e.g.
    distinguishing ReflectiveAgent reflection prompts from act prompts).
    The recorded lists are shallow copies taken at call time — later
    appends by the agent loop do not leak into earlier snapshots.
    """

    def __init__(
        self,
        responder: Callable[[int, list[dict]], dict[str, Any]],
    ):
        self._responder = responder
        self.received: list[list[dict]] = []
        self.call_count = 0

    async def chat_complete(
        self,
        messages: list[dict] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.call_count += 1
        snapshot = list(messages or [])
        self.received.append(snapshot)
        return self._responder(self.call_count, snapshot)

    async def close(self) -> None:
        pass


class MockToolSystem:
    """Mock tool system; counts executions per tool name."""

    def __init__(self) -> None:
        self._tools: dict[str, dict] = {}
        self.exec_counts: dict[str, int] = {}

    def add_tool(self, name: str, func: Any, description: str = "") -> None:
        self._tools[name] = {
            "func": func,
            "openai_format": {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        }

    def get_openai_tools(self, tags: list[str] | None = None) -> list[dict]:
        return [t["openai_format"] for t in self._tools.values()]

    async def execute_tool(self, name: str, **kwargs: Any) -> MockToolResult:
        self.exec_counts[name] = self.exec_counts.get(name, 0) + 1
        if name not in self._tools:
            return MockToolResult(success=False, error=f"Tool '{name}' not found")
        try:
            output = self._tools[name]["func"](**kwargs)
            return MockToolResult(success=True, output=output)
        except Exception as e:
            return MockToolResult(success=False, error=str(e))


class MockHarness:
    """Mock harness for agent testing without real API calls."""

    def __init__(self, model_id: str = "test-model") -> None:
        self.model_id = model_id
        self.config = MagicMock()
        self.config.default_model = model_id
        self.registry = MagicMock()
        self.registry._data: dict[str, ProviderConfig] = {}
        self.registry.get = lambda mid: self.registry._data.get(mid)
        self.provider_mesh = MagicMock()
        self.provider_mesh._adapters: dict[str, Any] = {}
        self.tool_system = None

    def register_model(self, model_id: str) -> ProviderConfig:
        config = ProviderConfig(
            model_id=model_id,
            provider="test",
            api_base="https://test.example.com/v1",
            api_key_env="TEST_API_KEY",
            api_key="test-key",
            temperature=0.2,
            cost_per_1k_input=0.001,
            cost_per_1k_output=0.002,
        )
        self.registry._data[model_id] = config
        return config

    def set_adapter(self, model_id: str, adapter: RecordingAdapter) -> None:
        self.provider_mesh._adapters[model_id] = adapter


def _make_tool_call(name: str, arguments: dict, call_id: str = "call_1") -> dict:
    """Build an OpenAI-format tool call dict."""
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _make_response(content: str = "", tool_calls: list[dict] | None = None) -> dict:
    """Build a mock chat_complete response dict."""
    return {
        "content": content,
        "tool_calls": tool_calls or [],
        "token_usage": {
            "prompt_tokens": 50,
            "completion_tokens": 30,
            "total_tokens": 80,
        },
    }


def _collect_steps(coro_factory):
    """Run an async agent and collect all yielded steps."""
    loop = asyncio.new_event_loop()

    async def _run():
        steps = []
        async for step in coro_factory():
            steps.append(step)
        return steps

    try:
        result = loop.run_until_complete(_run())
    finally:
        loop.close()
    return result


def _user_texts(messages: list[dict]) -> list[str]:
    """Plain-text content of every user message in a snapshot."""
    texts = []
    for m in messages:
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, str):
                texts.append(content)
    return texts


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture
def harness() -> MockHarness:
    h = MockHarness(model_id="test-model")
    h.register_model("test-model")
    return h


@pytest.fixture
def tool_system() -> MockToolSystem:
    ts = MockToolSystem()
    ts.add_tool(
        name="read_file",
        func=lambda path: f"contents of {path}",
        description="Read a file",
    )
    return ts


# ================================================================
# 1. _step_budget_notices thresholds (unit)
# ================================================================


class TestStepBudgetNotices:
    """Threshold behaviour of the shared budget-notice helper."""

    def test_checkpoint_fires_at_50_percent_for_run_of_10(self):
        notices = BaseAgent._step_budget_notices(
            step_num=5, max_steps=10, writes_done=2
        )
        assert [pct for pct, _ in notices] == [50]
        text = notices[0][1]
        assert "[CHECKPOINT]" in text
        assert "5/10" in text
        assert "REASSESS SCOPE" in text
        assert "ask_user" in text
        # Writes so far are reported so the agent can judge progress.
        assert "2" in text

    def test_checkpoint_only_on_the_threshold_step(self):
        for step in (1, 4, 6, 8, 10):
            assert BaseAgent._step_budget_notices(step, 10, 0) == []

    def test_final_step_notice_for_short_runs(self):
        """Short runs get no checkpoint, but always get the final-step
        nudge at max_steps - 1 (eval evidence: cap-stops with no answer)."""
        for max_steps in (4, 5, 8, 9, 10):
            for step in range(1, max_steps + 1):
                notices = BaseAgent._step_budget_notices(
                    step, max_steps, 0)
                if step == max_steps - 1:
                    assert [pct for pct, _ in notices] == [99]
                    assert "[FINAL STEP]" in notices[0][1]
                else:
                    assert all(pct != 99 for pct, _ in notices)

    def test_no_final_step_notice_for_tiny_runs(self):
        for step in (1, 2, 3):
            assert BaseAgent._step_budget_notices(step, 3, 0) == []

    def test_wrapup_warnings_unchanged_for_long_runs(self):
        """max_steps=20: 50% at step 10, 70% at step 14, 90% at step 18."""
        notices50 = BaseAgent._step_budget_notices(10, 20, 0)
        assert [pct for pct, _ in notices50] == [50]

        notices70 = BaseAgent._step_budget_notices(14, 20, 3)
        assert [pct for pct, _ in notices70] == [70]
        assert "[BUDGET]" in notices70[0][1]
        assert "14/20" in notices70[0][1]
        assert "Skip optional polish" in notices70[0][1]

        notices90 = BaseAgent._step_budget_notices(18, 20, 3)
        assert [pct for pct, _ in notices90] == [90]
        assert "[BUDGET]" in notices90[0][1]

    def test_runs_of_15_get_all_three_notices(self):
        assert [p for p, _ in BaseAgent._step_budget_notices(7, 15, 0)] == [50]
        assert [p for p, _ in BaseAgent._step_budget_notices(10, 15, 0)] == [70]
        assert [p for p, _ in BaseAgent._step_budget_notices(13, 15, 0)] == [90]


# ================================================================
# 2. Loop wiring: the checkpoint reaches the model
# ================================================================


class TestReActCheckpointInjection:
    """The ReAct loop injects [CHECKPOINT] into the step-5 THINK call."""

    def test_checkpoint_injected_at_half_budget(self, harness, tool_system):
        def responder(call_count: int, messages: list[dict]) -> dict:
            if call_count <= 4:
                return _make_response(
                    content="Reading a file.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read some files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        assert adapter.call_count == 5
        # The 5th THINK call (step 5 = 50% of 10) saw the checkpoint;
        # the earlier calls did not.
        for snapshot in adapter.received[:4]:
            assert not any(
                "[CHECKPOINT]" in t for t in _user_texts(snapshot)
            )
        step5_texts = _user_texts(adapter.received[4])
        assert any("[CHECKPOINT]" in t for t in step5_texts)
        assert any("REASSESS SCOPE" in t for t in step5_texts)

    def test_short_run_gets_no_checkpoint(self, harness, tool_system):
        def responder(call_count: int, messages: list[dict]) -> dict:
            if call_count <= 2:
                return _make_response(
                    content="Reading.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=8)

        steps = _collect_steps(lambda: agent.run("Read two files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        for snapshot in adapter.received:
            assert not any(
                "[CHECKPOINT]" in t for t in _user_texts(snapshot)
            )


class TestReflectiveCheckpointInjection:
    """The Reflective loop injects [CHECKPOINT] the same way."""

    def test_checkpoint_injected_at_half_budget(self, harness, tool_system):
        reflection_json = json.dumps({
            "assessment": "success",
            "reasoning": "Tool succeeded",
            "next_action": "continue",
            "revised_approach": "",
        })
        act_calls = {"n": 0}

        def responder(call_count: int, messages: list[dict]) -> dict:
            # Reflection prompts are single user messages from
            # REFLECTION_PROMPT ("Analyze the result ...").
            if any("Analyze the result" in t for t in _user_texts(messages)):
                return _make_response(content=reflection_json)
            act_calls["n"] += 1
            if act_calls["n"] <= 4:
                return _make_response(
                    content="Reading a file.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReflectiveAgent(
            harness,
            tool_system=tool_system,
            model_id="test-model",
            max_steps=10,
            max_retries=3,
        )

        steps = _collect_steps(lambda: agent.run("Read some files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        # Some act-phase THINK call at step 5 carried the checkpoint.
        assert any(
            "[CHECKPOINT]" in t
            for snapshot in adapter.received
            for t in _user_texts(snapshot)
        )


# ================================================================
# 3. Environment context ("lazy recon")
# ================================================================


class TestEnvironmentContext:
    """The system prompt states environment facts up front."""

    def test_reports_platform_and_recon_facts(self):
        ctx = BaseAgent._environment_context()
        assert "ENVIRONMENT" in ctx
        assert "Operating system:" in ctx
        assert "Python:" in ctx
        assert "Workspace root:" in ctx
        assert "Package manifests at root:" in ctx
        assert "Package managers on PATH:" in ctx
        assert "Shells on PATH:" in ctx

    def test_tells_agent_not_to_recon(self):
        ctx = BaseAgent._environment_context()
        assert "detect_shell" in ctx
        assert "detect_package_manager" in ctx
        assert "do NOT spend steps on environment reconnaissance" in ctx

    def test_system_prompt_includes_environment(self, harness, tool_system):
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=5)
        prompt = agent._system_prompt_with_mode()
        assert "ENVIRONMENT" in prompt
        assert "Operating system:" in prompt


# ================================================================
# 4. Budget extension: user is asked to continue at the step cap
# ================================================================


def _tool_calling_responder(stop_after: int):
    """Responder factory: tool calls for the first ``stop_after`` act
    calls, then a final answer."""
    def responder(call_count: int, messages: list[dict]) -> dict:
        if call_count <= stop_after:
            return _make_response(
                content="Reading a file.",
                tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
            )
        return _make_response(content="FINAL_ANSWER: done")
    return responder


class TestBudgetExtension:
    """At the step cap the loop asks the user whether to continue."""

    def test_continue_extends_budget_and_completes(self, harness, tool_system):
        questions: list[str] = []

        async def question_handler(question, choices, multi):
            questions.append(question)
            return "Continue with 20 more steps"

        adapter = RecordingAdapter(_tool_calling_responder(stop_after=12))
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)
        agent.question_handler = question_handler

        steps = _collect_steps(lambda: agent.run("Read many files."))

        # Ran past the original budget of 10 and completed.
        assert steps[-1].status == AgentStatus.COMPLETED
        assert adapter.call_count == 13
        # Asked exactly once, with continue/stop choices.
        assert len(questions) == 1
        assert "max steps cap" in questions[0].lower()
        # The grant was fed back to the model as a user message.
        assert any(
            "granted 20 more steps" in t and "30 total" in t
            for snapshot in adapter.received
            for t in _user_texts(snapshot)
        )

    def test_stop_answer_fails_as_before(self, harness, tool_system):
        async def question_handler(question, choices, multi):
            return "Stop"

        adapter = RecordingAdapter(_tool_calling_responder(stop_after=99))
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)
        agent.question_handler = question_handler

        steps = _collect_steps(lambda: agent.run("Read many files."))

        assert steps[-1].status == AgentStatus.FAILED
        assert "max steps cap" in (steps[-1].thought or "")
        assert adapter.call_count == 10

    def test_no_handler_fails_without_asking(self, harness, tool_system):
        """Headless runs (no question_handler) behave exactly as before."""
        adapter = RecordingAdapter(_tool_calling_responder(stop_after=99))
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)

        steps = _collect_steps(lambda: agent.run("Read many files."))

        assert steps[-1].status == AgentStatus.FAILED
        assert adapter.call_count == 10

    def test_none_answer_stops(self, harness, tool_system):
        """Timeout / dismissed question (None) is treated as Stop."""
        async def question_handler(question, choices, multi):
            return None

        adapter = RecordingAdapter(_tool_calling_responder(stop_after=99))
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)
        agent.question_handler = question_handler

        steps = _collect_steps(lambda: agent.run("Read many files."))

        assert steps[-1].status == AgentStatus.FAILED
        assert adapter.call_count == 10

    def test_reflective_continue_extends_budget(self, harness, tool_system):
        """Same wiring in the reflective loop."""
        reflection_json = json.dumps({
            "assessment": "success",
            "reasoning": "Tool succeeded",
            "next_action": "continue",
            "revised_approach": "",
        })
        act_calls = {"n": 0}
        questions: list[str] = []

        async def question_handler(question, choices, multi):
            questions.append(question)
            return "Continue with 20 more steps"

        def responder(call_count: int, messages: list[dict]) -> dict:
            if any("Analyze the result" in t for t in _user_texts(messages)):
                return _make_response(content=reflection_json)
            act_calls["n"] += 1
            if act_calls["n"] <= 12:
                return _make_response(
                    content="Reading a file.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReflectiveAgent(
            harness,
            tool_system=tool_system,
            model_id="test-model",
            max_steps=10,
            max_retries=3,
        )
        agent.question_handler = question_handler

        steps = _collect_steps(lambda: agent.run("Read many files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        assert act_calls["n"] == 13
        assert len(questions) == 1


# ================================================================
# 5. Mid-run instruction injection
# ================================================================


class TestInstructionInjection:
    """Text queued on agent.pending_instructions lands in the history."""

    def test_react_drains_queue_into_think(self, harness, tool_system):
        agent_ref: dict[str, Any] = {}

        def responder(call_count: int, messages: list[dict]) -> dict:
            # Simulate the web route queueing an instruction mid-run.
            if call_count == 2:
                agent_ref["agent"].pending_instructions.append(
                    "Prefer pathlib over os.path"
                )
            if call_count <= 4:
                return _make_response(
                    content="Reading.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(harness, tool_system, model_id="test-model", max_steps=10)
        agent_ref["agent"] = agent

        steps = _collect_steps(lambda: agent.run("Read files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        # Queue fully drained.
        assert agent.pending_instructions == []
        # A THINK after queueing saw the active steering demand. Delivery
        # may happen immediately after the current THINK, not at a fixed index.
        assert any(
            "Prefer pathlib over os.path" in t and "STEER FROM USER" in t
            for snapshot in adapter.received
            for t in _user_texts(snapshot)
        )

    def test_final_think_reconsiders_new_instruction(self, harness, tool_system):
        agent_ref: dict[str, Any] = {}

        def responder(call_count: int, messages: list[dict]) -> dict:
            if call_count == 1:
                # The web route queues this while the terminal THINK is in
                # flight. The first answer must not complete the run yet.
                agent_ref["agent"].pending_instructions.append(
                    "Add the three password toggles"
                )
                return _make_response(content="FINAL_ANSWER: original answer")
            assert any(
                "Add the three password toggles" in t
                and "STEER FROM USER" in t
                for t in _user_texts(messages)
            )
            return _make_response(content="FINAL_ANSWER: applied steer")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReActAgent(
            harness, tool_system, model_id="test-model", max_steps=5
        )
        agent_ref["agent"] = agent

        steps = _collect_steps(lambda: agent.run("Fix the form"))

        assert adapter.call_count == 2
        assert steps[-1].status == AgentStatus.COMPLETED
        assert steps[-1].output == "applied steer"
        assert agent.pending_instructions == []
        assert agent.state.context["delivered_instructions"] == [
            "Add the three password toggles"
        ]

    def test_reflective_drains_queue_into_think(self, harness, tool_system):
        reflection_json = json.dumps({
            "assessment": "success",
            "reasoning": "Tool succeeded",
            "next_action": "continue",
            "revised_approach": "",
        })
        agent_ref: dict[str, Any] = {}
        act_calls = {"n": 0}

        def responder(call_count: int, messages: list[dict]) -> dict:
            if any("Analyze the result" in t for t in _user_texts(messages)):
                return _make_response(content=reflection_json)
            act_calls["n"] += 1
            if act_calls["n"] == 1:
                agent_ref["agent"].pending_instructions.append(
                    "Keep answers short"
                )
            if act_calls["n"] <= 2:
                return _make_response(
                    content="Reading.",
                    tool_calls=[_make_tool_call("read_file", {"path": "f.txt"})],
                )
            return _make_response(content="FINAL_ANSWER: done")

        adapter = RecordingAdapter(responder)
        harness.set_adapter("test-model", adapter)
        agent = ReflectiveAgent(
            harness,
            tool_system=tool_system,
            model_id="test-model",
            max_steps=10,
            max_retries=3,
        )
        agent_ref["agent"] = agent

        steps = _collect_steps(lambda: agent.run("Read files."))

        assert steps[-1].status == AgentStatus.COMPLETED
        assert agent.pending_instructions == []
        assert any(
            "Keep answers short" in t and "STEER FROM USER" in t
            for snapshot in adapter.received
            for t in _user_texts(snapshot)
        )


class _ConcreteAgent(BaseAgent):
    def _default_system_prompt(self):
        return ""
    async def run(self, *args, **kwargs):
        yield None


def _predicate_agent():
    # __new__ skips __init__; the predicates need no instance state.
    return _ConcreteAgent.__new__(_ConcreteAgent)


class TestNeedsFileAction:
    """The write-guard heuristic must respect no-write directives."""

    def test_read_only_plan_goal_is_not_a_file_action(self):
        goal = ("Do NOT modify any files. Produce a step-by-step plan "
                "for adding a new builtin tool 'calculator' to this "
                "harness, naming the file you would edit.")
        assert _predicate_agent()._needs_file_action(goal) is False

    def test_real_write_goal_still_detected(self):
        assert _predicate_agent()._needs_file_action(
            "Create a file report.md with a summary") is True

    def test_write_verb_without_file_noun_is_not_file_action(self):
        assert _predicate_agent()._needs_file_action(
            "Write a short summary of the document") is False
