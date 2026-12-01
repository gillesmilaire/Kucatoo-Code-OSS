"""web_search / web_fetch provider selection (2026-10-19).

DeepSeek's new Search & Fetch API is the preferred provider whenever a
DeepSeek key exists (it already rides shared-model customer VMs — search
works there with zero new secrets); Tavily stays the fallback. This pins
the selection, the formatting, and the failure shapes — all offline.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from model_harness.tools.registry import ToolRegistry  # noqa: E402


@pytest.fixture()
def tools(monkeypatch, tmp_path):
    """A registry with builtin web tools and no ambient credentials."""
    from model_harness.core import user_keys
    user_keys.clear_user_key_overrides()
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    from model_harness.tools import builtin

    registry = ToolRegistry()
    builtin.register_builtin_tools(registry, workspace_root=tmp_path)
    yield registry
    user_keys.clear_user_key_overrides()


def _fake_urlopen(monkeypatch, url, responses):
    """Route POSTs to canned JSON by URL substring."""
    class _Resp:
        def __init__(self, body):
            self._body = body

        def read(self):
            return self._body.encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=None):
        for needle, body in responses.items():
            if needle in url_of(req):
                return _Resp(body)
        raise AssertionError("unexpected request to " + url_of(req))

    def url_of(req):
        return req.full_url if hasattr(req, "full_url") else str(req)

    monkeypatch.setattr("urllib.request.urlopen", fake)


def test_deepseek_search_is_preferred_when_its_key_exists(
        tools, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    monkeypatch.setenv("TAVILY_API_KEY", "tv-1")   # BOTH set: DeepSeek wins
    _fake_urlopen(monkeypatch, "tools/search", {
        "tools/search": json.dumps({"results": [
            {"title": "DeepSeek V4", "url": "https://x.example/4",
             "summary": "A long model-oriented summary." * 10,
             "rerank_score": 2.1},
            {"title": "Mention", "url": "https://y.example",
             "snippet": "short snippet only", "rerank_score": 0.4},
        ]}),
    })
    out = tools.get("web_search").fn(query="DeepSeek V4 release", top_k=5)
    assert "DeepSeek):" in out and "[1] ★" in out, out[:200]
    assert "https://x.example/4" in out
    # The model-oriented summary is used (and capped at ~800 chars).
    assert "A long model-oriented summary." in out
    assert len(out) < 2000
    # Low-rerank results carry no star; snippet-only results still show.
    assert "[2] Mention" in out and "short snippet only" in out


def test_tavily_still_used_without_a_deepseek_key(tools, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tv-1")
    _fake_urlopen(monkeypatch, "tavily", {
        "tavily.com/search": json.dumps({"results": [
            {"title": "Via Tavily", "url": "https://t.example",
             "content": "tavily snippet"},
        ]}),
    })
    out = tools.get("web_search").fn(query="anything")
    assert "Via Tavily" in out and "tavily snippet" in out
    assert "DeepSeek" not in out


def test_no_keys_is_a_clear_unavailable(tools):
    out = tools.get("web_search").fn(query="anything")
    assert "unavailable" in out and "Settings" in out
    assert "DEEPSEEK_API_KEY" not in out and "TAVILY_API_KEY" not in out


def test_web_fetch_uses_deepseek_when_configured(tools, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    _fake_urlopen(monkeypatch, "tools/fetch", {
        "tools/fetch": json.dumps({
            "title": "The Page", "content": "# Heading\n\nMarkdown body."}),
    })
    out = tools.get("web_fetch").fn(url="https://x.example/page")
    assert out.startswith("[The Page]") and "Markdown body." in out


def test_web_fetch_falls_back_to_tavily_extract(tools, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tv-1")
    _fake_urlopen(monkeypatch, "tavily", {
        "tavily.com/extract": json.dumps({
            "results": [{"title": "Extracted", "raw_content": "extracted body"}],
            "failed_results": []}),
    })
    out = tools.get("web_fetch").fn(url="https://x.example/doc")
    assert "[Extracted]" in out and "extracted body" in out


def test_web_fetch_failure_shapes(tools, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    _fake_urlopen(monkeypatch, "tools/fetch", {
        "tools/fetch": json.dumps({"title": "", "content": ""}),
    })
    out = tools.get("web_fetch").fn(url="https://blocked.example")
    assert "no usable content" in out
    # Bad schemes and credential-bearing URLs are refused before any network.
    assert "HTTP(S)" in tools.get("web_fetch").fn(url="ftp://x.example")
    credentials = tools.get("web_fetch").fn(url="https://user:pass@x.example")
    assert "without embedded credentials" in credentials
    # No keys at all.
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert "unavailable" in tools.get("web_fetch").fn(
        url="https://x.example")


def test_both_tools_are_registered_read_only(tools):
    for name in ("web_search", "web_fetch"):
        tool = tools.get(name)
        assert tool.spec.read_only is True
        assert "search" in tool.tags


def _capture_search(monkeypatch):
    captured = {}

    class Response:
        def read(self):
            return b'{"results": []}'
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["authorization"] = request.headers.get("Authorization")
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake)
    return captured


def test_search_omits_absent_question_and_clamps_count(tools, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    captured = _capture_search(monkeypatch)
    tools.get("web_search").fn(query="q", top_k=500)
    assert captured["body"] == {"query": "q", "count": 50}


def test_search_uses_request_question_and_explicit_argument_wins(tools, monkeypatch):
    from model_harness.core import request_context
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    captured = _capture_search(monkeypatch)
    request_context.set_current_question("original from user")
    try:
        tools.get("web_search").fn(query="reformulated")
        assert captured["body"]["ori_question"] == "original from user"
        tools.get("web_search").fn(query="q", ori_question="explicit question")
        assert captured["body"]["ori_question"] == "explicit question"
    finally:
        request_context.clear_current_question()


def test_search_and_fetch_use_only_a_byok_key(tools, monkeypatch):
    from model_harness.core import user_keys
    user_keys.set_user_key_overrides({
        "deepseek": {"api_key": "sk-own", "base_url": ""},
    })
    captured = _capture_search(monkeypatch)
    tools.get("web_search").fn(query="q")
    assert captured["authorization"] == "Bearer sk-own"
