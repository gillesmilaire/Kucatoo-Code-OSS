"""
Offline tests for the guest-token store and sandbox scoping.

Covers:
- guests.py store: create/lookup/expiry/revoke/quota accounting.
- Workspace sandbox: the contextvar override confines tools to the guest dir
  and cannot escape; builtin tools honor it too.
- Guest issuance routes (owner or token role) with usage listing.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.ported import common as ported_common
from model_harness.web import guests as web_guests
from model_harness.web import auth as web_auth
from model_harness.web.routes import register_routes

TOKEN = "test-token-abc123"


@pytest.fixture
def store(tmp_path):
    web_guests.set_db_path(tmp_path / "data")
    yield tmp_path / "data"
    web_guests.set_db_path(None)


class TestGuestStore:
    def test_create_and_lookup(self, store):
        record = web_guests.create("demo", days=1, max_queries=3, max_tokens=1000)
        assert record["label"] == "demo"
        assert record["max_queries"] == 3
        found = web_guests.lookup(record["token"])
        assert found is not None
        assert found["token"] == record["token"]

    def test_lookup_unknown_is_none(self, store):
        assert web_guests.lookup("nope") is None
        assert web_guests.lookup("") is None

    def test_revoke(self, store):
        record = web_guests.create()
        assert web_guests.revoke(record["token"]) is True
        assert web_guests.lookup(record["token"]) is None
        assert web_guests.revoke(record["token"]) is False

    def test_expired_not_returned(self, store):
        record = web_guests.create(days=0)
        assert web_guests.lookup(record["token"]) is None
        assert web_guests.lookup(record["token"], include_invalid=True) is not None

    def test_quota_accounting(self, store):
        record = web_guests.create(max_queries=2, max_tokens=100)
        assert web_guests.within_quota(record) is True
        web_guests.record_query(record["token"])
        web_guests.record_query(record["token"])
        web_guests.record_tokens(record["token"], 150)
        updated = web_guests.lookup(record["token"])
        assert updated["queries_used"] == 2
        assert updated["tokens_used"] == 150
        assert web_guests.within_quota(updated) is False

    def test_usage_summary(self, store):
        record = web_guests.create("sam", max_queries=5, max_tokens=5000)
        web_guests.record_query(record["token"])
        web_guests.record_tokens(record["token"], 250)
        usage = web_guests.usage(record["token"])
        assert usage["label"] == "sam"
        assert usage["queries_used"] == 1
        assert usage["tokens_used"] == 250
        assert web_guests.usage("unknown") is None

    def test_list_all_with_status(self, store):
        a = web_guests.create("a")
        b = web_guests.create("b", days=0)
        listing = web_guests.list_all()
        assert len(listing) == 2
        by_label = {g["label"]: g for g in listing}
        assert by_label["a"]["expired"] is False
        assert by_label["b"]["expired"] is True


class TestSandbox:
    def test_scoped_root_overrides_global(self, tmp_path):
        guest_dir = tmp_path / "guests" / "abc123"
        guest_dir.mkdir(parents=True)
        ported_common.set_scoped_root(guest_dir)
        try:
            assert ported_common.get_workspace_root() == guest_dir.resolve()
        finally:
            ported_common.set_scoped_root(None)
        assert ported_common.get_workspace_root() != guest_dir.resolve()

    def test_resolve_confined_to_guest_dir(self, tmp_path):
        guest_dir = tmp_path / "guests" / "abc123"
        guest_dir.mkdir(parents=True)
        (guest_dir / "hello.txt").write_text("hi", encoding="utf-8")
        ported_common.set_scoped_root(guest_dir)
        try:
            resolved = ported_common.resolve_path("hello.txt", "test")
            assert str(resolved).startswith(str(guest_dir.resolve()))
            with pytest.raises(PathTraversalError):
                ported_common.resolve_path("../outside.txt", "test")
        finally:
            ported_common.set_scoped_root(None)

    def test_builtin_honors_scope(self, tmp_path):
        from model_harness.tools import builtin

        guest_dir = tmp_path / "guests" / "abc123"
        guest_dir.mkdir(parents=True)
        ported_common.set_scoped_root(guest_dir)
        try:
            assert builtin._get_workspace_root() == guest_dir.resolve()
        finally:
            ported_common.set_scoped_root(None)


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("API_TOKEN", TOKEN)
    app = Flask("test_guest_tokens")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    app.config["DATA_DIR_PATH"] = tmp_path / "data"
    web_guests.set_db_path(tmp_path / "data")
    web_auth.init_auth(app)
    register_routes(app)
    return app


class TestIssuance:
    def test_create_allows_token_role(self, tmp_path, monkeypatch):
        app = _app(tmp_path, monkeypatch)
        resp = app.test_client().post(
            "/api/guests", json={"label": "x"},
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200

    def test_create_requires_auth(self, tmp_path, monkeypatch):
        app = _app(tmp_path, monkeypatch)
        resp = app.test_client().post("/api/guests", json={"label": "x"})
        assert resp.status_code == 401

    def test_create_and_list_and_revoke(self, tmp_path, monkeypatch):
        app = _app(tmp_path, monkeypatch)
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["user"] = {"email": "owner@example.com"}
        resp = client.post("/api/guests", json={
            "label": "demo", "days": 1, "max_queries": 3, "max_tokens": 1000})
        assert resp.status_code == 200
        data = resp.get_json()
        token = data["guest"]["token"]
        assert "/?token=" in data["link"]

        listing = client.get("/api/guests").get_json()["guests"]
        assert len(listing) == 1
        assert listing[0]["label"] == "demo"

        resp = client.post(f"/api/guests/{token}/revoke")
        assert resp.get_json()["revoked"] is True
        assert web_guests.lookup(token) is None

    def test_guest_cannot_create(self, tmp_path, monkeypatch):
        app = _app(tmp_path, monkeypatch)
        record = web_guests.create()
        resp = app.test_client().post(
            "/api/guests", json={"label": "nested"},
            headers={"Authorization": f"Bearer {record['token']}"})
        assert resp.status_code == 403

    def test_scoped_root_cleared_after_request(self, tmp_path, monkeypatch):
        app = _app(tmp_path, monkeypatch)
        record = web_guests.create()
        resp = app.test_client().get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {record['token']}"})
        assert resp.status_code == 200
        assert ported_common._SCOPED_ROOT.get() is None
