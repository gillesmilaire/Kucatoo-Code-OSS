"""Read-heavy Reflective latency optimization and compatibility boundaries."""

from __future__ import annotations

from pathlib import Path

from model_harness.agents.modes import AgentMode
from model_harness.agents.reflective import ReflectiveAgent
from model_harness.tools.builtin import register_builtin_tools
from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry
from tests.test_react_termination import (
    MockChatAdapter,
    MockHarness,
    MockToolSystem,
    _collect_steps,
    _make_response,
    _make_tool_call,
)


_TRUNCATED = (
    "first 400 lines\n... (truncated at 400 lines; continue with "
    "read_file_lines(start_line=401, end_line=800))"
)
_REFLECT_CONTINUE = (
    '{"assessment": "success", "reasoning": "inspection recorded",'
    ' "next_action": "continue"}'
)


def _agent(
    responses, *, read_output="short", read_exception=False,
    mode=AgentMode.WRITE_TEST,
):
    harness = MockHarness()
    harness.register_model("test-model")
    tools = MockToolSystem()
    if read_exception:
        def fail_read(filepath):
            raise RuntimeError("file missing")
        tools.add_tool(name="read_file", func=fail_read)
    else:
        tools.add_tool(name="read_file", func=lambda filepath: read_output)
    tools.add_tool(name="write_file", func=lambda filepath, content: "written")
    adapter = MockChatAdapter(responses)
    harness.set_adapter("test-model", adapter)
    agent = ReflectiveAgent(
        harness, tools, model_id="test-model", mode=mode)
    return agent, adapter


def _read_response(output="read_file"):
    return _make_response(
        content="Inspect the file.",
        tool_calls=[_make_tool_call("read_file", {"filepath": "a.txt"})],
    )


def test_truncated_read_skips_only_reflection_and_adds_continuation():
    agent, adapter = _agent([
        _read_response(), _make_response(content="FINAL_ANSWER: done")
    ], read_output=_TRUNCATED)

    _collect_steps(lambda: agent.run("Inspect a large file"))

    assert adapter.call_count == 2
    continuations = [
        message["content"] for message in agent._messages
        if message.get("role") == "user"
        and "read_file_lines(start_line=401, end_line=800)" in message.get("content", "")
    ]
    assert len(continuations) == 1
    assert "Do not restart with another broad read" in continuations[0]


def test_non_truncated_read_also_skips_reflection_in_write_mode():
    agent, adapter = _agent([
        _read_response(),
        _make_response(content="FINAL_ANSWER: done"),
    ])

    _collect_steps(lambda: agent.run("Inspect a short file"))

    assert adapter.call_count == 2


def test_read_error_still_reflects():
    agent, adapter = _agent([
        _read_response(),
        _make_response(content=_REFLECT_CONTINUE),
        _make_response(content="FINAL_ANSWER: done"),
    ], read_exception=True)

    _collect_steps(lambda: agent.run("Inspect a missing file"))

    assert adapter.call_count == 3


def test_explore_retains_reflection_on_truncated_read():
    agent, adapter = _agent([
        _read_response(),
        _make_response(content=_REFLECT_CONTINUE),
        _make_response(content="FINAL_ANSWER: done"),
    ], read_output=_TRUNCATED, mode=AgentMode.EXPLORE)

    _collect_steps(lambda: agent.run("Investigate a large file"))

    assert adapter.call_count == 3


def test_plan_retains_reflection_on_truncated_read():
    agent, adapter = _agent([
        _read_response(),
        _make_response(content=_REFLECT_CONTINUE),
        _make_response(content="FINAL_ANSWER: done"),
    ], read_output=_TRUNCATED, mode=AgentMode.PLAN)

    _collect_steps(lambda: agent.run("Plan around a large file"))

    assert adapter.call_count == 3


def test_mutation_still_reflects():
    agent, adapter = _agent([
        _make_response(
            content="Write the artifact.",
            tool_calls=[_make_tool_call(
                "write_file", {"filepath": "a.txt", "content": "new"})],
        ),
        _make_response(content=_REFLECT_CONTINUE),
        _make_response(content="FINAL_ANSWER: done"),
    ], mode=AgentMode.WRITE_NO_TEST)

    _collect_steps(lambda: agent.run("Write an artifact"))

    assert adapter.call_count == 3


def test_read_file_streams_only_bounded_lines_and_has_timeout(
    tmp_path, monkeypatch
):
    path = tmp_path / "large.txt"
    path.write_text(
        "\n".join(f"line {index}" for index in range(1, 402)), encoding="utf-8")
    previous_root = common.WORKSPACE_ROOT
    try:
        registry = ToolRegistry()
        register_builtin_tools(registry, workspace_root=tmp_path)

        def fail_full_file_read(*args, **kwargs):
            raise AssertionError("read_file must not load the entire file")

        monkeypatch.setattr(Path, "read_text", fail_full_file_read)
        result = registry.get("read_file").fn(str(path))
    finally:
        common.set_workspace_root(previous_root)

    assert "line 400" in result
    assert "line 401" not in result
    assert "read_file_lines(start_line=401, end_line=800)" in result
    assert registry.get("read_file").timeout_sec == 10
