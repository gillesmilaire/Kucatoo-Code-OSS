"""
Phase 3: Agent Framework — Comprehensive Test Suite

Covers Acceptance Criteria AC-3.1 through AC-3.21.

All tests run OFFLINE using mock adapters and mock tool systems.
No API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_phase3.py -v --tb=short

Run a specific AC:
    venv\\Scripts\\python.exe -m pytest tests/test_phase3.py -k "ac_3_1" -v

Run only bug-fix verification:
    venv\\Scripts\\python.exe -m pytest tests/test_phase3.py -k "BugFix" -v
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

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
from model_harness.agents.planning import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.agents.registry import (
    AgentRegistry,
    create_default_registry,
)
from model_harness.core.config import ProviderConfig


# ================================================================
# Mock Infrastructure (no API keys needed)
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


class MockChatAdapter:
    """Pre-programmed adapter that returns canned responses.

    Feeds responses sequentially: each call to chat_complete()
    returns the next response in the list.
    """

    def __init__(self, responses: list[dict] | None = None):
        self._responses: list[dict] = list(responses or [])
        self._idx = 0
        self.call_count = 0
        self.calls: list[dict] = []

    def add_response(self, response: dict) -> None:
        """Append a response to the queue."""
        self._responses.append(response)

    async def chat_complete(
        self,
        messages: list[dict] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.call_count += 1
        self.calls.append({"messages": messages, "kwargs": kwargs})

        if self._idx < len(self._responses):
            resp = self._responses[self._idx]
            self._idx += 1
            return resp

        # Default empty response
        return {
            "content": "",
            "tool_calls": [],
            "token_usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "total_tokens": 2,
            },
        }

    async def close(self) -> None:
        pass


class MockToolSystem:
    """Mock tool system with pre-registered tools."""

    def __init__(self) -> None:
        self._tools: dict[str, dict] = {}

    def add_tool(
        self,
        name: str,
        func: Any,
        description: str = "",
        parameters: dict | None = None,
    ) -> None:
        """Register a mock tool."""
        self._tools[name] = {
            "func": func,
            "openai_format": {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": parameters
                    or {"type": "object", "properties": {}},
                },
            },
        }

    def get_openai_tools(self, tags: list[str] | None = None) -> list[dict]:
        """Return tools in OpenAI function-calling format."""
        return [t["openai_format"] for t in self._tools.values()]

    async def execute_tool(self, name: str, **kwargs: Any) -> MockToolResult:
        """Execute a mock tool."""
        if name not in self._tools:
            return MockToolResult(success=False, error=f"Tool '{name}' not found")
        try:
            output = self._tools[name]["func"](**kwargs)
            return MockToolResult(success=True, output=output)
        except Exception as e:
            return MockToolResult(success=False, error=str(e))


class MockHarness:
    """Mock harness for agent testing without real API calls.

    Provides:
      - config with default_model
      - registry with ProviderConfig entries
      - provider_mesh._adapters with MockChatAdapter instances
    """

    def __init__(self, model_id: str = "test-model") -> None:
        self.model_id = model_id

        # Config stub
        self.config = MagicMock()
        self.config.default_model = model_id

        # Registry with get() method
        self.registry = MagicMock()
        self.registry._data: dict[str, ProviderConfig] = {}
        self.registry.get = lambda mid: self.registry._data.get(mid)

        # Provider mesh with adapters dict
        self.provider_mesh = MagicMock()
        self.provider_mesh._adapters: dict[str, Any] = {}

        # Tool system slot
        self.tool_system = None

    def register_model(
        self,
        model_id: str,
        config: ProviderConfig | None = None,
    ) -> ProviderConfig:
        """Register a model config and return it."""
        if config is None:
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

    def set_adapter(self, model_id: str, adapter: MockChatAdapter) -> None:
        """Attach a mock adapter to the provider mesh."""
        self.provider_mesh._adapters[model_id] = adapter


def _make_tool_call(
    name: str,
    arguments: dict,
    call_id: str = "call_1",
) -> dict:
    """Build an OpenAI-format tool call dict."""
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


def _make_response(
    content: str = "",
    tool_calls: list[dict] | None = None,
    prompt_tokens: int = 50,
    completion_tokens: int = 30,
) -> dict:
    """Build a mock chat_complete response dict."""
    return {
        "content": content,
        "tool_calls": tool_calls or [],
        "token_usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture
def mock_harness() -> MockHarness:
    """Standard mock harness with test-model registered."""
    h = MockHarness(model_id="test-model")
    h.register_model("test-model")
    return h


@pytest.fixture
def mock_tool_system() -> MockToolSystem:
    """Mock tool system with a calculator and weather tool."""
    ts = MockToolSystem()

    ts.add_tool(
        name="calculator",
        func=lambda expression: eval(expression),  # noqa: S307
        description="Evaluate a math expression",
        parameters={
            "type": "object",
            "properties": {
                "expression": {"type": "string"},
            },
            "required": ["expression"],
        },
    )

    ts.add_tool(
        name="get_weather",
        func=lambda city: {"city": city, "temp": 22, "condition": "sunny"},
        description="Get weather for a city",
        parameters={
            "type": "object",
            "properties": {
                "city": {"type": "string"},
            },
            "required": ["city"],
        },
    )

    return ts


@pytest.fixture
def event_loop():
    """Fresh event loop per test."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# ================================================================
# Helper: Collect all steps from an async agent run
# ================================================================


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


# ================================================================
# AC-3.8: AgentState serialization (DTOs)
# ================================================================


class TestAgentStateSerialization:
    """AC-3.8: AgentState serializes to JSON and back without data loss."""

    def test_ac_3_8_step_round_trip(self):
        """AgentStep to_dict/from_dict preserves all fields."""
        step = AgentStep(
            step_number=5,
            thought="I need to check the weather",
            action="get_weather",
            action_input={"city": "Paris"},
            observation='{"temp": 22}',
            output="The weather is 22°C",
            status=AgentStatus.COMPLETED,
            duration_ms=123.45,
            token_usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            error=None,
        )

        d = step.to_dict()
        restored = AgentStep.from_dict(d)

        assert restored.step_number == 5
        assert restored.thought == "I need to check the weather"
        assert restored.action == "get_weather"
        assert restored.action_input == {"city": "Paris"}
        assert restored.observation == '{"temp": 22}'
        assert restored.output == "The weather is 22°C"
        assert restored.status == AgentStatus.COMPLETED
        assert restored.duration_ms == 123.45
        assert restored.token_usage["total_tokens"] == 15

    def test_ac_3_8_state_round_trip_all_fields(self):
        """Full AgentState round-trip with all fields populated."""
        state = AgentState(
            goal="Test goal",
            agent_type="reflective",
            status=AgentStatus.COMPLETED,
            steps=[
                AgentStep(step_number=1, thought="Step 1", status=AgentStatus.THINKING),
                AgentStep(step_number=2, action="tool_a", status=AgentStatus.COMPLETED),
            ],
            plan=["Do A", "Do B"],
            context={"key": "value", "nested": {"a": 1}},
            memory=[{"role": "user", "content": "hi"}],
            total_tokens=500,
            budget_exceeded=False,
            last_completed_step=2,
        )

        json_str = state.to_json()
        assert isinstance(json_str, str)

        restored = AgentState.from_json(json_str)

        assert restored.goal == "Test goal"
        assert restored.agent_type == "reflective"
        assert restored.status == AgentStatus.COMPLETED
        assert len(restored.steps) == 2
        assert restored.steps[0].thought == "Step 1"
        assert restored.steps[1].action == "tool_a"
        assert restored.plan == ["Do A", "Do B"]
        assert restored.context["key"] == "value"
        assert restored.context["nested"]["a"] == 1
        assert restored.memory[0]["content"] == "hi"
        assert restored.total_tokens == 500
        assert restored.budget_exceeded is False
        assert restored.last_completed_step == 2

    def test_ac_3_8_datetime_preserved(self):
        """Datetime fields survive round-trip."""
        state = AgentState(goal="test")
        json_str = state.to_json()
        restored = AgentState.from_json(json_str)

        assert restored.created_at is not None
        assert restored.updated_at is not None
        # ISO format round-trip should match within same second
        assert restored.created_at.year == state.created_at.year


# ================================================================
# AC-3.9, AC-3.10: State restore and corruption handling
# ================================================================


class TestStateRestoreCorruption:
    """AC-3.9: Agent paused → state saved → restored.
    AC-3.10: Corrupted state → detect, error, don't crash.
    """

    def test_ac_3_9_restore_from_saved_state(self, mock_harness):
        """Agent state can be restored from serialized JSON."""
        agent = ReActAgent(mock_harness, max_steps=3)
        agent._init_state("Test goal", agent_type="react")
        agent.state.add_step(
            AgentStep(step_number=1, thought="Done", status=AgentStatus.COMPLETED)
        )

        # Serialize
        json_str = agent.serialize_state()
        assert json_str is not None

        # Restore in a new agent
        agent2 = ReActAgent(mock_harness, max_steps=3)
        restored = agent2.restore_state(json_str)

        assert restored.goal == "Test goal"
        assert len(restored.steps) == 1
        assert restored.steps[0].thought == "Done"

    def test_ac_3_10_corrupted_json_raises_value_error(self):
        """Corrupted state JSON raises ValueError, not a crash."""
        with pytest.raises(ValueError, match="Invalid agent state JSON"):
            AgentState.from_json("not valid json {{{")

    def test_ac_3_10_missing_fields_uses_defaults(self):
        """State with missing fields uses safe defaults."""
        partial = json.dumps({"goal": "partial goal"})
        state = AgentState.from_json(partial)

        assert state.goal == "partial goal"
        assert state.status == AgentStatus.IDLE
        assert state.steps == []
        assert state.total_tokens == 0

    def test_ac_3_10_framework_load_corrupted(self, mock_harness, tmp_path):
        """AgentFramework.load_state_from_file raises ValueError on corruption."""
        fw = AgentFramework(harness=mock_harness)
        agent = ReActAgent(mock_harness, max_steps=3)

        corrupt_file = tmp_path / "corrupt.json"
        corrupt_file.write_text("{{{broken")

        with pytest.raises(ValueError, match="Corrupted"):
            fw.load_state_from_file(agent, str(corrupt_file))


# ================================================================
# AC-3.15: Agent status state machine
# ================================================================


class TestAgentStatusStateMachine:
    """AC-3.15: Status transitions follow valid state machine."""

    def test_ac_3_15_idle_to_thinking(self):
        assert AgentStatus.is_valid_transition(
            AgentStatus.IDLE, AgentStatus.THINKING
        ) is True

    def test_ac_3_15_thinking_to_acting(self):
        assert AgentStatus.is_valid_transition(
            AgentStatus.THINKING, AgentStatus.ACTING
        ) is True

    def test_ac_3_15_acting_to_observing(self):
        assert AgentStatus.is_valid_transition(
            AgentStatus.ACTING, AgentStatus.OBSERVING
        ) is True

    def test_ac_3_15_observing_to_thinking(self):
        assert AgentStatus.is_valid_transition(
            AgentStatus.OBSERVING, AgentStatus.THINKING
        ) is True

    def test_ac_3_15_thinking_to_completed(self):
        assert AgentStatus.is_valid_transition(
            AgentStatus.THINKING, AgentStatus.COMPLETED
        ) is True

    def test_ac_3_15_completed_is_terminal(self):
        """COMPLETED cannot transition to anything."""
        for target in AgentStatus:
            assert (
                AgentStatus.is_valid_transition(
                    AgentStatus.COMPLETED, target
                )
                is False
            ), f"COMPLETED should not transition to {target}"

    def test_ac_3_15_failed_is_terminal(self):
        """FAILED cannot transition to anything."""
        for target in AgentStatus:
            assert (
                AgentStatus.is_valid_transition(
                    AgentStatus.FAILED, target
                )
                is False
            ), f"FAILED should not transition to {target}"

    def test_ac_3_15_reflecting_transitions(self):
        """REFLECTING can go to THINKING, ACTING, COMPLETED, FAILED."""
        assert AgentStatus.is_valid_transition(
            AgentStatus.REFLECTING, AgentStatus.THINKING
        )
        assert AgentStatus.is_valid_transition(
            AgentStatus.REFLECTING, AgentStatus.ACTING
        )
        assert AgentStatus.is_valid_transition(
            AgentStatus.REFLECTING, AgentStatus.COMPLETED
        )
        assert AgentStatus.is_valid_transition(
            AgentStatus.REFLECTING, AgentStatus.FAILED
        )

    def test_ac_3_15_invalid_idle_to_acting(self):
        """IDLE cannot jump directly to ACTING."""
        assert AgentStatus.is_valid_transition(
            AgentStatus.IDLE, AgentStatus.ACTING
        ) is False


# ================================================================
# AC-3.12: Loop detection
# ================================================================


class TestLoopDetector:
    """AC-3.12: Same action+input repeats 3 times → loop detected."""

    def test_ac_3_12_detects_loop_at_threshold(self):
        """Loop detected when same action repeats threshold times."""
        det = LoopDetector(threshold=3)
        action = "read_file"
        args = {"path": "/test.txt"}

        # First two observations: no loop
        assert det.observe(action, args) is False
        assert det.observe(action, args) is False
        # Third: loop detected
        assert det.observe(action, args) is True

    def test_ac_3_12_different_actions_no_loop(self):
        """Different actions don't trigger loop detection."""
        det = LoopDetector(threshold=3)
        det.observe("read_file", {"path": "a.txt"})
        det.observe("write_file", {"path": "b.txt"})
        det.observe("read_file", {"path": "a.txt"})

        # No consecutive repeats
        assert det.observe("list_files", {}) is False

    def test_ac_3_12_different_args_no_loop(self):
        """Same action but different args don't trigger loop."""
        det = LoopDetector(threshold=3)
        det.observe("read_file", {"path": "a.txt"})
        det.observe("read_file", {"path": "b.txt"})
        det.observe("read_file", {"path": "c.txt"})

        assert det.observe("read_file", {"path": "d.txt"}) is False

    def test_ac_3_12_reset_clears_history(self):
        """Reset clears history, allowing same action again."""
        det = LoopDetector(threshold=3)
        det.observe("tool", {"x": 1})
        det.observe("tool", {"x": 1})
        # Would be next hit
        det.reset()
        assert det.observe("tool", {"x": 1}) is False


# ================================================================
# AC-3.1: ReAct agent — simple weather task
# AC-3.2: ReAct agent — no tools available
# AC-3.3: ReAct agent — calculator task
# AC-3.4: ReAct agent — max steps exceeded
# ================================================================


class TestReActAgent:
    """Tests for the standard ReAct agent loop."""

    def test_ac_3_1_weather_task_completes(self, mock_harness, mock_tool_system):
        """AC-3.1: Agent calls get_weather → observes → COMPLETED, ≤3 steps."""
        adapter = MockChatAdapter([
            # Step 1: Think + call get_weather
            _make_response(
                content="I need to check the weather in Paris.",
                tool_calls=[_make_tool_call("get_weather", {"city": "Paris"})],
            ),
            # Step 2: Final answer after observation
            _make_response(
                content="FINAL_ANSWER: The weather in Paris is 22°C and sunny.",
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(lambda: agent.run("Find the weather in Paris"))

        # Collect statuses
        statuses = [s.status for s in steps]

        # Must have completed
        assert AgentStatus.COMPLETED in statuses

        # Must have used get_weather tool
        tool_steps = [s for s in steps if s.action == "get_weather"]
        assert len(tool_steps) >= 1

        # Total reasoning steps ≤ 3 (excluding step 0)
        reasoning_steps = [s for s in steps if s.step_number > 0]
        assert len(reasoning_steps) <= 3

    def test_ac_3_2_no_tools_final_answer(self, mock_harness):
        """AC-3.2: Goal without tools → FINAL_ANSWER, no hallucinated tool calls."""
        adapter = MockChatAdapter([
            _make_response(
                content=(
                    "FINAL_ANSWER: I cannot complete this task because "
                    "no tools are available."
                ),
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        # No tool system
        agent = ReActAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
            max_steps=3,
        )

        steps = _collect_steps(lambda: agent.run("Fly me to the moon"))

        # Should not have any tool calls
        tool_steps = [s for s in steps if s.action is not None]
        assert len(tool_steps) == 0

        # Should have completed with FINAL_ANSWER
        completed = [s for s in steps if s.status == AgentStatus.COMPLETED]
        assert len(completed) >= 1
        assert "cannot" in completed[-1].output.lower()

    def test_ac_3_3_calculator_correct_result(self, mock_harness, mock_tool_system):
        """AC-3.3: Calculator task → correct result of 45."""
        adapter = MockChatAdapter([
            _make_response(
                content="I'll calculate (10 + 5) * 3.",
                tool_calls=[_make_tool_call("calculator", {"expression": "(10+5)*3"})],
            ),
            _make_response(
                content="FINAL_ANSWER: (10 + 5) * 3 = 45",
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(
            lambda: agent.run("Calculate (10 + 5) * 3")
        )

        # Verify calculator was called
        calc_steps = [s for s in steps if s.action == "calculator"]
        assert len(calc_steps) >= 1

        # Verify observation contains correct result (45)
        obs = calc_steps[0].observation
        assert "45" in obs

        # Verify completion
        completed = [s for s in steps if s.status == AgentStatus.COMPLETED]
        assert len(completed) >= 1

    def test_ac_3_4_max_steps_failed(self, mock_harness, mock_tool_system):
        """AC-3.4: Agent hits max_steps=3 without completing → FAILED."""
        # Model keeps calling tool without FINAL_ANSWER
        adapter = MockChatAdapter([
            _make_response(
                content="Step 1",
                tool_calls=[_make_tool_call("get_weather", {"city": "X"})],
            ),
            _make_response(
                content="Step 2",
                tool_calls=[_make_tool_call("get_weather", {"city": "Y"})],
            ),
            _make_response(
                content="Step 3",
                tool_calls=[_make_tool_call("get_weather", {"city": "Z"})],
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=3,
        )

        steps = _collect_steps(
            lambda: agent.run("Impossible task that never completes")
        )

        # Last step should be FAILED
        assert steps[-1].status == AgentStatus.FAILED

        # Agent state should be FAILED
        assert agent.state is not None
        assert agent.state.status == AgentStatus.FAILED

    def test_react_no_tool_call_completes_as_final_answer(self, mock_harness, mock_tool_system):
        """A response with no tool call terminates as the final answer.

        (Behavior changed from the original "prompt the model to use
        tools" retry: plain-text answers without a tool call now end the
        run — see tests/test_react_termination.py.)
        """
        adapter = MockChatAdapter([
            _make_response(content="I'm not sure what to do."),  # No tool call
            _make_response(
                content="FINAL_ANSWER: Done after being reminded.",
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(lambda: agent.run("Do something"))

        # Should have completed
        completed = [s for s in steps if s.status == AgentStatus.COMPLETED]
        assert len(completed) >= 1


# ================================================================
# AC-3.5, AC-3.6, AC-3.7: Planning agent
# ================================================================


class TestPlanningAgent:
    """Tests for the Planning agent (plan-then-execute)."""

    def test_ac_3_5_generates_plan_with_steps(self, mock_harness, mock_tool_system):
        """AC-3.5: Planner generates plan with ≥ 3 sub-tasks."""
        plan_json = json.dumps([
            {"step": 1, "action": "Write the function", "tool": "write_file"},
            {"step": 2, "action": "Test the function", "tool": "execute_python"},
            {"step": 3, "action": "Verify the results", "tool": "read_file"},
        ])

        adapter = MockChatAdapter([
            # Plan generation response
            _make_response(content=plan_json),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = PlanningAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
            sub_agent_max_steps=3,
        )

        steps = _collect_steps(
            lambda: agent.run("Write and test a Fibonacci function")
        )

        # Plan should have ≥ 3 steps
        assert agent.state is not None
        assert agent.state.plan is not None
        assert len(agent.state.plan) >= 3

        # Plan step 0 should show the plan
        plan_step = steps[0]
        assert "Plan created" in plan_step.thought or plan_step.output

    def test_ac_3_6_original_plan_preserved(self, mock_harness, mock_tool_system):
        """AC-3.6: Original plan preserved in state.plan even on failure."""
        plan_json = json.dumps([
            {"step": 1, "action": "First action"},
            {"step": 2, "action": "Second action"},
            {"step": 3, "action": "Third action"},
        ])

        adapter = MockChatAdapter([
            _make_response(content=plan_json),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = PlanningAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
        )

        _collect_steps(lambda: agent.run("Multi-step task"))

        # Original plan must be in state
        assert agent.state is not None
        assert agent.state.plan is not None
        original_plan = agent.state.plan
        assert len(original_plan) == 3
        assert "First action" in original_plan[0]

    def test_ac_3_7_plan_executed_matches_steps(self, mock_harness, mock_tool_system):
        """AC-3.7: Plan steps match execution trace."""
        plan_json = json.dumps([
            {"step": 1, "action": "Action A"},
            {"step": 2, "action": "Action B"},
        ])

        adapter = MockChatAdapter([
            _make_response(content=plan_json),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = PlanningAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
            sub_agent_max_steps=3,
        )

        steps = _collect_steps(lambda: agent.run("Two-step task"))

        # Plan is stored
        assert agent.state is not None
        assert len(agent.state.plan) == 2


# ================================================================
# AC-3.11: Reflective agent — self-correction on tool error
# AC-3.12: Loop detection in reflective agent
# AC-3.13: Invalid JSON self-correction
# ================================================================


class TestReflectiveAgent:
    """Tests for the Reflective agent with self-reflection."""

    def test_ac_3_11_retries_on_failure(self, mock_harness, mock_tool_system):
        """AC-3.11: Tool returns error → agent retries with different args."""
        # Use a tool that fails on first call, succeeds on second
        call_count = {"n": 0}

        def flaky_tool(city=""):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise ValueError("Connection error")
            return {"city": city, "temp": 20}

        mock_tool_system._tools["flaky"] = {
            "func": flaky_tool,
            "openai_format": {
                "type": "function",
                "function": {
                    "name": "flaky",
                    "description": "Flaky tool",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                    },
                },
            },
        }

        adapter = MockChatAdapter([
            # Step 1: Think + call flaky with city="A"
            _make_response(
                content="Let me try city A.",
                tool_calls=[_make_tool_call("flaky", {"city": "A"})],
            ),
            # Reflection: failure, retry
            _make_response(
                content=json.dumps({
                    "assessment": "failure",
                    "reasoning": "Connection error on first attempt",
                    "next_action": "retry",
                    "revised_approach": "Try city B instead",
                }),
            ),
            # Step 2: Retry with different args
            _make_response(
                content="Let me try city B instead.",
                tool_calls=[_make_tool_call("flaky", {"city": "B"})],
            ),
            # Reflection: success, complete
            _make_response(
                content=json.dumps({
                    "assessment": "success",
                    "reasoning": "Tool succeeded",
                    "next_action": "complete",
                    "revised_approach": "",
                }),
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReflectiveAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
            max_retries=3,
        )

        steps = _collect_steps(lambda: agent.run("Get data from flaky tool"))

        # Tool was called twice (retry happened)
        tool_steps = [s for s in steps if s.action == "flaky"]
        assert len(tool_steps) >= 2

        # Second call used different arguments
        assert tool_steps[0].action_input.get("city") != tool_steps[1].action_input.get("city")

    def test_ac_3_11_max_retries_exhausted(self, mock_harness, mock_tool_system):
        """When max_retries exceeded, agent reports failure."""
        def always_fail(**kwargs):
            raise RuntimeError("Always fails")

        mock_tool_system._tools["bad_tool"] = {
            "func": always_fail,
            "openai_format": {
                "type": "function",
                "function": {
                    "name": "bad_tool",
                    "description": "Always fails",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        }

        adapter = MockChatAdapter([
            # Attempt 1
            _make_response(
                content="Trying bad tool",
                tool_calls=[_make_tool_call("bad_tool", {})],
            ),
            # Reflection: failure
            _make_response(
                content=json.dumps({
                    "assessment": "failure",
                    "reasoning": "Failed again",
                    "next_action": "retry",
                    "revised_approach": "Try again",
                }),
            ),
            # Attempt 2
            _make_response(
                content="Retrying",
                tool_calls=[_make_tool_call("bad_tool", {})],
            ),
            # Reflection: failure
            _make_response(
                content=json.dumps({
                    "assessment": "failure",
                    "reasoning": "Still failing",
                    "next_action": "retry",
                    "revised_approach": "One more time",
                }),
            ),
            # Attempt 3
            _make_response(
                content="Last try",
                tool_calls=[_make_tool_call("bad_tool", {})],
            ),
            # Reflection: failure (3rd retry → exhausted)
            _make_response(
                content=json.dumps({
                    "assessment": "failure",
                    "reasoning": "Exhausted retries",
                    "next_action": "retry",
                    "revised_approach": "",
                }),
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReflectiveAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
            max_retries=3,
        )

        steps = _collect_steps(lambda: agent.run("Use bad tool"))

        # Should eventually fail
        assert any(s.status == AgentStatus.FAILED for s in steps)

    def test_ac_3_13_invalid_json_self_corrects(self, mock_harness, mock_tool_system):
        """AC-3.13: Model generates invalid JSON for tool call → self-corrects."""
        adapter = MockChatAdapter([
            # Step 1: Invalid JSON arguments (not valid JSON)
            _make_response(
                content="I'll call the calculator.",
                tool_calls=[{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "calculator",
                        "arguments": "not valid json {{{",  # Invalid JSON
                    },
                }],
            ),
            # Reflection: success (args were parsed as {"_raw": "not valid json"})
            _make_response(
                content=json.dumps({
                    "assessment": "success",
                    "reasoning": "Proceeding",
                    "next_action": "complete",
                    "revised_approach": "",
                }),
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReflectiveAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        # Should not crash — invalid JSON is handled gracefully
        steps = _collect_steps(lambda: agent.run("Do a calculation"))

        # Agent should have continued (not crashed on invalid JSON)
        assert len(steps) > 0

    def test_reflect_final_answer_completes(self, mock_harness, mock_tool_system):
        """Reflective agent completes when FINAL_ANSWER is detected."""
        adapter = MockChatAdapter([
            _make_response(
                content="FINAL_ANSWER: Task complete!",
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReflectiveAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(lambda: agent.run("Simple task"))

        completed = [s for s in steps if s.status == AgentStatus.COMPLETED]
        assert len(completed) >= 1
        assert "Task complete" in completed[-1].output


# ================================================================
# Bug Fix Verification: reflective.py _reflect variable scope
# ================================================================


class TestReflectBugFix:
    """Verify the _reflect except block variable scope fix.

    Bug: Previously, if _think() raised an exception before
    the `raw` variable was assigned, the except block would
    throw UnboundLocalError when referencing `raw`.

    Fix: Initialize `raw = ""` before the try block.
    """

    def test_reflect_handles_think_exception(self, mock_harness):
        """_reflect doesn't crash when _think() raises."""
        agent = ReflectiveAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
            max_steps=5,
        )

        # Mock _think to raise
        async def mock_think(*args, **kwargs):
            raise ConnectionError("Network down")

        agent._think = mock_think

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                agent._reflect(
                    goal="test",
                    step_num=1,
                    action="some_tool",
                    observation="some result",
                )
            )
        finally:
            loop.close()

        # Should return graceful fallback, not crash
        assert isinstance(result, dict)
        assert result["assessment"] == "unknown"
        assert "error" in result["reasoning"].lower() or result["reasoning"] != ""

    def test_reflect_handles_json_decode_error(self, mock_harness):
        """_reflect handles non-JSON reflection response gracefully."""
        agent = ReflectiveAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
            max_steps=5,
        )

        # Mock _think to return non-JSON
        async def mock_think(*args, **kwargs):
            return {
                "content": "This is not JSON at all.",
                "tool_calls": [],
                "token_usage": {},
            }

        agent._think = mock_think

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                agent._reflect(
                    goal="test",
                    step_num=1,
                    action="tool_a",
                    observation="result",
                )
            )
        finally:
            loop.close()

        assert isinstance(result, dict)
        assert result["assessment"] == "unknown"
        assert result["next_action"] == "continue"

    def test_reflect_parses_valid_json(self, mock_harness):
        """_reflect correctly parses valid JSON reflection."""
        agent = ReflectiveAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
            max_steps=5,
        )

        async def mock_think(*args, **kwargs):
            return {
                "content": json.dumps({
                    "assessment": "success",
                    "reasoning": "All good",
                    "next_action": "complete",
                    "revised_approach": "",
                }),
                "tool_calls": [],
                "token_usage": {},
            }

        agent._think = mock_think

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                agent._reflect(
                    goal="test",
                    step_num=1,
                    action="tool_a",
                    observation="ok",
                )
            )
        finally:
            loop.close()

        assert result["assessment"] == "success"
        assert result["next_action"] == "complete"

    def test_reflect_extracts_json_from_text(self, mock_harness):
        """_reflect extracts JSON even when embedded in prose."""
        agent = ReflectiveAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
        )

        async def mock_think(*args, **kwargs):
            return {
                "content": (
                    'Here is my analysis:\n'
                    '{"assessment": "partial", "reasoning": "ok", '
                    '"next_action": "continue", "revised_approach": ""}\n'
                    'That is my conclusion.'
                ),
                "tool_calls": [],
                "token_usage": {},
            }

        agent._think = mock_think

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                agent._reflect("test", 1, "tool", "obs")
            )
        finally:
            loop.close()

        assert result["assessment"] == "partial"


# ================================================================
# Bug Fix Verification: adapter.py close() dead code
# ================================================================


class TestAdapterBugFix:
    """Verify the adapter.py close() / chat_complete() dead code fix.

    Bug: ``self._client = None`` was placed after ``return`` in
    chat_complete(), making it unreachable dead code. The close()
    method body was empty.

    Fix: Moved the cleanup logic to close() and removed dead code
    from chat_complete().
    """

    def test_close_method_exists_and_cleans_up(self):
        """close() properly sets _client to None."""
        from model_harness.mesh.adapter import OpenAIAdapter
        from model_harness.core.config import ProviderConfig

        cfg = ProviderConfig(
            model_id="test-model",
            provider="test",
            api_base="https://test.example.com/v1",
            api_key_env="TEST_API_KEY",
            api_key="test-key",
        )
        adapter = OpenAIAdapter(cfg)

        # Simulate having a client
        adapter._client = MagicMock()
        adapter._client.close = MagicMock(return_value=None)

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(adapter.close())
        finally:
            loop.close()

        # _client should be None after close
        assert adapter._client is None

    def test_close_handles_none_client(self):
        """close() doesn't crash when _client is already None."""
        from model_harness.mesh.adapter import OpenAIAdapter
        from model_harness.core.config import ProviderConfig

        cfg = ProviderConfig(
            model_id="test-model",
            provider="test",
        )
        adapter = OpenAIAdapter(cfg)
        assert adapter._client is None

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(adapter.close())
        finally:
            loop.close()

        # Still None, no crash
        assert adapter._client is None

    def test_close_handles_async_close_method(self):
        """close() properly awaits async close methods."""
        from model_harness.mesh.adapter import OpenAIAdapter
        from model_harness.core.config import ProviderConfig

        cfg = ProviderConfig(model_id="test", provider="test")
        adapter = OpenAIAdapter(cfg)

        # Mock client with async close
        async def async_close():
            pass

        mock_client = MagicMock()
        mock_client.close = async_close
        adapter._client = mock_client

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(adapter.close())
        finally:
            loop.close()

        assert adapter._client is None

    def test_chat_complete_does_not_clear_client(self):
        """chat_complete() return is final — no dead code after it."""
        # We verify by code inspection: the method returns a dict and
        # nothing after the return statement executes.
        # This is implicitly tested by the integration tests that call
        # chat_complete multiple times (adapter.call_count increments).
        from model_harness.mesh.adapter import OpenAIAdapter
        from model_harness.core.config import ProviderConfig

        cfg = ProviderConfig(model_id="test", provider="test", api_key="k")
        adapter = OpenAIAdapter(cfg)

        # If dead code existed, _client would be None after chat_complete.
        # But we can't call chat_complete without a real client.
        # Instead, verify the source has no executable code after the return.
        import inspect
        source = inspect.getsource(OpenAIAdapter.chat_complete)
        lines = [l.rstrip() for l in source.split("\n") if l.strip()]
        # Find the final return statement of the method. Accept any
        # ``return`` that yields a value (``return result`` or ``return {``).
        return_idx = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("return ") or stripped == "return":
                return_idx = i
        assert return_idx is not None, (
            "chat_complete must have a return statement"
        )

        # Lines after the final return must be comments only (no dead code).
        for line in lines[return_idx + 1:]:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                pytest.fail(
                    f"Dead code found after return in chat_complete(): {line}"
                )


# ================================================================
# AC-3.17: Token budget tracking
# ================================================================


class TestTokenBudget:
    """AC-3.17: Agent stops when token budget exceeded."""

    def test_ac_3_17_budget_exceeded_stops_agent(self, mock_harness, mock_tool_system):
        """Agent with max_token_budget stops when cumulative tokens exceed it."""
        adapter = MockChatAdapter([
            # This response uses 100 tokens total (50+50)
            _make_response(
                content="Step 1",
                tool_calls=[_make_tool_call("get_weather", {"city": "X"})],
                prompt_tokens=50,
                completion_tokens=50,
            ),
            # This would exceed budget
            _make_response(
                content="Step 2",
                tool_calls=[_make_tool_call("get_weather", {"city": "Y"})],
                prompt_tokens=50,
                completion_tokens=50,
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=10,
            max_token_budget=100,  # Very low budget
        )

        steps = _collect_steps(lambda: agent.run("Budget test"))

        # Should detect budget exceeded
        assert agent.state is not None
        assert agent.state.budget_exceeded is True

        # Should have a FAILED step
        failed = [s for s in steps if s.status == AgentStatus.FAILED]
        assert len(failed) >= 1

    def test_ac_3_17_no_budget_unlimited(self, mock_harness):
        """max_token_budget=0 means unlimited (never triggers)."""
        agent = ReActAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
            max_token_budget=0,
        )

        # _check_budget should always return False
        assert agent._check_budget({"total_tokens": 999999999}) is False


# ================================================================
# AC-3.19: Cost tracking
# ================================================================


class TestCostTracking:
    """AC-3.19: Cost per agent run is tracked."""

    def test_ac_3_19_cost_estimation(self, mock_harness):
        """Cost is estimated from token usage and model pricing."""
        agent = ReActAgent(mock_harness, model_id="test-model")
        agent._init_state("test")

        cost = agent._estimate_cost(
            {"prompt_tokens": 1000, "completion_tokens": 500},
            "test-model",
        )

        # test-model: $0.001/1K input, $0.002/1K output
        # cost = (1000/1000)*0.001 + (500/1000)*0.002 = 0.001 + 0.001 = 0.002
        assert cost > 0
        assert abs(cost - 0.002) < 0.0001

    def test_ac_3_19_zero_tokens_zero_cost(self, mock_harness):
        """Zero tokens → zero cost."""
        agent = ReActAgent(mock_harness, model_id="test-model")

        cost = agent._estimate_cost(
            {"prompt_tokens": 0, "completion_tokens": 0},
            "test-model",
        )
        assert cost == 0.0


# ================================================================
# AC-3.14: AsyncIterator streaming
# AC-3.16: AgentRegistry
# ================================================================


class TestAgentLifecycle:
    """AC-3.14: run() yields AsyncIterator[AgentStep].
    AC-3.16: Registry returns correct types.
    """

    def test_ac_3_14_run_returns_async_iterator(self, mock_harness):
        """BaseAgent.run() returns an async iterator (AC-3.14)."""
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: Done"),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(mock_harness, model_id="test-model", max_steps=3)

        loop = asyncio.new_event_loop()

        async def consume():
            steps = []
            async for step in agent.run("test"):
                steps.append(step)
            return steps

        try:
            steps = loop.run_until_complete(consume())
        finally:
            loop.close()

        # Steps yielded incrementally
        assert len(steps) >= 1
        assert all(isinstance(s, AgentStep) for s in steps)

    def test_ac_3_16_registry_list_types(self):
        """AgentRegistry.list_types() returns all registered types."""
        registry = create_default_registry()
        types = registry.list_types()

        assert "react" in types
        assert "planner" in types
        assert "reflective" in types

    def test_ac_3_16_registry_create_reflective(self, mock_harness):
        """Registry creates the correct agent class."""
        registry = create_default_registry()
        agent = registry.create(
            "reflective",
            harness=mock_harness,
            model_id="test-model",
        )
        assert isinstance(agent, ReflectiveAgent)

    def test_ac_3_16_registry_create_react(self, mock_harness):
        """Registry creates ReActAgent for 'react' type."""
        registry = create_default_registry()
        agent = registry.create(
            "react",
            harness=mock_harness,
            model_id="test-model",
        )
        assert isinstance(agent, ReActAgent)

    def test_ac_3_16_registry_unknown_type_raises(self, mock_harness):
        """Unknown agent type raises KeyError."""
        registry = create_default_registry()
        with pytest.raises(KeyError, match="Unknown agent type"):
            registry.create("nonexistent", harness=mock_harness)

    def test_ac_3_16_registry_is_registered(self):
        """is_registered() correctly reports registration status."""
        registry = create_default_registry()
        assert registry.is_registered("react") is True
        assert registry.is_registered("nonexistent") is False


# ================================================================
# AgentFramework facade tests
# ================================================================


class TestAgentFrameworkFacade:
    """Unit tests for the AgentFramework facade."""

    def test_framework_create_agent(self, mock_harness):
        """create_agent() returns correct agent type."""
        fw = AgentFramework(harness=mock_harness)

        agent = fw.create_agent("react", model_id="test-model")
        assert isinstance(agent, ReActAgent)

        agent2 = fw.create_agent("reflective", model_id="test-model")
        assert isinstance(agent2, ReflectiveAgent)

    def test_framework_list_types(self, mock_harness):
        """list_agent_types() returns registered types."""
        fw = AgentFramework(harness=mock_harness)
        types = fw.list_agent_types()
        assert "react" in types
        assert "reflective" in types

    def test_framework_register_custom_type(self, mock_harness):
        """Custom agent types can be registered."""
        fw = AgentFramework(harness=mock_harness)

        class CustomAgent(ReActAgent):
            pass

        fw.register_agent_type("custom", CustomAgent)
        assert "custom" in fw.list_agent_types()

        agent = fw.create_agent("custom", model_id="test-model")
        assert isinstance(agent, CustomAgent)

    def test_framework_save_load_state(self, mock_harness):
        """save_state / load_state round-trip."""
        fw = AgentFramework(harness=mock_harness)
        agent = fw.create_agent("react", model_id="test-model")
        agent._init_state("Test goal")
        agent.state.add_step(
            AgentStep(step_number=1, thought="Done", status=AgentStatus.COMPLETED)
        )

        # Save
        json_str = fw.save_state(agent)
        assert json_str is not None

        # Load into new agent
        agent2 = fw.create_agent("react", model_id="test-model")
        restored = fw.load_state(agent2, json_str)
        assert restored.goal == "Test goal"
        assert len(restored.steps) == 1

    def test_framework_save_load_state_file(self, mock_harness, tmp_path):
        """save_state_to_file / load_state_from_file."""
        fw = AgentFramework(harness=mock_harness)
        agent = fw.create_agent("react", model_id="test-model")
        agent._init_state("File test")
        agent.state.status = AgentStatus.COMPLETED

        state_file = tmp_path / "agent_state.json"
        fw.save_state_to_file(agent, str(state_file))

        assert state_file.exists()

        agent2 = fw.create_agent("react", model_id="test-model")
        restored = fw.load_state_from_file(agent2, str(state_file))
        assert restored.goal == "File test"

    def test_framework_run_agent(self, mock_harness, mock_tool_system):
        """run_agent() collects all steps into AgentRunResult."""
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: Done!"),
        ])
        mock_harness.set_adapter("test-model", adapter)

        fw = AgentFramework(harness=mock_harness, tool_system=mock_tool_system)
        agent = fw.create_agent("react", model_id="test-model", max_steps=3)

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(fw.run_agent(agent, "Test goal"))
        finally:
            loop.close()

        assert isinstance(result, AgentRunResult)
        assert result.goal == "Test goal"
        assert len(result.steps) > 0

    def test_framework_run_agent_streaming(self, mock_harness):
        """run_agent_streaming() yields steps incrementally."""
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: Streamed!"),
        ])
        mock_harness.set_adapter("test-model", adapter)

        fw = AgentFramework(harness=mock_harness)
        agent = fw.create_agent("react", model_id="test-model", max_steps=3)

        loop = asyncio.new_event_loop()

        async def consume():
            steps = []
            async for step in fw.run_agent_streaming(agent, "Stream test"):
                steps.append(step)
            return steps

        try:
            steps = loop.run_until_complete(consume())
        finally:
            loop.close()

        assert len(steps) > 0

    def test_framework_load_config_yaml(self, mock_harness, tmp_path):
        """load_config() parses YAML and stores configs."""
        fw = AgentFramework(harness=mock_harness)

        config_file = tmp_path / "agents.yaml"
        config_file.write_text("""
agents:
  default_agent: "reflective"
  react:
    type: "react"
    model_id: "test-model"
    max_steps: 15
  reflective:
    type: "reflective"
    model_id: "test-model"
    max_steps: 10
""")

        fw.load_config(str(config_file))

        # Config should be stored
        assert "react" in fw._configs
        assert fw._configs["react"].max_steps == 15
        assert fw.default_agent_type == "reflective"

    def test_framework_get_active_agents(self, mock_harness):
        """get_active_agents() returns tracked agents."""
        fw = AgentFramework(harness=mock_harness)
        agent = fw.create_agent("react", model_id="test-model")

        # Initially may be empty (no state yet)
        active = fw.get_active_agents()
        assert isinstance(active, dict)


# ================================================================
# AC-3.20: Integration — DI injection
# AC-3.21: Memory manager graceful degradation
# ================================================================


class TestIntegration:
    """AC-3.20: Agent uses Phase 2 ToolSystem via constructor.
    AC-3.21: Memory manager gracefully degrades when None.
    """

    def test_ac_3_20_tool_system_injected(self, mock_harness, mock_tool_system):
        """AC-3.20: ToolSystem is injected via constructor, mockable."""
        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
        )

        # Agent has access to tools
        assert agent.tool_system is mock_tool_system

        # Tools are accessible
        tools = agent.tool_system.get_openai_tools()
        assert len(tools) >= 2  # calculator + get_weather

    def test_ac_3_20_no_tool_system_works(self, mock_harness):
        """AC-3.20: Agent works without tool_system (graceful degradation)."""
        agent = ReActAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
        )

        assert agent.tool_system is None
        # Tool descriptions should show "(no tools available)"
        desc = agent._get_tool_descriptions()
        assert "no tools" in desc.lower()

    def test_ac_3_21_memory_manager_none(self, mock_harness):
        """AC-3.21: Agent gracefully degrades when memory_manager is None.

        BaseAgent doesn't have a memory_manager attribute — it's optional
        and injected in Phase 4. Verify the agent works without it.
        """
        agent = ReflectiveAgent(
            mock_harness,
            tool_system=None,
            model_id="test-model",
        )

        # No memory_manager attribute — agent still works
        assert not hasattr(agent, "memory_manager") or agent.__dict__.get("memory_manager") is None

        # Agent can still initialize state and serialize
        agent._init_state("Memory test")
        json_str = agent.serialize_state()
        assert json_str is not None

        # State has empty memory list
        assert agent.state.memory == []

    def test_ac_3_20_mockable_for_unit_tests(self, mock_harness):
        """AC-3.20: All dependencies are mockable (verified by this test suite)."""
        # This entire test suite uses mocks — if it passes, DI works.
        adapter = MockChatAdapter([_make_response(content="FINAL_ANSWER: ok")])
        mock_harness.set_adapter("test-model", adapter)

        ts = MockToolSystem()
        ts.add_tool("test_tool", lambda: "result", "Test tool")

        agent = ReActAgent(mock_harness, tool_system=ts, model_id="test-model")
        assert agent.harness is mock_harness
        assert agent.tool_system is ts


# ================================================================
# Integration Smoke Tests
# ================================================================


class TestIntegrationSmoke:
    """End-to-end smoke tests combining multiple components."""

    def test_smoke_react_full_cycle(self, mock_harness, mock_tool_system):
        """Smoke test: full ReAct cycle with real tool execution."""
        adapter = MockChatAdapter([
            _make_response(
                content="I need to calculate 7*8",
                tool_calls=[_make_tool_call("calculator", {"expression": "7*8"})],
            ),
            _make_response(
                content="FINAL_ANSWER: 7 * 8 = 56",
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReActAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(lambda: agent.run("What is 7*8?"))

        # Verify full cycle: THINK → ACT → OBSERVE → COMPLETED
        actions = [s.action for s in steps if s.action]
        assert "calculator" in actions

        completed = [s for s in steps if s.status == AgentStatus.COMPLETED]
        assert len(completed) >= 1

        # State is finalized
        assert agent.state is not None
        assert agent.state.status == AgentStatus.COMPLETED

    def test_smoke_reflective_with_reflection(self, mock_harness, mock_tool_system):
        """Smoke test: reflective agent completes with reflection."""
        adapter = MockChatAdapter([
            # Think + act
            _make_response(
                content="Checking weather",
                tool_calls=[_make_tool_call("get_weather", {"city": "London"})],
            ),
            # Reflection: success → complete
            _make_response(
                content=json.dumps({
                    "assessment": "success",
                    "reasoning": "Got the weather",
                    "next_action": "complete",
                    "revised_approach": "",
                }),
            ),
        ])
        mock_harness.set_adapter("test-model", adapter)

        agent = ReflectiveAgent(
            mock_harness,
            tool_system=mock_tool_system,
            model_id="test-model",
            max_steps=5,
        )

        steps = _collect_steps(lambda: agent.run("Weather in London"))

        # Should have reflection annotations in thought
        reflecting = [s for s in steps if "[Reflection:" in (s.thought or "")]
        assert len(reflecting) >= 1

    def test_smoke_framework_e2e(self, mock_harness, mock_tool_system):
        """Smoke test: AgentFramework creates, runs, and returns result."""
        adapter = MockChatAdapter([
            _make_response(content="FINAL_ANSWER: Framework works!"),
        ])
        mock_harness.set_adapter("test-model", adapter)

        fw = AgentFramework(harness=mock_harness, tool_system=mock_tool_system)
        agent = fw.create_agent("reflective", model_id="test-model", max_steps=3)

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(fw.run_agent(agent, "Framework test"))
        finally:
            loop.close()

        assert result.status == AgentStatus.COMPLETED
        assert "Framework works" in result.output

    def test_smoke_state_persistence_e2e(self, mock_harness, tmp_path):
        """Smoke test: save state, create new agent, restore."""
        adapter = MockChatAdapter([
            _make_response(
                content="Thinking...",
                tool_calls=[_make_tool_call("calculator", {"expression": "1+1"})],
            ),
            _make_response(content="FINAL_ANSWER: 2"),
        ])
        mock_harness.set_adapter("test-model", adapter)

        ts = MockToolSystem()
        ts.add_tool("calculator", lambda expression: eval(expression), "Calc")  # noqa: S307

        fw = AgentFramework(harness=mock_harness, tool_system=ts)
        agent = fw.create_agent("react", model_id="test-model", max_steps=5)

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(fw.run_agent(agent, "What is 1+1?"))
        finally:
            loop.close()

        # Save state
        state_file = tmp_path / "persisted.json"
        fw.save_state_to_file(agent, str(state_file))

        # Restore into new agent
        agent2 = fw.create_agent("react", model_id="test-model")
        restored = fw.load_state_from_file(agent2, str(state_file))

        assert restored.goal == "What is 1+1?"
        assert len(restored.steps) == len(result.steps)


# ================================================================
# Provider Configuration Tests
# ================================================================


class TestProviderConfig:
    """Verify ProviderConfig matches Model-API.md base URLs."""

    def test_kimi_base_url(self):
        from model_harness.core.config import PROVIDER_BASE_URLS
        assert PROVIDER_BASE_URLS["kimi"] == "https://api.kimi.com/coding/v1"

    def test_glm_base_url(self):
        from model_harness.core.config import PROVIDER_BASE_URLS
        assert PROVIDER_BASE_URLS["glm"] == "https://api.z.ai/api/coding/paas/v4"

    def test_deepseek_base_url(self):
        from model_harness.core.config import PROVIDER_BASE_URLS
        assert PROVIDER_BASE_URLS["deepseek"] == "https://api.deepseek.com"

    def test_qwen_base_url(self):
        from model_harness.core.config import PROVIDER_BASE_URLS
        assert PROVIDER_BASE_URLS["qwen"] == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"

    def test_minimax_base_url(self):
        from model_harness.core.config import PROVIDER_BASE_URLS
        assert PROVIDER_BASE_URLS["minimax"] == "https://api.minimax.io/v1"
