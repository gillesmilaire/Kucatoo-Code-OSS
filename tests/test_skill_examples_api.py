"""
Offline tests for the skill-examples routes
(``model_harness/web/routes_skill_examples.py``).

Mirrors tests/test_tool_examples_api.py:
- ``GET /api/skills/examples`` — lazy seeding of
  ``<workspace>/example-payloads/``, seed never overwriting user edits,
  malformed example files surfaced as warnings.
- ``POST /api/skills/examples/reset`` — directory regenerated to defaults.
- Drift guard: every bundled example's ``args`` (the skill params) match the
  live skill registry's SkillParameter list.

Everything runs against throwaway tmp_path dirs; WORKSPACE_DIR/DATA_DIR
env vars are overridden per-test so nothing leaks into the real workspace.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_workspaces.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.skills.catalog import register_builtin_skills
from model_harness.skills.registry import SkillRegistry
from model_harness.tools.ported import common as ported_common
from model_harness.web.routes import register_routes
from model_harness.web.routes_skill_examples import (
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
    monkeypatch.setenv("EXAMPLES_DIR", str(tmp_path / "examples"))

    prev_root = ported_common.WORKSPACE_ROOT
    ported_common.set_workspace_root(root)
    yield {"root": root, "data_dir": data_dir}
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    flask_app = Flask("test_skill_examples")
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
    return Path(os.environ["EXAMPLES_DIR"]) / EXAMPLES_DIR_NAME.split("/")[-1]


# ──────────────────────────────────────────────────────────────────────
# GET /api/skills/examples
# ──────────────────────────────────────────────────────────────────────

class TestGetExamples:
    def test_get_does_not_seed_workspace(self, client, ws_env):
        """2026-08-15 policy: GET serves the bundled defaults from memory
        and never writes the workspace — page-load auto-seeding polluted
        every workspace the console touched."""
        resp = client.get("/api/skills/examples")
        assert resp.status_code == 200
        payload = resp.get_json()
        assert payload["seeded"] is False
        assert payload["examples"], "defaults served from memory"
        examples_dir = Path(os.environ["EXAMPLES_DIR"]) / EXAMPLES_DIR_NAME.split("/")[-1]
        assert not examples_dir.exists(), "GET must not create the directory"

    def test_serving_preserves_user_edits(self, client, ws_env):
        """After an explicit Reset seeds the directory, user edits to the
        example files are served (and never overwritten)."""
        client.post("/api/skills/examples/reset")
        examples_dir = Path(os.environ["EXAMPLES_DIR"]) / EXAMPLES_DIR_NAME.split("/")[-1]
        first = sorted(examples_dir.glob("*.json"))[0]
        first.write_text(
            json.dumps({"args": {"edited": True}, "note": "mine"}),
            encoding="utf-8",
        )
        resp = client.get("/api/skills/examples")
        payload = resp.get_json()
        assert payload["examples"][first.stem]["args"] == {"edited": True}

    def test_malformed_example_warns_and_is_skipped(self, client, ws_env):
        client.post("/api/skills/examples/reset")  # seed (explicit)
        (_examples_dir(ws_env) / "broken.json").write_text("{not json", encoding="utf-8")
        data = client.get("/api/skills/examples").get_json()
        assert "broken.json" in " ".join(data["warnings"])
        assert "broken" not in data["examples"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/skills/examples/reset
# ──────────────────────────────────────────────────────────────────────

class TestResetExamples:
    def test_reset_restores_defaults(self, client, ws_env):
        client.post("/api/skills/examples/reset")  # seed (explicit)
        directory = _examples_dir(ws_env)
        (directory / "sample.csv").write_text("user edit\n", encoding="utf-8")
        (directory / "summarizer.json").unlink()

        resp = client.post("/api/skills/examples/reset")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["reset"] is True
        assert (directory / "sample.csv").read_text(encoding="utf-8") == FIXTURES["sample.csv"]
        assert (directory / "summarizer.json").is_file()
        assert set(data["examples"]) == set(DEFAULT_EXAMPLES)

    def test_reset_works_when_directory_missing(self, client, ws_env):
        resp = client.post("/api/skills/examples/reset")
        assert resp.status_code == 200
        assert _examples_dir(ws_env).is_dir()


# ──────────────────────────────────────────────────────────────────────
# Drift guard: examples must match the live skill registry
# ──────────────────────────────────────────────────────────────────────

class TestExamplesMatchRegistry:
    def test_example_args_match_skill_parameters(self, tmp_path):
        registry = SkillRegistry(tmp_path / "skills.db")
        register_builtin_skills(registry, persist=False)
        for skill_id, example in DEFAULT_EXAMPLES.items():
            skill = registry.get(skill_id)
            assert skill is not None, f"example for unregistered skill: {skill_id}"
            params = {p.name for p in skill.parameters}
            required = {p.name for p in skill.parameters if p.required}
            arg_keys = set(example["args"])
            assert arg_keys <= params, (
                f"{skill_id}: example args {sorted(arg_keys - params)} "
                f"not in parameters {sorted(params)}"
            )
            missing = required - arg_keys
            assert not missing, (
                f"{skill_id}: example omits required params {sorted(missing)}"
            )
