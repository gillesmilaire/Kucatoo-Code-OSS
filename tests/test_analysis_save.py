"""
POST /api/analysis/save — companion-file analysis persistence

Covers:
  - Empty/missing analysis -> 400 {"ok": false, ...}.
  - Full payload -> 200 with four files on disk under
    ``<active workspace>/docs/analysis/``, all sharing one sortable
    ``<stamp>_<slug>`` base name.
  - Partial payload (no trace) -> only present files are written.
  - ANALYSIS_DIR env var overrides the destination (absolute, and relative
    to the workspace).
  - No workspace active AND no override -> falls back to responses_dir.
  - Response shape: {ok, base, files: {kind: filename}, paths: {kind: path}}.

No LLM involved. OFFLINE.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_analysis_save.py -v
"""

from __future__ import annotations

import pytest
from flask import Flask

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_trace, routes_workspaces
from model_harness.web.routes import register_routes


def _build_app(tmp_path, workspace) -> Flask:
    app = Flask("test_analysis_save")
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
def ws_env(monkeypatch, tmp_path):
    """Isolated workspace root + data dir; module state restored after.

    Pins the active workspace to ``tmp_path/ws`` so analysis files land in a
    known, isolated ``tmp_path/ws/docs/analysis`` directory. Mirrors the
    pattern in ``tests/test_files_routes.py``.
    """
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.delenv("ANALYSIS_DIR", raising=False)

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    ported_common.set_workspace_root(workspace)
    yield {"ws": workspace, "data_dir": data_dir, "tmp": tmp_path}
    routes_workspaces._DATA_DIR = prev_data_dir
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    return _build_app(ws_env["tmp"], ws_env["ws"])


@pytest.fixture
def client(app):
    yield app.test_client()


def _analysis_dir(ws_env) -> "object":
    """Where save_analysis() is expected to write for this fixture."""
    return ws_env["ws"] / "docs" / "analysis"


def test_empty_analysis_rejected(client):
    resp = client.post(
        "/api/analysis/save",
        json={"prompt": "p", "response": "r", "trace": "t", "analysis": ""},
    )
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["ok"] is False
    assert data["error"]


def test_missing_analysis_rejected(client):
    resp = client.post("/api/analysis/save", json={"prompt": "p"})
    assert resp.status_code == 400
    assert resp.get_json()["ok"] is False


def test_full_payload_writes_four_companion_files(client, ws_env):
    resp = client.post(
        "/api/analysis/save",
        json={
            "prompt": "Summarize the run",
            "response": "All steps succeeded.",
            "trace": "[thought] reading file\n[tool] write_file",
            "analysis": "## assistant\n\nThe agent behaved correctly.",
            "name": "My Analysis",
        },
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["base"].endswith("_My_Analysis")
    assert set(data["files"]) == {"prompt", "response", "trace", "analysis"}

    target_dir = _analysis_dir(ws_env)
    for kind, filename in data["files"].items():
        path = target_dir / filename
        assert path.is_file(), f"{kind} file missing: {filename}"
        assert filename.startswith(data["base"]), "companion base mismatch"

    assert (target_dir / data["files"]["prompt"]).read_text(encoding="utf-8") == \
        "Summarize the run"
    assert (target_dir / data["files"]["response"]).read_text(encoding="utf-8") == \
        "All steps succeeded."
    assert (target_dir / data["files"]["trace"]).read_text(encoding="utf-8") == \
        "[thought] reading file\n[tool] write_file"
    assert (target_dir / data["files"]["analysis"]).read_text(encoding="utf-8") == \
        "## assistant\n\nThe agent behaved correctly."


def test_partial_payload_skips_empty_companions(client, ws_env):
    resp = client.post(
        "/api/analysis/save",
        json={
            "prompt": "Only prompt and analysis",
            "analysis": "Short verdict.",
        },
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert set(data["files"]) == {"prompt", "analysis"}

    target_dir = _analysis_dir(ws_env)
    assert not list(target_dir.glob(data["base"] + ".response.txt"))
    assert not list(target_dir.glob(data["base"] + ".trace.txt"))
    assert (target_dir / data["files"]["prompt"]).is_file()
    assert (target_dir / data["files"]["analysis"]).is_file()


def test_analysis_only_default_slug(client, ws_env):
    resp = client.post("/api/analysis/save", json={"analysis": "Verdict."})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["base"].endswith("_analysis")
    assert set(data["files"]) == {"analysis"}
    target_dir = _analysis_dir(ws_env)
    path = target_dir / data["files"]["analysis"]
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == "Verdict."


def test_writes_under_workspace_docs_analysis_not_responses(client, ws_env):
    """Regression guard: the destination is docs/analysis, not the legacy
    responses dir (the original behaviour the user asked to change)."""
    client.post("/api/analysis/save", json={"analysis": "x"})
    responses_dir = ws_env["data_dir"].parent / "responses"
    assert _analysis_dir(ws_env).is_dir()
    # Nothing should have been written under the responses dir.
    assert not responses_dir.exists() or not any(responses_dir.iterdir())


def test_analysis_dir_env_override_absolute(monkeypatch, ws_env, client):
    """ANALYSIS_DIR as an absolute path relocates the destination entirely."""
    alt = ws_env["tmp"] / "alt-analyses"
    monkeypatch.setenv("ANALYSIS_DIR", str(alt))
    resp = client.post("/api/analysis/save", json={"analysis": "elsewhere"})
    assert resp.status_code == 200
    files = list(alt.glob("*.analysis.md"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == "elsewhere"
    # The workspace's docs/analysis must NOT have been used.
    assert not _analysis_dir(ws_env).exists()


def test_analysis_dir_env_override_relative_to_workspace(monkeypatch, ws_env, client):
    """A relative ANALYSIS_DIR resolves against the active workspace."""
    monkeypatch.setenv("ANALYSIS_DIR", "reports/analyses")
    resp = client.post("/api/analysis/save", json={"analysis": "rel"})
    assert resp.status_code == 200
    expected = ws_env["ws"] / "reports" / "analyses"
    files = list(expected.glob("*.analysis.md"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == "rel"


def test_falls_back_to_responses_dir_when_workspace_unresolvable(monkeypatch, tmp_path):
    """The legacy responses dir is the last-resort fallback, used only when
    the active workspace cannot be resolved (get_workspace_root raises) and
    no ANALYSIS_DIR override is set. In normal operation get_workspace_root()
    always falls back to cwd, so this path is reached only on failure."""
    responses_dir = tmp_path / "responses"
    monkeypatch.delenv("ANALYSIS_DIR", raising=False)

    # Force get_workspace_root() to fail so the helper reaches fallback #3.
    real_gw = ported_common.get_workspace_root

    def _boom():
        raise RuntimeError("workspace unavailable")

    monkeypatch.setattr(ported_common, "get_workspace_root", _boom)
    try:
        app = Flask("test_analysis_save_fallback")
        app.secret_key = "test"
        app.config["STORAGE_PATHS"] = {
            "data_dir": tmp_path / "data",
            "responses_dir": responses_dir,
            "log_dir": tmp_path / "logs",
        }
        register_routes(app)
        client = app.test_client()
        resp = client.post("/api/analysis/save", json={"analysis": "legacy"})
        assert resp.status_code == 200
        assert routes_trace._analysis_save_dir() == responses_dir
        files = list(responses_dir.glob("*.analysis.md"))
        assert len(files) == 1
        assert files[0].read_text(encoding="utf-8") == "legacy"
    finally:
        # routes_trace._analysis_save_dir captured the patched function at
        # call time via a local import, so restoring here is enough.
        ported_common.get_workspace_root = real_gw  # type: ignore[assignment]
