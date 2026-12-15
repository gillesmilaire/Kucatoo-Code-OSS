"""Offline tests for persistent provider/model token and latency reporting."""

from __future__ import annotations

import json
from pathlib import Path

from model_harness.agents.dtos import AgentStep
from model_harness.usage import UsageLog


def test_usage_log_persists_and_filters_without_model_content(tmp_path):
    path = tmp_path / "data" / "usage.jsonl"
    log = UsageLog(path)
    log.record(
        workspace=str(tmp_path / "one"), session_id="session-a",
        provider="deepseek", model_id="deepseek-flash",
        prompt_tokens=100, completion_tokens=25, duration_ms=1250.5)
    log.record(
        workspace=str(tmp_path / "two"), session_id="session-b",
        provider="kimi", model_id="kimi-k3",
        prompt_tokens=50, completion_tokens=10, duration_ms=250)

    assert len(log.read()) == 2
    assert len(log.read(workspace=str(tmp_path / "one"))) == 1
    assert len(log.read(session_id="session-b")) == 1
    assert len(log.read(model_id="deepseek-flash")) == 1
    event = log.read(session_id="session-a")[0]
    assert event["total_tokens"] == 125
    assert event["duration_ms"] == 1250.5
    assert event["workspace"] == str((tmp_path / "one").resolve())
    for forbidden in ("prompt", "response", "content", "api_key", "arguments"):
        assert forbidden not in event
    raw = path.read_text(encoding="utf-8")
    assert "model content" not in raw


def test_usage_log_skips_malformed_lines_and_caps_reads(tmp_path):
    path = tmp_path / "usage.jsonl"
    log = UsageLog(path)
    for index in range(3):
        log.record(
            workspace=str(tmp_path), session_id=str(index), provider="p",
            model_id="m", prompt_tokens=index, completion_tokens=1,
            duration_ms=1)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('not json\n[]\n{"prompt_tokens": "invalid"}\n')
    events = log.read(limit=2)
    assert len(events) == 2
    assert {event["session_id"] for event in events} == {"1", "2"}


def test_agent_step_model_id_round_trip():
    step = AgentStep(step_number=3, model_id="serving-model")
    assert AgentStep.from_dict(step.to_dict()).model_id == "serving-model"
    assert AgentStep.from_dict({}).model_id is None
