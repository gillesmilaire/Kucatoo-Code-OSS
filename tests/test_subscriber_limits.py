"""
Offline tests for the subscriber shared-model caps (pricing locked
2026-08-16): dollar budgets per tier, shared-model sets, the query gate
(model gating + over-cap + BYOK bypass) and the usage ledger.

No network: the harness/registry are faked and clients.db is a throwaway
tmp file. The back-door property is asserted structurally: caps are
dollar-denominated (env), so a provider price increase changes only the
customer-facing token estimate, never the operator's exposure.
"""

from __future__ import annotations

import os
import sys

import pytest
from flask import Flask, g

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clients as clients_store
from model_harness.web import query_gates
from model_harness.web import subscriber_limits

CLERK = "user_subscriber"


class _FakeCfg:
    def __init__(self, provider="deepseek"):
        self.provider = provider


class _FakeRegistry:
    def get(self, model_id):
        return _FakeCfg() if model_id else None


class _FakeHarness:
    registry = _FakeRegistry()


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    clients_store.set_db_path(tmp_path / "data")
    for name in ("SUBSCRIBER_CAP_MICRO_USD", "SUBSCRIBER_CAP_BASIC_USD",
                 "SUBSCRIBER_CAP_PLUS_USD", "SUBSCRIBER_CAP_PRO_USD"):
        monkeypatch.delenv(name, raising=False)
    yield
    clients_store.set_db_path(None)


def _seed_subscriber(tier="basic", status="active", clerk=CLERK):
    row = clients_store.upsert_from_subscription(
        stripe_customer_id="cus_sub", stripe_subscription_id="sub_1",
        email="sub@example.com", clerk_user_id=clerk, status=status,
        price_id="price_basic")
    assert row is not None
    if tier:
        clients_store.update_client_deployment(
            "cus_sub", tier=tier, vm_size="shared-cpu-1x",
            memory_mb=512, volume_gb=2)
    return row


def _gate(model_id, clerk=CLERK, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setattr(query_gates, "get_harness", lambda: _FakeHarness())
        monkeypatch.setattr(query_gates, "_default_model_id",
                            lambda harness: "deepseek-v4-flash")
    app = Flask("gate_test")
    with app.test_request_context():
        g.user_role = "token"
        g.auth_via = "clerk"
        g.clerk_user_id = clerk
        return query_gates.subscriber_gate_error(model_id)


# ── catalog / policy ───────────────────────────────────────────────────

def test_shared_models_and_default_caps():
    assert subscriber_limits.shared_models("micro") == []
    assert subscriber_limits.shared_models("basic") == ["deepseek-v4-flash"]
    assert subscriber_limits.shared_models("plus") == [
        "deepseek-v4-flash", "deepseek-v4-pro"]
    assert subscriber_limits.cap_usd("micro") == 0.0
    assert subscriber_limits.cap_usd("basic") == 6.0
    assert subscriber_limits.cap_usd("plus") == 10.0
    assert subscriber_limits.cap_usd("pro") == 15.0
    assert subscriber_limits.tier_of(None) == "basic"
    assert subscriber_limits.tier_of({"tier": "plus"}) == "plus"
    assert subscriber_limits.tier_of({"tier": "mega"}) == "basic"


def test_cap_env_override(monkeypatch):
    monkeypatch.setenv("SUBSCRIBER_CAP_BASIC_USD", "2.00")
    assert subscriber_limits.cap_usd("basic") == 2.0
    monkeypatch.setenv("SUBSCRIBER_CAP_BASIC_USD", "garbage")
    assert subscriber_limits.cap_usd("basic") == 6.0  # fail-open default


def test_gate_policy_decisions():
    row = {"tier": "basic"}
    # Own key always passes.
    assert subscriber_limits.gate("deepseek-v4-pro", CLERK, True, row)[0]
    # Wrong model on basic is refused with a hint.
    ok, message = subscriber_limits.gate("deepseek-v4-pro", CLERK, False, row)
    assert not ok and "not included" in message
    # Flash on basic, under cap, passes.
    assert subscriber_limits.gate("deepseek-v4-flash", CLERK, False, row)[0]
    # Over cap refused.
    clients_store.record_subscriber_cost(CLERK, 6.0)
    ok, message = subscriber_limits.gate("deepseek-v4-flash", CLERK, False, row)
    assert not ok and "credits are used up" in message


# ── usage ledger ───────────────────────────────────────────────────────

def test_subscriber_cost_accumulates_in_month():
    assert subscriber_limits.used_usd(CLERK)["cost_usd"] == 0.0
    clients_store.record_subscriber_cost(CLERK, 1.25)
    clients_store.record_subscriber_cost(CLERK, 0.75)
    assert subscriber_limits.used_usd(CLERK)["cost_usd"] == 2.0
    # Negative/zero records are ignored.
    clients_store.record_subscriber_cost(CLERK, 0.0)
    clients_store.record_subscriber_cost(CLERK, -1.0)
    assert subscriber_limits.used_usd(CLERK)["cost_usd"] == 2.0


def test_status_payload_shape():
    _seed_subscriber(tier="plus")
    clients_store.record_subscriber_cost(CLERK, 4.0)
    status = subscriber_limits.status(CLERK, {"tier": "plus"})
    assert status["tier"] == "plus"
    # 1 credit = $0.01 → Plus cap $10 = 1,000 credits; $4 used = 400 credits.
    assert status["cap_credits"] == 1000
    assert status["credits_used"] == 400
    assert status["credits_left"] == 600
    assert status["over_cap"] is False
    assert "deepseek-v4-pro" in status["shared_models"]


# ── bandwidth allowance + egress metering ──────────────────────────────

def test_bandwidth_tier_defaults():
    assert subscriber_limits.bandwidth_tier(None) == "small"
    assert subscriber_limits.bandwidth_tier({"bandwidth": "large"}) == "large"
    assert subscriber_limits.bandwidth_tier({"bandwidth": "bogus"}) == "small"
    assert subscriber_limits.bandwidth_allowance_bytes(None) == 10 * 1024 ** 3
    assert (subscriber_limits.bandwidth_allowance_bytes({"bandwidth": "large"})
            == 1000 * 1024 ** 3)


def test_bandwidth_env_override(monkeypatch):
    monkeypatch.setenv("SUBSCRIBER_BANDWIDTH_SMALL_GB", "20")
    assert subscriber_limits.bandwidth_allowance_bytes(None) == 20 * 1024 ** 3


def test_egress_ledger_accumulates_in_month():
    assert subscriber_limits.egress_used(CLERK) == 0
    clients_store.record_subscriber_egress(CLERK, 1000)
    clients_store.record_subscriber_egress(CLERK, 500)
    assert subscriber_limits.egress_used(CLERK) == 1500
    # Zero/negative records are ignored.
    clients_store.record_subscriber_egress(CLERK, 0)
    clients_store.record_subscriber_egress(CLERK, -10)
    assert subscriber_limits.egress_used(CLERK) == 1500


def test_bandwidth_tool_gate_blocks_only_when_over():
    row = {"bandwidth": "small"}
    assert subscriber_limits.bandwidth_tool_gate(CLERK, row)[0]
    # Well under allowance → allowed (no warn gating at the tool level).
    clients_store.record_subscriber_egress(CLERK, 9 * 1024 ** 3)
    assert subscriber_limits.bandwidth_tool_gate(CLERK, row)[0]
    # At/over allowance → blocked.
    clients_store.record_subscriber_egress(CLERK, 1 * 1024 ** 3)
    ok, message = subscriber_limits.bandwidth_tool_gate(CLERK, row)
    assert not ok and "bandwidth allowance is used up" in message


def test_live_egress_includes_unsampled_delta(monkeypatch):
    from model_harness.web import egress
    egress._reset()
    egress._last_value = 1000
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: 1500)
    clients_store.record_subscriber_egress(CLERK, 500)
    # persisted 500 + unsampled delta (1500 - 1000) = 1000.
    assert subscriber_limits.live_egress_used(CLERK) == 1000


def test_status_includes_bandwidth():
    clients_store.record_subscriber_egress(CLERK, 1024 ** 3)
    status = subscriber_limits.status(CLERK, {"tier": "basic", "bandwidth": "medium"})
    assert status["bandwidth"] == "medium"
    assert status["egress_bytes"] == 1024 ** 3
    assert status["egress_allowance_bytes"] == 100 * 1024 ** 3
    assert status["bandwidth_pct"] == 1
    assert status["bandwidth_warn"] is False
    assert status["over_bandwidth"] is False


def test_status_bandwidth_warn_band():
    # 90 GB of a 100 GB allowance → warn (>= 80%), not over.
    clients_store.record_subscriber_egress(CLERK, 90 * 1024 ** 3)
    status = subscriber_limits.status(CLERK, {"tier": "basic", "bandwidth": "medium"})
    assert status["bandwidth_warn"] is True
    assert status["over_bandwidth"] is False


def test_bandwidth_snapshot_live_includes_delta(monkeypatch):
    from model_harness.web import egress
    egress._reset()
    egress._last_value = 0
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: 9 * 1024 ** 3)
    # small allowance = 10 GB; live = 0 persisted + 9 GB unsampled → 90%.
    snap = subscriber_limits.bandwidth_snapshot(
        CLERK, {"bandwidth": "small"}, live=True)
    assert snap["pct"] == 90
    assert snap["warn"] is True
    assert snap["over"] is False


# ── query gate (Flask g context) ───────────────────────────────────────

def test_gate_allows_shared_model_and_flags_recording(monkeypatch):
    _seed_subscriber(tier="basic")
    with Flask("t").test_request_context():
        g.user_role = "token"
        g.auth_via = "clerk"
        g.clerk_user_id = CLERK
        monkeypatch.setattr(query_gates, "get_harness", lambda: _FakeHarness())
        monkeypatch.setattr(query_gates, "_default_model_id",
                            lambda harness: "deepseek-v4-flash")
        assert query_gates.subscriber_gate_error("deepseek-v4-flash") is None
        assert g.subscriber_shared is True
        assert g.subscriber_tier == "basic"


def test_gate_blocks_pro_model_on_basic(monkeypatch):
    _seed_subscriber(tier="basic")
    message = _gate("deepseek-v4-pro", monkeypatch=monkeypatch)
    assert message and "not included" in message and "Basic" in message


def test_gate_bypasses_with_own_key(monkeypatch):
    _seed_subscriber(tier="basic")
    clients_store.set_subscriber_key(CLERK, "deepseek", "sk_own")
    app = Flask("t")
    with app.test_request_context():
        g.user_role = "token"
        g.auth_via = "clerk"
        g.clerk_user_id = CLERK
        monkeypatch.setattr(query_gates, "get_harness", lambda: _FakeHarness())
        monkeypatch.setattr(query_gates, "_default_model_id",
                            lambda harness: "deepseek-v4-flash")
        assert query_gates.subscriber_gate_error("deepseek-v4-pro") is None
        assert not hasattr(g, "subscriber_shared")  # BYOK, not shared-key


def test_gate_blocks_over_cap(monkeypatch):
    _seed_subscriber(tier="basic")
    clients_store.record_subscriber_cost(CLERK, 6.0)
    message = _gate("deepseek-v4-flash", monkeypatch=monkeypatch)
    assert message and "credits are used up" in message


def test_query_gate_does_not_block_chat_on_bandwidth(monkeypatch):
    """Bandwidth gates TOOLS only — chat/inference stays open even when over."""
    _seed_subscriber(tier="basic")  # default bandwidth = small (10 GB)
    clients_store.record_subscriber_egress(CLERK, 10 * 1024 ** 3)  # over
    assert _gate("deepseek-v4-flash", monkeypatch=monkeypatch) is None


def test_gate_ignores_trials_and_guests(monkeypatch):
    _seed_subscriber(tier="basic", status="canceled")  # not active
    assert _gate("deepseek-v4-pro", monkeypatch=monkeypatch) is None
    app = Flask("t")
    with app.test_request_context():
        g.user_role = "guest"
        g.auth_via = ""
        g.clerk_user_id = None
        assert query_gates.subscriber_gate_error("deepseek-v4-pro") is None
