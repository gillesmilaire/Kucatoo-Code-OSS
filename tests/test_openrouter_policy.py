"""Offline tests for OpenRouter policy: what we offer, and how it is configured.

The rules under test are the owner's decisions: BYOK only, curated top tier
(including Grok and Meta), free models auto-discovered but offered only once
labelled agentic, the long tail behind an operator switch, and non-agentic
models never handed an agent loop.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.openrouter import catalog, labels, policy


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HARNESS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DISABLE_OPENROUTER", raising=False)
    monkeypatch.delenv("OPENROUTER_SETS", raising=False)
    for flag in ("openrouter_enabled", "openrouter_all_models"):
        monkeypatch.setattr(policy, "enabled_sets", policy.enabled_sets)
    yield


def _model(model_id, *, free=False, tools=True, ctx=200_000, vision=False,
           efforts=("low", "high"), price_in=0.003, price_out=0.012,
           cached=0.0003):
    return {
        "id": model_id, "name": model_id, "vendor": model_id.split("/")[0],
        "created": 0, "context_length": ctx, "max_completion_tokens": 8_000,
        "canonical_slug": "", "alias_target": "", "expiration_date": "",
        "description": "d", "supported_parameters": ["tools"] if tools else [],
        "vision": vision, "tools": tools, "structured_outputs": False,
        "reasoning_efforts": list(efforts), "reasoning_mandatory": False,
        "cost_per_1k_input": 0.0 if free else price_in,
        "cost_per_1k_output": 0.0 if free else price_out,
        "cost_per_1k_cached_input": cached, "free": free,
        "per_request_limits": None,
    }


# ── Sets and the operator's knob ─────────────────────────────────────
#
# ``failover`` is present in every result by design and is not an operator
# choice: those ids are the targets cross-provider failover needs registered
# (owner decision D5, docs/plan/cross-provider-failover-2026-09-12.md). They are
# tagged so the picker hides them, so "registered" never means "offered".

def test_default_sets_are_curated_and_free_plus_failover(monkeypatch):
    assert policy.enabled_sets() == {"curated", "free", "failover"}


def test_sets_can_be_pinned_from_the_environment(monkeypatch):
    monkeypatch.setenv("OPENROUTER_SETS", "curated")
    assert policy.enabled_sets() == {"curated", "failover"}
    monkeypatch.setenv("OPENROUTER_SETS", "curated,free,all")
    assert policy.enabled_sets() == {"curated", "free", "all", "failover"}
    monkeypatch.setenv("OPENROUTER_SETS", "nonsense")
    assert policy.enabled_sets() == {"curated", "failover"}  # never empty


def test_failover_ids_are_registered_but_never_offered(monkeypatch):
    """The whole point of the set: addressable, not advertised."""
    ids = policy.failover_ids()
    assert ids, "the substitute table must name at least one OpenRouter id"
    failover_only = next(model_id for model_id in ids if model_id not in policy.curated_ids())
    row = {"id": failover_only, "tools": True, "context_length": 1_000_000,
           "free": False, "vendor": failover_only.split("/")[0]}
    # Registered…
    assert policy.in_set(row, policy.enabled_sets())
    # …and tagged so /api/models drops it from the picker.
    assert policy.is_failover_only(failover_only)
    assert policy.FAILOVER_TAG in policy.model_tags(row, "agentic")
    # A failover-only id never outranks something we actually offer.
    assert policy.priority_for(row, "agentic") == policy.PRIORITY_ALL
    dual = "moonshotai/kimi-k3"
    assert dual in policy.failover_ids() and dual in policy.curated_ids()
    assert not policy.is_failover_only(dual)
    assert policy.FAILOVER_TAG not in policy.model_tags({"id": dual, "vendor": "moonshotai"}, "agentic")


def test_failover_ids_clear_the_agentic_gate_on_a_cold_install(monkeypatch):
    """On a fresh instance the label store is empty, so the asserted set is the
    only thing standing between a failover target and 'unprobed' — which would
    mean the target is never registered and the feature is silently inert."""
    from model_harness.openrouter import labels

    for model_id in policy.failover_ids():
        assert labels.label_for(model_id, asserted_ids=(),
                                entries={}) == labels.UNPROBED
        assert labels.label_for(model_id, asserted_ids=policy.asserted_ids(),
                                entries={}) == labels.ASSERTED


def test_all_models_flag_adds_the_long_tail(monkeypatch):
    from model_harness import feature_flags

    monkeypatch.setenv("HARNESS_DATA_DIR", os.environ["HARNESS_DATA_DIR"])
    feature_flags.set_flag("openrouter_all_models", True)
    assert "all" in policy.enabled_sets()
    feature_flags.set_flag("openrouter_all_models", False)
    assert "all" not in policy.enabled_sets()


def test_free_models_need_the_context_floor():
    small = _model("v/tiny", free=True, ctx=8_000)
    big = _model("v/big", free=True, ctx=262_144)
    assert policy.in_set(small, {"free"}) is False
    assert policy.in_set(big, {"free"}) is True


def test_long_tail_requires_tool_support():
    assert policy.in_set(_model("v/nomodel", tools=False), {"all"}) is False
    assert policy.in_set(_model("v/ok"), {"all"}) is True


# ── Labels ───────────────────────────────────────────────────────────

def test_curated_models_are_asserted_not_verified():
    label = policy.classify(_model("x-ai/grok-4.6"))
    assert label == labels.ASSERTED
    assert labels.is_agentic(label) is True


def test_free_model_is_unprobed_until_the_probe_says_otherwise():
    model = _model("v/free-agent", free=True)
    assert policy.classify(model) == labels.UNPROBED
    assert labels.is_agentic(labels.UNPROBED) is False
    labels.set_label("v/free-agent", labels.VERIFIED, probed_at="2026-09-11",
                     passed=7, total=8)
    assert policy.classify(model) == labels.VERIFIED
    assert labels.is_agentic(policy.classify(model)) is True


def test_a_failed_probe_demotes_even_a_curated_model():
    """Evidence beats the list: the picker must stop offering it."""
    model = _model("openai/gpt-6-astra")
    labels.set_label(model["id"], labels.UTILITY, probed_at="2026-09-11",
                     passed=2, total=8)
    assert policy.classify(model) == labels.UTILITY
    assert labels.is_agentic(policy.classify(model)) is False


def test_label_store_rejects_unknown_labels():
    with pytest.raises(ValueError):
        labels.set_label("v/x", "totally-agentic")


def test_label_store_is_fail_open(tmp_path):
    path = labels.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert labels.load() == {}


# ── Derived configs ──────────────────────────────────────────────────

def test_derived_config_is_ready_to_run():
    config = policy.derive_config(_model("meta-llama/llama-4-maverick",
                                         vision=True, cached=0.000_02),
                                  labels.ASSERTED)
    assert config.provider == "openrouter"
    assert config.api_key_env == "OPENROUTER_API_KEY"
    assert config.api_base == "https://openrouter.ai/api/v1"
    assert config.max_context_window == 200_000
    assert config.supports_tools is True and config.supports_vision is True
    assert config.supports_reasoning_effort is True
    assert config.reasoning_efforts == ["low", "high"]
    assert config.cost_per_1k_input == pytest.approx(0.003)
    assert config.cache_price_ratio == pytest.approx(0.000_02 / 0.003, rel=0.01)
    assert config.supports_prompt_cache is True
    assert config.priority == policy.PRIORITY_CURATED
    # Attribution is how we show up in OpenRouter's directory.
    assert config.extra_headers["X-OpenRouter-Title"] == "Kucatoo-Code"
    assert "curated" in config.tags and "agentic-asserted" in config.tags


def test_no_cache_price_means_no_assumed_discount():
    config = policy.derive_config(_model("v/nocache", cached=0.0), labels.ASSERTED)
    assert config.cache_price_ratio == 1.0
    assert config.supports_prompt_cache is False


def test_free_models_do_not_register_until_labelled(monkeypatch):
    monkeypatch.setenv("OPENROUTER_SETS", "curated,free")
    data = {"models": [_model("openai/gpt-6-astra"),
                       _model("v/free-one", free=True)]}
    ids = [c.model_id for c in policy.derive_configs(data, with_retired=False)]
    assert ids == ["openai/gpt-6-astra"]           # free one is unprobed

    labels.set_label("v/free-one", labels.VERIFIED, probed_at="2026-09-11")
    ids = [c.model_id for c in policy.derive_configs(data, with_retired=False)]
    assert ids == ["openai/gpt-6-astra", "v/free-one"]


def test_curated_only_mode_hides_free_models(monkeypatch):
    monkeypatch.setenv("OPENROUTER_SETS", "curated")
    labels.set_label("v/free-one", labels.VERIFIED, probed_at="2026-09-11")
    data = {"models": [_model("openai/gpt-6-astra"), _model("v/free-one", free=True)]}
    ids = [c.model_id for c in policy.derive_configs(data, with_retired=False)]
    assert ids == ["openai/gpt-6-astra"]


def test_a_model_that_leaves_the_catalogue_stays_resolvable():
    """Never-delete: a saved preference must survive a catalog removal."""
    data = {"models": [_model("v/vanishing")]}
    labels.set_label("v/vanishing", labels.VERIFIED, probed_at="2026-09-11")
    first = policy.derive_configs(data, sets={"all"}, with_retired=False)
    assert [c.model_id for c in first] == ["v/vanishing"]

    empty = {"models": []}
    configs = policy.derive_configs(empty)
    retired = {c.model_id: c for c in configs}
    assert "v/vanishing" in retired
    assert "retired" in retired["v/vanishing"].tags
    assert retired["v/vanishing"].deprecated is True


def test_an_unselected_model_is_not_resurrected_as_retired():
    """Policy choices are not retirements.

    A model we simply do not offer (curated entry without tool support, or a set
    the operator switched off) must vanish from the registry — only a model that
    left the *catalogue* comes back as retired.
    """
    live = _model("v/live-but-not-offered", tools=False)     # unselected (no tools)
    gone = _model("v/gone")
    labels.set_label("v/gone", labels.VERIFIED, probed_at="2026-09-11")
    policy._remember([gone])                                  # it was offered before

    configs = policy.derive_configs({"models": [live]})
    ids = {c.model_id: c for c in configs}
    assert "v/live-but-not-offered" not in ids
    assert "v/gone" in ids and "retired" in ids["v/gone"].tags


def test_utility_models_are_registered_only_when_asked():
    data = {"models": [_model("v/chat-only", tools=False)]}
    assert [c.model_id for c in policy.derive_configs(data, with_retired=False)] == []
    rows = policy.select_models(data["models"], sets={"all"}, include_utility=True)
    assert [(m["id"], label) for m, label, _ in rows] == [("v/chat-only", labels.UTILITY)]


# ── Registration + fail-open ─────────────────────────────────────────

def test_extra_providers_registers_the_curated_set():
    configs = policy.extra_providers()
    ids = {c.model_id for c in configs}
    assert "x-ai/grok-4.6" in ids          # owner asked for Grok
    assert "meta-llama/llama-4-maverick" in ids   # …and Meta
    assert all(c.provider == "openrouter" for c in configs)
    assert all("agentic-asserted" in c.tags for c in configs if c.supports_tools)


def test_extra_providers_honours_the_kill_switch(monkeypatch):
    monkeypatch.setenv("DISABLE_OPENROUTER", "1")
    assert policy.extra_providers() == []


def test_extra_providers_honours_the_flag(monkeypatch):
    from model_harness import feature_flags

    feature_flags.set_flag("openrouter_enabled", False)
    assert policy.extra_providers() == []
    feature_flags.set_flag("openrouter_enabled", True)
    assert policy.extra_providers()


def test_extra_providers_fail_open_on_a_broken_catalogue(monkeypatch):
    monkeypatch.setattr(catalog, "boot_models",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert policy.extra_providers() == []


def test_harness_registers_openrouter_models_for_default_callers():
    """The web app builds with no explicit models — it must get them."""
    from model_harness.factory import create_minimal_harness

    registry = create_minimal_harness().registry
    assert "x-ai/grok-4.6" in registry
    assert registry["x-ai/grok-4.6"].api_key_env == "OPENROUTER_API_KEY"


def test_explicit_model_lists_stay_hermetic():
    """Tests and embedders that pass their own models get exactly those."""
    from model_harness.core.config import DEFAULT_PROVIDERS, HarnessConfig
    from model_harness.factory import create_minimal_harness

    registry = create_minimal_harness(models=list(DEFAULT_PROVIDERS)).registry
    assert not [mid for mid in registry if "/" in mid]
    config = HarnessConfig(providers=list(DEFAULT_PROVIDERS))
    registry = create_minimal_harness(config=config).registry
    assert not [mid for mid in registry if "/" in mid]


def test_curated_chinese_order_counts_and_retained_entries():
    ids = policy.curated_ids()
    assert ids[:11] == (
        "moonshotai/kimi-k3.1-pro",
        "moonshotai/kimi-k3",
        "moonshotai/kimi-k2.7-code",
        "deepseek/deepseek-v4-pro",
        "deepseek/deepseek-v4.1-flash-1017",
        "z-ai/glm-5.3",
        "z-ai/glm-5.3-flash",
        "z-ai/glm-5.2",
        "qwen/qwen3.8-max-0902",
        "qwen/qwen3.7-max",
        "minimax/minimax-m3",
    )
    american = {"google", "openai", "anthropic", "meta-llama", "microsoft", "x-ai", "nvidia"}
    assert sum(model_id.split("/")[0] in american for model_id in ids) <= 20
    assert sum(model_id.startswith("mistralai/") for model_id in ids) == 2
    assert len(ids) == 35
    assert "microsoft/phi-4" not in ids
    assert "anthropic/claude-opus-5" in ids and "openai/gpt-6-astra" in ids
    assert "z-ai/glm-5.4" not in ids


def test_gemini_and_seed_curated_additions_keep_order_and_tool_gate():
    ids = policy.curated_ids()
    assert ids[11:18] == (
        "google/gemini-4-argon",
        "google/gemini-4-carbon",
        "google/gemini-4-hydrogen",
        "google/gemini-4-neon",
        "bytedance-seed/seed-2-1-turbo",
        "bytedance-seed/seed-2.0-lite",
        "bytedance-seed/seed-2.0-mini",
    )
    for model_id in ids[11:18]:
        model = _model(model_id)
        assert policy.classify(model) == labels.ASSERTED
        assert policy.in_set(model, {"curated"}) is True

    ui_tars_id = "bytedance/ui-tars-1.5-7b"
    ui_tars = _model(ui_tars_id, tools=False)
    assert ui_tars_id not in ids
    assert policy.classify(ui_tars) == labels.UTILITY
    assert policy.in_set(ui_tars, {"all"}) is False
    assert policy.select_models(
        [ui_tars], sets={"all"}, include_utility=False
    ) == []


def test_curated_tuple_order_precedes_free_models():
    free = _model("v/free-agent", free=True)
    labels.set_label("v/free-agent", labels.VERIFIED, probed_at="2026-11-24",
                     passed=8, total=8)
    rows = policy.select_models(
        [free, _model(policy.curated_ids()[1]), _model(policy.curated_ids()[0])],
        sets={"curated", "free"},
    )
    ordered = [model["id"] for model, _, _ in rows]
    assert ordered[:2] == [policy.curated_ids()[0], policy.curated_ids()[1]]
    assert ordered[-1] == "v/free-agent"


def test_offline_snapshot_contains_every_curated_model_in_order():
    data = json.loads(catalog.SNAPSHOT_FILE.read_text(encoding="utf-8"))
    snapshot_ids = [model["id"] for model in data["models"]]
    assert set(policy.curated_ids()) <= set(snapshot_ids)
    curated_positions = [snapshot_ids.index(model_id) for model_id in policy.curated_ids()]
    assert curated_positions == sorted(curated_positions)
