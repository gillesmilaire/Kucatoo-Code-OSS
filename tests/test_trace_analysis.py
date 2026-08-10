"""
Trace-analysis managed session state — Test Suite

Covers:

  - ``TraceAnalysisStore``: per-session {trace_path, model_id, messages}
    with TTL eviction (same discipline as ChatSessionStore).
  - Model resolution: no state anywhere ⇒ ``deepseek-v4-flash``
    (DEFAULT_ANALYSIS_MODEL); session state beats the settings file.
  - ``POST /api/trace/analyze`` with session_id stores the conversation.
  - ``POST /api/trace/ask`` with session_id sends only the new question;
    history comes from the store and grows per exchange.
  - ``GET  /api/trace/state`` returns null + default_model when no state
    exists, and the stored state after an analysis.
  - Legacy ask (client-supplied messages, no session_id) still works.

All LLM calls are mocked (``routes_trace._llm_query``). OFFLINE.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_trace_analysis.py -v
"""

from __future__ import annotations

import time

import pytest
from flask import Flask

from model_harness.web import routes_trace
from model_harness.web.routes import register_routes
from model_harness.web.sessions import (
    DEFAULT_ANALYSIS_MODEL,
    TraceAnalysisStore,
    get_trace_analysis_store,
)


def _build_app(tmp_path) -> Flask:
    app = Flask("test_trace_analysis")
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
def client(tmp_path, monkeypatch):
    app = _build_app(tmp_path)

    async def fake_llm(messages, model_id=None):
        return f"ANSWER via {model_id}"

    monkeypatch.setattr(routes_trace, "_llm_query", fake_llm)
    # Fresh store per test (reset the lazy singleton for isolation).
    routes_trace_sessions_patch(TraceAnalysisStore())
    yield app.test_client()
    routes_trace_sessions_patch(TraceAnalysisStore())


def routes_trace_sessions_patch(store):
    """Swap the store singleton used by the routes (test isolation)."""
    import model_harness.web.sessions as sessions_mod

    sessions_mod._default_trace_store = store


def _save_trace(client) -> str:
    resp = client.post(
        "/api/trace/save",
        json={"trace_text": "step 1: read_file\nstep 2: write_file", "name": "t"},
    )
    assert resp.status_code == 200
    return resp.get_json()["path"]


# ================================================================
# Store unit tests
# ================================================================


class TestTraceAnalysisStore:
    def test_roundtrip(self):
        store = TraceAnalysisStore()
        assert store.get_state("s1") is None
        store.set_state(
            "s1",
            trace_path="/tmp/t.trace.txt",
            model_id="deepseek-v4-flash",
            messages=[{"role": "user", "content": "q"}],
        )
        state = store.get_state("s1")
        assert state["trace_path"] == "/tmp/t.trace.txt"
        assert state["model_id"] == "deepseek-v4-flash"
        assert state["messages"] == [{"role": "user", "content": "q"}]
        # Copies, not live references.
        state["messages"].append({"role": "user", "content": "mutated"})
        assert len(store.get_state("s1")["messages"]) == 1

    def test_append_exchange(self):
        store = TraceAnalysisStore()
        store.set_state(
            "s1", trace_path="p", model_id="m",
            messages=[{"role": "user", "content": "start"}],
        )
        store.append_exchange("s1", "why?", "because")
        msgs = store.get_state("s1")["messages"]
        assert msgs[-2] == {"role": "user", "content": "why?"}
        assert msgs[-1] == {"role": "assistant", "content": "because"}
        # Unknown session is a no-op.
        store.append_exchange("nope", "q", "a")

    def test_ttl_eviction(self):
        store = TraceAnalysisStore(ttl_sec=0.01)
        store.set_state("s1", trace_path="p", model_id="m", messages=[])
        time.sleep(0.02)
        assert store.get_state("s1") is None


# ================================================================
# Model resolution
# ================================================================


class TestModelResolution:
    def test_no_state_defaults_to_deepseek(self, client):
        # Fresh session, no settings file in the tmp data dir.
        assert routes_trace._get_analysis_model("fresh-session") == (
            DEFAULT_ANALYSIS_MODEL
        )
        assert DEFAULT_ANALYSIS_MODEL == "deepseek-v4-flash"

    def test_session_state_wins(self, client):
        get_trace_analysis_store().set_state(
            "s1", trace_path="p", model_id="some-other-model", messages=[],
        )
        try:
            assert routes_trace._get_analysis_model("s1") == "some-other-model"
        finally:
            routes_trace_sessions_patch(TraceAnalysisStore())


# ================================================================
# Routes
# ================================================================


class TestAnalyzeRoute:
    def test_analyze_stores_session_state(self, client):
        trace_path = _save_trace(client)
        resp = client.post(
            "/api/trace/analyze",
            json={"trace_path": trace_path, "session_id": "s1"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["model"] == "deepseek-v4-flash"  # no state existed
        assert data["analysis"].startswith("ANSWER via deepseek-v4-flash")

        state = get_trace_analysis_store().get_state("s1")
        assert state["trace_path"] == trace_path
        assert state["model_id"] == "deepseek-v4-flash"
        assert state["messages"][0]["role"] == "user"
        assert state["messages"][1]["role"] == "assistant"

    def test_explicit_model_overrides_and_is_stored(self, client):
        trace_path = _save_trace(client)
        resp = client.post(
            "/api/trace/analyze",
            json={
                "trace_path": trace_path,
                "session_id": "s2",
                "model_id": "kimi-for-coding",
            },
        )
        data = resp.get_json()
        assert data["model"] == "kimi-for-coding"
        state = get_trace_analysis_store().get_state("s2")
        assert state["model_id"] == "kimi-for-coding"


class TestAskRoute:
    def test_session_ask_uses_and_grows_stored_history(self, client):
        trace_path = _save_trace(client)
        client.post(
            "/api/trace/analyze",
            json={"trace_path": trace_path, "session_id": "s1"},
        )
        resp = client.post(
            "/api/trace/ask",
            json={"session_id": "s1", "question": "why did step 2 fail?"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert "ANSWER via deepseek-v4-flash" in data["answer"]

        msgs = get_trace_analysis_store().get_state("s1")["messages"]
        # 2 from analyze + 2 from this exchange.
        assert len(msgs) == 4
        assert msgs[-2] == {"role": "user", "content": "why did step 2 fail?"}
        assert msgs[-1]["role"] == "assistant"

    def test_session_ask_without_question_is_400(self, client):
        resp = client.post("/api/trace/ask", json={"session_id": "s1"})
        assert resp.status_code == 400

    def test_legacy_messages_path_still_works(self, client):
        trace_path = _save_trace(client)
        resp = client.post(
            "/api/trace/ask",
            json={
                "trace_path": trace_path,
                "messages": [{"role": "user", "content": "summarize"}],
            },
        )
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True


class TestStateRoute:
    def test_no_state_returns_null_and_default(self, client):
        resp = client.get("/api/trace/state?session_id=unknown")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["state"] is None
        assert data["default_model"] == "deepseek-v4-flash"

    def test_state_returned_after_analyze(self, client):
        trace_path = _save_trace(client)
        client.post(
            "/api/trace/analyze",
            json={"trace_path": trace_path, "session_id": "s1"},
        )
        resp = client.get("/api/trace/state?session_id=s1")
        data = resp.get_json()
        assert data["state"]["trace_path"] == trace_path
        assert data["state"]["model_id"] == "deepseek-v4-flash"
        assert len(data["state"]["messages"]) == 2

    def test_missing_session_id_is_400(self, client):
        resp = client.get("/api/trace/state")
        assert resp.status_code == 400


class TestSummarizeTrace:
    def test_long_tool_line_is_clipped_with_size_marker(self):
        big = "[tool] write_file " + "x" * 5000
        raw = "[thought] checking\n" + big + "\n[obs] done"
        out = routes_trace.summarize_trace(raw)
        marker = "[content truncated for display, %d chars total]" % len(big)
        assert marker in out
        assert big not in out

    def test_short_lines_pass_through_unclipped(self):
        raw = "[thought] ok\n[tool] read_file {\"a\": 1}\n[obs] done"
        out = routes_trace.summarize_trace(raw)
        assert "truncated for display" not in out
        assert "[tool] read_file" in out

    def test_goal_and_structural_lines_kept(self):
        raw = "Goal: do the thing\nnoise line\n[reflecting] #1: read_pdf\n"
        out = routes_trace.summarize_trace(raw)
        assert "Goal: do the thing" in out
        assert "noise line" not in out
        assert "[reflecting] #1: read_pdf" in out
