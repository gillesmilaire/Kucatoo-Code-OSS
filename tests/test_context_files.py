"""
Offline tests for the ``context_files`` feature on ``POST /api/query``
(``model_harness/web/routes_query.py``).

Covers:
- ``_validate_context_files`` + route-level validation: >20 files rejected,
  ``../`` traversal rejected, valid workspace-relative paths accepted.
- ``_build_context_block``: injects file contents under
  ``=== Context files ===``, skips binary/non-UTF-8 files, enforces the
  per-file and total size caps.

Route tests use the same fake-harness pattern as test_api_auth.py; the
workspace root is pinned to a tmp_path so nothing escapes.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_api_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes as web_routes
from model_harness.web import routes_query, routes_workspaces
from model_harness.web.routes import register_routes


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

class _FakeHarness:
    """Just enough harness for /api/query validation (no provider mesh)."""

    class config:
        default_model = "fake-model"

    registry: dict = {}
    provider_mesh = None

    def list_models(self):
        return ["fake-model"]


@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Isolated workspace root; module state restored after the test."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    ported_common.set_workspace_root(workspace)
    yield {"ws": workspace, "tmp": tmp_path}
    routes_workspaces._DATA_DIR = prev_data_dir
    ported_common.set_workspace_root(prev_root)


def _drain_stream(agen):
    """Test double for ``web.runtime.stream`` (the SSE bridge).

    The real bridge lazily constructs the production harness on a
    background event loop — that pins ``builtin.WORKSPACE_ROOT`` and opens
    provider meshes. Draining the async generator on a throwaway loop
    keeps the route test fully offline and leak-free.
    """
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        while True:
            try:
                yield loop.run_until_complete(agen.__anext__())
            except StopAsyncIteration:
                break
    finally:
        loop.close()


@pytest.fixture
def app(ws_env, monkeypatch):
    monkeypatch.setattr(web_routes, "get_harness", lambda: _FakeHarness())
    monkeypatch.setattr(routes_query, "stream", _drain_stream)
    flask_app = Flask("test_context_files")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": ws_env["tmp"] / "data",
        "prompts_dir": ws_env["tmp"] / "prompts",
        "responses_dir": ws_env["tmp"] / "responses",
        "log_dir": ws_env["tmp"] / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


# ──────────────────────────────────────────────────────────────────────
# Validation (unit + route level)
# ──────────────────────────────────────────────────────────────────────

class TestValidation:
    def test_valid_paths_accepted(self, ws_env):
        (ws_env["ws"] / "a.txt").write_text("a", encoding="utf-8")
        assert routes_query._validate_context_files(["a.txt"]) is None

    def test_more_than_20_files_rejected(self, ws_env):
        paths = [f"f{i}.txt" for i in range(routes_query.MAX_CONTEXT_FILES + 1)]
        error = routes_query._validate_context_files(paths)
        assert error is not None
        assert "At most" in error

    def test_traversal_rejected(self, ws_env):
        for bad in ("../secret.txt", "..", "a/../../secret.txt"):
            error = routes_query._validate_context_files([bad])
            assert error is not None, bad

    def test_absolute_outside_workspace_rejected(self, ws_env, tmp_path):
        error = routes_query._validate_context_files([str(tmp_path / "x.txt")])
        assert error is not None

    def test_non_list_rejected(self, ws_env):
        assert routes_query._validate_context_files("a.txt") is not None
        assert routes_query._validate_context_files([1, 2]) is not None

    # ── Route level (through POST /api/query) ──

    def test_query_rejects_too_many_context_files(self, client):
        paths = [f"f{i}.txt" for i in range(routes_query.MAX_CONTEXT_FILES + 1)]
        resp = client.post(
            "/api/query", json={"prompt": "hi", "context_files": paths}
        )
        assert resp.status_code == 400
        assert "At most" in resp.get_data(as_text=True)

    def test_query_rejects_traversal_context_file(self, client):
        resp = client.post(
            "/api/query",
            json={"prompt": "hi", "context_files": ["../secret.txt"]},
        )
        assert resp.status_code == 400
        assert "escapes the workspace" in resp.get_data(as_text=True)

    def test_query_accepts_valid_context_files(self, client, ws_env):
        (ws_env["ws"] / "ok.txt").write_text("ctx", encoding="utf-8")
        resp = client.post(
            "/api/query", json={"prompt": "hi", "context_files": ["ok.txt"]}
        )
        # Validation passes; the stream itself fails over to an error event
        # because the fake harness has no provider mesh — but it is a 200
        # SSE response, not a 400 validation rejection.
        assert resp.status_code == 200
        assert resp.mimetype == "text/event-stream"


# ──────────────────────────────────────────────────────────────────────
# _build_context_block
# ──────────────────────────────────────────────────────────────────────

class TestBuildContextBlock:
    def test_includes_file_contents(self, ws_env):
        ws = ws_env["ws"]
        (ws / "one.txt").write_text("first content", encoding="utf-8")
        (ws / "sub").mkdir()
        (ws / "sub" / "two.md").write_text("second content", encoding="utf-8")
        block = routes_query._build_context_block(["one.txt", "sub/two.md"])
        assert block.startswith("=== Context files ===")
        assert "one.txt:\nfirst content" in block
        assert "sub/two.md:\nsecond content" in block

    def test_skips_binary_files(self, ws_env):
        ws = ws_env["ws"]
        (ws / "bin.dat").write_bytes(b"\x00\x01\x02binary")
        (ws / "text.txt").write_text("kept", encoding="utf-8")
        block = routes_query._build_context_block(["bin.dat", "text.txt"])
        assert "bin.dat" not in block
        assert "text.txt:\nkept" in block

    def test_skips_non_utf8_files(self, ws_env):
        ws = ws_env["ws"]
        (ws / "latin.txt").write_bytes("café".encode("latin-1"))
        block = routes_query._build_context_block(["latin.txt"])
        assert block == ""

    def test_skips_missing_files(self, ws_env):
        (ws_env["ws"] / "real.txt").write_text("here", encoding="utf-8")
        block = routes_query._build_context_block(["nope.txt", "real.txt"])
        assert "nope.txt" not in block
        assert "real.txt:\nhere" in block

    def test_per_file_size_cap(self, ws_env):
        ws = ws_env["ws"]
        big = "x" * (routes_query.MAX_CONTEXT_FILE_CHARS + 5000)
        (ws / "big.txt").write_text(big, encoding="utf-8")
        block = routes_query._build_context_block(["big.txt"])
        assert "truncated" in block
        # Kept content is capped at MAX_CONTEXT_FILE_CHARS plus marker.
        kept = block.split("big.txt:\n", 1)[1]
        assert kept.startswith("x" * 100)
        assert len(kept) < routes_query.MAX_CONTEXT_FILE_CHARS + 200

    def test_total_size_cap(self, ws_env):
        ws = ws_env["ws"]
        # Each file is under the per-file cap; together they blow past the
        # 200 KB total budget.
        chunk = "y" * (60 * 1024)
        names = []
        for i in range(5):
            name = f"chunk{i}.txt"
            (ws / name).write_text(chunk, encoding="utf-8")
            names.append(name)
        block = routes_query._build_context_block(names)
        included = [n for n in names if f"{n}:" in block]
        # 200 KB / 60 KB = 3 full files at most.
        assert 0 < len(included) <= 3
        assert len(included) < len(names)

    def test_empty_when_nothing_readable(self, ws_env):
        assert routes_query._build_context_block(["nope.txt"]) == ""


# ──────────────────────────────────────────────────────────────────────
# SSE_HEADERS must not carry hop-by-hop headers (regression: waitress 3.x
# raises "Connection is a hop-by-hop header" on /api/query → 500).
# ──────────────────────────────────────────────────────────────────────

def test_sse_headers_have_no_hop_by_hop_headers():
    from model_harness.web.streaming import SSE_HEADERS
    hop_by_hop = {"Connection", "Keep-Alive", "Proxy-Authenticate",
                  "Proxy-Authorization", "TE", "Trailer",
                  "Transfer-Encoding", "Upgrade"}
    assert not (set(SSE_HEADERS) & hop_by_hop), SSE_HEADERS
