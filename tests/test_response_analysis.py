"""
Offline tests for the prompt/response + series analysis routes and the
analysis log (``model_harness/web/routes_trace.py`` additions).

Covers:
- ``POST /api/analysis/response`` — validation, pair-only and pair+trace
  analysis, metrics, SCORES parsing, analysis_log.jsonl record, session state.
- ``POST /api/analysis/series`` — workspace filtering of history, empty-series
  error, prior-analysis delta section.
- ``POST /api/analysis/ask`` — managed follow-ups against stored context.
- ``GET /api/analysis/log`` — filtering + aggregates.
- ``_parse_scores`` / ``_trace_metrics`` units; store kind/context roundtrip.

The LLM call (``routes_trace._llm_query``) is stubbed; ``run`` is replaced
with a plain asyncio runner. Everything else runs against tmp_path dirs.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_workspaces.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_trace
from model_harness.web.routes import register_routes
from model_harness.web.routes_trace import _parse_scores, _trace_metrics
from model_harness.web.sessions import TraceAnalysisStore

CANNED = (
    "The response addresses the prompt but misses edge cases.\n\n"
    'SCORES: {"quality": 7, "efficiency": 5, "process": 6}'
)


@pytest.fixture
def llm_stub(monkeypatch):
    """Replace the LLM call with a canned answer; records message lists."""
    calls: list = []

    async def stub(messages, model_id=None):
        calls.append(messages)
        return CANNED

    monkeypatch.setattr(routes_trace, "_llm_query", stub)
    monkeypatch.setattr(routes_trace, "run", lambda coro: asyncio.run(coro))
    return calls


@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Isolated WORKSPACE_DIR/DATA_DIR + restored workspace root."""
    root = tmp_path / "workspaces"
    root.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(root))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    prev_root = ported_common.WORKSPACE_ROOT
    ported_common.set_workspace_root(root)
    yield {"root": root, "data_dir": data_dir}
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    flask_app = Flask("test_response_analysis")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": ws_env["data_dir"],
        "prompts_dir": ws_env["data_dir"] / "prompts",
        "responses_dir": ws_env["data_dir"] / "responses",
        "traces_dir": ws_env["data_dir"] / "traces",
        "log_dir": ws_env["data_dir"] / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app, llm_stub):
    return app.test_client()


def _log_path(ws_env):
    return ws_env["data_dir"] / "analysis_log.jsonl"


def _log_records(ws_env):
    path = _log_path(ws_env)
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _write_history(ws_env, entries):
    hdir = ws_env["data_dir"] / "history"
    hdir.mkdir(parents=True, exist_ok=True)
    with (hdir / "history.jsonl").open("w", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")


def _history_entry(i, workspace="."):
    return {
        "ts": f"2026-08-04T09:0{i}:00",
        "mode": "direct",
        "model": "kimi-for-coding",
        "workspace": workspace,
        "prompt": f"prompt {i}",
        "response": f"response {i}",
        "elapsed": 1.5 + i,
        "tokens": {"prompt": 10, "completion": 20, "total": 30},
    }


# ──────────────────────────────────────────────────────────────────────
# Units
# ──────────────────────────────────────────────────────────────────────

class TestParseScores:
    def test_valid(self):
        assert _parse_scores(CANNED) == {"quality": 7, "efficiency": 5, "process": 6}

    def test_missing(self):
        assert _parse_scores("no scores here") == {}

    def test_malformed(self):
        assert _parse_scores("SCORES: {not json}") == {}

    def test_non_numeric_dropped(self):
        out = _parse_scores('SCORES: {"quality": 8, "note": "great"}')
        assert out == {"quality": 8}


class TestTraceMetrics:
    def test_counts(self):
        raw = "[thought] a\n[tool] read_file\n[obs] ok\n[failed] boom\n[Retry 1]\n[thought] b\n"
        m = _trace_metrics(raw)
        assert m["steps"] == 2
        assert m["tool_calls"] == 1
        assert m["failures"] == 1
        assert m["retries"] == 1


class TestStoreKindContext:
    def test_roundtrip(self):
        store = TraceAnalysisStore()
        store.set_state("s1", trace_path="", model_id="m",
                        messages=[{"role": "user", "content": "q"}],
                        kind="series", context="CTX")
        state = store.get_state("s1")
        assert state["kind"] == "series"
        assert state["context"] == "CTX"

    def test_defaults_unchanged(self):
        store = TraceAnalysisStore()
        store.set_state("s2", trace_path="t", model_id="m", messages=[])
        state = store.get_state("s2")
        assert state["kind"] == "trace"
        assert state["context"] == ""


# ──────────────────────────────────────────────────────────────────────
# POST /api/analysis/response
# ──────────────────────────────────────────────────────────────────────

class TestResponseAnalysis:
    def test_requires_prompt_and_response(self, client):
        resp = client.post("/api/analysis/response", json={"prompt": "x"})
        assert resp.status_code == 400
        resp = client.post("/api/analysis/response",
                           json={"prompt": "x", "response": "y"})
        assert resp.status_code == 200

    def test_pair_only(self, client, ws_env, llm_stub):
        resp = client.post("/api/analysis/response", json={
            "prompt": "What is 2+2?", "response": "4",
            "session_id": "t-pair",
        })
        data = resp.get_json()
        assert data["ok"] is True
        assert data["analysis"] == CANNED
        assert data["scores"] == {"quality": 7, "efficiency": 5, "process": 6}
        assert data["trace_included"] is False
        # Prompt + response both reached the LLM.
        sent = llm_stub[0][1]["content"]
        assert "What is 2+2?" in sent and "4" in sent
        assert "Agent Trace Summary" not in sent
        # Logged with deterministic metrics + scores.
        records = _log_records(ws_env)
        assert len(records) == 1
        rec = records[0]
        assert rec["kind"] == "response"
        assert rec["metrics"]["prompt_chars"] == len("What is 2+2?")
        assert rec["scores"]["quality"] == 7
        assert rec["subject"]["prompt_sha1"]

    def test_pair_with_trace(self, client, ws_env, llm_stub):
        trace = "[thought] plan\n[tool] read_file\n[obs] contents\n[failed] boom\n"
        tdir = ws_env["data_dir"] / "responses"
        tdir.mkdir(parents=True, exist_ok=True)
        tpath = tdir / "run.trace.txt"
        tpath.write_text(trace, encoding="utf-8")

        resp = client.post("/api/analysis/response", json={
            "prompt": "p", "response": "r",
            "include_trace": True, "trace_path": str(tpath),
            "session_id": "t-pairtrace",
        })
        data = resp.get_json()
        assert data["ok"] is True
        assert data["trace_included"] is True
        assert "Agent Trace Summary" in llm_stub[0][1]["content"]
        rec = _log_records(ws_env)[0]
        assert rec["metrics"]["trace_included"] is True
        assert rec["metrics"]["tool_calls"] == 1
        assert rec["metrics"]["failures"] == 1

    def test_state_stored_for_followups(self, client):
        client.post("/api/analysis/response", json={
            "prompt": "p", "response": "r", "session_id": "t-state",
        })
        state = routes_trace.get_trace_analysis_store().get_state("t-state")
        assert state["kind"] == "response"
        assert "## Prompt" in state["context"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/analysis/series
# ──────────────────────────────────────────────────────────────────────

class TestSeriesAnalysis:
    def test_no_history_is_404(self, client):
        resp = client.post("/api/analysis/series", json={"session_id": "t-s0"})
        assert resp.status_code == 404
        assert "No history" in resp.get_json()["error"]

    def test_filters_by_workspace(self, client, ws_env, llm_stub):
        _write_history(ws_env, [
            _history_entry(0),                    # workspace "." (active)
            _history_entry(1),                    # workspace "."
            _history_entry(2, workspace="other"), # different workspace
            {"ts": "2026-08-04T08:00:00", "prompt": "old", "response": "old"},
        ])
        resp = client.post("/api/analysis/series", json={"session_id": "t-s1"})
        data = resp.get_json()
        assert data["ok"] is True
        assert data["run_count"] == 2  # untagged + other-workspace excluded
        sent = llm_stub[0][1]["content"]
        assert "prompt 0" in sent and "prompt 1" in sent
        assert "prompt 2" not in sent
        rec = _log_records(ws_env)[0]
        assert rec["kind"] == "series"
        assert rec["metrics"]["run_count"] == 2
        assert rec["metrics"]["total_tokens"] == 60

    def test_prior_analysis_feeds_delta(self, client, ws_env, llm_stub):
        _write_history(ws_env, [_history_entry(0)])
        client.post("/api/analysis/series", json={"session_id": "t-s2"})
        client.post("/api/analysis/series", json={"session_id": "t-s2"})
        # Second call's prompt must reference the first analysis' scores.
        assert "Previous analysis" in llm_stub[1][1]["content"]
        assert '"quality": 7' in llm_stub[1][1]["content"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/analysis/ask
# ──────────────────────────────────────────────────────────────────────

class TestAnalysisAsk:
    def test_requires_state(self, client):
        resp = client.post("/api/analysis/ask", json={
            "session_id": "nobody", "question": "q",
        })
        assert resp.status_code == 400

    def test_followup_uses_stored_context(self, client, llm_stub):
        client.post("/api/analysis/response", json={
            "prompt": "capital of France?", "response": "Paris",
            "session_id": "t-ask",
        })
        resp = client.post("/api/analysis/ask", json={
            "session_id": "t-ask", "question": "was it correct?",
        })
        data = resp.get_json()
        assert data["ok"] is True
        assert data["answer"] == CANNED
        # The follow-up conversation carries the stored pair context.
        system_msg = llm_stub[1][0]["content"]
        assert "Under discussion" in system_msg
        assert "capital of France?" in system_msg


# ──────────────────────────────────────────────────────────────────────
# GET /api/analysis/log
# ──────────────────────────────────────────────────────────────────────

class TestAnalysisLog:
    def test_aggregates(self, client, ws_env):
        client.post("/api/analysis/response", json={
            "prompt": "p", "response": "r", "session_id": "t-log1",
        })
        client.post("/api/analysis/response", json={
            "prompt": "p2", "response": "r2", "session_id": "t-log2",
        })
        resp = client.get("/api/analysis/log?kind=response")
        data = resp.get_json()
        assert data["ok"] is True
        assert data["aggregates"]["count"] == 2
        assert data["aggregates"]["mean_scores"]["quality"] == 7
        assert len(data["records"]) == 2

    def test_kind_filter(self, client, ws_env):
        _write_history(ws_env, [_history_entry(0)])
        client.post("/api/analysis/response", json={
            "prompt": "p", "response": "r", "session_id": "t-log3",
        })
        client.post("/api/analysis/series", json={"session_id": "t-log3"})
        data = client.get("/api/analysis/log?kind=series").get_json()
        assert data["aggregates"]["count"] == 1
        assert data["records"][0]["kind"] == "series"
