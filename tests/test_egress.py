"""Offline tests for per-VM egress metering (``model_harness/web/egress.py``).

No real /sys: the interface-counter glob and the tx counter are faked, so
the accumulator's delta/throttle/reset behaviour is exercised without a
Linux host.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clients as clients_store
from model_harness.web import egress


@pytest.fixture(autouse=True)
def _reset(monkeypatch, tmp_path):
    clients_store.set_db_path(tmp_path / "data")
    egress._reset()
    yield
    egress._reset()
    clients_store.set_db_path(None)


def test_vm_tx_bytes_sums_interfaces(monkeypatch, tmp_path):
    net = tmp_path / "net"
    (net / "eth0" / "statistics").mkdir(parents=True)
    (net / "eth1" / "statistics").mkdir(parents=True)
    (net / "eth0" / "statistics" / "tx_bytes").write_text("100")
    (net / "eth1" / "statistics" / "tx_bytes").write_text("200")
    monkeypatch.setattr(egress.glob, "glob", lambda pattern: [
        str(net / "eth0" / "statistics" / "tx_bytes"),
        str(net / "eth1" / "statistics" / "tx_bytes"),
    ])
    assert egress.vm_tx_bytes() == 300


def test_vm_tx_bytes_zero_when_missing(monkeypatch):
    monkeypatch.setattr(egress.glob, "glob", lambda pattern: [])
    assert egress.vm_tx_bytes() == 0


def test_sample_egress_accumulates_delta(monkeypatch):
    values = iter([1000, 1500])
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: next(values))
    egress.sample_egress("user_1")  # first sample = baseline, no record
    assert clients_store.subscriber_egress_used("user_1") == 0
    egress._last_sample_monotonic = 0.0  # force a re-sample
    egress.sample_egress("user_1")  # delta = 500
    assert clients_store.subscriber_egress_used("user_1") == 500


def test_sample_egress_is_throttled(monkeypatch):
    egress.sample_egress("user_1")  # real sample now (counter reads once)
    reads = []
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: reads.append(1) or 0)
    egress.sample_egress("user_1")  # within the throttle window
    assert reads == []


def test_sample_egress_handles_counter_reset(monkeypatch):
    values = iter([5000, 10])  # counter resets (machine restart)
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: next(values))
    egress.sample_egress("user_1")
    egress._last_sample_monotonic = 0.0
    egress.sample_egress("user_1")  # non-monotonic → delta = fresh value
    assert clients_store.subscriber_egress_used("user_1") == 10


def test_sample_egress_ignores_empty_clerk(monkeypatch):
    reads = []
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: reads.append(1) or 0)
    egress.sample_egress("")
    assert reads == []


def test_unsampled_delta_reports_bytes_since_last_sample(monkeypatch):
    egress._reset()
    egress._last_value = 1000
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: 1500)
    assert egress.unsampled_delta() == 500


def test_unsampled_delta_zero_before_first_sample(monkeypatch):
    egress._reset()
    monkeypatch.setattr(egress, "vm_tx_bytes", lambda: 1500)
    assert egress.unsampled_delta() == 0
