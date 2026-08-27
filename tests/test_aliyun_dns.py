"""
Offline tests for the Alibaba Cloud DNS client (aliyun_dns.py).

Covers: configuration gating, the RPC signature (verified against the official
aliyun-python-sdk-core algorithm), and create/delete fail-open behavior with a
stubbed requests.get.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import aliyun_dns


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("ALIBABA_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("ALIBABA_ACCESS_KEY_SECRET", raising=False)
    monkeypatch.delenv("FLY_APP_DOMAIN", raising=False)


def test_configured_requires_all(monkeypatch):
    assert aliyun_dns.configured() is False
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_ID", "k")
    assert aliyun_dns.configured() is False
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_SECRET", "s")
    assert aliyun_dns.configured() is False
    monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")
    assert aliyun_dns.configured() is True


def test_sign_matches_official_sdk():
    # The canonical Alibaba RPC example (testid/testsecret), verified against
    # aliyun-python-sdk-core's rpc_signature_composer.
    params = {
        "AccessKeyId": "testid",
        "Action": "DescribeRegions",
        "Format": "XML",
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": "3ee8c1b8-83d3-44af-a94f-4e0ad82fd6cf",
        "SignatureVersion": "1.0",
        "Timestamp": "2016-02-23T12:46:24Z",
        "Version": "2014-05-26",
    }
    assert aliyun_dns._sign(params, "testsecret") == \
        "OLeaidS1JvxuMvnyHOwuJ+uX5qY="


def test_create_unconfigured_returns_none():
    assert aliyun_dns.create_subdomain_record("k-abc", "kucatoo-k-abc") is None


def test_create_returns_record_id(monkeypatch):
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_SECRET", "s")
    monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")

    class _Resp:
        status_code = 200

        def json(self):
            return {"RecordId": "12345", "RequestId": "r"}

    monkeypatch.setattr(aliyun_dns.requests, "get", lambda *a, **kw: _Resp())
    assert aliyun_dns.create_subdomain_record("k-abc", "kucatoo-k-abc") == "12345"


def test_delete_unconfigured_returns_false():
    assert aliyun_dns.delete_record("12345") is False


def test_add_record_generic_types(monkeypatch):
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_SECRET", "s")
    monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")

    class _Resp:
        status_code = 200

        def json(self):
            return {"RecordId": "abc123", "RequestId": "r"}

    monkeypatch.setattr(aliyun_dns.requests, "get", lambda *a, **kw: _Resp())
    assert aliyun_dns.add_record("kucatoo.ai", "_fly-ownership.client-1",
                                 "TXT", "app-token") == "abc123"
    assert aliyun_dns.add_record("kucatoo.ai", "_acme-challenge.client-1",
                                 "CNAME", "client-1.kucatoo.ai.tok.flydns.net") \
        == "abc123"


def test_add_record_unconfigured_returns_none():
    assert aliyun_dns.add_record("kucatoo.ai", "x", "TXT", "v") is None


def test_delete_returns_true_on_success(monkeypatch):
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_SECRET", "s")
    monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")

    class _Resp:
        status_code = 200

        def json(self):
            return {"RecordId": "12345", "RequestId": "r"}

    monkeypatch.setattr(aliyun_dns.requests, "get", lambda *a, **kw: _Resp())
    assert aliyun_dns.delete_record("12345") is True


def test_call_detects_alibaba_error_body(monkeypatch):
    # Alibaba reports business errors as HTTP 200 with a ``Code`` field.
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("ALIBABA_ACCESS_KEY_SECRET", "s")
    monkeypatch.setenv("FLY_APP_DOMAIN", "kucatoo.ai")

    class _Resp:
        status_code = 200

        def json(self):
            return {"Code": "InvalidDomainName.NoExist", "Message": "nope"}

    monkeypatch.setattr(aliyun_dns.requests, "get", lambda *a, **kw: _Resp())
    assert aliyun_dns.create_subdomain_record("k-abc", "kucatoo-k-abc") is None
