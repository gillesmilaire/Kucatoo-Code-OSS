"""Mocked, offline tests for web and pinned-GitHub reference reads."""

from __future__ import annotations

import base64
import json
import subprocess

import pytest

from model_harness import references


class FakeResponse:
    def __init__(self, body=b"", status=200, content_type="text/plain", headers=None,
                 chunks=None):
        self.status_code = status
        self.headers = {"Content-Type": content_type, **(headers or {})}
        self._chunks = chunks if chunks is not None else [body]
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield from self._chunks

    def close(self):
        self.closed = True


class FakeCookies:
    def __init__(self):
        self.cleared = False

    def clear(self):
        self.cleared = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.trust_env = True
        self.cookies = FakeCookies()
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if callable(response):
            response = response(url)
        return response


@pytest.fixture(autouse=True)
def registry(tmp_path, monkeypatch):
    references.set_data_dir(tmp_path / "data")
    references.set_principal("alice", True)
    monkeypatch.setattr(references, "_public_host", lambda host, port: None)
    yield tmp_path
    references.clear_principal()
    references.set_data_dir(None)


def install_session(monkeypatch, *responses):
    session = FakeSession(responses)
    monkeypatch.setattr(references.requests, "Session", lambda: session)
    return session


def add_web(url="https://example.com/docs"):
    return references.add_record("Web", "web", url)


def commit_response(sha="a" * 40):
    return FakeResponse(json.dumps({"sha": sha}).encode(),
                        content_type="application/json")


def tree_response(entries, truncated=False):
    return FakeResponse(json.dumps({"truncated": truncated, "tree": entries}).encode(),
                        content_type="application/json")


def blob_response(data, sha="b" * 40):
    # GitHub's API may include line breaks in base64 content.
    encoded = base64.b64encode(data).decode()
    if len(encoded) > 12:
        encoded = encoded[:12] + "\n" + encoded[12:]
    return FakeResponse(json.dumps({"encoding": "base64", "size": len(data),
                                    "sha": sha, "content": encoded}).encode(),
                        content_type="application/json")


def add_github(ref="main"):
    install_session_globals = []
    return references.add_record("Repo", "github",
                                 {"owner": "octo", "repo": "docs", "ref": ref})


def test_web_add_requires_exact_https_public_origin(registry):
    for url in ("http://example.com/docs", "https://user:pass@example.com/docs",
                "https://127.0.0.1/docs", "https://localhost/docs",
                "https://example.com/docs?x=1", "https://example.com/a/../b"):
        with pytest.raises(references.ReferenceError):
            references.add_record("Bad", "web", url)
    record = add_web("HTTPS://EXAMPLE.COM:443/docs/")
    assert record["source"] == {"url": "https://example.com/docs/"}


def test_web_read_enforces_origin_prefix_and_public_dns(registry, monkeypatch):
    record = add_web()
    for url in ("https://other.com/docs/a", "https://example.com/other",
                "https://example.com/docs-evil"):
        with pytest.raises(references.ReferenceError) as outside:
            references.read_content(record["id"], url=url)
        assert outside.value.status == 403

    def private_dns(host, port):
        raise references.ReferenceError("web destination resolves to a non-public address", 403)

    monkeypatch.setattr(references, "_public_host", private_dns)
    with pytest.raises(references.ReferenceError) as ssrf:
        references.read_content(record["id"], url="https://example.com/docs/a")
    assert ssrf.value.status == 403


def test_web_redirects_are_revalidated_and_html_becomes_inert_text(registry, monkeypatch):
    record = add_web()
    session = install_session(
        monkeypatch,
        FakeResponse(status=302, headers={"Location": "/docs/next"}),
        FakeResponse(b"<html><style>x</style><body><h1>Title</h1>"
                     b"<script>alert(1)</script><p>Safe text</p></body></html>",
                     content_type="text/html"),
    )
    result = references.read_content(record["id"], url="https://example.com/docs/start")
    assert result["content"] == "Title\nSafe text"
    assert "script" not in result["content"]
    assert result["source"] == "https://example.com/docs/next"
    assert session.trust_env is False
    assert session.cookies.cleared is True
    for _, kwargs in session.calls:
        assert kwargs["allow_redirects"] is False
        assert kwargs["stream"] is True
        assert "Authorization" not in kwargs["headers"]
        assert "Cookie" not in kwargs["headers"]

    outside = install_session(
        monkeypatch, FakeResponse(status=302,
                                  headers={"Location": "https://example.com/private"}))
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], url="https://example.com/docs/start")
    assert outside.responses == []


def test_web_stream_size_content_type_and_image_rules(registry, monkeypatch):
    record = add_web()
    install_session(monkeypatch, FakeResponse(chunks=[b"x" * 65536] * 20))
    with pytest.raises(references.ReferenceError) as oversized:
        references.read_content(record["id"], url="https://example.com/docs/large")
    assert oversized.value.status == 413

    install_session(monkeypatch, FakeResponse(b"<svg onload=alert(1)>",
                                              content_type="image/svg+xml"))
    with pytest.raises(references.ReferenceError) as active:
        references.read_image(record["id"], url="https://example.com/docs/x.svg")
    assert active.value.status == 415

    install_session(monkeypatch, FakeResponse(b"png-data", content_type="image/png"))
    image = references.read_image(record["id"], url="https://example.com/docs/x.png")
    assert image["content"] == b"png-data"
    assert image["media_type"] == "image/png"


def test_web_pdf_is_extracted_within_the_granted_origin(registry, monkeypatch):
    record = add_web()

    class _Page:
        def extract_text(self):
            return "remote PDF text"

    class _Reader:
        is_encrypted = False
        pages = [_Page()]

        def __init__(self, stream):
            pass

    monkeypatch.setattr("pypdf.PdfReader", _Reader)
    session = install_session(
        monkeypatch,
        FakeResponse(b"%PDF-1.4\nremote", content_type="application/pdf"),
    )
    result = references.read_content(
        record["id"], url="https://example.com/docs/guide.pdf")

    assert result["content"] == "remote PDF text"
    assert result["source"] == "https://example.com/docs/guide.pdf"
    assert "application/pdf" in session.calls[0][1]["headers"]["Accept"]


def test_github_add_pins_explicit_ref_and_reads_only_pinned_blob(registry, monkeypatch):
    session = install_session(
        monkeypatch,
        commit_response(),
        tree_response([{"path": "guide.txt", "mode": "100644", "type": "blob",
                        "sha": "b" * 40, "size": 11}]),
        blob_response(b"hello repo\n"),
    )
    record = add_github()
    assert record["source"] == {"owner": "octo", "repo": "docs", "ref": "main",
                                "commit": "a" * 40}
    result = references.read_content(record["id"], "guide.txt")
    assert result["content"] == "hello repo\n"
    assert "/blob/" + "a" * 40 + "/guide.txt" in result["source"]
    assert "/commits/main" in session.calls[0][0]
    assert "/git/trees/" + "a" * 40 in session.calls[1][0]
    assert "/git/blobs/" + "b" * 40 in session.calls[2][0]
    assert all("main" not in url for url, _ in session.calls[1:])
    assert all(call[1]["allow_redirects"] is False for call in session.calls)


def test_github_requires_explicit_ref_and_full_commit(registry, monkeypatch):
    with pytest.raises(references.ReferenceError):
        references.add_record("Repo", "github", "octo/docs")
    install_session(monkeypatch, commit_response("short"))
    with pytest.raises(references.ReferenceError) as invalid:
        add_github()
    assert invalid.value.status == 502


@pytest.mark.parametrize("entries,truncated", [
    ([{"path": "link", "mode": "120000", "type": "blob", "sha": "b" * 40}], False),
    ([{"path": "module", "mode": "160000", "type": "commit", "sha": "b" * 40}], False),
    ([{"path": "guide.txt", "mode": "100644", "type": "blob", "sha": "b" * 40}], True),
])
def test_github_rejects_symlinks_submodules_and_truncated_trees(
        registry, monkeypatch, entries, truncated):
    install_session(monkeypatch, commit_response(), tree_response(entries, truncated))
    record = add_github()
    with pytest.raises(references.ReferenceError):
        references.list_content(record["id"])


def test_github_rejects_oversized_blob_without_reading_it(registry, monkeypatch):
    session = install_session(
        monkeypatch, commit_response(),
        tree_response([{"path": "huge.txt", "mode": "100644", "type": "blob",
                        "sha": "b" * 40, "size": references.MAX_FILE_BYTES + 1}]),
    )
    record = add_github()
    with pytest.raises(references.ReferenceError) as oversized:
        references.read_content(record["id"], "huge.txt")
    assert oversized.value.status == 413
    assert len(session.calls) == 2


def test_remote_reads_do_not_spawn_or_mutate_active_workspace(registry, monkeypatch):
    workspace = registry / "workspace"
    workspace.mkdir()
    before = set(workspace.iterdir())

    def forbidden(*args, **kwargs):
        raise AssertionError("subprocess use is forbidden")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    record = add_web()
    install_session(monkeypatch, FakeResponse(b"safe docs"))
    result = references.read_content(record["id"], active_workspace=workspace)
    assert result["content"] == "safe docs"
    assert set(workspace.iterdir()) == before


def test_unknown_remote_suggestion_performs_no_network(registry, monkeypatch):
    def network_forbidden():
        raise AssertionError("suggestions must not fetch")

    monkeypatch.setattr(references.requests, "Session", network_forbidden)
    suggestions = references.suggest_references("Read https://github.com/octo/new-repo")
    assert suggestions == [{"action": "add", "type": "github", "name": "octo/new-repo",
                            "source": {"owner": "octo", "repo": "new-repo"},
                            "reason": "not_registered"}]


def test_crawl_checks_robots_and_refusal_never_fetches_target(registry, monkeypatch):
    record = add_web()
    session = install_session(
        monkeypatch,
        FakeResponse(b"User-agent: *\nDisallow: /docs", content_type="text/plain"),
    )
    references.clear_crawl_consent_handler()
    with pytest.raises(references.ReferenceError, match="human consent"):
        references.crawl_content(record["id"])
    assert [call[0] for call in session.calls] == ["https://example.com/robots.txt"]

    session = install_session(
        monkeypatch, FakeResponse(b"User-agent: *\nDisallow: /docs"))
    token = references.set_crawl_consent_handler(lambda request: False)
    try:
        with pytest.raises(references.ReferenceError, match="declined"):
            references.crawl_content(record["id"])
        assert [call[0] for call in session.calls] == ["https://example.com/robots.txt"]
    finally:
        references.clear_crawl_consent_handler(token)


def test_crawl_user_may_proceed_despite_robots_disallow(registry, monkeypatch):
    record = add_web()
    session = install_session(
        monkeypatch,
        FakeResponse(b"User-agent: *\nDisallow: /docs", content_type="text/plain"),
        FakeResponse(
            b'<html><body>Start <a href="/docs/next">Next</a>'
            b'<a href="/outside">Outside</a>'
            b'<a href="https://other.com/docs/other">Other origin</a></body></html>',
            content_type="text/html"),
        FakeResponse(b"<html><body>Child text</body></html>", content_type="text/html"),
    )
    requests = []

    def approve(request):
        requests.append(request)
        return True

    token = references.set_crawl_consent_handler(approve)
    try:
        result = references.crawl_content(record["id"], max_pages=10, max_depth=2)
    finally:
        references.clear_crawl_consent_handler(token)

    assert [call[0] for call in session.calls] == [
        "https://example.com/robots.txt",
        "https://example.com/docs",
        "https://example.com/docs/next",
    ]
    assert result["robots"]["allowed"] is False
    assert "Disallow: /docs" in requests[0]["robots"]["content"]
    assert [page["content"] for page in result["pages"]] == [
        "Start NextOutsideOther origin", "Child text"]


def test_crawl_missing_robots_still_requires_decision(registry, monkeypatch):
    record = add_web()
    install_session(
        monkeypatch,
        FakeResponse(b"missing", status=404),
        FakeResponse(b"allowed content"),
    )
    requests = []
    token = references.set_crawl_consent_handler(
        lambda request: requests.append(request) or True)
    try:
        result = references.crawl_content(record["id"])
    finally:
        references.clear_crawl_consent_handler(token)
    assert result["robots"]["error"] == "remote reference content not found"
    assert requests[0]["robots"]["allowed"] is None
    assert result["pages"][0]["content"] == "allowed content"


def test_crawl_page_cap_reports_pending_links(registry, monkeypatch):
    record = add_web()
    install_session(
        monkeypatch,
        FakeResponse(b"User-agent: *\nAllow: /"),
        FakeResponse(
            b'<html><body>One <a href="/docs/two">Two</a></body></html>',
            content_type="text/html"),
    )
    token = references.set_crawl_consent_handler(lambda request: True)
    try:
        result = references.crawl_content(record["id"], max_pages=1)
    finally:
        references.clear_crawl_consent_handler(token)
    assert len(result["pages"]) == 1
    assert result["truncated"] is True
