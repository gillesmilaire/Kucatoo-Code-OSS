"""Revision-aware reuse for exact filesystem read calls."""

from __future__ import annotations

import json

import pytest

from model_harness.agents.react import ReActAgent
from model_harness.core.config import ProviderConfig
from model_harness.tools.ported import common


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

    async def chat_complete(self, messages=None, **kwargs):
        scripted = self._responses.pop(0)
        if isinstance(scripted, dict):
            scripted.setdefault("token_usage", {})
            return scripted
        return {"content": scripted, "tool_calls": [], "token_usage": {}}


def _tool_call(action: str, **arguments) -> dict:
    return {
        "content": f"Calling {action}.",
        "tool_calls": [{"name": action, "arguments": arguments}],
    }


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(common, "WORKSPACE_ROOT", root)
    return root


def _agent(responses):
    agent = ReActAgent(StubHarness(), None, model_id="test-model")
    adapter = FakeAdapter(responses)
    agent._get_adapter = lambda model_id: adapter
    executions = []

    async def _exec(action: str, arguments: dict):
        executions.append((action, dict(arguments)))
        raw_path = (
            arguments.get("filepath") or arguments.get("path")
            or arguments.get("directory") or "."
        )
        path = common.resolve_path(raw_path, action)
        if action == "read_file":
            return True, path.read_text(encoding="utf-8"), None
        if action == "list_files":
            return True, sorted(child.name for child in path.iterdir()), None
        raise AssertionError(f"Unexpected tool: {action}")

    agent._execute_tool_call = _exec
    return agent, executions


async def _collect(agent, executions, after_execution=None, **kwargs):
    handled = 0
    steps = []
    async for step in agent.run("Inspect the workspace", **kwargs):
        steps.append(step)
        if len(executions) > handled:
            handled = len(executions)
            if after_execution is not None:
                after_execution(handled)
    return steps


async def test_unchanged_file_read_reuses_cached_result(workspace):
    path = workspace / "a.txt"
    path.write_text("current", encoding="utf-8")
    call = _tool_call("read_file", filepath="a.txt")
    agent, executions = _agent([call, call, "FINAL_ANSWER: done"])

    await _collect(agent, executions)

    assert len(executions) == 1
    assert any(
        "already called 'read_file'" in (step.observation or "")
        for step in agent.state.steps
    )


async def test_external_file_edit_forces_a_fresh_read(workspace):
    path = workspace / "a.txt"
    path.write_text("old", encoding="utf-8")
    call = _tool_call("read_file", filepath="a.txt")
    agent, executions = _agent([call, call, "FINAL_ANSWER: done"])

    def edit_after_first(count):
        if count == 1:
            path.write_text("new content with a different size", encoding="utf-8")

    await _collect(agent, executions, edit_after_first)

    assert len(executions) == 2
    read_observations = [
        step.observation for step in agent.state.steps
        if step.action == "read_file" and step.status.value == "observing"
    ]
    assert any("new content with a different size" in text for text in read_observations)


async def test_directory_add_and_remove_force_fresh_listings(workspace):
    (workspace / "a.txt").write_text("a", encoding="utf-8")
    call = _tool_call("list_files", directory=".", pattern="*")
    agent, executions = _agent([call, call, call, "FINAL_ANSWER: done"])

    def change_directory(count):
        added = workspace / "b.txt"
        if count == 1:
            added.write_text("b", encoding="utf-8")
        elif count == 2:
            added.unlink()

    await _collect(agent, executions, change_directory)

    assert len(executions) == 3
    listing_observations = [
        step.observation for step in agent.state.steps
        if step.action == "list_files" and step.status.value == "observing"
    ]
    assert any("b.txt" in text for text in listing_observations)
    assert not any(
        "already called 'list_files'" in (step.observation or "")
        for step in agent.state.steps
    )


async def test_resume_without_saved_revision_reads_once_afresh(workspace):
    (workspace / "a.txt").write_text("current", encoding="utf-8")
    arguments = {"filepath": "a.txt"}
    call_key = "read_file\x00" + json.dumps(
        arguments, sort_keys=True, default=str)
    checkpoint = {
        "executed_calls": {call_key: "stale cached content"},
        "step_num": 1,
    }
    call = _tool_call("read_file", **arguments)
    agent, executions = _agent([call, "FINAL_ANSWER: done"])

    await _collect(agent, executions, resume_checkpoint=checkpoint)

    assert len(executions) == 1
    assert any(
        "current" in (step.observation or "")
        for step in agent.state.steps if step.action == "read_file"
    )


async def test_workspace_traversal_never_reuses_or_stats_outside_file(
    workspace, tmp_path
):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    arguments = {"filepath": "../outside.txt"}
    call = _tool_call("read_file", **arguments)
    agent, executions = _agent([call, call, "FINAL_ANSWER: done"])

    assert agent._read_call_revision("read_file", arguments) is None

    async def reject_without_reading(action: str, arguments: dict):
        executions.append((action, dict(arguments)))
        return True, "workspace boundary rejected the path", None

    agent._execute_tool_call = reject_without_reading
    await _collect(agent, executions)

    assert len(executions) == 2
    assert not any(
        "already called 'read_file'" in (step.observation or "")
        for step in agent.state.steps
    )
