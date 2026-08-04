"""
Offline tests for the tool-examples routes
(``model_harness/web/routes_tool_examples.py``).

Covers:
- ``GET /api/tools/examples`` — lazy seeding of ``<workspace>/Tools-Examples/``
  (fixtures + per-tool JSON examples), seed never overwriting user edits,
  malformed example files surfaced as warnings.
- ``POST /api/tools/examples/reset`` — directory regenerated to defaults.
- Drift guard: every bundled example's ``args`` keys match the live
  registered tool's JSON-schema parameters.

Everything runs against throwaway tmp_path dirs; WORKSPACE_DIR/DATA_DIR
env vars are overridden per-test so nothing leaks into the real workspace.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_workspaces.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.tools.system import ToolSystem
from model_harness.web.routes import register_routes
from model_harness.web.routes_tool_examples import (
    DEFAULT_EXAMPLES,
    EXAMPLES_DIR_NAME,
    FIXTURES,
)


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
    flask_app = Flask("test_tool_examples")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": ws_env["data_dir"],
        "prompts_dir": ws_env["data_dir"] / "prompts",
        "responses_dir": ws_env["data_dir"] / "responses",
        "log_dir": ws_env["data_dir"] / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


def _examples_dir(ws_env):
    return ws_env["root"].resolve() / EXAMPLES_DIR_NAME


# ──────────────────────────────────────────────────────────────────────
# GET /api/tools/examples
# ──────────────────────────────────────────────────────────────────────

class TestGetExamples:
    def test_first_get_seeds_directory(self, client, ws_env):
        resp = client.get("/api/tools/examples")
        assert resp.status_code == 200
        data = resp.get_json()

        directory = _examples_dir(ws_env)
        assert directory.is_dir()
        assert directory.is_relative_to(ws_env["root"].resolve())
        # Fixtures and every bundled example were written.
        for filename in FIXTURES:
            assert (directory / filename).is_file(), filename
        for tool_name in DEFAULT_EXAMPLES:
            assert (directory / f"{tool_name}.json").is_file(), tool_name

        assert data["dir"] == EXAMPLES_DIR_NAME
        assert set(data["examples"]) == set(DEFAULT_EXAMPLES)
        for entry in data["examples"].values():
            assert isinstance(entry["args"], dict)
            assert isinstance(entry["note"], str)
        assert data["warnings"] == []

    def test_seed_preserves_user_edits(self, client, ws_env):
        client.get("/api/tools/examples")  # seed
        sample = _examples_dir(ws_env) / "sample.txt"
        sample.write_text("user edit\n", encoding="utf-8")
        example_file = _examples_dir(ws_env) / "read_file.json"
        example_file.write_text(
            json.dumps({"args": {"filepath": "custom.txt"}, "note": "mine"}),
            encoding="utf-8",
        )

        data = client.get("/api/tools/examples").get_json()
        assert sample.read_text(encoding="utf-8") == "user edit\n"
        assert data["examples"]["read_file"]["note"] == "mine"
        assert data["examples"]["read_file"]["args"] == {"filepath": "custom.txt"}

    def test_user_added_example_is_served(self, client, ws_env):
        client.get("/api/tools/examples")  # seed
        (_examples_dir(ws_env) / "my_tool.json").write_text(
            json.dumps({"args": {"x": 1}, "note": "custom"}), encoding="utf-8"
        )
        data = client.get("/api/tools/examples").get_json()
        assert data["examples"]["my_tool"] == {"args": {"x": 1}, "note": "custom"}

    def test_malformed_example_warns_and_is_skipped(self, client, ws_env):
        client.get("/api/tools/examples")  # seed
        (_examples_dir(ws_env) / "broken.json").write_text("{not json", encoding="utf-8")
        (_examples_dir(ws_env) / "noargs.json").write_text(
            json.dumps({"note": "missing args"}), encoding="utf-8"
        )
        data = client.get("/api/tools/examples").get_json()
        warned = " ".join(data["warnings"])
        assert "broken.json" in warned
        assert "noargs.json" in warned
        assert "broken" not in data["examples"]
        assert "noargs" not in data["examples"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/tools/examples/reset
# ──────────────────────────────────────────────────────────────────────

class TestResetExamples:
    def test_reset_restores_defaults(self, client, ws_env):
        client.get("/api/tools/examples")  # seed
        directory = _examples_dir(ws_env)
        # User edits: change a fixture, delete an example, add a custom file.
        (directory / "sample.txt").write_text("user edit\n", encoding="utf-8")
        (directory / "read_file.json").unlink()
        (directory / "custom.json").write_text(
            json.dumps({"args": {}, "note": "keep?"}), encoding="utf-8"
        )

        resp = client.post("/api/tools/examples/reset")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["reset"] is True

        # Defaults restored verbatim; the custom file is gone.
        assert (directory / "sample.txt").read_text(encoding="utf-8") == FIXTURES["sample.txt"]
        assert (directory / "read_file.json").is_file()
        assert not (directory / "custom.json").exists()
        assert set(data["examples"]) == set(DEFAULT_EXAMPLES)

    def test_reset_works_when_directory_missing(self, client, ws_env):
        resp = client.post("/api/tools/examples/reset")
        assert resp.status_code == 200
        assert _examples_dir(ws_env).is_dir()


# ──────────────────────────────────────────────────────────────────────
# Drift guard: examples must match the live tool registry
# ──────────────────────────────────────────────────────────────────────

class TestExamplesMatchRegistry:
    def test_example_args_match_tool_parameters(self, tmp_path):
        ts = ToolSystem(workspace_root=tmp_path)
        for tool_name, example in DEFAULT_EXAMPLES.items():
            tool = ts.get_tool(tool_name)
            assert tool is not None, f"example for unregistered tool: {tool_name}"
            params = set(tool.spec.parameters)
            required = set(tool.spec.required)
            arg_keys = set(example["args"])
            assert arg_keys <= params, (
                f"{tool_name}: example args {sorted(arg_keys - params)} "
                f"not in signature {sorted(params)}"
            )
            missing = required - arg_keys
            assert not missing, (
                f"{tool_name}: example omits required args {sorted(missing)}"
            )
