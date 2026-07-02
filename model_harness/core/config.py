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
from typing import Any, Optional


# ═══════════════════════════════════════════════════════════════
# Provider Base URLs (from Model-API.md V1.09)
# ═══════════════════════════════════════════════════════════════

PROVIDER_BASE_URLS: dict[str, str] = {
    "kimi":     "https://api.moonshot.cn/v1",
    "glm":      "https://open.bigmodel.cn/api/paas/v4",
    "minimax":  "https://api.minimax.io/v1",
    "qwen":     "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "deepseek": "https://api.deepseek.com",
}


# ═══════════════════════════════════════════════════════════════
# Data Models
# ═══════════════════════════════════════════════════════════════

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

    def to_dict(self) -> dict:
        return {
            "max_context_window": self.max_context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "supports_structured_output": self.supports_structured_output,
            "supports_streaming": self.supports_streaming,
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
        priority:           Routing priority (lower = preferred)
        tags:               Free-form tags for categorization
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
    priority: int = 5
    tags: list[str] = field(default_factory=list)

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
        )

    def get_api_key(self) -> Optional[str]:
        """Resolve the API key — direct key takes priority, then env var."""
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env)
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
            "priority": self.priority,
            "tags": list(self.tags),
            "has_api_key": self.has_api_key(),
        }


# Alias for clarity — PRD refers to "ModelConfig" in some contexts
ModelConfig = ProviderConfig


# ═══════════════════════════════════════════════════════════════
# Provider Presets (from Model-API.md V1.09)
# ═══════════════ Protocol (OpenAI SDK)
    # ────────────────────────
    model_id: str
    provider: str
    api_base: str
    api_key_env: str
    label: str
    description: str
    temperature: float
    cost_per_1k_input: float
    cost_per_1k_output: float
    max_context_window: int
    supports_tools: bool
    supports_vision: bool
    priority: int
    tags: list[str]
    has_api_key: bool  # computed, not serialized to key material


KIMI_K27_CODE = ProviderConfig(
    model_id="kimi-k2.7-code",
    provider="kimi",
    api_base="https://api.moonshot.cn/v1",
    api_key_env="KIMI_API_KEY",
    label="kimi-k2.7-code",
    description="Moonshot Kimi K2.7 — 128K context, code-optimized",
    temperature=1.0,
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=1,
    tags=["kimi", "moonshot", "code", "reasoning"],
)

KIMI_K27_HIGHSPEED = ProviderConfig(
    model_id="kimi-k2.7-highspeed",
    provider="kapi.moonshot.cn/v1",
    api_key_env="KIMI_API_KEY",
    label="Kimi K2.7 Highspeed",
    description="Moonshot Kimi K2.7 — low-latency variant for fast responses",
    temperature=1.0,
    cost_per_1k_input=0.0005,
    cost_per_1k_output=0.001,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=2,
    tags=["kimi", "moonshot", "highspeed", "fast"],
)

DEEPSEEK_V4_PRO = ProviderConfig(
    model_id="deepseek-v4-pro",
    provider="deepseek",
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Pro",
    description="DeepSeek V4 Pro — professional-grade reasoning & multimodal",
    temperature=0.2,
    cost_per_1k_input=0.004,
    cost_per_1k_output=0.012,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=3,
    tags=["deepseek", "pro", "reasoning", "multimodal"],
)

DEEPSEEK_V4_FLASH = ProviderConfig(
    model_id="deepseek-v4-flash",
    provider="deepseek",
    api_base="https://api.deepseek.com",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Flash",
    description="DeepSeek V4 Flash — fast, cost-effective variant",
    temperature=0.2,
    cost_per_1k_input=0.002,
    cost_per_1k_output=0.006,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=4,
    tags=["deepseek", "flash", "fast", "cheap"],
)

GLM_52_CODE = ProviderConfig(
    model_id="glm-5.2-code",
    provider="glm",
    api_base="https://open.bigmodel.cn/api/paas/v4",
    api_key_env="GLM_API_KEY",
    label="GLM 5.2 Code",
    description="Zhipu GLM 5.2 — optimized for code generation",
    temperature=0.2,
    cost_per_1k_input=0.003,
    cost_uk",  # restore original
    cost_per_1k_output=0.008,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=3,
    tags=["glm", "zhipu", "code", "multimodal"],
)

MINIMAX_M3 = ProviderConfig(
    model_id="MiniMax-M3",
    provider="minimax",
    api_base="https://api.minimax.io/v1",
    api_key_env="MINIMAX_API_KEY",
    label="MiniMax M3",
    description="MiniMax M3 — multimodal model",
    temperature=0.2,
    cost_per_1k_input=0.002,
    cost_per_1k_output=0.006,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=True,
    priority=5,
    tags=["minimax", "multimodal"],
)

QWEN_37_MAX = ProviderConfig(
    model_id="qwen3.7-max",
    provider="qwen",
    api_base="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    api_key_env="QWEN_API_KEY",
    label="Qwen 3.7 Max",
    description="Alibaba Qwen 3.7 Max — multimodal model",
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
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    GLM_52_CODE,
]


# ═══════════════════════════════════════════════════════════════
# Harness Config
# ═══════════════════════════════════════════════════════════════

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
    """
    harness_name: str = "Model Harness"
    debug: bool = False
    log_level: str = "INFO"
    data_dir: str = "data"
    default_model: str = "kimi-k2.7-code"
    providers: list[ProviderConfig] = field(default_factory=lambda: list(DEFAULT_PROVIDERS))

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

        return cls(
            harness_name=data.get("harness_name", "Model Harness"),
            debug=data.get("debug", False),
            log_level=data.get("log_level", "INFO"),
            data_dir=data.get("data_dir", "data"),
            default_model=data.get("default_model", "kimi-k2.7-code"),
            providers=providers or list(DEFAULT_PROVIDERS),
        )

    def to_dict(self) -> dict:
        return {
            "harness_name": self.harness_name,
            "debug": self.debug,
            "log_level": self.log_level,
            "data_dir": self.data_dir,
            "default_model": self.default_model,
            "providers": [p.to_dict() for p in self.providers],
        }
