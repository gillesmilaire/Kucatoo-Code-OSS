"""Exact TODO child failure reporting."""

import asyncio
from types import SimpleNamespace

from model_harness.agents.dtos import AgentStatus, AgentStep
from model_harness.agents.planning import PlanningAgent
from tests.test_phase3 import MockHarness


class _FailingExecutor:
    def __init__(self, *args, **kwargs):
        self.state = SimpleNamespace(
            status=AgentStatus.FAILED,
            stop_reason="interrupted",
            steps=[
                AgentStep(step_number=1, action="read_file"),
                AgentStep(
                    step_number=2,
                    action="run_tests",
                    status=AgentStatus.FAILED,
                    error="ToolQueryError: Request timed out.",
                ),
            ],
        )

    async def run(self, goal, **kwargs):
        yield self.state.steps[-1]


def test_parent_preserves_exact_child_error_and_last_action(tmp_path, monkeypatch):
    path = tmp_path / "todo.md"
    path.write_text("- [ ] Write the plan\n", encoding="utf-8")
    from model_harness.agents import react
    monkeypatch.setattr(react, "ReActAgent", _FailingExecutor)
    agent = PlanningAgent(MockHarness())

    async def collect():
        return [step async for step in agent.run("TODO", todo_path=str(path))]
    steps = asyncio.run(collect())

    failed = steps[-1]
    assert failed.error == "ToolQueryError: Request timed out."
    assert "Request timed out" in failed.observation
    assert agent.state.context["last_child_error"] == {
        "item_id": "1",
        "reason": "interrupted",
        "detail": "ToolQueryError: Request timed out.",
        "last_successful_action": "read_file",
    }
