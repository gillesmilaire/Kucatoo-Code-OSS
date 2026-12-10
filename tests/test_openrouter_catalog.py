"""Offline tests for the OpenRouter catalogue client.

Everything here runs without a network: fixtures stand in for ``/api/v1/models``
and the only test that would touch the wire is the one that asserts
``refresh()`` fails open when the request blows up.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.openrouter import catalog


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    """A throwaway DATA_DIR per test; snapshot file left alone (read-only)."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DISABLE_OPENROUTER", raising=False)
    yield


def _raw(model_id="acme/model-1", *, prompt="0.000003", completion="0.000012",
         ctx=200_000, params=("tools", "reasoning_effort"), modalities=("text",),
         efforts=("low", "high"), overrides=None):
    pricing = {"prompt": prompt, "completion": completion,
               "input_cache_read": "0.0000003"}
    if overrides:
        pricing["overrides"] = overrides
    return {
        "id": model_id,
        "name": f"Acme: {model_id}",
        "created": 1_700_000_000,
        "context_length": ctx,
        "canonical_slug": f"{model_id}-20260101",
        "pricing": pricing,
        "supported_parameters": list(params),
        "architecture": {"input_modalities": list(modalities)},
        "reasoning": {"supported_efforts": list(efforts), "mandatory": False},
        "top_provider": {"context_length": ctx, "max_completion_tokens": 8_000},
        "per_request_limits": None,
        "expiration_date": None,
    }


# ── Normalisation ────────────────────────────────────────────────────

def test_normalise_derives_the_fields_we_use():
    model = catalog.normalise_model(_raw())
    assert model["id"] == "acme/model-1"
    assert model["vendor"] == "acme"
    # Prices are per-token strings upstream; we store per-1K floats.
    assert model["cost_per_1k_input"] == pytest.approx(0.003)
    assert model["cost_per_1k_output"] == pytest.approx(0.012)
    assert model["cost_per_1k_cached_input"] == pytest.approx(0.0003)
    assert model["tools"] is True
    assert model["vision"] is False
    assert model["reasoning_efforts"] == ["low", "high"]
    assert model["free"] is False


def test_normalise_detects_free_vision_and_no_tools():
    model = catalog.normalise_model(_raw(
        model_id="vendor/free-vl", prompt="0", completion="0",
        params=(), modalities=("text", "image")))
    assert model["free"] is True
    assert model["vision"] is True
    assert model["tools"] is False


def test_normalise_uses_the_base_rate_when_overrides_exist():
    """Overrides are time-of-day rates; the sticker price is the base."""
    raw = _raw(overrides=[{"utc_days": "monday", "prompt": "0.00003",
                           "completion": "0.00012"}])
    assert catalog.normalise_model(raw)["cost_per_1k_input"] == pytest.approx(0.003)


def test_normalise_rejects_junk():
    assert catalog.normalise_model({"id": "no-slash"}) is None
    assert catalog.normalise_model({"id": ""}) is None
    assert catalog.normalise_model("nope") is None
    assert catalog.normalise({"data": [{"id": "x"}, _raw()]}) == [
        catalog.normalise_model(_raw())]


def test_normalise_dedupes_and_sorts():
    models = catalog.normalise({"data": [_raw("b/two"), _raw("a/one"),
                                         _raw("b/two")]})
    assert [m["id"] for m in models] == ["a/one", "b/two"]


# ── Cache + snapshot ─────────────────────────────────────────────────

def test_save_load_cache_round_trip():
    models = catalog.normalise({"data": [_raw()]})
    assert catalog.save_cache(models, fetched_at="2026-09-11T00:00:00+00:00") is True
    cached = catalog.load_cached()
    assert cached["source"] == "cache"
    assert cached["fetched_at"] == "2026-09-11T00:00:00+00:00"
    assert [m["id"] for m in cached["models"]] == ["acme/model-1"]


def test_corrupt_cache_reads_as_empty_and_boot_falls_back_to_snapshot(
        tmp_path, monkeypatch):
    path = catalog.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert catalog.load_cached() == {}

    snapshot = tmp_path / "snap.json"
    snapshot.write_text(json.dumps({"fetched_at": "x", "models": [_raw()]}),
                        encoding="utf-8")
    monkeypatch.setattr(catalog, "SNAPSHOT_FILE", snapshot)
    boot = catalog.boot_models()
    assert boot["source"] == "snapshot"
    assert [m["id"] for m in boot["models"]] == ["acme/model-1"]


def test_committed_snapshot_is_usable():
    """The repo's baseline must parse and carry the curated ids."""
    from model_harness.openrouter import policy

    boot = catalog.load_snapshot()
    assert boot, "config/openrouter_snapshot.json is missing or unreadable"
    ids = {m["id"] for m in boot["models"]}
    assert set(policy.curated_ids()) <= ids
    assert boot["models"], "snapshot carries no models"


# ── Diff + change log ────────────────────────────────────────────────

def test_diff_reports_added_removed_repriced_and_renamed():
    old = catalog.normalise({"data": [_raw("a/keep"), _raw("a/gone"),
                                      _raw("a/old-name")]})
    new = catalog.normalise({"data": [
        _raw("a/keep", prompt="0.000006"),          # repriced
        _raw("a/new"),                               # added
        _raw("a/new-name"),                          # renamed target
    ]})
    for model in new:
        if model["id"] == "a/new-name":
            model["alias_target"] = "a/old-name"
    delta = catalog.diff(old, new)
    assert delta["added"] == ["a/new", "a/new-name"]
    assert delta["removed"] == ["a/gone", "a/old-name"]
    assert delta["renamed"] == [{"from": "a/old-name", "to": "a/new-name"}]
    assert delta["repriced"][0]["id"] == "a/keep"


def test_refresh_writes_cache_and_change_log(monkeypatch):
    monkeypatch.setattr(catalog, "fetch",
                        lambda timeout=20.0: (catalog.normalise({"data": [_raw()]}),
                                              None))
    result = catalog.refresh()
    assert result["ok"] is True and result["count"] == 1
    assert catalog.load_cached()["models"][0]["id"] == "acme/model-1"
    log = catalog.changes()
    assert log[0]["kind"] == "refresh" and log[0]["added_count"] >= 0


def test_refresh_failure_keeps_the_previous_catalogue(monkeypatch):
    catalog.save_cache(catalog.normalise({"data": [_raw()]}), fetched_at="t0")
    monkeypatch.setattr(catalog, "fetch", lambda timeout=20.0: (None, "HTTP 503"))
    result = catalog.refresh()
    assert result["ok"] is False and result["error"] == "HTTP 503"
    assert catalog.load_cached()["fetched_at"] == "t0"     # untouched
    assert catalog.changes()[0]["kind"] == "refresh_failed"


def test_fetch_fails_open_on_a_bad_response(monkeypatch):
    class _Resp:
        status_code = 500
        text = "boom"

        def json(self):
            return {}

    monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
    models, error = catalog.fetch()
    assert models is None and "500" in error


def test_fetch_returns_an_error_when_requests_explodes(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no network")

    monkeypatch.setattr("requests.get", boom)
    models, error = catalog.fetch()
    assert models is None and "no network" in error


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("DISABLE_OPENROUTER", "1")
    assert catalog.disabled() is True
    monkeypatch.setenv("DISABLE_OPENROUTER", "0")
    assert catalog.disabled() is False
