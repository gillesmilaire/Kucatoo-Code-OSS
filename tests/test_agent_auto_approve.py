"""
Tests for the mid-run auto-approve toggle:

  - ``LiveAgentRegistry`` holds the currently-running agent keyed by
    session_id (registered by ``_agent_run_async``, removed when the run
    ends).
  - ``POST /api/agent/auto-approve`` flips ``auto_confirm_tools`` on the
    live agent object; unknown sessions get a 404 so the client knows the
    toggle only applies to the next request body.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_agent_auto_approve.py -v
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from flask import Flask

from model_harness.web.permissions import LiveAgentRegistry, live_agent_runs
from model_harness.web.routes import register_routes


def _build_app(tmp_path) -> Flask:
    app = Flask("test_agent_auto_approve")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app


@pytest.fixture
def client(tmp_path):
    app = _build_app(tmp_path)
    return app.test_client()


@pytest.fixture
def agent():
    """Stand-in for a live agent object (only the toggled attribute matters)."""
    return SimpleNamespace(auto_confirm_tools=False)


class TestLiveAgentRegistry:
    def test_register_get_unregister(self, agent):
        reg = LiveAgentRegistry()
        assert reg.get("s1") is None
        reg.register("s1", agent)
        assert reg.get("s1") is agent
        reg.unregister("s1")
        assert reg.get("s1") is None

    def test_unregister_unknown_is_noop(self):
        reg = LiveAgentRegistry()
        reg.unregister("nope")  # must not raise

    def test_register_overwrites_stale_entry(self, agent):
        reg = LiveAgentRegistry()
        other = SimpleNamespace(auto_confirm_tools=True)
        reg.register("s1", agent)
        reg.register("s1", other)
        assert reg.get("s1") is other


class TestAutoApproveRoute:
    def test_flips_flag_true_then_false(self, client, agent):
        live_agent_runs.register("s1", agent)
        try:
            resp = client.post(
                "/api/agent/auto-approve",
                json={"session_id": "s1", "enabled": True},
            )
            assert resp.status_code == 200
            assert resp.get_json() == {"ok": True, "enabled": True}
            assert agent.auto_confirm_tools is True

            resp = client.post(
                "/api/agent/auto-approve",
                json={"session_id": "s1", "enabled": False},
            )
            assert resp.status_code == 200
            assert resp.get_json() == {"ok": True, "enabled": False}
            assert agent.auto_confirm_tools is False
        finally:
            live_agent_runs.unregister("s1")

    def test_unknown_session_returns_404(self, client):
        resp = client.post(
            "/api/agent/auto-approve",
            json={"session_id": "no-such-session", "enabled": True},
        )
        assert resp.status_code == 404
        assert resp.get_json()["ok"] is False

    def test_missing_session_id_returns_400(self, client):
        resp = client.post("/api/agent/auto-approve", json={"enabled": True})
        assert resp.status_code == 400

    def test_unregistered_after_run_returns_404(self, client, agent):
        # Simulates the run ending: _agent_run_async unregisters in a finally,
        # so a late toggle finds no live agent.
        live_agent_runs.register("s1", agent)
        live_agent_runs.unregister("s1")
        resp = client.post(
            "/api/agent/auto-approve",
            json={"session_id": "s1", "enabled": True},
        )
        assert resp.status_code == 404
        assert agent.auto_confirm_tools is False


class TestInstructRoute:
    """``POST /api/agent/instruct`` queues mid-run user instructions."""

    @pytest.fixture
    def instruct_agent(self):
        return SimpleNamespace(pending_instructions=[])

    def test_queues_instruction_on_live_agent(self, client, instruct_agent):
        live_agent_runs.register("s1", instruct_agent)
        try:
            resp = client.post(
                "/api/agent/instruct",
                json={"session_id": "s1", "text": "Prefer pathlib"},
            )
            assert resp.status_code == 200
            assert resp.get_json() == {"ok": True, "queued": 1}
            assert instruct_agent.pending_instructions == ["Prefer pathlib"]

            resp = client.post(
                "/api/agent/instruct",
                json={"session_id": "s1", "text": "And keep it short"},
            )
            assert resp.get_json() == {"ok": True, "queued": 2}
            assert instruct_agent.pending_instructions == [
                "Prefer pathlib", "And keep it short",
            ]
        finally:
            live_agent_runs.unregister("s1")

    def test_unknown_session_returns_404(self, client):
        resp = client.post(
            "/api/agent/instruct",
            json={"session_id": "no-such-session", "text": "hello"},
        )
        assert resp.status_code == 404
        assert resp.get_json()["ok"] is False

    def test_missing_text_returns_400(self, client, instruct_agent):
        live_agent_runs.register("s1", instruct_agent)
        try:
            resp = client.post(
                "/api/agent/instruct", json={"session_id": "s1", "text": "  "},
            )
            assert resp.status_code == 400
            assert instruct_agent.pending_instructions == []
        finally:
            live_agent_runs.unregister("s1")

    def test_missing_session_id_returns_400(self, client):
        resp = client.post("/api/agent/instruct", json={"text": "hello"})
        assert resp.status_code == 400
