"""TODO-only completion once write and verifier evidence are committed."""

from __future__ import annotations

from model_harness.agents.dtos import AgentStatus
from model_harness.agents.modes import AgentMode
from model_harness.agents.planning import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class StubHarness:
    def __init__(self, model_id: str = "test-model") -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()
        self.registry = {model_id: _provider(model_id)}
        self.memory_systems = None


class FakeAdapter:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def chat_complete(self, messages=None, **kwargs):
        self.calls.append(messages or [])
        scripted = self._responses.pop(0)
        if isinstance(scripted, dict):
            scripted.setdefault("token_usage", {})
            return scripted
        return {"content": scripted, "tool_calls": [], "token_usage": {}}


def _tool_call(name: str) -> dict:
    return {
        "content": f"Calling {name}.",
        "tool_calls": [{"name": name, "arguments": {}}],
    }


_WRITE = _tool_call("write_file")
_RUN_TESTS = _tool_call("run_tests")


def _stub_tools(agent) -> None:
    async def _exec(tool_name: str, arguments: dict):
        return True, f"{tool_name} ok", None

    agent._execute_tool_call = _exec


def _react(responses, *, latch: bool, mode=AgentMode.WRITE_NO_TEST):
    agent = ReActAgent(StubHarness(), None, model_id="test-model", mode=mode)
    fake = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: fake
    agent.verified_completion_latch = latch
    _stub_tools(agent)
    return agent, fake


async def _collect(agent, goal="Create and verify an artifact", **kwargs):
    return [step async for step in agent.run(goal, **kwargs)]


async def test_latch_completes_after_write_and_verifier_without_extra_model_call():
    agent, fake = _react(
        [_WRITE, _RUN_TESTS, "FINAL_ANSWER: unnecessary"], latch=True)

    await _collect(agent)

    assert len(fake.calls) == 2
    assert agent.state.status == AgentStatus.COMPLETED
    assert agent.state.stop_reason == "completed"
    assert agent.state.get_final_output() == (
        "TODO leaf completed with successful write and verification."
    )


async def test_latch_does_not_complete_for_write_without_verifier():
    agent, fake = _react([_WRITE, "FINAL_ANSWER: written"], latch=True)

    await _collect(agent)

    assert len(fake.calls) == 2
    assert agent.state.get_final_output() == "written"


async def test_latch_does_not_complete_for_verifier_without_artifact():
    agent, fake = _react([_RUN_TESTS, "FINAL_ANSWER: checked"], latch=True)

    await _collect(agent)

    assert len(fake.calls) == 2
    assert agent.state.get_final_output() == "checked"


async def test_ordinary_react_still_uses_model_terminal_after_verification():
    agent, fake = _react(
        [_WRITE, _RUN_TESTS, "FINAL_ANSWER: model terminal"], latch=False)

    await _collect(agent)

    assert len(fake.calls) == 3
    assert agent.state.get_final_output() == "model terminal"


async def test_todo_checkoffs_and_subsequent_leaves_use_the_latch(
    tmp_path, monkeypatch
):
    from model_harness.agents import react

    instances = []

    class TodoReAct(ReActAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.adapter = FakeAdapter(
                [_WRITE, _RUN_TESTS, "FINAL_ANSWER: unnecessary"])
            self._get_adapter = lambda model_id: self.adapter
            _stub_tools(self)
            instances.append(self)

    monkeypatch.setattr(react, "ReActAgent", TodoReAct)
    path = tmp_path / "todo.md"
    path.write_text("- [ ] First\n- [ ] Second\n", encoding="utf-8")
    planner = PlanningAgent(StubHarness(), None, model_id="test-model")

    await _collect(planner, "TODO", todo_path=str(path))

    assert path.read_text(encoding="utf-8") == "- [x] First\n- [x] Second\n"
    assert len(instances) == 2
    assert all(executor.verified_completion_latch for executor in instances)
    assert [len(executor.adapter.calls) for executor in instances] == [2, 2]
    assert planner.state.status == AgentStatus.COMPLETED
    assert planner.state.stop_reason == "completed"
