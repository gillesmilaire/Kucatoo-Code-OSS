"""
Configuration module for Model Harness.

Contains:
- ProviderConfig: Single provider/model configuration
- ModelConfig: Full model config with capabilities
- ModelCapabilities: What a model supports (tools, vision, etc.)
- HarnessConfig: Top-level harness configuration
- Provider presets matching Model-API.md V1.09
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from model_harness.core.provider_keys import PROVIDER_BASE_URL_ENV


# ==================================================================
# Provider Base URLs (from Model-API.md V1.09)
# ==================================================================

PROVIDER_BASE_URLS: dict[str, str] = {
    "kimi":     "https://api.kimi.com/coding/v1",
    "glm":      "https://api.z.ai/api/coding/paas/v4",
    "minimax":  "https://api.minimax.io/v1",
    "qwen":     "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "dashscope": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "deepseek": "https://api.deepseek.com",
    # OpenRouter: BYOK key storage + future routing; no models registered yet.
    "openrouter": "https://openrouter.ai/api/v1",
    "tavily":   "https://api.tavily.com",
}


# Substrings that mark a template/placeholder credential rather than a real
# one (e.g. "sk-your-kimi-key-here", "your-zhipu-key"). Matched case-
# insensitively against the whole value.
_PLACEHOLDER_KEY_MARKERS = (
    "your",
    "placeholder",
    "changeme",
    "change_me",
    "change-me",
    "xxx",
    "...",
    "…",
)


def is_placeholder_api_key(value: Optional[str]) -> bool:
    """True when ``value`` looks like a template placeholder, not a real key.

    Setup flows typically only test "non-empty", so template values like
    ``sk-your-kimi-key`` pass as "set" and then fail every call with 401s.
    Treating them as unset keeps diagnostics honest and routing away from
    providers that can never authenticate.
    """
    if not value:
        return False
    v = value.strip().lower()
    return any(marker in v for marker in _PLACEHOLDER_KEY_MARKERS)


# ==================================================================
# Data Models
# ==================================================================

@dataclass
class ModelCapabilities:
    """Describes what a model supports.

    Fallback: If ``max_context_window`` is 0, defaults to 128_000.
    """
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_structured_output: bool = True
    supports_streaming: bool = True
    supports_prompt_cache: bool = False

    def to_dict(self) -> dict:
        return {
            "max_context_window": self.max_context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "supports_structured_output": self.supports_structured_output,
            "supports_streaming": self.supports_streaming,
            "supports_prompt_cache": self.supports_prompt_cache,
        }


@dataclass
class ProviderConfig:
    """Configuration for a single AI model provider.

    Fields:
        model_id:           Unique model identifier (e.g., "kimi-for-coding")
        provider:           Provider key (e.g., "kimi", "glm", "deepseek")
        credential_slot:    Optional BYOK override slot when it differs from
                            provider (e.g. DashScope for a Qwen chat model)
        api_base:           OpenAI-compatible base URL
        api_key_env:        Environment variable name holding the API key
        api_key:            Direct API key (overrides env var; for testing)
        label:              Human-readable display name
        description:        Short description
        temperature:        Default temperature for this model
        omit_temperature:   If True, skip temperature in API requests
        system_prompt:      Optional system prompt prepended to every request
        cost_per_1k_input:  Estimated cost per 1K input tokens (USD)
        cost_per_1k_output: Estimated cost per 1K output tokens (USD)
        max_context_window: Max input context tokens
        supports_tools:     Whether this model supports function calling
        supports_vision:    Whether this model supports image input
        supports_reasoning_effort: Whether this model accepts a top-level
                            ``reasoning_effort`` parameter (thinking effort)
        reasoning_efforts:  Allowed ``reasoning_effort`` values (empty when
                            unsupported)
        reasoning_effort_default: UI default effort (DeepSeek: high)
        supports_thinking_toggle: Whether this model accepts a
                            ``thinking: {"type": "enabled"|"disabled"}``
                            parameter
        supports_safety_check: Whether this model accepts DeepSeek's
                            ``safety_check: {"level": "high"}`` parameter
        supports_prompt_cache: Whether this provider does automatic
                            server-side prompt-prefix caching and reports
                            cache counters in usage (Kimi/Moonshot, DeepSeek).
                            Observability only — no request change.
        priority:           Routing priority (lower = preferred)
        tags:               Free-form tags for categorization
        aliases:            Retired API model names this entry answers to
                            (e.g. the pre-V4.1 DeepSeek flash names). The
                            registry resolves them; the picker hides them.
        extra_headers:      Extra HTTP headers to send on every request to
                            this provider. Values beginning with "$" are
                            resolved from the named environment variable at
                            call time (e.g. {"GroupId": "$MINIMAX_GROUP_ID"}),
                            so secrets stay out of the config. Used for
                            providers like MiniMax that require non-standard
                            auth headers on every request.
        api_key_env_fallback: Secondary env var for the API key, checked
                            after api_key_env (e.g. MOONSHOT_API_KEY for Kimi,
                            ZAI_API_KEY for GLM).
        top_p:              Pinned top_p sent on every request when set
                            (Kimi presets pin top_p=0.95).
        top_p_thinking_disabled: Non-thinking top_p default for hybrid models
                            (Qwen 4 uses 0.8).
        extra_body:         Provider-specific body keys merged into every
                            request's extra_body (e.g. MiniMax M3 needs
                            {"reasoning_split": True}).
    """
    model_id: str
    provider: str
    api_base: str = ""
    api_key_env: str = ""
    api_key: str = ""
    label: str = ""
    description: str = ""
    temperature: float = 0.2
    omit_temperature: bool = False
    # When True, per-call temperature overrides are ignored and the preset
    # temperature is always sent (the Kimi Code API rejects any temperature
    # other than 1 for its models).
    lock_temperature: bool = False
    # Kimi Code quirk (verified live): the mandated temperature depends on
    # the thinking state — thinking enabled/omitted requires 1.0, thinking
    # disabled requires 0.6. When lock_temperature is on and a call sends
    # thinking=False, this value (if set) is sent instead of `temperature`.
    temperature_thinking_disabled: Optional[float] = None
    # Default checked-state for the GUI thinking checkbox (None = leave the
    # checkbox as-is). Surfaced via to_dict for the web UI.
    thinking_default: Optional[bool] = None
    system_prompt: str = ""
    cost_per_1k_input: float = 0.001
    cost_per_1k_output: float = 0.002
    # Cached-prompt price as a ratio of the input price (DeepSeek
    # documents 0.1; 1.0 = no documented cache discount).
    cache_price_ratio: float = 1.0
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_reasoning_effort: bool = False
    reasoning_efforts: list[str] = field(default_factory=list)
    reasoning_effort_default: Optional[str] = None
    supports_thinking_toggle: bool = False
    supports_safety_check: bool = False
    supports_prompt_cache: bool = False
    priority: int = 5
    tags: list[str] = field(default_factory=list)
    extra_headers: dict = field(default_factory=dict)
    # Secondary env var tried when api_key_env is unset (e.g. Kucatoo uses
    # MOONSHOT_API_KEY for Kimi, ZAI_API_KEY for GLM).
    api_key_env_fallback: str = ""
    # Pinned top_p sent on every request when set (Kimi pins top_p=0.95).
    top_p: Optional[float] = None
    # Non-thinking top_p default for hybrid models (Qwen 4 uses 0.8).
    top_p_thinking_disabled: Optional[float] = None
    # Provider-specific body keys merged into every request's extra_body
    # (e.g. MiniMax M3 needs {"reasoning_split": True}).
    extra_body: dict = field(default_factory=dict)
    # Retired/renamed API model names this entry still answers to. The
    # registry resolves them to this config (so persisted schedules,
    # preferences and saved sessions keep working) while ``list_models``
    # and the picker show only the canonical id.
    aliases: tuple[str, ...] = ()
    # Optional request-scoped BYOK slot. Kept at the end so existing
    # positional ProviderConfig construction remains compatible.
    credential_slot: str = ""

    def __post_init__(self):
        if not self.api_base:
            self.api_base = PROVIDER_BASE_URLS.get(
                self.provider, "https://api.openai.com/v1"
            )
        if not self.label:
            self.label = self.model_id

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return a ModelCapabilities object derived from this config."""
        return ModelCapabilities(
            max_context_window=self.max_context_window,
            supports_tools=self.supports_tools,
            supports_vision=self.supports_vision,
            supports_structured_output=True,
            supports_streaming=True,
            supports_prompt_cache=self.supports_prompt_cache,
        )

    def _resolve_api_key(self) -> Optional[str]:
        """Raw key resolution -- request-scoped user override (BYOK), then
        direct key, then primary env var, then fallback. No placeholder
        filtering; use :meth:`get_api_key` for the usable key."""
        from model_harness.core import user_keys

        override = user_keys.get_user_key_override(
            self.credential_slot or self.provider
        )
        if override and override.get("api_key"):
            return override["api_key"]
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if key:
                return key
        if self.api_key_env_fallback:
            return os.environ.get(self.api_key_env_fallback)
        return None

    def get_api_key(self) -> Optional[str]:
        """Resolve the API key. Template placeholder values (e.g.
        "sk-your-kimi-key") are treated as unset so callers never send a
        guaranteed-to-fail credential."""
        key = self._resolve_api_key()
        if key is not None and is_placeholder_api_key(key):
            return None
        return key

    def key_is_placeholder(self) -> bool:
        """True when a key is configured but is an obvious template
        placeholder (distinguishable from "no key configured", which may
        still be satisfied per-request via a BYOK override)."""
        return is_placeholder_api_key(self._resolve_api_key())

    def get_api_base(self) -> str:
        """Resolve BYOK first, then an env override for a default endpoint.

        A code-level custom ``api_base`` is authoritative and is never replaced
        by an environment variable.
        """
        from model_harness.core import user_keys

        slot = self.credential_slot or self.provider
        override = user_keys.get_user_key_override(slot)
        if override and override.get("base_url"):
            return override["base_url"]
        if self.api_base == PROVIDER_BASE_URLS.get(slot):
            env_name = PROVIDER_BASE_URL_ENV.get(slot, "")
            env_base = (os.environ.get(env_name) or "").strip()
            if env_base:
                return env_base.rstrip("/")
        return self.api_base

    @property
    def deprecated(self) -> bool:
        """True when this entry is retired-but-addressable (see
        :func:`is_deprecated`). Such an entry still resolves and still runs —
        it is simply not a model to advertise, pick or plan around."""
        return is_deprecated(self)

    def has_api_key(self) -> bool:
        """Check if an API key is available."""
        return bool(self.get_api_key())

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "provider": self.provider,
            "credential_slot": self.credential_slot,
            "api_base": self.api_base,
            "api_key_env": self.api_key_env,
            "label": self.label,
            "description": self.description,
            "temperature": self.temperature,
            "omit_temperature": self.omit_temperature,
            "lock_temperature": self.lock_temperature,
            "temperature_thinking_disabled": self.temperature_thinking_disabled,
            "thinking_default": self.thinking_default,
            "cost_per_1k_input": self.cost_per_1k_input,
            "cost_per_1k_output": self.cost_per_1k_output,
            "max_context_window": self.max_context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "supports_reasoning_effort": self.supports_reasoning_effort,
            "reasoning_efforts": list(self.reasoning_efforts),
            "reasoning_effort_default": self.reasoning_effort_default,
            "supports_thinking_toggle": self.supports_thinking_toggle,
            "supports_safety_check": self.supports_safety_check,
            "supports_prompt_cache": self.supports_prompt_cache,
            "priority": self.priority,
            "tags": list(self.tags),
            "extra_headers": dict(self.extra_headers),
            "api_key_env_fallback": self.api_key_env_fallback,
            "top_p": self.top_p,
            "top_p_thinking_disabled": self.top_p_thinking_disabled,
            "extra_body": dict(self.extra_body),
            "has_api_key": self.has_api_key(),
        }

    def resolve_extra_headers(self) -> dict[str, str]:
        """Resolve ``extra_headers`` to actual values for an API call.

        Values beginning with ``"$"`` are read from the named environment
        variable (e.g. ``"$MINIMAX_GROUP_ID"`` → the value of that env var).
        This keeps secrets/IDs out of the config while still letting the
        adapter send provider-specific headers like MiniMax's ``GroupId``.
        Unresolved env vars are dropped (the header is omitted rather than
        sent literally).
        """
        resolved: dict[str, str] = {}
        for header, value in self.extra_headers.items():
            if isinstance(value, str) and value.startswith("$"):
                env_name = value[1:]
                env_value = os.environ.get(env_name)
                if env_value:
                    resolved[header] = env_value
                # else: env var unset -> drop the header silently
            else:
                resolved[header] = str(value)
        return resolved


# Alias for clarity -- PRD refers to "ModelConfig" in some contexts
ModelConfig = ProviderConfig

#: Tags that mark a provider entry as retired-but-addressable.
_DEPRECATED_TAGS = frozenset({"legacy", "deprecated", "retired"})


def is_deprecated(config: "ProviderConfig") -> bool:
    """True when a provider entry is retired but still resolvable.

    A deprecated entry keeps working for anything already pointing at it (a
    persisted schedule, a saved preference, a customer's pinned model) while
    staying out of the surfaces that advertise what we *currently* serve — the
    Status tab's ``registered_models`` and the model picker. Marking it is a
    tag (``legacy``/``deprecated``/``retired``) so no schema changes and no
    parallel boolean to drift.
    """
    tags = getattr(config, "tags", ()) or ()
    return any(str(tag).lower() in _DEPRECATED_TAGS for tag in tags)


# ==================================================================
# Provider Presets (from Model-API.md V1.09)
# ==================================================================

KIMI_K27_CODE = ProviderConfig(
    model_id="kimi-for-coding",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="kimi-for-coding",
    description="Kimi Code K2.7 - 256K context, code-optimized",
    # Kimi Code API couples temperature to thinking state (verified live):
    # thinking on/omitted -> only 1.0 allowed; thinking off -> only 0.6.
    temperature=1.0,
    lock_temperature=True,
    temperature_thinking_disabled=0.6,
    thinking_default=True,
    top_p=0.95,
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=256_000,
    supports_tools=True,
    supports_vision=False,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K2.x controls thinking via thinking={"type": "enabled"|"disabled"}
    # (platform.kimi.ai/docs/api/chat), NOT reasoning_effort.
    supports_thinking_toggle=True,
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning"],
)

KIMI_K27_HIGHSPEED = ProviderConfig(
    model_id="kimi-for-coding-highspeed",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K2.7 HighSpeed",
    description="Kimi Code K2.7 HighSpeed - low-latency code variant for fast responses",
    # Same temperature/thinking coupling as kimi-for-coding.
    temperature=1.0,
    lock_temperature=True,
    temperature_thinking_disabled=0.6,
    thinking_default=True,
    top_p=0.95,
    cost_per_1k_input=0.0005,
    cost_per_1k_output=0.001,
    max_context_window=256_000,
    supports_tools=True,
    supports_vision=False,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K2.x controls thinking via thinking={"type": "enabled"|"disabled"}
    # (platform.kimi.ai/docs/api/chat), NOT reasoning_effort.
    supports_thinking_toggle=True,
    priority=2,
    tags=["kimi", "moonshot", "highspeed", "fast"],
)

KIMI_K3 = ProviderConfig(
    model_id="k3",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K3",
    description="Kimi K3 - 1M context, flagship open-weight MoE, vision + reasoning",
    temperature=1.0,
    lock_temperature=True,
    top_p=0.95,
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.015,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K3 always reasons; reasoning_effort accepts low/high/max
    # (platform.kimi.ai/docs/api/chat).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning", "multimodal", "flagship"],
)

KIMI_K3_256K = ProviderConfig(
    model_id="k3-256k",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K3 256K",
    description="Kimi K3 256K - same K3 quality at 256K context, ~half the quota usage of 1M; image input only (no video)",
    temperature=1.0,
    lock_temperature=True,
    top_p=0.95,
    cost_per_1k_input=0.0015,
    cost_per_1k_output=0.0075,
    max_context_window=256_000,
    supports_tools=True,
    supports_vision=True,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Same reasoning_effort contract as k3 (low/high/max).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning", "multimodal"],
)

KIMI_K31_PRO = ProviderConfig(
    model_id="k3.1-pro",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K3.1 Pro",
    description="Kimi K3.1 Pro - 1M context flagship, vision + reasoning (verified live 2026-10-22: always reasons)",
    temperature=1.0,
    lock_temperature=True,
    top_p=0.95,
    # Costs mirror the K3 flagship rates pending Moonshot's published
    # 3.1 pricing (usage stats only — never billed to customers).
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.015,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Same reasoning_effort contract as k3 (low/high/max).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning", "multimodal", "flagship"],
)

KIMI_K31_PRO_HIGHSPEED = ProviderConfig(
    model_id="k3.1-pro-highspeed",
    provider="kimi",
    api_base="https://api.kimi.com/coding/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K3.1 Pro HighSpeed",
    description="Kimi K3.1 Pro HighSpeed - low-latency flagship variant for fast responses",
    temperature=1.0,
    lock_temperature=True,
    top_p=0.95,
    cost_per_1k_input=0.0015,
    cost_per_1k_output=0.0075,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    # Kimi does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Same reasoning_effort contract as k3 (low/high/max).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=2,
    tags=["kimi", "moonshot", "highspeed", "fast", "flagship"],
)

DEEPSEEK_V4_PRO = ProviderConfig(
    model_id="deepseek-v4-pro",
    provider="deepseek",
    # DeepSeek direct API (DEEPSEEK_API_KEY) — same endpoint/key family as
    # deepseek-flash. Moved off the Bailian Coding Plan (token plan)
    # endpoint: the plan's weekly quota is separate from the DeepSeek
    # account quota and is currently exhausted (resets 08-11 10:36 UTC).
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Pro",
    # REVERSAL (owner report, verified 2026-09-11): the retirement was
    # CANCELLED. DeepSeek had announced (2026-09-10) that from 12:00
    # Beijing time on 2026-09-14 every `deepseek-v4-pro` request would be
    # served by V4.1 Flash at Flash pricing. After developer pushback —
    # production prompts and agent workflows had been tuned around V4 Pro,
    # and swapping the model server-side changes behaviour — DeepSeek
    # retracted it: "the V4 Pro API will continue to be available after
    # September 14, with pricing unchanged. The previously planned
    # automatic switch to V4.1 Flash has also been canceled."
    # (en.theblockbeats.news/flash/366635, 2026-09-11.)
    # So V4 Pro is a CURRENT model again, not a legacy one: it is
    # advertised in registered_models and offered in the picker. The
    # entry was never removed, so nothing else had to change.
    description="DeepSeek V4 Pro - pro tier (retirement cancelled 2026-09-11)",
    temperature=0.2,
    # Rates = DeepSeek's 2026-08-17 peak card (off-peak is half; peak
    # hours 01:00-04:00 and 06:00-10:00 UTC). Caps charge at PEAK —
    # off-peak and cache hits are margin. Cache hit = 0.044/1.32 ≈ 3.3%.
    cache_price_ratio=0.032,
    cost_per_1k_input=0.00132,
    cost_per_1k_output=0.00396,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=False,
    # DeepSeek does automatic server-side context caching and reports
    # prompt_cache_hit_tokens / prompt_cache_miss_tokens in usage.
    supports_prompt_cache=True,
    # DeepSeek thinking defaults to enabled/high; both are explicit controls.
    # Aliases minimal→low and medium/xhigh→high are normalized by the adapter.
    supports_thinking_toggle=True,
    thinking_default=True,
    supports_reasoning_effort=True,
    reasoning_efforts=["none", "low", "high", "max"],
    reasoning_effort_default="high",
    supports_safety_check=True,
    priority=6,
    tags=["deepseek", "pro", "reasoning"],
)

DEEPSEEK_FLASH = ProviderConfig(
    model_id="deepseek-flash",
    provider="deepseek",
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4.1 Flash",
    # V4.1 Flash (2026-09-10): smallest model of the new architecture
    # family — faster inference, higher throughput, and the first DeepSeek
    # flash with NATIVE multimodal visual understanding.
    description=("DeepSeek V4.1 Flash - new-architecture flagship flash "
                 "with native vision, 1M context"),
    temperature=0.2,
    # Rates = DeepSeek's 2026-09-10 peak card (off-peak is half; peak
    # hours 01:00-04:00 and 06:00-10:00 UTC). Caps charge at PEAK —
    # off-peak is margin. Cache hit = 0.006/0.3 = 2%.
    cache_price_ratio=0.02,
    cost_per_1k_input=0.0003,
    cost_per_1k_output=0.0012,
    max_context_window=1_000_000,
    supports_tools=True,
    # Native multimodal input (the retired DeepSeek-V4-Flash-Vision-Exp
    # model's job is now part of the base flash model).
    supports_vision=True,
    # DeepSeek does automatic server-side context caching and reports
    # prompt_cache_hit_tokens / prompt_cache_miss_tokens in usage.
    supports_prompt_cache=True,
    # DeepSeek thinking defaults to enabled/high; both are explicit controls.
    # Aliases minimal→low and medium/xhigh→high are normalized by the adapter.
    supports_thinking_toggle=True,
    thinking_default=True,
    supports_reasoning_effort=True,
    reasoning_efforts=["none", "low", "high", "max"],
    reasoning_effort_default="high",
    supports_safety_check=True,
    # Retired names, still routed server-side to V4.1 Flash. Resolving
    # them here keeps saved schedules/preferences/sessions working.
    aliases=("deepseek-v4-flash", "deepseek-v4-flash-vision-exp"),
    priority=4,
    tags=["deepseek", "flash", "fast", "cheap", "multimodal", "vision"],
)

#: Deprecated alias — pre-V4.1 imports. Use :data:`DEEPSEEK_FLASH`.
DEEPSEEK_V4_FLASH = DEEPSEEK_FLASH

GLM_54 = ProviderConfig(
    model_id="glm-5.4",
    provider="glm",
    api_base="https://api.z.ai/api/coding/paas/v4",
    api_key_env="GLM_API_KEY",
    api_key_env_fallback="ZAI_API_KEY",
    label="GLM 5.4",
    description="Zhipu GLM 5.4 - multimodal Loop Transformer flagship, 1M context",
    temperature=0.2,
    # Coding-plan served; carry GLM-5.3 rates until separate API pricing is published.
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.008,
    max_context_window=1_000_000,
    supports_tools=True,
    # GLM-5.4 is the Loop Transformer flagship with coding and vision support.
    supports_vision=True,
    priority=3,
    tags=["glm", "zhipu", "code", "vision", "multimodal", "flagship"],
)


GLM_53 = ProviderConfig(
    model_id="glm-5.3",
    provider="glm",
    # Same z.ai international coding endpoint + key as GLM-5.2 (verified live
    # 2026-08-14: the GLM_API_KEY serving glm-5.2 also serves glm-5.3, and the
    # coding plan now redirects glm-5.2 calls to glm-5.3 server-side).
    # NOTE: the model ID has NO "-code" suffix — glm-5.3-code returns
    # 400 "modelCode: does not exist".
    api_base="https://api.z.ai/api/coding/paas/v4",
    api_key_env="GLM_API_KEY",
    api_key_env_fallback="ZAI_API_KEY",
    label="GLM 5.3",
    description="Zhipu GLM 5.3 - frontier coding model, always reasons, 1M context",
    temperature=0.2,
    # API pricing not announced yet (coding-plan served); carry GLM-5.2 rates.
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.008,
    # 1M context / 128K max output per docs.z.ai/guides/llm/glm-5.3.
    max_context_window=1_000_000,
    supports_tools=True,
    # Text-only model (docs.z.ai): input and output modalities are text.
    supports_vision=False,
    # GLM-5.3 always reasons (thinking "disabled" is ignored server-side,
    # verified live) and takes top-level reasoning_effort low/high/max
    # (default max) — same contract as Kimi K3.
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=3,
    tags=["glm", "zhipu", "code", "reasoning", "flagship"],
)

GLM_53_FLASH = ProviderConfig(
    model_id="glm-5.3-flash",
    provider="glm",
    # GLM-5.3-Flash (released 2026-08-26) is natively multimodal
    # (text/image/video/file input). It is served from the SAME z.ai
    # international CODING endpoint + key as GLM-5.2/5.3 — verified live:
    # the standard api/paas/v4 endpoint returns 429/1113 "Insufficient
    # balance or no resource package" on this account, while
    # api/coding/paas/v4 returns 200 (the coding plan carries the funded
    # resource package).
    api_base="https://api.z.ai/api/coding/paas/v4",
    api_key_env="GLM_API_KEY",
    api_key_env_fallback="ZAI_API_KEY",
    label="GLM 5.3 Flash",
    description="Zhipu GLM 5.3 Flash - natively multimodal (vision) MoE model, 1M context",
    temperature=0.2,
    # z.ai list rates: $0.15/M input, $0.50/M output.
    cost_per_1k_input=0.00015,
    cost_per_1k_output=0.0005,
    max_context_window=1_048_576,
    supports_tools=True,
    supports_vision=True,
    # GLM-5.3-Flash accepts top-level reasoning_effort low/high/max
    # (default max) — same contract as GLM-5.3 / Kimi K3.
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=4,
    tags=["glm", "zhipu", "code", "vision", "multimodal", "flash"],
)

GLM_52_CODE = ProviderConfig(
    model_id="glm-5.2",
    provider="glm",
    # Zhipu z.ai international coding endpoint (GLM_API_KEY). Moved off the
    # Bailian Coding Plan (token plan) endpoint: the plan's weekly quota is
    # separate from — and currently exhausted despite — the user's Zhipu
    # quota. ZAI_API_KEY is the documented GLM fallback (.env.example).
    api_base="https://api.z.ai/api/coding/paas/v4",
    api_key_env="GLM_API_KEY",
    api_key_env_fallback="ZAI_API_KEY",
    label="GLM 5.2 Code",
    description="Zhipu GLM 5.2 - optimized for code generation",
    temperature=0.2,
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.008,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    # z.ai GLM-4.5+/5.2: thinking toggle + effort levels ("high"/"max")
    # that scale the thinking budget. Selecting an effort auto-enables
    # thinking in the adapter when the user didn't choose explicitly.
    supports_thinking_toggle=True,
    supports_reasoning_effort=True,
    reasoning_efforts=["high", "max"],
    priority=3,
    tags=["glm", "zhipu", "code", "multimodal"],
)

MINIMAX_M3 = ProviderConfig(
    model_id="MiniMax-M3",
    provider="minimax",
    api_base="https://api.minimax.io/v1",
    api_key_env="MINIMAX_API_KEY",
    label="MiniMax M3",
    description="MiniMax M3 - multimodal model",
    temperature=0.2,
    cost_per_1k_input=0.002,
    cost_per_1k_output=0.006,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=5,
    tags=["minimax", "multimodal"],
    # MiniMax requires a GroupId header on every request. Resolved from the
    # MINIMAX_GROUP_ID env var at call time (see resolve_extra_headers).
    extra_headers={"GroupId": "$MINIMAX_GROUP_ID"},
    # M3 needs reasoning_split so reasoning_details are returned separately.
    extra_body={"reasoning_split": True},
)

MINIMAX_M4 = ProviderConfig(
    model_id="MiniMax-M4",
    provider="minimax",
    api_base="https://api.minimax.io/v1",
    api_key_env="MINIMAX_API_KEY",
    label="MiniMax M4",
    description=(
        "MiniMax M4 - 2.74T flagship multimodal reasoning model "
        "(1M context, long-horizon coding)"
    ),
    # M4 fixes temperature (1) and top_p (0.95) server-side; any value sent
    # is ignored, so the preset omits temperature entirely.
    omit_temperature=True,
    # Official direct rates: $0.80/M input, $3.10/M output; cached input
    # $0.05/M → 0.0625 of the input price.
    cost_per_1k_input=0.0008,
    cost_per_1k_output=0.0031,
    cache_price_ratio=0.0625,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    # M4 always thinks (thinking={"type":"disabled"} is a 400) — no toggle.
    # Depth is tunable via reasoning_effort, server default max.
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "medium", "high", "xhigh", "max"],
    reasoning_effort_default="max",
    priority=5,
    tags=["minimax", "multimodal", "flagship", "reasoning"],
    # Same provider auth as M3: GroupId header on every request.
    extra_headers={"GroupId": "$MINIMAX_GROUP_ID"},
    # reasoning_split separates thinking into reasoning_content.
    extra_body={"reasoning_split": True},
)

QWEN_37_MAX = ProviderConfig(
    model_id="qwen3.7-max",
    provider="qwen",
    # Bailian Coding Plan endpoint (token plan) — not the free-quota
    # dashscope-intl endpoint, which TTS/voiceclone/imagegen still use.
    api_base="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    api_key_env="BAILIAN_CODING_PLAN_API_KEY",
    label="Qwen 3.7 Max",
    description="Alibaba Qwen 3.7 Max - multimodal model",
    temperature=0.2,
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.008,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=5,
    tags=["qwen", "alibaba", "multimodal"],
)

QWEN_4_MAX = ProviderConfig(
    model_id="qwen4-max",
    provider="qwen",
    # Bailian Coding Plan endpoint (token plan), Singapore.
    api_base="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    api_key_env="BAILIAN_CODING_PLAN_API_KEY",
    label="Qwen 4 Max",
    description=(
        "Alibaba Qwen 4 Max - 1M-context flagship; text/image/video input, "
        "text output, tools, structured output, thinking"
    ),
    temperature=1.0,
    temperature_thinking_disabled=0.7,
    top_p=0.95,
    top_p_thinking_disabled=0.8,
    # Singapore pay-per-token rates: $1.50/M input, $4.50/M output.
    cost_per_1k_input=0.0015,
    cost_per_1k_output=0.0045,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    supports_prompt_cache=True,
    supports_thinking_toggle=True,
    thinking_default=True,
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "xhigh"],
    reasoning_effort_default="high",
    # Summaries are display text; encrypted_content is replayed separately.
    # Server defaults supply reasoning_effort=high and thinking_budget=131072;
    # Qwen rejects explicitly setting effort and budget together.
    extra_body={
        "enable_thinking": True,
        "thinking_display": "summarized",
        "preserve_thinking": True,
    },
    aliases=("qwen4-max-preview",),
    priority=5,
    tags=["qwen", "alibaba", "multimodal", "flagship", "reasoning"],
)

QWEN_FLASH = ProviderConfig(
    model_id="qwen-flash",
    provider="qwen",
    credential_slot="dashscope",
    # Direct DashScope Singapore endpoint used by Kucatoo-Voice.
    api_base="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    api_key_env="DASHSCOPE_API_KEY",
    label="Qwen Flash",
    description="Alibaba Qwen Flash - low-latency text model for voice intent and discussion",
    temperature=0.1,
    # Official Singapore <=256K band: $0.05/M input and $0.40/M output.
    cost_per_1k_input=0.00005,
    cost_per_1k_output=0.0004,
    max_context_window=256_000,
    supports_tools=False,
    supports_vision=False,
    supports_thinking_toggle=True,
    thinking_default=False,
    priority=4,
    tags=["qwen", "alibaba", "flash", "fast", "low-latency", "text"],
)

QWEN_38_FLASH = ProviderConfig(
    model_id="qwen3.8-flash",
    provider="qwen",
    credential_slot="dashscope",
    # Direct DashScope Singapore endpoint used by the voice stack.
    api_base="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    api_key_env="DASHSCOPE_API_KEY",
    label="Qwen 3.8 Flash",
    description="Alibaba Qwen 3.8 Flash - low-latency text model for voice intent and discussion",
    temperature=0.1,
    # Published Singapore rates: $0.15/M input and $0.47/M output.
    cost_per_1k_input=0.00015,
    cost_per_1k_output=0.00047,
    max_context_window=1_000_000,
    supports_tools=False,
    supports_vision=False,
    priority=4,
    tags=["qwen", "alibaba", "flash", "fast", "low-latency", "text"],
)

QWEN_38_MAX = ProviderConfig(
    model_id="qwen3.8-max",
    provider="qwen",
    # Bailian Coding Plan endpoint (token plan) — not the free-quota
    # dashscope-intl endpoint, which TTS/voiceclone/imagegen still use.
    api_base="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    api_key_env="BAILIAN_CODING_PLAN_API_KEY",
    label="Qwen 3.8 Max",
    description="Alibaba Qwen 3.8 Max - flagship multimodal model (vision, tools, thinking)",
    temperature=0.2,
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.008,
    max_context_window=256_000,
    supports_tools=True,
    supports_vision=True,
    # Hybrid thinking model: thinking toggle (default ON) plus effort
    # levels, both sent via extra_body. The adapter strips these params
    # fail-open if an endpoint rejects them.
    supports_thinking_toggle=True,
    thinking_default=True,
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "medium", "high", "max"],
    priority=5,
    tags=["qwen", "alibaba", "multimodal", "flagship"],
)


# Default model and provider list
DEFAULT_PROVIDER = KIMI_K27_CODE

DEFAULT_PROVIDERS: list[ProviderConfig] = [
    KIMI_K31_PRO,
    KIMI_K31_PRO_HIGHSPEED,
    KIMI_K3,
    KIMI_K3_256K,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_FLASH,
    GLM_54,
    GLM_53,
    GLM_53_FLASH,
    GLM_52_CODE,
    QWEN_4_MAX,
    QWEN_38_FLASH,
    QWEN_38_MAX,
    QWEN_FLASH,
    QWEN_37_MAX,
    MINIMAX_M3,
    MINIMAX_M4,
]


# ==================================================================
# MCP Server Config
# ==================================================================

@dataclass
class MCPServerConfig:
    """Configuration for one MCP satellite server (MCP-Arc.md).

    The harness is an MCP *client*: each entry describes an external
    server to bridge into the tool registry. Two transports are
    supported (2026-08-15, §3.3 of the opportunities plan):

      - ``stdio``  (default): spawn a local subprocess (command/args/env)
      - ``sse``/``http``:     connect to a remote server at ``url``
                              (HTTP+SSE, protocol 2024-11-05 — POST
                              requests, SSE responses)

    Fields:
        name:        Unique server label (used in logs and as the
                     ``"{name}__{tool}"`` prefix for bridged tools)
        command:     Executable to spawn (resolved via PATH if relative)
        args:        Command-line arguments
        env:         Extra environment variables for the subprocess
                     (merged over the inherited environment)
        url:         Server root URL for the SSE transport
                     (e.g. http://localhost:8000); ignored for stdio
        transport:   "stdio" (default) | "sse" | "http"
        headers:     Extra HTTP headers for the SSE transport
        enabled:     Master switch — disabled entries are skipped
        timeout_sec: Default per-request timeout
        read_only_tools: Remote tool names allowed in read-only agent modes
        confirm_tools: Remote tool names requiring confirmation; "*" confirms
                       every non-read-only tool
    """
    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict = field(default_factory=dict)
    url: str = ""
    transport: str = "stdio"
    headers: dict = field(default_factory=dict)
    enabled: bool = True
    timeout_sec: float = 30.0
    read_only_tools: list[str] = field(default_factory=list)
    confirm_tools: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "url": self.url,
            "transport": self.transport,
            "headers": dict(self.headers),
            "enabled": self.enabled,
            "timeout_sec": self.timeout_sec,
            "read_only_tools": list(self.read_only_tools),
            "confirm_tools": list(self.confirm_tools),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MCPServerConfig":
        return cls(
            name=str(d["name"]),
            command=str(d.get("command", "")),
            args=[str(a) for a in (d.get("args") or [])],
            env={str(k): str(v) for k, v in (d.get("env") or {}).items()},
            url=str(d.get("url", "")),
            transport=str(d.get("transport", "stdio")).lower(),
            headers={str(k): str(v) for k, v in (d.get("headers") or {}).items()},
            enabled=bool(d.get("enabled", True)),
            timeout_sec=float(d.get("timeout_sec", 30.0)),
            read_only_tools=[str(v) for v in (d.get("read_only_tools") or [])],
            confirm_tools=[str(v) for v in (d.get("confirm_tools") or [])],
        )


# ==================================================================
# Harness Config
# ==================================================================

@dataclass
class HarnessConfig:
    """Top-level harness configuration.

    Fields:
        harness_name:   Human-readable name for this harness instance
        debug:          Enable debug-level logging
        log_level:      Logging level (DEBUG, INFO, WARNING, ERROR)
        data_dir:       Directory for runtime data (DBs, state, vector stores)
        default_model:  Model ID to use when no model_id is specified
        providers:      List of ProviderConfig for available models
        embedding_model:        Model name for the remote embeddings API
        embedding_base_url:     OpenAI-compatible base URL for embeddings
                                (empty = provider default / OPENAI_BASE_URL)
        embedding_api_key_env:  Env var holding the embeddings API key
                                (default OPENAI_API_KEY)
        direct_chat_memory_recall: Inject relevant memories into
                                direct-mode chat system prompts (default
                                True; False reverts to no memory in chat)
        direct_chat_history_enabled: Send prior session turns with each
                                direct-mode prompt (default True)
        direct_chat_history_max_turns: Max turns kept per chat session
                                (default 20)
        direct_chat_memory_proposals: Propose explicit "remember …"
                                intents as confirmable cards instead of a
                                model answer (default True)
        voice_intent_enabled:     Enable the /api/voice/intent and
                                /api/voice/discuss endpoints (default True)
        voice_intent_model:       Model used for spoken-intent reconstruction
                                (default "qwen-flash")
        voice_discuss_model:      Model used for voice discussion and prompt
                                edits (default "qwen-flash")
        mcp_servers:    List of MCPServerConfig for MCP satellite servers
                        (empty = no MCP connections; HARNESS_MCP_SERVERS
                        env var is the env-based alternative)
        review_pass_enabled:    Run the independent post-run review pass
                                after self-claimed completions (default
                                False; env REVIEW_PASS_ENABLED)
        review_model_id:        Explicit reviewer model (default None =
                                cheapest configured chat model; env
                                REVIEW_MODEL_ID)
        skills_agent_enabled:   Register the use_skill tool and inject the
                                committed-skill catalog into agent system
                                prompts (default True; env
                                SKILLS_AGENT_ENABLED)
        domain_context_enabled: Inject domain RAG context into agent system
                                prompts when domain detection is confident
                                (default True; env DOMAIN_CONTEXT_ENABLED)
        user_profile_context_enabled: Inject known-user preference context
                                into agent system prompts (default True;
                                env USER_PROFILE_CONTEXT_ENABLED)
    """
    harness_name: str = "Model Harness"
    debug: bool = False
    log_level: str = "INFO"
    data_dir: str = "data"
    default_model: str = "kimi-for-coding"
    providers: list[ProviderConfig] = field(default_factory=lambda: list(DEFAULT_PROVIDERS))
    # Remote (OpenAI-compatible) embeddings endpoint used when the optional
    # local sentence-transformers engine is not installed.
    embedding_model: str = "text-embedding-3-small"
    embedding_base_url: str = ""
    embedding_api_key_env: str = "OPENAI_API_KEY"
    # Inject relevant memories into direct-mode chat (POST /api/query
    # without use_agent). Default ON; set False to revert to the pre-fix
    # behavior (no memory in direct chat) without a code change.
    direct_chat_memory_recall: bool = True
    # Server-side conversation history for direct-mode chat: prior turns
    # of the session are sent with each prompt (default ON, last 20
    # turns). Set direct_chat_history_enabled=False to revert to
    # stateless one-shot prompts without a code change.
    direct_chat_history_enabled: bool = True
    direct_chat_history_max_turns: int = 20
    # Detect explicit "remember …" intents in direct-mode chat and propose
    # the fact with a confirmation card instead of calling the model
    # (default ON; False treats them as normal prompts).
    direct_chat_memory_proposals: bool = True
    # Spoken-intent reconstruction and discussion (POST /api/voice/intent
    # and /api/voice/discuss). Default ON with an inexpensive model;
    # unavailable models degrade to raw-transcript/structured fallbacks.
    voice_intent_enabled: bool = True
    voice_intent_model: str = "qwen-flash"
    voice_discuss_model: str = "qwen-flash"
    # MCP satellite servers to bridge into the tool registry at connect
    # time (see model_harness/mcp/). Empty by default — fully opt-in.
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)
    # Independent post-run review pass (Argus §3.2, agents/review.py):
    # after a self-claimed successful agent run, a fresh reviewer model
    # call checks the artifact/trace evidence and returns a verdict. Off
    # by default; env REVIEW_PASS_ENABLED=true enables, REVIEW_MODEL_ID
    # pins the reviewer model (default: cheapest configured chat model).
    review_pass_enabled: bool = field(
        default_factory=lambda: os.environ.get("REVIEW_PASS_ENABLED", "")
        .strip().lower() in ("1", "true", "yes", "on")
    )
    #: Reviewer/supervisor model. Pinned to DeepSeek V4.1 Flash by default
    #: (2026-09-10, owner direction): it is the cheapest configured model per
    #: token AND the best-shaped one for supervision — 1M context, vision, and
    #: native prompt-cache pricing (a cache hit bills at 0.02x, off-peak at
    #: half rate), which is what makes watching every checkpoint affordable.
    #: Override with REVIEW_MODEL_ID; the generic "cheapest by table" fallback
    #: in agents/review.py still applies when Flash is not registered.
    review_model_id: Optional[str] = field(
        default_factory=lambda: os.environ.get("REVIEW_MODEL_ID")
        or "deepseek-flash"
    )
    # Model-visible skills (§2.3 of the 2026-08-15 opportunities plan):
    # register the use_skill tool and list committed skills in agent
    # system prompts. Default ON; admission-gated (candidates invisible).
    skills_agent_enabled: bool = field(
        default_factory=lambda: os.environ.get("SKILLS_AGENT_ENABLED", "")
        .strip().lower() not in ("0", "false", "no", "off")
    )
    # Domain context (H7 wired via the prompt-section pipeline): inject the
    # detected domain's knowledge-base context into agent system prompts.
    # Default ON; omitted automatically on low-confidence detection.
    domain_context_enabled: bool = field(
        default_factory=lambda: os.environ.get("DOMAIN_CONTEXT_ENABLED", "")
        .strip().lower() not in ("0", "false", "no", "off")
    )
    # User-profile context (H8 wired via the prompt-section pipeline):
    # inject the identified user's preferences into agent system prompts.
    # Default ON; requires the web layer to pass the caller's user_id.
    user_profile_context_enabled: bool = field(
        default_factory=lambda: os.environ.get(
            "USER_PROFILE_CONTEXT_ENABLED", ""
        ).strip().lower() not in ("0", "false", "no", "off")
    )
    # Subagent delegation (S3.2): register the `task` tool so a running
    # agent can spawn one scoped child agent. Default ON; children are
    # depth-capped at 1, mode-clamped to the parent, and budget-passed.
    subagent_tool_enabled: bool = field(
        default_factory=lambda: os.environ.get("SUBAGENT_TOOL_ENABLED", "")
        .strip().lower() not in ("0", "false", "no", "off")
    )

    def __post_init__(self):
        # Ensure data directory exists
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_yaml(cls, path: str) -> HarnessConfig:
        """Load config from a YAML file.

        Raises HarnessError if YAML parsing fails.
        """
        import yaml
        from model_harness.core.interfaces import HarnessError

        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f)
        except FileNotFoundError:
            raise HarnessError(
                code="CONFIG_FILE_NOT_FOUND",
                message=f"Config file not found: {path}",
                phase="H0",
            )
        except yaml.YAMLError as e:
            raise HarnessError(
                code="CONFIG_PARSE_ERROR",
                message=f"Failed to parse YAML config: {e}",
                phase="H0",
            )

        data = raw or {}
        providers = []
        for p in data.get("providers", []):
            providers.append(ProviderConfig(**p))

        mcp_servers = []
        for s in data.get("mcp_servers", []) or []:
            mcp_servers.append(MCPServerConfig.from_dict(s))

        return cls(
            harness_name=data.get("harness_name", "Model Harness"),
            debug=data.get("debug", False),
            log_level=data.get("log_level", "INFO"),
            data_dir=data.get("data_dir", "data"),
            default_model=data.get("default_model", "kimi-for-coding"),
            providers=providers or list(DEFAULT_PROVIDERS),
            embedding_model=data.get("embedding_model", "text-embedding-3-small"),
            embedding_base_url=data.get("embedding_base_url", ""),
            embedding_api_key_env=data.get("embedding_api_key_env", "OPENAI_API_KEY"),
            direct_chat_memory_recall=data.get("direct_chat_memory_recall", True),
            direct_chat_history_enabled=data.get("direct_chat_history_enabled", True),
            direct_chat_history_max_turns=data.get("direct_chat_history_max_turns", 20),
            direct_chat_memory_proposals=data.get("direct_chat_memory_proposals", True),
            voice_intent_enabled=data.get("voice_intent_enabled", True),
            voice_intent_model=data.get("voice_intent_model", "qwen-flash"),
            voice_discuss_model=data.get("voice_discuss_model", "qwen-flash"),
            mcp_servers=mcp_servers,
            review_pass_enabled=data.get(
                "review_pass_enabled",
                os.environ.get("REVIEW_PASS_ENABLED", "").strip().lower()
                in ("1", "true", "yes", "on"),
            ),
            review_model_id=data.get(
                "review_model_id", os.environ.get("REVIEW_MODEL_ID")
                or "deepseek-flash"
            ),
            skills_agent_enabled=data.get(
                "skills_agent_enabled",
                os.environ.get("SKILLS_AGENT_ENABLED", "").strip().lower()
                not in ("0", "false", "no", "off"),
            ),
            domain_context_enabled=data.get(
                "domain_context_enabled",
                os.environ.get("DOMAIN_CONTEXT_ENABLED", "").strip().lower()
                not in ("0", "false", "no", "off"),
            ),
            user_profile_context_enabled=data.get(
                "user_profile_context_enabled",
                os.environ.get(
                    "USER_PROFILE_CONTEXT_ENABLED", ""
                ).strip().lower() not in ("0", "false", "no", "off"),
            ),
        )

    def to_dict(self) -> dict:
        return {
            "harness_name": self.harness_name,
            "debug": self.debug,
            "log_level": self.log_level,
            "data_dir": self.data_dir,
            "default_model": self.default_model,
            "providers": [p.to_dict() for p in self.providers],
            "embedding_model": self.embedding_model,
            "embedding_base_url": self.embedding_base_url,
            "embedding_api_key_env": self.embedding_api_key_env,
            "direct_chat_memory_recall": self.direct_chat_memory_recall,
            "direct_chat_history_enabled": self.direct_chat_history_enabled,
            "direct_chat_history_max_turns": self.direct_chat_history_max_turns,
            "direct_chat_memory_proposals": self.direct_chat_memory_proposals,
            "voice_intent_enabled": self.voice_intent_enabled,
            "voice_intent_model": self.voice_intent_model,
            "voice_discuss_model": self.voice_discuss_model,
            "mcp_servers": [s.to_dict() for s in self.mcp_servers],
            "review_pass_enabled": self.review_pass_enabled,
            "review_model_id": self.review_model_id,
            "skills_agent_enabled": self.skills_agent_enabled,
            "domain_context_enabled": self.domain_context_enabled,
            "user_profile_context_enabled": self.user_profile_context_enabled,
            "subagent_tool_enabled": self.subagent_tool_enabled,
        }
