"""
Offline tests for the fly.io client-VM routes
(``model_harness/web/routes_fly.py``).

Covers:
- ``GET /api/fly/apps`` — JSON parsing (preferred), text-table fallback,
  CLI-missing and CLI-error fail-open behaviour.
- ``POST /api/fly/provision`` — name normalization/validation, prefix
  enforcement, step sequence (apps create → volumes create → background
  deploy), idempotent "already exists" handling, step-failure reporting.
- ``GET /api/fly/provision-status/<name>`` — shape and process reaping.
- ``POST /api/fly/destroy`` — prefix guard, own-app guard, confirm guard,
  happy path (``apps destroy <app> --yes``).
- Guests are blocked (403), the default friction-free setup works.

No real flyctl invocations: the subprocess runner is monkeypatched.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_sites_routes.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import auth as web_auth
from model_harness.web import clients as clients_store
from model_harness.web import routes_fly
from model_harness.web.routes import register_routes

SAMPLE_JSON = (
    '[{"Name": "kucatoo-code", "Status": "deployed", "CurrentRelease": '
    '{"CreatedAt": "2026-08-06T12:07:52Z"}}, '
    '{"Name": "kucatoo-client-a", "Status": "deployed", "CurrentRelease": null}]'
)

SAMPLE_TEXT = (
    " NAME            │ OWNER    │ STATUS   │ LATEST DEPLOY    \n"
    " kucatoo-code    │ personal │ deployed │ Aug 6 2026 12:07 \n"
    " kucatoo-client-a│ personal │ deployed │                  \n"
)


@pytest.fixture
def calls():
    """Recorded flyctl invocations + a queue of scripted (rc, out) replies."""
    record = {"args": [], "replies": []}

    def runner(args, timeout=30):
        record["args"].append(list(args))
        if record["replies"]:
            return record["replies"].pop(0)
        return 0, "ok"

    record["runner"] = runner
    return record


@pytest.fixture
def app(monkeypatch, tmp_path, calls):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    # Point flyctl at a real file so the CLI is "available".
    monkeypatch.setenv("FLYCTL_PATH", sys.executable)
    # The Basic tier's price (resolve_tier gate); billing itself stays off
    # (no STRIPE_SECRET_KEY — the dev .env may set it), so the subscription
    # gate is skipped.
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_basic")
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    # Force the flyctl fallback path — REST-path tests set the token
    # explicitly and stub the client.
    monkeypatch.delenv("FLY_API_TOKEN", raising=False)
    monkeypatch.setattr(routes_fly, "_run_flyctl", calls["runner"])
    flask_app = Flask("test_fly")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    web_auth.init_auth(flask_app)
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


class _FakeProc:
    """Popen stand-in: poll() returns the scripted exit codes in order,
    then keeps returning the last one (None = still running)."""

    def __init__(self, codes):
        self._codes = list(codes)
        self._last = None

    def poll(self):
        if self._codes:
            self._last = self._codes.pop(0)
        return self._last


def _fake_popen(codes):
    def popen(name, image_tag, log_file):
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("deploying\nline2\n", encoding="utf-8")
        proc = _FakeProc(codes)
        return proc
    return popen


# ──────────────────────────────────────────────────────────────────────
# GET /api/fly/apps
# ──────────────────────────────────────────────────────────────────────

class TestListApps:
    def test_json_parsing(self, client, calls):
        calls["replies"].append((0, SAMPLE_JSON))
        data = client.get("/api/fly/apps").get_json()
        assert data["ok"] is True
        assert data["cli"] == "available"
        assert calls["args"] == [["apps", "list", "--json"]]
        by_name = {a["name"]: a for a in data["apps"]}
        assert by_name["kucatoo-code"]["status"] == "deployed"
        assert by_name["kucatoo-code"]["latest_deploy"] == "2026-08-06T12:07:52Z"
        assert by_name["kucatoo-code"]["created_at"] is None
        assert by_name["kucatoo-client-a"]["latest_deploy"] is None

    def test_text_fallback(self, client, calls):
        calls["replies"].extend([(1, "unknown flag: --json"), (0, SAMPLE_TEXT)])
        data = client.get("/api/fly/apps").get_json()
        assert data["ok"] is True
        assert calls["args"] == [["apps", "list", "--json"], ["apps", "list"]]
        apps = {a["name"]: a for a in data["apps"]}
        assert apps["kucatoo-code"]["status"] == "deployed"
        assert apps["kucatoo-code"]["latest_deploy"] == "Aug 6 2026 12:07"
        assert apps["kucatoo-client-a"]["latest_deploy"] is None

    def test_cli_missing(self, client, monkeypatch):
        monkeypatch.setenv("FLYCTL_PATH", "/nonexistent/flyctl.exe")
        data = client.get("/api/fly/apps").get_json()
        assert data == {"ok": True, "apps": [], "cli": "missing"}

    def test_cli_error_fails_open(self, client, calls):
        calls["replies"].extend([(1, "x"), (1, "boom")])
        resp = client.get("/api/fly/apps")
        assert resp.status_code == 500
        data = resp.get_json()
        assert data["ok"] is False
        assert "boom" in data["error"]


# ──────────────────────────────────────────────────────────────────────
# POST /api/fly/provision
# ──────────────────────────────────────────────────────────────────────

class TestProvision:
    def test_bad_name_rejected(self, client):
        resp = client.post("/api/fly/provision", json={"name": "!!!"})
        assert resp.status_code == 400

    def test_prefix_enforced(self, client):
        resp = client.post("/api/fly/provision", json={"name": "other-app"})
        assert resp.status_code == 400
        assert "kucatoo-" in resp.get_json()["error"]

    def test_happy_path_step_sequence(self, client, calls, monkeypatch):
        monkeypatch.setattr(routes_fly, "_popen_deploy", _fake_popen([0]))
        resp = client.post("/api/fly/provision",
                           json={"name": "Kucatoo-Client-Acme",
                                 "tier": "basic", "volume_gb": 2})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["name"] == "kucatoo-client-acme"
        assert data["deploy"] == "started"
        assert data["tier"] == "basic"
        assert calls["args"] == [
            ["apps", "create", "kucatoo-client-acme"],
            ["volumes", "create", "data", "--size", "2",
             "-a", "kucatoo-client-acme", "-r", "fra", "--yes"],
        ]
        # Status endpoint reaps the finished process; the best-effort memory
        # resize runs on completion (512 MB for Basic).
        status = client.get(
            "/api/fly/provision-status/kucatoo-client-acme").get_json()
        assert status["ok"] is True
        assert status["deploy"] == "done"
        assert status["log_tail"] == ["deploying", "line2"]
        assert status["memory_note"] == "memory set to 512 MB"
        assert calls["args"][-1][:2] == ["machines", "update"]

    def test_already_exists_is_idempotent(self, client, calls, monkeypatch):
        monkeypatch.setattr(routes_fly, "_popen_deploy", _fake_popen([None, 1]))
        calls["replies"].extend([
            (1, "Error app already exists"),
            (1, "volume already exists"),
        ])
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-a",
                                 "tier": "basic", "volume_gb": 1})
        data = resp.get_json()
        assert data["ok"] is True
        assert any("already exists" in n for n in data["notes"])
        # Still running (first poll returns None).
        status = client.get("/api/fly/provision-status/kucatoo-client-a")
        assert status.get_json()["deploy"] == "running"
        # Second poll: exit code 1 → failed, log tail included.
        status = client.get("/api/fly/provision-status/kucatoo-client-a")
        assert status.get_json()["deploy"] == "failed"

    def test_step_failure_reported(self, client, calls):
        calls["replies"].append((1, "org limit reached"))
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-x",
                                 "tier": "basic", "volume_gb": 1})
        assert resp.status_code == 500
        data = resp.get_json()
        assert data["ok"] is False
        assert "create app" in data["error"]
        assert "org limit reached" in data["error"]

    def test_bad_tier_or_volume_rejected(self, client, calls):
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-x", "tier": "mega"})
        assert resp.status_code == 400
        assert "unknown tier" in resp.get_json()["error"]
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-x",
                                 "tier": "basic", "volume_gb": 9})
        assert resp.status_code == 400
        assert "not offered" in resp.get_json()["error"]
        assert calls["args"] == []  # nothing touched fly.io

    def test_status_unknown_name_404(self, client):
        resp = client.get("/api/fly/provision-status/kucatoo-nope")
        assert resp.status_code == 404


# ──────────────────────────────────────────────────────────────────────
# POST /api/fly/destroy
# ──────────────────────────────────────────────────────────────────────

class TestDestroy:
    def test_wrong_prefix_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "other-app", "confirm": "other-app"})
        assert resp.status_code == 400
        assert calls["args"] == []

    def test_own_app_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "kucatoo-code", "confirm": "kucatoo-code"})
        assert resp.status_code == 400
        assert "operator" in resp.get_json()["error"]
        assert calls["args"] == []

    def test_confirm_mismatch_rejected(self, client, calls):
        resp = client.post("/api/fly/destroy",
                           json={"app": "kucatoo-client-a", "confirm": "nope"})
        assert resp.status_code == 400
        assert calls["args"] == []

    def test_happy_path(self, client, calls):
        resp = client.post(
            "/api/fly/destroy",
            json={"app": "kucatoo-client-a", "confirm": "kucatoo-client-a"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert calls["args"] == [["apps", "destroy", "kucatoo-client-a", "--yes"]]


# ──────────────────────────────────────────────────────────────────────
# REST client path (FLY_API_TOKEN set → ported fly_client, plan §8)
# ──────────────────────────────────────────────────────────────────────

class _StubFly:
    """Stand-in FlyClient: records calls, returns canned resource ids."""

    def __init__(self):
        self.calls = []
        self.volume_id = "vol_1"
        self.machine_id = "mid_1"

    def create_app(self, name, region="fra"):
        self.calls.append(("create_app", name, region))
        return {}

    def create_volume(self, name, region, size_gb, name_="data"):
        self.calls.append(("create_volume", name, region, size_gb))
        return {"id": self.volume_id}

    def list_volumes(self, name):
        self.calls.append(("list_volumes", name))
        return [{"id": self.volume_id, "name": "data"}]

    def create_machine(self, name, config, region=None, name_=None):
        self.calls.append(("create_machine", name, config, region))
        return {"id": self.machine_id}

    def wait_for_state(self, name, mid, state="started", timeout=60,
                       instance_id=None):
        self.calls.append(("wait", name, mid, state))
        return {}

    def allocate_shared_ipv4(self, name):
        self.calls.append(("ip", name))
        return {}

    def add_certificate(self, name, hostname):
        self.calls.append(("cert", name, hostname))
        return {}

    def create_release(self, name, image, memory_mb, region):
        self.calls.append(("release", name, image, memory_mb, region))
        return {"version": 1}

    def list_machines(self, name):
        self.calls.append(("list_machines", name))
        return [{"id": self.machine_id}]

    def delete_machine(self, name, mid, force=True):
        self.calls.append(("delete_machine", name, mid, force))
        return {}

    def delete_volume(self, name, vid):
        self.calls.append(("delete_volume", name, vid))
        return {}

    def delete_app(self, name):
        self.calls.append(("delete_app", name))
        return {}

    def list_apps(self):
        self.calls.append(("list_apps",))
        return [{"name": "kucatoo-client-a", "status": "deployed",
                 "latest_deploy": None, "created_at": None}]


class TestRestPath:
    def test_provision_rest(self, client, monkeypatch):
        stub = _StubFly()
        monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
        monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-a",
                                 "tier": "basic", "volume_gb": 2,
                                 "subdomain": "acme"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["deploy"] == "done"
        assert data["tier"] == "basic"
        kinds = [c[0] for c in stub.calls]
        assert kinds == ["create_app", "create_volume", "create_machine",
                         "wait", "ip", "release", "cert"]
        _, _, config, _ = stub.calls[2]
        assert config["image"].startswith("registry.fly.io/kucatoo-code:slim")
        assert config["guest"]["memory_mb"] == 512
        assert config["mounts"][0]["path"] == "/data"
        # Shape persisted + audited (clients.db lives in the fixture tmp dir).
        events = clients_store.list_deployment_events()
        assert events and events[0]["event_type"] == "provision"
        assert "basic" in events[0]["detail"]
        # Status endpoint reports the settled state.
        status = client.get(
            "/api/fly/provision-status/kucatoo-client-a").get_json()
        assert status["ok"] is True
        assert status["deploy"] == "done"

    def test_provision_rest_requires_valid_tier(self, client, monkeypatch):
        stub = _StubFly()
        monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
        resp = client.post("/api/fly/provision",
                           json={"name": "kucatoo-client-a", "tier": "mega"})
        assert resp.status_code == 400
        assert stub.calls == []  # nothing touched fly.io

    def test_destroy_rest(self, client, monkeypatch):
        stub = _StubFly()
        monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
        resp = client.post("/api/fly/destroy",
                           json={"app": "kucatoo-client-a",
                                 "confirm": "kucatoo-client-a"})
        data = resp.get_json()
        assert resp.status_code == 200
        assert data["ok"] is True
        kinds = [c[0] for c in stub.calls]
        assert kinds == ["list_machines", "delete_machine",
                         "list_volumes", "delete_volume", "delete_app"]

    def test_list_apps_rest(self, client, monkeypatch):
        stub = _StubFly()
        monkeypatch.setattr(routes_fly, "_fly_client", lambda: stub)
        data = client.get("/api/fly/apps").get_json()
        assert data["ok"] is True
        assert data["cli"] == "rest"
        assert data["apps"][0]["name"] == "kucatoo-client-a"


# ──────────────────────────────────────────────────────────────────────
# Auth: guests blocked, friction-free default works
# ──────────────────────────────────────────────────────────────────────

class TestAuth:
    def test_guest_blocked(self, monkeypatch, tmp_path):
        from model_harness.web import auth as web_auth
        from model_harness.web import guests as web_guests

        monkeypatch.setenv("API_TOKEN", "owner-token-xyz")
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("FLYCTL_PATH", "/nonexistent/flyctl.exe")
        web_guests.set_db_path(tmp_path / "data")
        flask_app = Flask("test_fly_guest")
        flask_app.secret_key = "test"
        flask_app.config["STORAGE_PATHS"] = {
            "data_dir": tmp_path / "data",
            "prompts_dir": tmp_path / "prompts",
            "responses_dir": tmp_path / "responses",
            "log_dir": tmp_path / "logs",
        }
        web_auth.init_auth(flask_app)
        register_routes(flask_app)
        c = flask_app.test_client()
        record = web_guests.create()
        resp = c.get("/api/fly/apps",
                     headers={"Authorization": f"Bearer {record['token']}"})
        assert resp.status_code == 403
        assert resp.get_json()["error"] == "guest_forbidden"

    def test_default_unauthenticated_works(self, client):
        # conftest forces CLERK_REQUIRE_SIGNIN=false: no token needed.
        resp = client.get("/api/fly/apps")
        assert resp.status_code == 200
