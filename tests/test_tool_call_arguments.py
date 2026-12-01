"""Tool arguments are strict JSON objects and are never silently repaired."""

from __future__ import annotations

import asyncio
import json

from model_harness.agents.base import (
    BaseAgent, _parse_tool_arguments, _raw_argument_error,
)


def test_plain_json_object_and_empty_arguments():
    assert _parse_tool_arguments('{"path": "app.py"}') == {"path": "app.py"}
    assert _parse_tool_arguments("") == {}
    assert _parse_tool_arguments("   ") == {}


def test_malformed_json_is_not_repaired():
    raw = '{"cmd":"echo unchanged",}'
    assert _parse_tool_arguments(raw) == {"_raw": raw}


def test_fences_single_quotes_and_trailing_commas_are_not_repaired():
    for raw in (
        '```json\n{"path":"app.py"}\n```',
        "{'path': 'app.py'}",
        '{"path":"app.py",}',
    ):
        assert _parse_tool_arguments(raw) == {"_raw": raw}


def test_non_object_json_is_rejected_without_guessing_parameters():
    for value in (["captureBtn"], "text", 1, True, None):
        raw = json.dumps(value)
        assert _parse_tool_arguments(raw) == {"_raw": raw}


def test_string_contents_are_never_edited():
    value = {"cmd": "echo ,} and ,] and https://example.test/a,b"}
    raw = json.dumps(value)
    assert _parse_tool_arguments(raw) == value


def test_raw_marker_becomes_actionable_error_and_blocks_execution():
    message = _raw_argument_error("run_command", {"_raw": "not json"})
    assert message and "valid JSON object" in message
    assert "run_command" in message and "not json" in message
    assert _raw_argument_error("run_command", {"cmd": "echo ok"}) is None


class _BareAgent(BaseAgent):
    async def _default_system_prompt(self) -> str:
        return ""

    async def run(self, goal, **kwargs):
        if False:
            yield goal


def test_bad_arguments_never_reach_a_tool():
    agent = object.__new__(_BareAgent)
    success, output, error = asyncio.run(
        agent._execute_tool_call("run_command", {"_raw": "not json"})
    )
    assert success is False and output is None
    assert "valid JSON object" in error
