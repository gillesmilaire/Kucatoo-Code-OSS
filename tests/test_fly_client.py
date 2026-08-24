"""
Offline tests for the ported Fly.io REST client
(``model_harness/web/fly_client.py``, hosting plan §8).

No network: ``requests.Session`` is replaced with a fake that records every
call and returns scripted responses. Covers the ported lifecycle surface
(apps/volumes/machines/IP/certs) plus the tier-lifecycle additions:
``set_machine_memory`` and ``extend_volume`` (§3), ``suspend_app`` /
``resume_app`` (§4) and ``list_apps`` (GraphQL).
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import fly_client


class FakeResponse:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.content = (
            json.dumps(payload).encode() if payload is not None else b"")

    def json(self):
        return self._payload


class FakeSession:
    """Records (method, url, json, params); returns scripted replies.

    Replies pop from the queue; the LAST reply repeats forever, so a
    single-scripted reply serves any number of calls.
    """

    def __init__(self, replies=None):
        self.calls = []
        self.replies = list(replies or [])
        self.headers = {}

    def request(self, method, url, json=None, params=None, timeout=30):
        self.calls.append({"method": method, "url": url,
                           "json": json, "params": params})
        if not self.replies:
            return FakeResponse(200, {})
        if len(self.replies) == 1:
            return self.replies[0]
        return self.replies.pop(0)

    def post(self, url, json=None, timeout=30):
        return self.request("POST", url, json=json, timeout=timeout)


@pytest.fixture
def pair(monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(fly_client.requests, "Session", lambda: session)
    return fly_client.FlyClient("tok-test", org="myorg"), session


def _call(calls, method, url):
    return next(c for c in calls
                if c["method"] == method and c["url"] == url)


# ── low level ──────────────────────────────────────────────────────────

def test_request_raises_fly_api_error_on_http_error(pair):
    client, session = pair
    session.replies.append(FakeResponse(500, None, "boom"))
    with pytest.raises(fly_client.FlyAPIError) as excinfo:
        client.create_app("x")
    assert excinfo.value.status == 500
    assert "boom" in excinfo.value.body


def test_request_204_returns_empty_dict(pair):
    client, session = pair
    session.replies.append(FakeResponse(204))
    assert client.delete_app("x") == {}


# ── apps / machines / volumes shapes ──────────────────────────────────

def test_create_app_uses_graphql_with_subdomains(pair):
    client, session = pair
    client.create_app("kucatoo-a")
    create_calls = [c for c in session.calls
                    if c["method"] == "POST" and c["url"] == client.GRAPHQL
                    and "createApp" in c["json"]["query"]]
    assert create_calls, "createApp GraphQL mutation not called"
    inp = create_calls[0]["json"]["variables"]["input"]
    assert inp["name"] == "kucatoo-a"
    assert inp["enableSubdomains"] is True
    assert inp["machines"] is True
    assert inp["organizationId"] == "myorg"  # falls back to the slug when unknown


def test_create_volume_and_extend(pair):
    client, session = pair
    client.create_volume("kucatoo-a", "fra", 2)
    call = _call(session.calls, "POST", f"{client.API_BASE}/apps/kucatoo-a/volumes")
    assert call["json"] == {"name": "data", "region": "fra", "size_gb": 2}
    client.extend_volume("kucatoo-a", "vol_1", 5)
    call = _call(session.calls, "PUT", f"{client.API_BASE}/apps/kucatoo-a/volumes/vol_1")
    assert call["json"] == {"size_gb": 5}


def test_create_machine_config_and_body(pair):
    client, session = pair
    cfg = fly_client.FlyClient.build_machine_config(
        image="kucatoo-code:slim", volume_id="vol_1", memory_mb=512)
    assert cfg["guest"] == {"cpu_kind": "shared", "cpus": 1, "memory_mb": 512}
    assert cfg["image"] == "kucatoo-code:slim"
    assert cfg["mounts"] == [{"volume": "vol_1", "path": "/data"}]
    assert cfg["services"][0]["min_machines_running"] == 0
    assert cfg["services"][0]["internal_port"] == 8080
    client.create_machine("kucatoo-a", cfg, region="fra", name="m1")
    call = _call(session.calls, "POST", f"{client.API_BASE}/apps/kucatoo-a/machines")
    assert call["json"] == {"config": cfg, "region": "fra", "name": "m1"}


def test_set_machine_memory_sends_partial_guest_config(pair):
    client, session = pair
    client.set_machine_memory("kucatoo-a", "mid_1", 1024)
    call = _call(session.calls, "POST",
                 f"{client.API_BASE}/apps/kucatoo-a/machines/mid_1")
    assert call["json"] == {"config": {
        "guest": {"cpu_kind": "shared", "cpus": 1, "memory_mb": 1024}}}


def test_suspend_and_resume_app(pair):
    client, session = pair
    client.suspend_app("kucatoo-a")
    assert _call(session.calls, "POST",
                 f"{client.API_BASE}/apps/kucatoo-a/suspend")
    client.resume_app("kucatoo-a")
    assert _call(session.calls, "POST",
                 f"{client.API_BASE}/apps/kucatoo-a/resume")


def test_delete_machine_forces(pair):
    client, session = pair
    client.delete_machine("kucatoo-a", "mid_1")
    call = _call(session.calls, "DELETE",
                 f"{client.API_BASE}/apps/kucatoo-a/machines/mid_1")
    assert call["params"] == {"force": "true"}


def test_get_app_404_returns_none(pair):
    client, session = pair
    session.replies.append(FakeResponse(404, None, "not found"))
    assert client.get_app("kucatoo-nope") is None


# ── list_apps (GraphQL) ───────────────────────────────────────────────

def test_list_apps_parses_graphql(pair):
    client, session = pair
    session.replies.append(FakeResponse(200, {
        "data": {"apps": {"nodes": [
            {"name": "kucatoo-code", "status": "deployed",
             "currentRelease": {"createdAt": "2026-08-06T12:07:52Z"}},
            {"name": "kucatoo-client-a", "status": "suspended",
             "currentRelease": None},
        ]}}}))
    apps = client.list_apps()
    assert [a["name"] for a in apps] == ["kucatoo-code", "kucatoo-client-a"]
    assert apps[0]["latest_deploy"] == "2026-08-06T12:07:52Z"
    assert apps[1]["latest_deploy"] is None


def test_list_apps_fails_open_to_empty(pair):
    client, session = pair
    session.replies.append(FakeResponse(400, None, "no"))
    assert client.list_apps() == []
