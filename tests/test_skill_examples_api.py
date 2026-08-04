"""
Offline tests for the skill-examples routes
(``model_harness/web/routes_skill_examples.py``).

Mirrors tests/test_tool_examples_api.py:
- ``GET /api/skills/examples`` — lazy seeding of
  ``<workspace>/Skills-Examples/``, seed never overwriting user edits,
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
    return ws_env["root"].resolve() / EXAMPLES_DIR_NAME


# ──────────────────────────────────────────────────────────────────────
# GET /api/skills/examples
# ──────────────────────────────────────────────────────────────────────

class TestGetExamples:
    def test_first_get_seeds_directory(self, client, ws_env):
        resp = client.get("/api/skills/examples")
        assert resp.status_code == 200
        data = resp.get_json()

        directory = _examples_dir(ws_env)
        assert directory.is_dir()
        assert directory.is_relative_to(ws_env["root"].resolve())
        for filename in FIXTURES:
            assert (directory / filename).is_file(), filename
        for skill_id in DEFAULT_EXAMPLES:
            assert (directory / f"{skill_id}.json").is_file(), skill_id

        assert data["dir"] == EXAMPLES_DIR_NAME
        assert set(data["examples"]) == set(DEFAULT_EXAMPLES)
        for entry in data["examples"].values():
            assert isinstance(entry["args"], dict)
            assert isinstance(entry["note"], str)
        assert data["warnings"] == []

    def test_seed_preserves_user_edits(self, client, ws_env):
        client.get("/api/skills/examples")  # seed
        example_file = _examples_dir(ws_env) / "summarizer.json"
        example_file.write_text(
            json.dumps({"args": {"text": "custom"}, "note": "mine"}),
            encoding="utf-8",
        )
        data = client.get("/api/skills/examples").get_json()
        assert data["examples"]["summarizer"]["note"] == "mine"
        assert data["examples"]["summarizer"]["args"] == {"text": "custom"}

    def test_malformed_example_warns_and_is_skipped(self, client, ws_env):
        client.get("/api/skills/examples")  # seed
        (_examples_dir(ws_env) / "broken.json").write_text("{not json", encoding="utf-8")
        data = client.get("/api/skills/examples").get_json()
        assert "broken.json" in " ".join(data["warnings"])
        assert "broken" not in data["examples"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/skills/examples/reset
# ──────────────────────────────────────────────────────────────────────

class TestResetExamples:
    def test_reset_restores_defaults(self, client, ws_env):
        client.get("/api/skills/examples")  # seed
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
