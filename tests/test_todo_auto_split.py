"""Automatic decomposition of oversized TODO leaves at the child step cap."""

from __future__ import annotations

from types import SimpleNamespace

from model_harness.agents.dtos import AgentStatus, AgentStep
from model_harness.agents.planning import PlanningAgent
from model_harness.agents.react import ReActAgent
from model_harness.agents.todo_doc import TodoDocument
from tests.test_completion_latch import (
    FakeAdapter,
    StubHarness,
    _stub_tools,
    _tool_call,
)


class _FakeExecutor:
    outcomes = []
    instances = []

    def __init__(self, *args, **kwargs):
        outcome = self.outcomes[len(self.instances)]
        self.instances.append(self)
        self.outcome = outcome
        self.steps_executed = outcome.get("steps", 1)
        self.effective_max_steps = outcome.get("cap", 20)
        self.state = SimpleNamespace(
            status=outcome.get("status", AgentStatus.COMPLETED),
            stop_reason=outcome.get("reason", "completed"),
            steps=[],
            context={"evidence_handoff": {
                "objective": "Capped parent",
                "consulted": [{"action": "read_file", "target": "a.py", "revision": "x"}],
                "artifacts": [{"path": "templates/admin/images.html", "status": "created"}],
                "evidence": [{"kind": "artifact", "ref": "images.html", "summary": "written"}],
                "next_action": "Finish the remaining interactions",
            }},
            goal="",
            to_dict=self._state_dict,
        )
        self.goal = None

    def _state_dict(self):
        return {"goal": self.goal, "context": self.state.context}

    async def run(self, goal, **kwargs):
        self.goal = goal
        self.state.goal = goal
        self.run_kwargs = kwargs
        yield AgentStep(step_number=1, status=self.state.status, output="done")

    def _has_successful_write(self):
        return self.outcome.get("wrote", True)

    def _has_verifier_evidence(self):
        return self.outcome.get("verified", True)


def _executors(monkeypatch, outcomes):
    from model_harness.agents import react

    _FakeExecutor.outcomes = list(outcomes)
    _FakeExecutor.instances = []
    monkeypatch.setattr(react, "ReActAgent", _FakeExecutor)
    return _FakeExecutor.instances


def _split_requested(steps=1, cap=20):
    return {
        "status": AgentStatus.FAILED,
        "reason": "split_requested",
        "steps": steps,
        "cap": cap,
    }


def _splitter(agent, texts=None):
    async def generate(item, executor):
        return list(texts or [
            "Alpha implementation and focused test",
            "Beta implementation and focused test",
        ])

    agent._generate_todo_split = generate


async def _collect(agent, path):
    return [
        step async for step in agent.run("TODO", todo_path=str(path))
    ]


async def test_cap_splits_todo_and_continues_with_evidence(
    tmp_path, monkeypatch
):
    path = tmp_path / "todo.md"
    path.write_text("- [ ] Big task\n- [ ] Later\n", encoding="utf-8")
    instances = _executors(monkeypatch, [_split_requested(), {}, {}, {}])
    agent = PlanningAgent(
        StubHarness(), max_steps=5, sub_agent_max_steps=2)
    _splitter(agent)
    checkpoints = []

    def capture(run, phase, step=None):
        checkpoints.append((run, phase, step.output if step else ""))

    agent.checkpoint_handler = capture

    steps = await _collect(agent, path)

    assert len(instances) == 4
    assert instances[0].auto_split_on_cap is True
    first_messages = instances[1].run_kwargs["prior_messages"]
    assert first_messages[0]["content"].startswith("[PRIOR WORK — do not repeat]")
    assert "images.html" in first_messages[0]["content"]
    assert "prior_messages" not in instances[2].run_kwargs
    assert "prior_messages" not in instances[3].run_kwargs
    assert path.read_text(encoding="utf-8") == (
        "- [x] Big task\n"
        "  - [x] Alpha implementation and focused test\n"
        "  - [x] Beta implementation and focused test\n"
        "- [x] Later\n"
    )
    assert any(
        "Split TODO 1 into 2" in (step.output or "") for step in steps
    )
    assert any(
        run is None and phase == "committed" and "Split TODO 1" in output
        for run, phase, output in checkpoints
    )
    assert agent.state.context["todo_auto_splits"][0]["item_id"] == "1"
    assert agent.state.status == AgentStatus.COMPLETED


async def test_overlong_split_action_is_decomposed_without_losing_content():
    long_action = (
        "Reconcile every verified claim with the runtime baseline, then implement "
        "the missing workflow and prove each route with focused browser checks. "
        + "Include every remaining acceptance detail without dropping context. " * 8
    )
    agent = PlanningAgent(StubHarness())

    async def generate(goal):
        return ([
            {"action": long_action},
            {"action": "Verify the independent later item with its focused test"},
        ], "[]")

    agent._generate_plan = generate
    executor = SimpleNamespace(
        state=SimpleNamespace(to_dict=lambda: {"context": {}}))

    actions = await agent._generate_todo_split(
        SimpleNamespace(item_id="7", text="Oversized verification task"), executor)

    assert 3 <= len(actions) <= 6
    assert all(1 <= len(action) <= 400 for action in actions)
    assert all("focused verification" in action for action in actions[:-1])
    assert actions[0].startswith("Part 1/")
    assert actions[-1] == "Verify the independent later item with its focused test"
    combined = " ".join(actions)
    assert "Reconcile every verified claim" in combined
    assert "acceptance detail without dropping context" in combined


async def test_overlong_split_completes_instead_of_failing_run(
    tmp_path, monkeypatch
):
    long_action = (
        "Complete the dynamic runtime baseline and reconcile its evidence, then "
        "implement the remaining operator workflow and verify it in Chromium. "
        + "Preserve each acceptance requirement and verification detail. " * 8
    )
    planned_parts = PlanningAgent._split_overlong_action(long_action)
    path = tmp_path / "todo.md"
    path.write_text("- [ ] Big task\n- [ ] Later\n", encoding="utf-8")
    instances = _executors(
        monkeypatch,
        [_split_requested()] + [{} for _ in range(len(planned_parts) + 2)],
    )
    agent = PlanningAgent(StubHarness(), max_steps=8, sub_agent_max_steps=2)

    async def generate(goal):
        return ([
            {"action": long_action},
            {"action": "Beta implementation and focused test"},
        ], "[]")

    agent._generate_plan = generate

    steps = await _collect(agent, path)

    assert len(instances) == len(planned_parts) + 3
    assert not any("TODO split failed" in (step.observation or "") for step in steps)
    document = TodoDocument.load(path)
    assert document.all_complete is True
    assert all(len(item.text) <= 400 for item in document.leaves)
    assert agent.state.status == AgentStatus.COMPLETED


async def test_invalid_split_leaves_document_unchanged_and_reports_child_telemetry(
    tmp_path, monkeypatch
):
    path = tmp_path / "todo.md"
    original = "- [ ] Big task\n- [ ] Later\n"
    path.write_text(original, encoding="utf-8")
    _executors(monkeypatch, [_split_requested(steps=2, cap=2)])
    agent = PlanningAgent(StubHarness(), max_steps=5, sub_agent_max_steps=2)
    _splitter(agent, ["Only one leaf"])

    await _collect(agent, path)

    assert path.read_text(encoding="utf-8") == original
    assert agent.state.status == AgentStatus.FAILED
    assert agent.state.stop_reason == "failed"
    assert "2–6" in agent.state.context["last_child_error"]["detail"]
    assert agent.steps_executed == 2
    assert agent.effective_max_steps == 2


async def test_cumulative_step_budget_prevents_split_from_resetting_cap(
    tmp_path, monkeypatch
):
    path = tmp_path / "todo.md"
    original = "- [ ] Big task\n"
    path.write_text(original, encoding="utf-8")
    _executors(monkeypatch, [_split_requested(steps=1, cap=1)])
    agent = PlanningAgent(StubHarness(), max_steps=1, sub_agent_max_steps=1)
    called = False

    async def generate(item, executor):
        nonlocal called
        called = True
        return ["A and test", "B and test"]

    agent._generate_todo_split = generate
    await _collect(agent, path)

    assert called is False
    assert path.read_text(encoding="utf-8") == original
    assert agent.state.stop_reason == "max_steps"


async def test_run_split_limit_stops_without_rewriting_fourth_item(
    tmp_path, monkeypatch
):
    path = tmp_path / "todo.md"
    path.write_text(
        "- [ ] First\n- [ ] Second\n- [ ] Third\n- [ ] Fourth\n",
        encoding="utf-8",
    )
    outcomes = []
    for _ in range(3):
        outcomes.extend([_split_requested(), {}, {}])
    outcomes.append(_split_requested())
    _executors(monkeypatch, outcomes)
    agent = PlanningAgent(StubHarness(), max_steps=20, sub_agent_max_steps=20)
    _splitter(agent)

    await _collect(agent, path)

    assert len(agent.state.context["todo_auto_splits"]) == 3
    assert agent.state.stop_reason == "max_steps"
    text = path.read_text(encoding="utf-8")
    assert "- [ ] Fourth" in text
    assert text.count("Alpha implementation and focused test") == 3
    assert text.count("Beta implementation and focused test") == 3


async def test_engine_split_request_is_todo_only_and_skips_cap_question():
    def make_agent():
        agent = ReActAgent(StubHarness(), None, max_steps=1)
        adapter = FakeAdapter([_tool_call("echo")])
        agent._get_adapter = lambda model_id: adapter
        _stub_tools(agent)
        return agent

    ordinary = make_agent()
    questions = []

    async def question_handler(question, choices, multi):
        questions.append(question)
        return "Stop"

    ordinary.question_handler = question_handler
    async for _ in ordinary.run("Work"):
        pass
    assert ordinary.state.stop_reason == "max_steps"
    assert len(questions) == 1

    child = make_agent()
    child.auto_split_on_cap = True
    child.question_handler = question_handler
    phases = []
    child.checkpoint_handler = lambda run, phase, step: phases.append(phase)
    async for _ in child.run("Work"):
        pass

    assert child.state.stop_reason == "split_requested"
    assert len(questions) == 1
    assert "split_requested" in phases
