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


# ==================================================================
# Provider Base URLs (from Model-API.md V1.09)
# ==================================================================

PROVIDER_BASE_URLS: dict[str, str] = {
    "kimi":     "https://api.moonshot.ai/v1",
    "glm":      "https://api.z.ai/api/coding/paas/v4",
    "minimax":  "https://api.minimax.io/v1",
    "qwen":     "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "deepseek": "https://api.deepseek.com",
}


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
        model_id:           Unique model identifier (e.g., "kimi-k2.7-code")
        provider:           Provider key (e.g., "kimi", "glm", "deepseek")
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
        supports_thinking_toggle: Whether this model accepts a
                            ``thinking: {"type": "enabled"|"disabled"}``
                            parameter (Kimi K2.x-style thinking toggle)
        supports_prompt_cache: Whether this provider does automatic
                            server-side prompt-prefix caching and reports
                            cache counters in usage (Kimi/Moonshot, DeepSeek).
                            Observability only — no request change.
        priority:           Routing priority (lower = preferred)
        tags:               Free-form tags for categorization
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
    system_prompt: str = ""
    cost_per_1k_input: float = 0.001
    cost_per_1k_output: float = 0.002
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_reasoning_effort: bool = False
    reasoning_efforts: list[str] = field(default_factory=list)
    supports_thinking_toggle: bool = False
    supports_prompt_cache: bool = False
    priority: int = 5
    tags: list[str] = field(default_factory=list)
    extra_headers: dict = field(default_factory=dict)
    # Secondary env var tried when api_key_env is unset (e.g. Kucatoo uses
    # MOONSHOT_API_KEY for Kimi, ZAI_API_KEY for GLM).
    api_key_env_fallback: str = ""
    # Pinned top_p sent on every request when set (Kimi pins top_p=0.95).
    top_p: Optional[float] = None
    # Provider-specific body keys merged into every request's extra_body
    # (e.g. MiniMax M3 needs {"reasoning_split": True}).
    extra_body: dict = field(default_factory=dict)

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

    def get_api_key(self) -> Optional[str]:
        """Resolve the API key -- direct key, then primary env var, then fallback."""
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if key:
                return key
        if self.api_key_env_fallback:
            return os.environ.get(self.api_key_env_fallback)
        return None

    def has_api_key(self) -> bool:
        """Check if an API key is available."""
        return bool(self.get_api_key())

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "provider": self.provider,
            "api_base": self.api_base,
            "api_key_env": self.api_key_env,
            "label": self.label,
            "description": self.description,
            "temperature": self.temperature,
            "omit_temperature": self.omit_temperature,
            "cost_per_1k_input": self.cost_per_1k_input,
            "cost_per_1k_output": self.cost_per_1k_output,
            "max_context_window": self.max_context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "supports_reasoning_effort": self.supports_reasoning_effort,
            "reasoning_efforts": list(self.reasoning_efforts),
            "supports_thinking_toggle": self.supports_thinking_toggle,
            "supports_prompt_cache": self.supports_prompt_cache,
            "priority": self.priority,
            "tags": list(self.tags),
            "extra_headers": dict(self.extra_headers),
            "api_key_env_fallback": self.api_key_env_fallback,
            "top_p": self.top_p,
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


# ==================================================================
# Provider Presets (from Model-API.md V1.09)
# ==================================================================

KIMI_K27_CODE = ProviderConfig(
    model_id="kimi-k2.7-code",
    provider="kimi",
    api_base="https://api.moonshot.ai/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="kimi-k2.7-code",
    description="Moonshot Kimi K2.7 - 128K context, code-optimized",
    temperature=1.0,
    top_p=0.95,
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    # Moonshot does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K2.x controls thinking via thinking={"type": "enabled"|"disabled"}
    # (platform.kimi.ai/docs/api/chat), NOT reasoning_effort.
    supports_thinking_toggle=True,
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning"],
)

KIMI_K27_HIGHSPEED = ProviderConfig(
    model_id="kimi-k2.7-code-highspeed",
    provider="kimi",
    api_base="https://api.moonshot.ai/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K2.7 Highspeed",
    description="Moonshot Kimi K2.7 - low-latency code variant for fast responses",
    temperature=1.0,
    top_p=0.95,
    cost_per_1k_input=0.0005,
    cost_per_1k_output=0.001,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    # Moonshot does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K2.x controls thinking via thinking={"type": "enabled"|"disabled"}
    # (platform.kimi.ai/docs/api/chat), NOT reasoning_effort.
    supports_thinking_toggle=True,
    priority=2,
    tags=["kimi", "moonshot", "highspeed", "fast"],
)

KIMI_K3 = ProviderConfig(
    model_id="kimi-k3",
    provider="kimi",
    api_base="https://api.moonshot.ai/v1",
    api_key_env="KIMI_API_KEY",
    api_key_env_fallback="MOONSHOT_API_KEY",
    label="Kimi K3",
    description="Moonshot Kimi K3 - 1M context, flagship open-weight MoE, vision + reasoning",
    temperature=1.0,
    top_p=0.95,
    cost_per_1k_input=0.003,
    cost_per_1k_output=0.015,
    max_context_window=1_000_000,
    supports_tools=True,
    supports_vision=True,
    # Moonshot does automatic server-side prompt caching and reports
    # prompt_tokens_details.cached_tokens in usage.
    supports_prompt_cache=True,
    # Kimi K3 always reasons; reasoning_effort accepts low/high/max
    # (platform.kimi.ai/docs/api/chat).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "high", "max"],
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning", "multimodal", "flagship"],
)

DEEPSEEK_V4_PRO = ProviderConfig(
    model_id="deepseek-v4-pro",
    provider="deepseek",
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Pro",
    description="DeepSeek V4 Pro - professional-grade reasoning & multimodal",
    temperature=0.2,
    cost_per_1k_input=0.004,
    cost_per_1k_output=0.012,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    # DeepSeek does automatic server-side context caching and reports
    # prompt_cache_hit_tokens / prompt_cache_miss_tokens in usage.
    supports_prompt_cache=True,
    # DeepSeek V4 accepts top-level reasoning_effort: low/medium/high/max
    # (api-docs.deepseek.com/guides/thinking_mode).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "medium", "high", "max"],
    priority=3,
    tags=["deepseek", "pro", "reasoning", "multimodal"],
)

DEEPSEEK_V4_FLASH = ProviderConfig(
    model_id="deepseek-v4-flash",
    provider="deepseek",
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Flash",
    description="DeepSeek V4 Flash - fast, cost-effective variant",
    temperature=0.2,
    cost_per_1k_input=0.002,
    cost_per_1k_output=0.006,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    # DeepSeek does automatic server-side context caching and reports
    # prompt_cache_hit_tokens / prompt_cache_miss_tokens in usage.
    supports_prompt_cache=True,
    # DeepSeek V4 accepts top-level reasoning_effort: low/medium/high/max
    # (api-docs.deepseek.com/guides/thinking_mode).
    supports_reasoning_effort=True,
    reasoning_efforts=["low", "medium", "high", "max"],
    priority=4,
    tags=["deepseek", "flash", "fast", "cheap"],
)

GLM_52_CODE = ProviderConfig(
    model_id="glm-5.2",
    provider="glm",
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

QWEN_37_MAX = ProviderConfig(
    model_id="qwen3.7-max",
    provider="qwen",
    api_base="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    api_key_env="DASHSCOPE_API_KEY",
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


# Default model and provider list
DEFAULT_PROVIDER = KIMI_K27_CODE

DEFAULT_PROVIDERS: list[ProviderConfig] = [
    KIMI_K3,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    GLM_52_CODE,
    QWEN_37_MAX,
    MINIMAX_M3,
]


# ==================================================================
# MCP Server Config
# ==================================================================

@dataclass
class MCPServerConfig:
    """Configuration for one MCP satellite server (MCP-Arc.md).

    The harness is an MCP *client*: each entry describes an external
    server to spawn and bridge into the tool registry (stdio transport;
    SSE/HTTP transports are deferred).

    Fields:
        name:        Unique server label (used in logs and as the
                     ``"{name}__{tool}"`` prefix for bridged tools)
        command:     Executable to spawn (resolved via PATH if relative)
        args:        Command-line arguments
        env:         Extra environment variables for the subprocess
                     (merged over the inherited environment)
        enabled:     Master switch — disabled entries are skipped
        timeout_sec: Default per-request timeout
    """
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict = field(default_factory=dict)
    enabled: bool = True
    timeout_sec: float = 30.0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "enabled": self.enabled,
            "timeout_sec": self.timeout_sec,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MCPServerConfig":
        return cls(
            name=str(d["name"]),
            command=str(d.get("command", "")),
            args=[str(a) for a in (d.get("args") or [])],
            env={str(k): str(v) for k, v in (d.get("env") or {}).items()},
            enabled=bool(d.get("enabled", True)),
            timeout_sec=float(d.get("timeout_sec", 30.0)),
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
        mcp_servers:    List of MCPServerConfig for MCP satellite servers
                        (empty = no MCP connections; HARNESS_MCP_SERVERS
                        env var is the env-based alternative)
    """
    harness_name: str = "Model Harness"
    debug: bool = False
    log_level: str = "INFO"
    data_dir: str = "data"
    default_model: str = "kimi-k2.7-code"
    providers: list[ProviderConfig] = field(default_factory=lambda: list(DEFAULT_PROVIDERS))
    # Remote (OpenAI-compatible) embeddings endpoint used when the optional
    # local sentence-transformers engine is not installed.
    embedding_model: str = "text-embedding-3-small"
    embedding_base_url: str = ""
    embedding_api_key_env: str = "OPENAI_API_KEY"
    # MCP satellite servers to bridge into the tool registry at connect
    # time (see model_harness/mcp/). Empty by default — fully opt-in.
    mcp_servers: list[MCPServerConfig] = field(default_factory=list)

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
            default_model=data.get("default_model", "kimi-k2.7-code"),
            providers=providers or list(DEFAULT_PROVIDERS),
            embedding_model=data.get("embedding_model", "text-embedding-3-small"),
            embedding_base_url=data.get("embedding_base_url", ""),
            embedding_api_key_env=data.get("embedding_api_key_env", "OPENAI_API_KEY"),
            mcp_servers=mcp_servers,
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
            "mcp_servers": [s.to_dict() for s in self.mcp_servers],
        }
