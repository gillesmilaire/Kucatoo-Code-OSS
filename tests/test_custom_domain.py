"""Custom (business) domain endpoints — offline tests.

Covers: tier gate (Plus/Pro), domain validation + blocked suffixes, duplicate
409, set → verify (cert configured) transitions, and remove. The fly client is
stubbed; no network.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from flask import Flask, g

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clerk_admin
from model_harness.web import clients as clients_store
from model_harness.web import routes_fly
from model_harness.web.routes import register_routes


class _StubFly:
    def __init__(self):
        self.calls = []

    def add_certificate(self, name, hostname):
        self.calls.append(("add", name, hostname))
        return {"hostname": hostname, "configured": False}

    def get_certificate(self, name, hostname):
        return {"hostname": hostname, "configured": True}

    def delete_certificate(self, name, hostname):
        self.calls.append(("del", name, hostname))
        return {}


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    from model_harness.web import auth as web_auth
    flask_app = Flask("test_domain")
    flask_app.secret_key = "t"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data", "prompts_dir": tmp_path / "p",
        "responses_dir": tmp_path / "r", "log_dir": tmp_path / "l",
    }
    web_auth.init_auth(flask_app)
    register_routes(flask_app)
    return flask_app


def _seed(clerk="user_domain", tier="plus", email="d@example.com", app_name="kucatoo-k-abc123"):
    clients_store.upsert_from_subscription(
        stripe_customer_id=f"cus_{clerk}", email=email,
        clerk_user_id=clerk, status="active")
    clients_store.update_client_deployment(
        f"cus_{clerk}", tier=tier, fly_app=app_name)


def _call(app, view, *, clerk="user_domain", method="GET", body=None):
    kwargs = {"method": method}
    if body is not None:
        kwargs["data"] = json.dumps(body)
        kwargs["content_type"] = "application/json"
    with app.test_request_context("/api/settings/domain", **kwargs):
        g.clerk_user_id = clerk
        return app.view_functions[view]()


def test_set_domain_tier_gate_and_store(app, monkeypatch):
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: _StubFly())
    _seed(tier="basic")
    resp = _call(app, "settings.api_settings_domain_set", method="POST",
                 body={"domain": "app.you.com"})
    assert resp[1] == 403  # basic not allowed
    _seed(clerk="user_plus", tier="plus", email="plus@example.com")
    resp = _call(app, "settings.api_settings_domain_set", method="POST",
                 body={"domain": "app.you.com"}, clerk="user_plus")
    assert resp[0].status_code == 200
    row = clients_store.find_client("user_plus")
    assert row["custom_domain"] == "app.you.com"
    assert row["custom_domain_status"] == "pending_cert"


def test_domain_validation(app):
    _seed()
    cases = ["", "https://x.com/", "app.you.com:8080", "bad_domain", "-bad.com",
             "app.kucatoo.ai", "kucatoo.ai", "x.fly.dev"]
    for bad in cases:
        resp = _call(app, "settings.api_settings_domain_set", method="POST",
                     body={"domain": bad})
        assert resp[1] == 400, f"expected reject for {bad!r}"


def test_domain_duplicate_409(app):
    _seed(clerk="a", email="a@example.com")
    _seed(clerk="b", email="b@example.com")
    _call(app, "settings.api_settings_domain_set", method="POST",
          body={"domain": "app.you.com"}, clerk="a")
    resp = _call(app, "settings.api_settings_domain_set", method="POST",
                 body={"domain": "app.you.com"}, clerk="b")
    assert resp[1] == 409


def test_verify_marks_active(app, monkeypatch):
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: _StubFly())
    _seed()
    _call(app, "settings.api_settings_domain_set", method="POST",
          body={"domain": "app.you.com"})
    resp = _call(app, "settings.api_settings_domain_verify", method="POST")
    assert resp[0].get_json()["status"] == "active"
    assert clients_store.find_client("user_domain")["custom_domain_status"] == "active"


def test_delete_clears_domain(app, monkeypatch):
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: _StubFly())
    _seed()
    _call(app, "settings.api_settings_domain_set", method="POST",
          body={"domain": "app.you.com"})
    resp = _call(app, "settings.api_settings_domain_delete", method="DELETE")
    assert resp[0].status_code == 200
    row = clients_store.find_client("user_domain")
    assert row["custom_domain"] is None
    assert row["custom_domain_status"] == "none"


def test_set_domain_adds_clerk_origin(app, monkeypatch):
    monkeypatch.setattr(routes_fly, "_fly_client", lambda: _StubFly())
    calls = []
    monkeypatch.setattr(clerk_admin, "add_allowed_origin",
                        lambda d: calls.append(d) or (True, ""))
    _seed()
    _call(app, "settings.api_settings_domain_set", method="POST",
          body={"domain": "app.you.com"})
    assert calls == ["app.you.com"]


def test_clerk_add_origin_appends(app, monkeypatch):
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"allowed_origins": ["https://a.com"]}

    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(("get", url))
        return Resp()

    def fake_patch(url, json=None, headers=None, timeout=None):
        calls.append(("patch", url, json))
        return Resp()

    monkeypatch.setattr(clerk_admin.requests, "get", fake_get)
    monkeypatch.setattr(clerk_admin.requests, "patch", fake_patch)
    ok, _ = clerk_admin.add_allowed_origin("app.you.com")
    assert ok is True
    assert ("patch", "https://api.clerk.com/v1/instance",
            {"allowed_origins": ["https://a.com", "https://app.you.com"]}) in calls


def test_clerk_add_origin_fails_open_without_key(app, monkeypatch):
    monkeypatch.delenv("CLERK_SECRET_KEY", raising=False)
    ok, msg = clerk_admin.add_allowed_origin("app.you.com")
    assert ok is False
    assert "CLERK_SECRET_KEY" in msg
