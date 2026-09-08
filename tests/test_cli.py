"""
Offline tests for the OSS CLI (``python app.py``): ask, agent, models,
doctor, validate, and the no-command chat default.

No network: the harness factory is monkeypatched to return a fake
mesh/framework. ``python app.py`` is imported as a plain module via
importlib so the tests run identically against the repo tree and the
OSS export.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "kucatoo_cli", ROOT / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@pytest.fixture
def cli():
    return _load_cli()


class _FakeMesh:
    async def query_complete(self, prompt, model_id=None, **kwargs):
        return SimpleNamespace(
            message="hello answer", model_used=model_id or "m1",
            cost_usd=0.001)


class _FakeFramework:
    def create_agent(self, agent_type, **kwargs):
        return SimpleNamespace()

    async def run_agent_streaming(self, agent, goal, **kwargs):
        from model_harness.agents.dtos import AgentStep
        yield AgentStep(step_number=1, thought="t", action="read_file",
                        observation="file contents")
        yield AgentStep(step_number=2, output="final answer")


class _FakeHarness:
    def __init__(self):
        self.registry = {"m1": SimpleNamespace(provider="kimi"),
                         "m2": SimpleNamespace(provider="deepseek")}
        self.provider_mesh = _FakeMesh()
        self.agent_framework = _FakeFramework()


@pytest.fixture
def fake_harness(monkeypatch, cli):
    async def _fake_build(workspace=None):
        return _FakeHarness()
    monkeypatch.setattr(cli, "_build_harness", _fake_build)


def test_ask_prints_answer(cli, fake_harness):
    result = CliRunner().invoke(cli.app, ["ask", "hi"])
    assert result.exit_code == 0
    assert "hello answer" in result.output
    assert "m1" in result.output


def test_agent_streams_steps_and_output(cli, fake_harness):
    result = CliRunner().invoke(
        cli.app, ["agent", "fix it", "--mode", "write_test", "-w", "."])
    assert result.exit_code == 0
    assert "action: read_file" in result.output
    assert "final answer" in result.output


def test_agent_rejects_bad_mode(cli, fake_harness):
    result = CliRunner().invoke(cli.app, ["agent", "fix it", "--mode", "nope"])
    assert result.exit_code == 2
    assert "explore" in result.output


def test_models_lists_registry_with_key_status(cli, monkeypatch):
    monkeypatch.setattr(cli, "_minimal_harness", _FakeHarness)
    monkeypatch.setenv("KIMI_API_KEY", "sk-test")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    result = CliRunner().invoke(cli.app, ["models"])
    assert result.exit_code == 0
    assert "m1" in result.output and "m2" in result.output
    assert "kimi" in result.output
    assert "set" in result.output


def test_doctor_runs_without_network(cli, monkeypatch):
    monkeypatch.setattr(cli, "_docker_ok", lambda: False)
    result = CliRunner().invoke(cli.app, ["doctor"])
    assert result.exit_code == 0
    assert "KIMI_API_KEY" in result.output
    assert "Python" in result.output


def test_validate_runs_pytest(cli, tmp_path):
    (tmp_path / "test_smoke.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["validate", str(tmp_path)])
    assert result.exit_code == 0
    assert "passed" in result.output


def test_default_command_opens_chat_and_exits(cli, fake_harness, monkeypatch):
    monkeypatch.setattr("builtins.input",
                        lambda prompt="": (_ for _ in ()).throw(EOFError()))
    result = CliRunner().invoke(cli.app, [])
    assert result.exit_code == 0
    assert "Kucatoo-Code chat" in result.output
    assert "Bye." in result.output
