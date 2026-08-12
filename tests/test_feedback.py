"""
POST /api/feedback + trace profile tagging — test suite.

Covers:
  - rating validation: missing/invalid rating -> 400 (bad input is never
    a 500)
  - model_id / session_id required -> 400
  - a valid vote appends one JSONL record to <DATA_DIR>/feedback.jsonl
    with {ts, rating, model_id, session_id, trace_id, profile_version,
    excerpt}
  - profile_version is resolved server-side: profile version when the
    model has a profile, null when it does not
  - excerpt capped at 500 chars
  - _record_trace tags persisted traces with model_id (mirroring the
    historical "model" field) and profile_version — present and absent
    profile cases

All tests run OFFLINE against tmp dirs — no API keys or network.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_feedback.py -v
"""

from __future__ import annotations

import json

import pytest
from flask import Flask

from model_harness.core import profiles
from model_harness.web import routes_common
from model_harness.web.routes import register_routes


def _build_app(tmp_path) -> Flask:
    app = Flask("test_feedback")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Isolated data dir + profile store; module state restored after."""
    profiles_dir = tmp_path / "model_profiles"
    profiles_dir.mkdir()
    monkeypatch.setenv("MODEL_PROFILES_DIR", str(profiles_dir))
    profiles.clear_cache()
    app = _build_app(tmp_path)
    yield {
        "client": app.test_client(),
        "data_dir": tmp_path / "data",
        "profiles_dir": profiles_dir,
    }
    profiles.clear_cache()


def _write_profile(profiles_dir, model_id: str, data: dict) -> None:
    (profiles_dir / f"{model_id}.json").write_text(
        json.dumps(data), encoding="utf-8"
    )
    profiles.clear_cache()


def _read_feedback(data_dir) -> list[dict]:
    path = data_dir / "feedback.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ──────────────────────────────────────────────────────────────
# Validation (400s — never a 500 on bad input)
# ──────────────────────────────────────────────────────────────

class TestFeedbackValidation:
    def test_missing_rating_is_400(self, env):
        resp = env["client"].post("/api/feedback", json={
            "model_id": "m1", "session_id": "s1",
        })
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False

    def test_invalid_rating_is_400(self, env):
        resp = env["client"].post("/api/feedback", json={
            "rating": "meh", "model_id": "m1", "session_id": "s1",
        })
        assert resp.status_code == 400

    @pytest.mark.parametrize("body", [
        {"rating": "up", "session_id": "s1"},                 # no model_id
        {"rating": "up", "model_id": "m1"},                   # no session_id
        {"rating": "up", "model_id": "  ", "session_id": "s1"},  # blank
    ])
    def test_missing_required_fields_are_400(self, env, body):
        resp = env["client"].post("/api/feedback", json=body)
        assert resp.status_code == 400

    def test_empty_body_is_400(self, env):
        resp = env["client"].post("/api/feedback", json={})
        assert resp.status_code == 400

    def test_bad_input_writes_nothing(self, env):
        env["client"].post("/api/feedback", json={"rating": "x"})
        assert _read_feedback(env["data_dir"]) == []


# ──────────────────────────────────────────────────────────────
# Record shape
# ──────────────────────────────────────────────────────────────

class TestFeedbackRecord:
    def test_valid_vote_appends_one_record(self, env):
        resp = env["client"].post("/api/feedback", json={
            "rating": "up",
            "model_id": "no-such-model",
            "session_id": "s1",
            "trace_id": "20260812_run.json",
            "excerpt": "good answer",
        })
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

        records = _read_feedback(env["data_dir"])
        assert len(records) == 1
        rec = records[0]
        assert rec["rating"] == "up"
        assert rec["model_id"] == "no-such-model"
        assert rec["session_id"] == "s1"
        assert rec["trace_id"] == "20260812_run.json"
        assert rec["excerpt"] == "good answer"
        assert rec["ts"]  # ISO timestamp present
        # No profile for this model -> null.
        assert rec["profile_version"] is None

    def test_optional_fields_default_to_none_and_empty(self, env):
        resp = env["client"].post("/api/feedback", json={
            "rating": "down", "model_id": "m1", "session_id": "s1",
        })
        assert resp.status_code == 200
        rec = _read_feedback(env["data_dir"])[0]
        assert rec["trace_id"] is None
        assert rec["excerpt"] == ""

    def test_profile_version_resolved_server_side(self, env):
        _write_profile(env["profiles_dir"], "m1", {"model_id": "m1", "version": 3})
        resp = env["client"].post("/api/feedback", json={
            "rating": "up", "model_id": "m1", "session_id": "s1",
        })
        assert resp.status_code == 200
        assert _read_feedback(env["data_dir"])[0]["profile_version"] == 3

    def test_excerpt_capped_at_500_chars(self, env):
        resp = env["client"].post("/api/feedback", json={
            "rating": "down",
            "model_id": "m1",
            "session_id": "s1",
            "excerpt": "x" * 900,
        })
        assert resp.status_code == 200
        assert len(_read_feedback(env["data_dir"])[0]["excerpt"]) == 500

    def test_multiple_votes_append(self, env):
        for rating in ("up", "down"):
            env["client"].post("/api/feedback", json={
                "rating": rating, "model_id": "m1", "session_id": "s1",
            })
        records = _read_feedback(env["data_dir"])
        assert [r["rating"] for r in records] == ["up", "down"]


# ──────────────────────────────────────────────────────────────
# Trace tagging (model_id + profile_version at persistence time)
# ──────────────────────────────────────────────────────────────

@pytest.fixture()
def traces_dir(tmp_path):
    """Point the trace store at a tmp dir; restore module state after."""
    prev = routes_common._TRACES_DIR
    d = tmp_path / "traces"
    routes_common.set_traces_dir(d)
    yield d
    routes_common.set_traces_dir(prev)


def _read_trace(traces_dir) -> dict:
    files = list(traces_dir.glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding="utf-8"))


class TestTraceTagging:
    def test_trace_gains_model_id_and_profile_version(
            self, env, traces_dir):
        _write_profile(env["profiles_dir"], "m1", {"model_id": "m1", "version": 2})
        routes_common._record_trace({
            "ts": "2026-08-12T00:00:00",
            "agent_type": "reflective",
            "model": "m1",
            "goal": "do something",
        })
        trace = _read_trace(traces_dir)
        assert trace["model"] == "m1"          # historical field untouched
        assert trace["model_id"] == "m1"       # additive mirror
        assert trace["profile_version"] == 2

    def test_trace_without_profile_gets_null_version(self, env, traces_dir):
        routes_common._record_trace({
            "agent_type": "reflective",
            "model": "no-profile-model",
            "goal": "do something",
        })
        trace = _read_trace(traces_dir)
        assert trace["model_id"] == "no-profile-model"
        assert trace["profile_version"] is None

    def test_existing_model_id_is_not_overwritten(self, env, traces_dir):
        routes_common._record_trace({
            "agent_type": "reflective",
            "model": "m-old",
            "model_id": "m-new",
            "goal": "do something",
        })
        trace = _read_trace(traces_dir)
        assert trace["model_id"] == "m-new"
        # profile_version resolves against the existing model_id
        assert trace["profile_version"] is None
