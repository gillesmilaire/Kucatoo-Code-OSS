"""
Prompt-tighten endpoint — POST /api/prompt/tighten.

The mesh call is faked (offline): the test double returns a canned
QueryResponse-shaped object; the runtime bridge is patched to run the
coroutine directly.
"""

from __future__ import annotations

import asyncio
import types

import pytest
from flask import Flask

from model_harness.web import routes_query
from model_harness.web import runtime as web_runtime
from model_harness.web.routes import register_routes


def _fake_run(coro, timeout=120.0):
    return asyncio.run(coro)


class _FakeMesh:
    """Canned mesh; ``reply`` controls the model's raw content."""

    reply = '{"prompt": "Tighter version.", "questions": ["Q1?"]}'

    async def query_complete(self, prompt, **kwargs):
        return types.SimpleNamespace(
            message=types.SimpleNamespace(content=self.reply),
            model_used="fake-model",
            cost_usd=0.0001,
        )


class _FakeHarness:
    class config:
        default_model = "fake-model"

    registry: dict = {}

    def __init__(self, mesh):
        self.provider_mesh = mesh

    def list_models(self):
        return ["fake-model"]


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(web_runtime, "run", _fake_run)
    monkeypatch.setattr(
        routes_query, "get_harness", lambda: _FakeHarness(_FakeMesh()))
    app = Flask("test_prompt_tighten")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app.test_client()


class TestTightenPrompt:
    def test_success_json_contract(self, client):
        resp = client.post("/api/prompt/tighten",
                           json={"text": "summarize the pdf"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["prompt"] == "Tighter version."
        assert data["questions"] == ["Q1?"]
        assert data["model_used"] == "fake-model"

    def test_empty_text_rejected(self, client):
        resp = client.post("/api/prompt/tighten", json={"text": "  "})
        assert resp.status_code == 400

    def test_missing_text_rejected(self, client):
        resp = client.post("/api/prompt/tighten", json={})
        assert resp.status_code == 400

    def test_lenient_fallback_for_non_json_reply(self, client, monkeypatch):
        monkeypatch.setattr(
            _FakeMesh, "reply", "Just tighten it yourself, I refuse JSON.")
        resp = client.post("/api/prompt/tighten", json={"text": "do stuff"})
        data = resp.get_json()
        assert data["ok"] is True
        assert data["prompt"].startswith("Just tighten")
        assert data["questions"] == []

    def test_fenced_json_accepted(self, client, monkeypatch):
        monkeypatch.setattr(
            _FakeMesh, "reply",
            'Here you go:\n```json\n{"prompt": "Fenced.", "questions": []}\n```')
        resp = client.post("/api/prompt/tighten", json={"text": "do stuff"})
        data = resp.get_json()
        assert data["prompt"] == "Fenced."

    def test_no_mesh_returns_503(self, client, monkeypatch):
        monkeypatch.setattr(
            routes_query, "get_harness", lambda: _FakeHarness(None))
        resp = client.post("/api/prompt/tighten", json={"text": "hi"})
        assert resp.status_code == 503

    def test_mesh_failure_returns_502(self, client, monkeypatch):
        async def _boom(self, prompt, **kw):
            raise RuntimeError("all providers exhausted")
        monkeypatch.setattr(_FakeMesh, "query_complete", _boom)
        resp = client.post("/api/prompt/tighten", json={"text": "hi"})
        assert resp.status_code == 502
        assert "exhausted" in resp.get_json()["error"]
