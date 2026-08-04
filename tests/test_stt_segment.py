"""
STT assist segment mode — Test Suite

Covers the phrase-review backend added to ``POST /api/stt/assist``:

  - ``_parse_segments``: JSON extraction tolerant of fences/chatter,
    strict about garbage.
  - segment mode end-to-end with a mocked provider mesh: phrase list
    returned; unparseable model output and mesh failure both fall back
    (``{"ok": false, "fallback": true}``) so the UI can use its local
    split — the feature degrades, never breaks.
  - Request validation: exactly one of transcript/instruction/segment.

OFFLINE. Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_stt_segment.py -v
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from flask import Flask

from model_harness.web import routes_stt
from model_harness.web.routes import register_routes
from model_harness.web.routes_stt import _parse_segments


def _build_app(tmp_path) -> Flask:
    app = Flask("test_stt_segment")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app


class _FakeMesh:
    def __init__(self, content: str = "", fail: bool = False):
        self._content = content
        self._fail = fail

    async def query_complete(self, prompt, model_id=None, system_prompt=None):
        if self._fail:
            raise RuntimeError("provider down")
        return SimpleNamespace(
            message=SimpleNamespace(content=self._content)
        )


def _fake_harness(content: str = "", fail: bool = False):
    return SimpleNamespace(
        config=SimpleNamespace(
            stt_assist_enabled=True, stt_assist_model="fake-model",
        ),
        provider_mesh=_FakeMesh(content, fail),
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = _build_app(tmp_path)
    monkeypatch.setattr(
        routes_stt, "get_harness",
        lambda: _fake_harness(
            '[{"text": "solid phrase one", "stray": false}, '
            '{"text": "random stray words", "stray": true}]'
        ),
    )
    return app.test_client()


# ================================================================
# _parse_segments (unit)
# ================================================================


class TestParseSegments:
    def test_plain_array(self):
        out = _parse_segments(
            '[{"text": "one", "stray": false}, {"text": "two", "stray": true}]'
        )
        assert out == [
            {"text": "one", "stray": False},
            {"text": "two", "stray": True},
        ]

    def test_fenced_with_chatter(self):
        out = _parse_segments('Sure!\n```json\n[{"text": "a"}]\n```\nDone.')
        assert out == [{"text": "a", "stray": False}]

    def test_missing_stray_defaults_false(self):
        assert _parse_segments('[{"text": "a"}]') == [
            {"text": "a", "stray": False}
        ]

    def test_garbage_returns_empty(self):
        assert _parse_segments("no json here") == []
        assert _parse_segments('{"not": "a list"}') == []
        assert _parse_segments('[{"notext": 1}, "junk", {"text": ""}]') == []
        assert _parse_segments("") == []


# ================================================================
# Route
# ================================================================


class TestSegmentRoute:
    def test_segment_returns_phrases(self, client):
        resp = client.post("/api/stt/assist", json={"segment": "some draft"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["phrases"] == [
            {"text": "solid phrase one", "stray": False},
            {"text": "random stray words", "stray": True},
        ]

    def test_unparseable_model_output_falls_back(self, tmp_path, monkeypatch):
        app = _build_app(tmp_path)
        monkeypatch.setattr(
            routes_stt, "get_harness",
            lambda: _fake_harness("I cannot help with that."),
        )
        resp = app.test_client().post(
            "/api/stt/assist", json={"segment": "some draft"},
        )
        data = resp.get_json()
        assert data["ok"] is False
        assert data["fallback"] is True

    def test_mesh_failure_falls_open(self, tmp_path, monkeypatch):
        app = _build_app(tmp_path)
        monkeypatch.setattr(
            routes_stt, "get_harness", lambda: _fake_harness(fail=True),
        )
        resp = app.test_client().post(
            "/api/stt/assist", json={"segment": "some draft"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is False
        assert data["fallback"] is True

    def test_segment_conflicts_with_transcript(self, client):
        resp = client.post(
            "/api/stt/assist",
            json={"segment": "draft", "transcript": "utterance"},
        )
        assert resp.status_code == 400

    def test_empty_body_is_400(self, client):
        resp = client.post("/api/stt/assist", json={})
        assert resp.status_code == 400

    def test_cleanup_mode_unchanged(self, tmp_path, monkeypatch):
        app = _build_app(tmp_path)
        monkeypatch.setattr(
            routes_stt, "get_harness",
            lambda: _fake_harness("cleaned text"),
        )
        resp = app.test_client().post(
            "/api/stt/assist", json={"transcript": "raw utterance"},
        )
        assert resp.get_json() == {"ok": True, "text": "cleaned text"}
