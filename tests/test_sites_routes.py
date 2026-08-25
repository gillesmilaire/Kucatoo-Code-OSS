"""
Offline tests for the Sites routes (``model_harness/web/routes_sites.py``).

Covers:
- ``GET /api/sites`` — merged registry view (group parsing, stage detection).
- Registry discipline: unknown/missing site names rejected on every route.
- Self-protection: start/stop on the Kucatoo-Code entry are refused.
- ``POST /api/sites/worktree`` and ``/api/sites/promote`` against a real
  tmp git repo (registry monkeypatched at it): worktree creation, 409 on
  existing, promote tags dev HEAD and points the prod worktree at the tag.
- ``GET /api/sites/log`` for a missing log (empty lines).
- ``POST /api/sites/backup`` with an injected runner (no real robocopy).

No network, no real servers started; git operations run in tmp_path.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_workspaces.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import routes_sites
from model_harness.web.routes import register_routes

SELF = routes_sites.SELF_SITE


@pytest.fixture
def registry(monkeypatch, tmp_path):
    """Fake sites registry: one real git site in tmp_path + the self entry."""
    root = tmp_path / "Sites" / "Test-Group" / "Test-Site"
    dev = root / "dev"
    dev.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(dev)], check=True)
    (dev / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(dev), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(dev), "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-q", "-m", "init"], check=True)

    entries = [
        {"name": "Test-Site", "path": str(dev), "category": "", "description": "",
         "port": None, "command": "start.bat"},
        {"name": SELF, "path": str(dev), "category": "", "description": "",
         "port": 59999, "command": "start.bat"},
    ]
    monkeypatch.setattr(
        routes_sites.projects_mod, "load_projects", lambda: entries)
    return {"dev": dev, "entries": entries}


@pytest.fixture
def app(registry, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    flask_app = Flask("test_sites")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(flask_app)

    # The sites routes are operator-only; the test app has no auth stack, so
    # simulate the operator (API-token) identity for every request.
    from flask import g as _g

    @flask_app.before_request
    def _simulate_operator():
        _g.user_role = "token"
        _g.auth_via = "token"

    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


# ──────────────────────────────────────────────────────────────────────
# GET /api/sites
# ──────────────────────────────────────────────────────────────────────

class TestListSites:
    def test_merged_view(self, client, registry):
        data = client.get("/api/sites").get_json()
        assert data["ok"] is True
        site = next(s for s in data["sites"] if s["name"] == "Test-Site")
        assert site["group"] == "Test-Group"
        assert site["exists"] is True
        assert site["running"] is False
        assert site["stages"] == ["dev"]
        assert site["prod_ref"] == ""
        self_entry = next(s for s in data["sites"] if s["name"] == SELF)
        assert self_entry["self"] is True


# ──────────────────────────────────────────────────────────────────────
# Registry discipline + self-protection
# ──────────────────────────────────────────────────────────────────────

class TestGuards:
    @pytest.mark.parametrize("url", [
        "/api/sites/start", "/api/sites/stop",
        "/api/sites/worktree", "/api/sites/promote",
    ])
    def test_unknown_site_rejected(self, client, url):
        resp = client.post(url, json={"name": "nope", "stage": "beta", "tag": "v1"})
        assert resp.status_code == 404

    @pytest.mark.parametrize("url", ["/api/sites/start", "/api/sites/stop"])
    def test_self_protected(self, client, url):
        resp = client.post(url, json={"name": SELF})
        assert resp.status_code == 400
        assert "manages itself" in resp.get_json()["error"]

    def test_worktree_stage_validated(self, client):
        resp = client.post("/api/sites/worktree",
                           json={"name": "Test-Site", "stage": "gamma"})
        assert resp.status_code == 400

    def test_promote_requires_tag(self, client):
        resp = client.post("/api/sites/promote", json={"name": "Test-Site"})
        assert resp.status_code == 400

    def test_promote_rejects_bad_tag(self, client):
        resp = client.post("/api/sites/promote",
                           json={"name": "Test-Site", "tag": "bad tag!"})
        assert resp.status_code == 400


# ──────────────────────────────────────────────────────────────────────
# Worktree + promote (real git in tmp_path)
# ──────────────────────────────────────────────────────────────────────

class TestStaging:
    def test_worktree_create_and_conflict(self, client, registry):
        resp = client.post("/api/sites/worktree",
                           json={"name": "Test-Site", "stage": "beta"})
        assert resp.status_code == 200
        assert (registry["dev"].parent / "beta").is_dir()

        resp = client.post("/api/sites/worktree",
                           json={"name": "Test-Site", "stage": "beta"})
        assert resp.status_code == 409

        data = client.get("/api/sites").get_json()
        site = next(s for s in data["sites"] if s["name"] == "Test-Site")
        assert "beta" in site["stages"]

    def test_promote_tags_and_points_prod(self, client, registry):
        resp = client.post("/api/sites/promote",
                           json={"name": "Test-Site", "tag": "v1.0.0"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["prod_ref"] == "v1.0.0"
        assert (registry["dev"].parent / "prod").is_dir()

        # Tag conflict on re-promote.
        resp = client.post("/api/sites/promote",
                           json={"name": "Test-Site", "tag": "v1.0.0"})
        assert resp.status_code == 409

        # Tags endpoint lists it.
        tags = client.get("/api/sites/tags?name=Test-Site").get_json()
        assert tags["tags"] == ["v1.0.0"]

        # A second promote moves the existing prod worktree.
        (registry["dev"] / "app.py").write_text("print('v2')\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(registry["dev"]), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(registry["dev"]),
                        "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "v2"], check=True)
        resp = client.post("/api/sites/promote",
                           json={"name": "Test-Site", "tag": "v2.0.0"})
        assert resp.status_code == 200
        assert resp.get_json()["prod_ref"] == "v2.0.0"


# ──────────────────────────────────────────────────────────────────────
# Log + backup
# ──────────────────────────────────────────────────────────────────────

class TestLogAndBackup:
    def test_log_empty_when_missing(self, client):
        data = client.get("/api/sites/log?name=Test-Site").get_json()
        assert data["ok"] is True
        assert data["lines"] == []

    def test_log_unknown_site(self, client):
        resp = client.get("/api/sites/log?name=nope")
        assert resp.status_code == 404

    def test_backup_endpoint_ok(self, client, monkeypatch):
        monkeypatch.setattr(
            routes_sites, "_run_backup",
            lambda jobs: [{"job": label, "rc": 1, "ok": True, "tail": "t"}
                          for label, _src in jobs])
        resp = client.post("/api/sites/backup", json={"names": ["Test-Site"]})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert [j["job"] for j in data["jobs"]] == ["Test-Site"]

    def test_backup_requires_selection(self, client):
        resp = client.post("/api/sites/backup", json={})
        assert resp.status_code == 400
        resp = client.post("/api/sites/backup", json={"names": []})
        assert resp.status_code == 400

    def test_backup_unknown_site_rejected(self, client):
        resp = client.post("/api/sites/backup", json={"names": ["nope"]})
        assert resp.status_code == 404

    def test_backup_endpoint_failure_500(self, client, monkeypatch):
        monkeypatch.setattr(
            routes_sites, "_run_backup",
            lambda jobs: [{"job": "Test-Site", "rc": 16, "ok": False, "tail": "boom"}])
        resp = client.post("/api/sites/backup", json={"names": ["Test-Site"]})
        assert resp.status_code == 500
        assert resp.get_json()["ok"] is False

    def test_run_backup_rc_semantics(self, monkeypatch, tmp_path):
        # _run_backup writes its log under DATA_DIR — keep it in tmp.
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        # Map backup roots into tmp so dest derivation is exercised safely.
        src_root = tmp_path / "Sites"
        dst_root = tmp_path / "Backups"
        monkeypatch.setattr(
            routes_sites, "_BACKUP_ROOTS", ((src_root, dst_root),))
        stage_root = src_root / "Test-Group" / "Test-Site"
        stage_root.mkdir(parents=True)

        captured = []

        class Good:
            returncode = 1   # robocopy: files copied — a success variant
            stdout = "summary\n"

        class Bad:
            returncode = 16  # robocopy: serious error
            stdout = ""

        def good_runner(cmd, **k):
            captured.append(cmd)
            return Good()

        results = routes_sites._run_backup(
            [("Test-Site", stage_root)], runner=good_runner)
        assert len(results) == 1
        assert results[0]["ok"] is True
        # robocopy mirrors the stage root into the matching backup tree.
        assert captured[0][2] == str(dst_root / "Test-Group" / "Test-Site")

        results = routes_sites._run_backup(
            [("Test-Site", stage_root)], runner=lambda *a, **k: Bad())
        assert not results[0]["ok"]

    def test_backup_dest_fallback_for_unrooted_site(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            routes_sites, "_BACKUP_ROOTS",
            ((tmp_path / "Sites", tmp_path / "Backups"),))
        stray = tmp_path / "elsewhere" / "Stray-Site"
        assert routes_sites._backup_dest(stray) == (
            tmp_path / "Backups" / "misc" / "Stray-Site")
