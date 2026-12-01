"""Authenticated live-page diagnostics without real network or secrets."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from model_harness.agents.react import ReActAgent
from model_harness.tools.builtin import register_builtin_tools
from model_harness.tools.registry import ToolRegistry
from tests.test_phase3 import MockHarness


class _Response:
    def __init__(self, status, text, url):
        self.status_code = status
        self.text = text
        self.url = url


class _Session:
    def __init__(self):
        self.headers = {}
        self.post_data = None

    def get(self, url, timeout):
        if url.endswith("/login"):
            return _Response(200, '<input type="hidden" name="csrf" value="token">', url)
        return _Response(200, "protected dashboard", url)

    def post(self, url, data, timeout):
        self.post_data = data
        return _Response(302, "", url)


def test_login_and_fetch_uses_workspace_credentials_file(tmp_path, monkeypatch):
    (tmp_path / "creds.json").write_text(json.dumps({
        "username": "operator", "password": "secret",
    }), encoding="utf-8")
    session = _Session()
    monkeypatch.setattr("requests.Session", lambda: session)
    registry = ToolRegistry()
    register_builtin_tools(registry, workspace_root=tmp_path)
    tool = registry.get("live_login_and_fetch")

    result = tool.fn(
        login_url="http://app.test/login",
        target_url="http://app.test/admin/",
        credentials_file="creds.json",
    )

    assert session.post_data == {
        "csrf": "token", "username": "operator", "password": "secret",
    }
    assert "Login: HTTP 302" in result
    assert "Target: HTTP 200" in result
    assert "protected dashboard" in result
    assert "secret" not in result


def test_missing_credentials_uses_the_approval_question_form():
    calls = []

    class Tools:
        async def execute_tool(self, name, **kwargs):
            calls.append((name, kwargs))
            return SimpleNamespace(success=True, confirmed=True, output={})

    agent = ReActAgent(MockHarness(), tool_system=Tools())

    async def answer(question, choices, multi):
        assert "credentials" in question
        return "operator:secret"

    agent.question_handler = answer
    success, _, error = asyncio.run(agent._execute_tool_call(
        "live_login_and_fetch", {}))

    assert success is True
    assert error is None
    assert calls[0][1]["username"] == "operator"
    assert calls[0][1]["password"] == "secret"


def test_log_tail_preserves_trailing_traceback(tmp_path, monkeypatch):
    session = _Session()
    text = "startup noise\nTraceback (most recent call last):\n  File \"app.py\", line 1\nValueError: broken"
    monkeypatch.setattr(session, "get", lambda url, timeout: _Response(200, text, url))
    monkeypatch.setattr("requests.Session", lambda: session)
    registry = ToolRegistry()
    register_builtin_tools(registry, workspace_root=tmp_path)

    result = registry.get("live_login_and_fetch").fn(
        login_url="http://app.test/login",
        target_url="http://app.test/admin/",
        username="operator", password="secret",
        tail_lines=3, errors_only=True,
    )

    assert "startup noise" not in result
    assert "Traceback (most recent call last)" in result
    assert "ValueError: broken" in result
    assert "secret" not in result
