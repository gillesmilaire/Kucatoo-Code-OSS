"""
Model profiles (model_harness.core.profiles) — Test Suite

Stage A of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md).

Covers:
  - load_profile: missing file -> {}, valid load, unknown keys ignored,
    unparseable file -> {}, mtime-based reload without restart
  - accessors: version / suffix / temperature / agent.max_steps /
    mode_addenda
  - system prompt composition: direct path (OpenAIAdapter /
    ProviderConfig) and agent path (BaseAgent._system_prompt_with_mode)
  - temperature override: profile wins over config default, explicit
    caller value wins over profile, lock_temperature ignores the profile,
    omit_temperature sends nothing
  - agent max_steps is never overridden by a profile

All tests run OFFLINE — no API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_model_profiles.py -v
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest

from model_harness.core import profiles
from model_harness.core.config import ProviderConfig
from model_harness.mesh.adapter import OpenAIAdapter


@pytest.fixture()
def profiles_dir(tmp_path, monkeypatch):
    """Point the profile store at a tmp dir and clear the mtime cache."""
    d = tmp_path / "model_profiles"
    d.mkdir()
    monkeypatch.setenv("MODEL_PROFILES_DIR", str(d))
    profiles.clear_cache()
    yield d
    profiles.clear_cache()


def _write_profile(profiles_dir, model_id: str, data: dict) -> None:
    (profiles_dir / f"{model_id}.json").write_text(
        json.dumps(data), encoding="utf-8"
    )
    profiles.clear_cache()


def _make_config(model_id="test-model", **overrides) -> ProviderConfig:
    kwargs = dict(
        model_id=model_id,
        provider="deepseek",
        api_key="test-key",  # lets the adapter build its client offline
        temperature=0.2,
    )
    kwargs.update(overrides)
    return ProviderConfig(**kwargs)


# ──────────────────────────────────────────────────────────────
# Loading
# ──────────────────────────────────────────────────────────────

class TestLoadProfile:
    def test_missing_file_returns_empty(self, profiles_dir):
        assert profiles.load_profile("no-such-model") == {}

    def test_none_model_returns_empty(self, profiles_dir):
        assert profiles.load_profile(None) == {}

    def test_valid_profile_loads(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {
            "model_id": "m1",
            "version": 3,
            "system_prompt_suffix": "Be thorough.",
            "temperature": 0.7,
            "agent": {"max_steps": 40},
            "mode_addenda": {"explore": "Read the wiki first."},
            "tool_hints": {"read_pdf": "Track page coverage."},
            "notes": "test",
            "future_unknown_key": {"anything": True},
        })
        profile = profiles.load_profile("m1")
        assert profile["version"] == 3
        assert profile["future_unknown_key"] == {"anything": True}
        # Accessors
        assert profiles.get_version("m1") == 3
        assert profiles.get_system_prompt_suffix("m1") == "Be thorough."
        assert profiles.get_temperature("m1") == 0.7
        assert profiles.get_agent_max_steps("m1") == 40
        assert profiles.get_mode_addendum("m1", "explore") == "Read the wiki first."
        assert profiles.get_mode_addendum("m1", "plan") == ""

    def test_unparseable_file_returns_empty(self, profiles_dir):
        (profiles_dir / "bad.json").write_text("{not json", encoding="utf-8")
        profiles.clear_cache()
        assert profiles.load_profile("bad") == {}

    def test_accessors_default_when_absent(self, profiles_dir):
        _write_profile(profiles_dir, "m2", {"model_id": "m2", "version": 1})
        assert profiles.get_system_prompt_suffix("m2") == ""
        assert profiles.get_temperature("m2") is None
        assert profiles.get_agent_max_steps("m2") is None
        assert profiles.get_mode_addendum("m2", "explore") == ""

    def test_mtime_change_reloads_without_restart(self, profiles_dir):
        path = profiles_dir / "m3.json"
        path.write_text(json.dumps({"version": 1, "system_prompt_suffix": "v1"}))
        profiles.clear_cache()
        assert profiles.get_system_prompt_suffix("m3") == "v1"

        # mtime resolution can be coarse; bump it explicitly.
        time.sleep(0.01)
        path.write_text(json.dumps({"version": 2, "system_prompt_suffix": "v2"}))
        os.utime(path, (time.time() + 1, time.time() + 1))
        # No clear_cache() — the mtime check must pick up the edit.
        assert profiles.get_system_prompt_suffix("m3") == "v2"
        assert profiles.get_version("m3") == 2


# ──────────────────────────────────────────────────────────────
# System prompt composition — direct (ProviderConfig) path
# ──────────────────────────────────────────────────────────────

class TestDirectSystemPrompt:
    def test_suffix_appended_after_config_prompt(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"system_prompt_suffix": "SUFFIX"})
        adapter = OpenAIAdapter(_make_config("m1", system_prompt="CONFIG"))
        composed = adapter._compose_system_prompt("CALLER")
        assert composed == "CONFIG\n\nCALLER\n\nSUFFIX"

    def test_suffix_alone_when_no_config_or_caller_prompt(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"system_prompt_suffix": "SUFFIX"})
        adapter = OpenAIAdapter(_make_config("m1"))
        assert adapter._compose_system_prompt(None) == "SUFFIX"

    def test_no_profile_no_change(self, profiles_dir):
        adapter = OpenAIAdapter(_make_config("unprofiled"))
        assert adapter._compose_system_prompt("CALLER") == "CALLER"
        assert adapter._compose_system_prompt(None) == ""

    def test_compose_helper_order(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"system_prompt_suffix": "S"})
        out = profiles.compose_system_prompt("m1", "A", "B")
        assert out == "A\n\nB\n\nS"


# ──────────────────────────────────────────────────────────────
# System prompt composition — agent path (_system_prompt_with_mode)
# ──────────────────────────────────────────────────────────────

def _make_agent(model_id, mode="explore", max_steps=10):
    """Minimal concrete BaseAgent for prompt/budget seam tests."""
    from model_harness.agents.base import BaseAgent

    class _DummyAgent(BaseAgent):
        def _default_system_prompt(self):
            return "BASE PROMPT"

        async def run(self, goal, **kwargs):  # pragma: no cover
            raise NotImplementedError
            yield  # make it an async generator

    harness = SimpleNamespace(config=SimpleNamespace(default_model=model_id))
    return _DummyAgent(harness, model_id=model_id, mode=mode, max_steps=max_steps)


class TestAgentSystemPrompt:
    def test_mode_addendum_after_policy_addendum(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {
            "mode_addenda": {"explore": "MODE EXTRA"},
        })
        agent = _make_agent("m1", mode="explore")
        prompt = agent._system_prompt_with_mode()
        policy_idx = prompt.index("MODE: EXPLORE")
        mode_idx = prompt.index("MODE EXTRA")
        assert policy_idx < mode_idx

    def test_suffix_at_end(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {
            "system_prompt_suffix": "SUFFIX",
            "mode_addenda": {"explore": "MODE EXTRA"},
        })
        agent = _make_agent("m1", mode="explore")
        prompt = agent._system_prompt_with_mode()
        assert prompt.endswith("SUFFIX")
        assert prompt.index("MODE EXTRA") < prompt.index("SUFFIX")

    def test_no_profile_prompt_unchanged(self, profiles_dir):
        agent = _make_agent("unprofiled", mode="explore")
        prompt = agent._system_prompt_with_mode()
        assert "MODE: EXPLORE" in prompt
        assert prompt.startswith("BASE PROMPT")

    def test_mode_addendum_only_for_matching_mode(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {
            "mode_addenda": {"plan": "PLAN ONLY"},
        })
        agent = _make_agent("m1", mode="explore")
        assert "PLAN ONLY" not in agent._system_prompt_with_mode()


# ──────────────────────────────────────────────────────────────
# Temperature
# ──────────────────────────────────────────────────────────────

class _CaptureAdapter:
    """Run chat_complete against a stubbed transport, capturing kwargs."""

    def __init__(self, adapter):
        self.adapter = adapter
        self.captured = None

    async def call(self, **kwargs):
        async def fake_create(client, call_kwargs, images=None):
            self.captured = call_kwargs
            response = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(
                    content="ok", tool_calls=None,
                ))],
                usage=SimpleNamespace(
                    prompt_tokens=1, completion_tokens=1,
                    prompt_tokens_details=None,
                    prompt_cache_hit_tokens=0,
                    prompt_cache_miss_tokens=0,
                ),
            )
            return response, None

        self.adapter._create_with_capability_retry = fake_create
        return await self.adapter.chat_complete(prompt="hi", **kwargs)


class TestTemperature:
    def test_profile_temperature_wins_over_config_default(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"temperature": 0.9})
        adapter = OpenAIAdapter(_make_config("m1", temperature=0.2))
        assert adapter._default_temperature() == 0.9

    def test_config_temperature_when_no_profile(self, profiles_dir):
        adapter = OpenAIAdapter(_make_config("unprofiled", temperature=0.2))
        assert adapter._default_temperature() == 0.2

    @pytest.mark.asyncio
    async def test_explicit_caller_temperature_wins(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"temperature": 0.9})
        cap = _CaptureAdapter(OpenAIAdapter(_make_config("m1")))
        await cap.call(temperature=0.5)
        assert cap.captured["temperature"] == 0.5

    @pytest.mark.asyncio
    async def test_profile_temperature_sent_when_caller_silent(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"temperature": 0.9})
        cap = _CaptureAdapter(OpenAIAdapter(_make_config("m1")))
        await cap.call()
        assert cap.captured["temperature"] == 0.9

    @pytest.mark.asyncio
    async def test_lock_temperature_ignores_profile(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"temperature": 0.9})
        config = _make_config("m1", temperature=1.0, lock_temperature=True)
        cap = _CaptureAdapter(OpenAIAdapter(config))
        await cap.call()
        assert cap.captured["temperature"] == 1.0

    @pytest.mark.asyncio
    async def test_omit_temperature_sends_nothing(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"temperature": 0.9})
        config = _make_config("m1", omit_temperature=True)
        cap = _CaptureAdapter(OpenAIAdapter(config))
        await cap.call()
        assert "temperature" not in cap.captured


# ──────────────────────────────────────────────────────────────
# Agent max_steps is independent of profiles
# ──────────────────────────────────────────────────────────────

class TestAgentMaxSteps:
    def test_profile_never_overrides_default(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"agent": {"max_steps": 40}})
        agent = _make_agent("m1")  # max_steps left at the default (10)
        assert agent.max_steps == 10

    def test_explicit_value_wins_over_profile(self, profiles_dir):
        _write_profile(profiles_dir, "m1", {"agent": {"max_steps": 40}})
        agent = _make_agent("m1", max_steps=25)
        assert agent.max_steps == 25

    def test_default_kept_when_no_profile(self, profiles_dir):
        agent = _make_agent("unprofiled")
        assert agent.max_steps == 10
