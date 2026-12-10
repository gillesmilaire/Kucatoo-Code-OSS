"""Which OpenRouter models we offer, and how they are configured.

Policy, not plumbing — the one place to change what customers see:

* ``CURATED`` — the closed top tier the owner asked for (Chinese direct-provider
  equivalents, Google, ByteDance Seed, Anthropic, OpenAI, xAI/Grok, Meta, NVIDIA,
  Mistral). Maintained by AI review, approved by the operator; a curated id that
  leaves the catalogue stays resolvable.
* ``free`` — OpenRouter's zero-price variants, auto-discovered, but offered
  **only once they carry an agentic label** (never on the strength of a
  "free" badge alone).
* ``all`` — the long tail (378 tool-capable models). Off by default; the
  operator turns it on with ``OPENROUTER_SETS=curated,free,all`` or the
  Settings toggle, because a 444-row picker is not a feature.

Non-agentic models are not offered for agent work at all: they are labelled
``utility`` and are registered only for direct chat and the harness's own
single-call roles (compaction, review, defect miner). Our own code already uses
exactly that pattern, so a cheap non-agentic model is genuinely useful — it just
must never be handed an agent loop.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Optional

from model_harness.core.config import PROVIDER_BASE_URLS, ProviderConfig
from model_harness.openrouter import catalog, labels

logger = logging.getLogger(__name__)

PROVIDER = "openrouter"
KEY_ENV = "OPENROUTER_API_KEY"

#: Curated top tier. ``why`` is the operator-readable rationale; the list is
#: reviewed when a vendor ships a flagship (see the plan §6). Ids are the
#: OpenRouter ids verbatim.
#:
#: Every entry must clear the tool-support gate (``classify``) to actually be
#: offered: a curated model that declares no ``tools`` is a chat model, and the
#: policy will hand it to the ``utility`` class instead of an agent loop.
#: Perplexity was dropped on 2026-09-11 for exactly that reason —
#: ``perplexity/sonar-*`` declares no tools, and its chat endpoints are reported
#: to retire 2026-09-27 (see the provider survey §7.6).
CURATED: tuple[dict[str, str], ...] = (
    # Chinese direct-provider equivalents, in DEFAULT_PROVIDERS order.
    {"id": "moonshotai/kimi-k3.1-pro", "why": "Kimi K3.1 Pro equivalent"},
    {"id": "moonshotai/kimi-k3", "why": "Kimi K3 equivalent"},
    {"id": "moonshotai/kimi-k2.7-code", "why": "Kimi K2.7 coding equivalent"},
    {"id": "deepseek/deepseek-v4-pro", "why": "DeepSeek V4 Pro equivalent"},
    {"id": "deepseek/deepseek-v4.1-flash-1017", "why": "Latest DeepSeek V4.1 Flash point release"},
    {"id": "z-ai/glm-5.3", "why": "GLM-5.3 equivalent"},
    {"id": "z-ai/glm-5.3-flash", "why": "GLM-5.3 Flash multimodal equivalent"},
    {"id": "z-ai/glm-5.2", "why": "GLM-5.2 equivalent"},
    {"id": "qwen/qwen3.8-max-0902", "why": "Qwen 3.8 Max equivalent"},
    {"id": "qwen/qwen3.7-max", "why": "Qwen 3.7 Max equivalent"},
    {"id": "minimax/minimax-m3", "why": "MiniMax M3 equivalent"},
    {"id": "google/gemini-4-argon", "why": "Gemini 4 Argon multimodal flagship"},
    {"id": "google/gemini-4-carbon", "why": "Gemini 4 Carbon multimodal flagship"},
    {"id": "google/gemini-4-hydrogen", "why": "Gemini 4 Hydrogen efficient multimodal model"},
    {"id": "google/gemini-4-neon", "why": "Gemini 4 Neon efficient multimodal model"},
    {"id": "bytedance-seed/seed-2-1-turbo", "why": "ByteDance Seed 2.1 Turbo tool-capable chat model"},
    {"id": "bytedance-seed/seed-2.0-lite", "why": "ByteDance Seed 2.0 Lite tool-capable chat model"},
    {"id": "bytedance-seed/seed-2.0-mini", "why": "ByteDance Seed 2.0 Mini tool-capable chat model"},
    # New flagships; existing entries below remain for saved preferences.
    {"id": "openai/gpt-6.2-astra-pro", "why": "OpenAI Astra flagship pro"},
    {"id": "openai/gpt-6.2-sol-pro", "why": "OpenAI Sol flagship pro"},
    {"id": "anthropic/claude-fable-5.2", "why": "Latest Anthropic Fable flagship"},
    {"id": "anthropic/claude-opus-5.5", "why": "Latest Anthropic Opus flagship"},
    {"id": "anthropic/claude-sonnet-5.5", "why": "Latest Anthropic Sonnet balanced flagship"},
    {"id": "meta-llama/llama-4-scout", "why": "Meta open-weight long-context vision model"},
    {"id": "x-ai/grok-4.7", "why": "Latest xAI/SpaceX Grok flagship"},
    {"id": "nvidia/nemotron-3.5-super-vl", "why": "NVIDIA multimodal flagship"},
    {"id": "anthropic/claude-opus-5", "why": "Flagship Anthropic reasoning"},
    {"id": "anthropic/claude-fable-5.1", "why": "Flagship Anthropic, 1M context"},
    {"id": "openai/gpt-6-astra", "why": "Flagship OpenAI"},
    {"id": "openai/gpt-6-astra-pro", "why": "Flagship OpenAI, pro variant"},
    {"id": "x-ai/grok-4.6", "why": "Grok — strong and cheap for its class"},
    {"id": "meta-llama/llama-4-maverick", "why": "Meta, open weights, cheap"},
    {"id": "nvidia/nemotron-3.5-lightning", "why": "NVIDIA, near-free paid tier"},
    {"id": "mistralai/mistral-large-4-0", "why": "Mistral multimodal flagship"},
    {"id": "mistralai/mistral-medium-3-5", "why": "Mistral balanced multimodal model"},
)

#: Date the curated set's bootstrap agentic assertion was made. Replaced by real
#: probe verdicts (``agentic-verified``) as P2 runs; a failed probe demotes a
#: curated model to ``utility`` and the picker stops offering it.
ASSERTED_AT = "2026-11-24"

#: Free models must clear this context floor to be worth offering at all.
FREE_MIN_CONTEXT = 131_072

#: Attribution: OpenRouter surfaces these in their app directory and rankings.
ATTRIBUTION_HEADERS = {
    "HTTP-Referer": "https://kucatoo.ai",
    "X-OpenRouter-Title": "Kucatoo-Code",
}

PRIORITY_CURATED = 4
PRIORITY_FREE = 8
PRIORITY_ALL = 9

KNOWN_NAME = "openrouter_known.json"

SETS = ("curated", "free", "all", "failover")
DEFAULT_SETS = ("curated", "free")

#: Failover-only models: registered so cross-provider failover has a target,
#: never offered in the picker (owner decision D5, 2026-09-12). The set is the
#: OpenRouter ids named by ``config/model_substitutes.json`` — the ids that
#: stand in for a model we serve directly.
FAILOVER_TAG = "failover"


def _data_dir() -> Path:
    from model_harness import feature_flags

    return feature_flags.data_dir()


def known_path() -> Path:
    return _data_dir() / KNOWN_NAME


# ── Set selection (the operator's knob) ──────────────────────────────

def enabled_sets() -> set[str]:
    """Which sets to offer: env list first, else the flags, else default.

    ``OPENROUTER_SETS=curated`` is the strictest useful setting (top tier only);
    ``OPENROUTER_SETS=curated,free,all`` exposes the long tail. The Settings
    toggle ``openrouter_all_models`` adds ``all`` for operators who prefer a
    switch to an environment variable.

    ``failover`` is added unconditionally: those ids are not an offering, they
    are the targets cross-provider failover needs to exist. Leaving them out
    would make the feature silently inert, which is the failure mode this whole
    plan exists to remove.
    """
    raw = (os.environ.get("OPENROUTER_SETS") or "").strip().lower()
    if raw:
        chosen = {part.strip() for part in raw.split(",") if part.strip()}
        return ({s for s in chosen if s in SETS} or {"curated"}) | {"failover"}
    chosen = set(DEFAULT_SETS)
    try:
        from model_harness import feature_flags

        if feature_flags.get_flag("openrouter_all_models"):
            chosen.add("all")
    except Exception:  # pragma: no cover - flags are optional here
        pass
    return chosen | {"failover"}


def curated_ids() -> tuple[str, ...]:
    return tuple(entry["id"] for entry in CURATED)


def asserted_ids() -> tuple[str, ...]:
    """Ids labelled ``agentic-asserted`` on a fresh instance.

    Curated, plus the failover-only ids. The failover ids need this: on a cold
    install the label store is empty, everything reads ``unprobed``, nothing is
    agentic, and ``select_models`` registers none of them — so the failover
    target would not exist on exactly the instance where a provider outage
    matters most.

    Scope of the assertion, stated honestly: the failover ids cleared a real
    single-tool-call probe against the live provider (see
    ``config/model_substitutes.json``, ``probed_at``). That is NOT the same
    evidence as the curated set's, and weaker than the P2 agentic probe suite
    the OpenRouter plan specifies (8 tasks, ≥2 tool calls each, no malformed-call
    cascade). Promotion from asserted to ``agentic-verified`` still requires
    running that suite; until then this label means "declares tools, and answered
    a real forced tool call with usable arguments".
    """
    return tuple(dict.fromkeys(curated_ids() + failover_ids()))


# ── Model predicates ─────────────────────────────────────────────────

def declares_tools(model: dict) -> bool:
    return bool(model.get("tools"))


def is_free(model: dict) -> bool:
    return bool(model.get("free"))


def failover_ids() -> tuple[str, ...]:
    """OpenRouter ids that exist to be a failover target, not a user choice.

    Read from the committed substitute table so the two can never drift: if a
    mapping names an id, that id is registered.
    """
    try:
        from model_harness.mesh import substitutes
    except Exception:  # pragma: no cover - import cycle guard
        return ()
    try:
        return tuple(substitutes.openrouter_ids())
    except Exception:  # pragma: no cover - defensive
        return ()


def is_failover_only(model_id: str) -> bool:
    model_id = str(model_id)
    return model_id in failover_ids() and model_id not in curated_ids()


def in_set(model: dict, sets: Iterable[str]) -> bool:
    sets = set(sets)
    model_id = str(model.get("id") or "")
    if "curated" in sets and model_id in curated_ids():
        return True
    if "failover" in sets and model_id in failover_ids():
        return True
    if "free" in sets and is_free(model) and int(model.get("context_length") or 0) >= FREE_MIN_CONTEXT:
        return True
    return "all" in sets and declares_tools(model)


def priority_for(model: dict, label: str) -> int:
    """Routing priority: curated beats free beats the long tail, always.

    Failover-only models sit with the long tail: they are addressable but not
    advertised, so they must never win an auto-routing contest against a model
    we actually offer.
    """
    model_id = str(model.get("id"))
    if model_id in curated_ids():
        return PRIORITY_CURATED
    if is_free(model):
        return PRIORITY_FREE
    return PRIORITY_ALL


def model_tags(model: dict, label: str) -> list[str]:
    model_id = str(model.get("id"))
    tags = ["openrouter", str(model.get("vendor") or "")]
    tags.append("free" if is_free(model) else "paid")
    tags.append(label)
    if model.get("vision"):
        tags.append("vision")
    if model_id in curated_ids():
        tags.append("curated")
    if is_failover_only(model_id):
        # The picker filters on this: registered, callable, never offered.
        tags.append(FAILOVER_TAG)
    return [t for t in tags if t]


def derive_config(model: dict, label: str) -> ProviderConfig:
    """A normalised catalogue entry → a ``ProviderConfig`` we can run.

    Pricing note: the config carries the **base** (sticker) rate, which is what
    a customer comparing us to OpenRouter's page expects to see. Models that
    publish time-of-day overrides (DeepSeek peak/off-peak) are billed at
    whichever rate applied, and the response's ``usage.cost`` is the exact
    figure — prefer it wherever the adapter can see it.
    """
    cached = float(model.get("cost_per_1k_cached_input") or 0.0)
    price_in = float(model.get("cost_per_1k_input") or 0.0)
    efforts = list(model.get("reasoning_efforts") or [])
    return ProviderConfig(
        model_id=str(model["id"]),
        provider=PROVIDER,
        api_base=PROVIDER_BASE_URLS.get(PROVIDER, "https://openrouter.ai/api/v1"),
        api_key_env=KEY_ENV,
        label=str(model.get("name") or model["id"]),
        description=(str(model.get("description") or "")[:300]
                     or f"OpenRouter · {model.get('vendor', '')}"),
        cost_per_1k_input=price_in,
        cost_per_1k_output=float(model.get("cost_per_1k_output") or 0.0),
        # A documented cache-read price as a ratio of the input price; 1.0 when
        # the model publishes none (no assumed discount).
        cache_price_ratio=(round(cached / price_in, 4) if cached and price_in else 1.0),
        max_context_window=int(model.get("context_length") or 128_000),
        supports_tools=declares_tools(model),
        supports_vision=bool(model.get("vision")),
        supports_reasoning_effort=bool(efforts),
        reasoning_efforts=efforts,
        supports_prompt_cache=bool(cached),
        priority=priority_for(model, label),
        tags=model_tags(model, label),
        extra_headers=dict(ATTRIBUTION_HEADERS),
    )


def classify(model: dict, entries: Optional[dict[str, dict]] = None) -> str:
    """The effective label for a catalogue entry (see ``labels``).

    Tool support is a **hard gate**: a model that does not declare ``tools``
    cannot drive an agent loop, so it is ``utility`` whatever the curated list
    or the label store says. (If a probe passed a model that later stopped
    declaring tools, the catalogue wins — better to offer one model fewer than
    to hand an agent loop to something that cannot call a tool.)
    """
    if not declares_tools(model):
        return labels.UTILITY
    effective = labels.label_for(str(model.get("id") or ""),
                                 asserted_ids=asserted_ids(), entries=entries)
    return labels.UTILITY if effective == labels.UTILITY else effective


# ── Registration ─────────────────────────────────────────────────────

def _load_known() -> dict[str, dict]:
    try:
        data = json.loads(known_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _remember(models: Iterable[dict]) -> None:
    """Remember every model we have registered, so a vanished id keeps working."""
    known = _load_known()
    changed = False
    for model in models:
        model_id = str(model.get("id") or "")
        if model_id and model_id not in known:
            known[model_id] = model
            changed = True
    if not changed:
        return
    try:
        path = known_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(known), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - fail-open
        logger.warning("openrouter known-model write failed: %s", exc)


def retired_configs(current_ids: set[str],
                    entries: Optional[dict[str, dict]] = None) -> list[ProviderConfig]:
    """Models we used to offer that have **left the catalogue**.

    ``current_ids`` must be every id the catalogue still contains — not just the
    ones we selected. Otherwise a model we simply chose not to offer (a curated
    entry that lost tool support, or a set the operator switched off) would be
    resurrected as "retired", which is both wrong and confusing.

    Retired entries stay **resolvable** (a saved preference, schedule or session
    keeps working) but are tagged retired, so nothing advertises them — the same
    advertised-vs-addressable split the harness already uses for DeepSeek.
    """
    out: list[ProviderConfig] = []
    for model_id, model in _load_known().items():
        if model_id in current_ids:
            continue
        label = labels.label_for(model_id, asserted_ids=asserted_ids(), entries=entries)
        config = derive_config(model, label)
        config.tags = [t for t in config.tags if t != "retired"] + ["retired", "legacy"]
        out.append(config)
    return out


def select_models(catalog_models: Iterable[dict], *,
                  sets: Optional[set[str]] = None,
                  entries: Optional[dict[str, dict]] = None,
                  include_utility: bool = False) -> list[tuple[dict, str, int]]:
    """``[(model, label, priority)]`` for the models we will register.

    The ``sets`` knob governs the **agentic** offering (curated / free / all).
    ``utility`` models are their own class — they are for direct chat and the
    harness's single-call roles — so they are returned only when the caller
    asks for them, and never smuggled in through a set.
    """
    sets = sets if sets is not None else enabled_sets()
    curated_order = {model_id: index for index, model_id in enumerate(curated_ids())}
    out: list[tuple[dict, str, int]] = []
    for model in catalog_models:
        label = classify(model, entries)
        if labels.is_agentic(label):
            if in_set(model, sets):
                out.append((model, label, priority_for(model, label)))
        elif include_utility and label == labels.UTILITY:
            out.append((model, label, PRIORITY_ALL))
    out.sort(key=lambda row: (
        row[2], curated_order.get(str(row[0]["id"]), len(curated_order)), row[0]["id"],
    ))
    return out


def derive_configs(catalog_data: Optional[dict] = None, *,
                   sets: Optional[set[str]] = None,
                   entries: Optional[dict[str, dict]] = None,
                   with_retired: bool = True) -> list[ProviderConfig]:
    """Every OpenRouter ``ProviderConfig`` to register with the harness."""
    data = catalog_data if catalog_data is not None else catalog.boot_models()
    models = list(data.get("models") or [])
    selected = select_models(models, sets=sets, entries=entries)
    configs = [derive_config(model, label) for model, label, _ in selected]
    if with_retired:
        # "Still in the catalogue" — not "still selected": an unselected model is
        # a policy choice, a missing one is a retirement.
        catalog_ids = {str(m.get("id")) for m in models if m.get("id")}
        configs.extend(retired_configs(catalog_ids, entries))
    _remember(model for model, _, _ in selected)
    return configs


def extra_providers() -> list[ProviderConfig]:
    """Configs to append to the registry at harness build time.

    Fail-open by construction: a kill switch, a disabled flag, a missing
    catalogue or any error yields ``[]`` — the harness then looks exactly as it
    did before OpenRouter existed.
    """
    if catalog.disabled():
        return []
    try:
        from model_harness import feature_flags

        flag = feature_flags.get_flag("openrouter_enabled")
        if flag is False:
            return []
    except Exception:  # pragma: no cover - flags are optional here
        pass
    try:
        return derive_configs()
    except Exception:
        logger.warning("openrouter provider derivation failed", exc_info=True)
        return []
