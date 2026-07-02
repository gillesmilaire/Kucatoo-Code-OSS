"""
Configuration dataclasses and provider presets for Model Harness.

All provider configurations match Model-API.md V1.09.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional


# ================================================================
# Provider Base URLs (from Model-API.md V1.09)
# ================================================================

PROVIDER_BASE_URLS = {
    "kimi": "https://api.moonshot.ai/v1",
    "glm": "https://api.z.ai/api/coding/paas/v4",
    "minimax": "https://api.minimax.io/v1",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
}

# Mapping provider -> default env var name
PROVIDER_ENV_VARS = {
    "kimi": "KIMI_API_KEY",
    "glm": "GLM_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "qwen": "QWEN_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
}


# ================================================================
# Model Capabilities
# ================================================================

@dataclass
class ModelCapabilities:
    """Describes what a model supports."""
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_streaming: bool = True
    supports_system_prompt: bool = True


# ================================================================
# Provider / Model Configuration
# ================================================================

@dataclass
class ProviderConfig:
    """Configuration for a single model/provider combination.

    Fields:
        model_id:          Unique model identifier (e.g. 'kimi-k2.7-code')
        provider:          Provider key (kimi, glm, deepseek, ...)
        api_base:          OpenAI-compatible base URL
        api_key_env:       Environment variable name holding the API key
        label:             Human-readable display name
        description:       Short description
        temperature:       Default temperature for this model
        system_prompt:     Optional system prompt prepended to every request
        omit_temperature:  If True, skip sending temperature param
        cost_per_1k_input:  Cost per 1K input tokens (USD)
        cost_per_1k_output: Cost per 1K output tokens (USD)
        max_context_window: Maximum context window in tokens
        supports_tools:    Whether model supports function-calling
        supports_vision:   Whether model accepts image inputs
        priority:          Routing priority (lower = higher priority)
        tags:              Categorization tags
    """
    model_id: str
    provider: str
    api_key_env: str = ""
    api_base: str = ""
    label: str = ""
    description: str = ""
    temperature: float = 0.2
    system_prompt: str = ""
    omit_temperature: bool = False
    cost_per_1k_input: float = 0.0
    cost_per_1k_output: float = 0.0
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    priority: int = 10
    tags: list[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.api_key_env:
            self.api_key_env = PROVIDER_ENV_VARS.get(self.provider, "OPENAI_API_KEY")
        if not self.api_base:
            self.api_base = PROVIDER_BASE_URLS.get(self.provider, "https://api.openai.com/v1")
        if not self.label:
            self.label = self.model_id
        if not self.tags:
            self.tags = [self.provider]

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return a ModelCapabilities object derived from this config."""
        return ModelCapabilities(
            max_context_window=self.max_context_window,
            supports_tools=self.supports_tools,
            supports_vision=self.supports_vision,
        )

    @property
    def api_key(self) -> Optional[str]:
        """Retrieve the actual API key from environment."""
        return os.environ.get(self.api_key_env)

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "model_id": self.model_id,
            "provider": self.provider,
            "api_base": self.api_base,
            "api_key_env": self.api_key_env,
            "label": self.label,
            "description": self.description,
            "temperature": self.temperature,
            "system_prompt": self.system_prompt,
            "omit_temperature": self.omit_temperature,
            "cost_per_1k_input": self.cost_per_1k_input,
            "cost_per_1k_output": self.cost_per_1k_output,
            "max_context_window": self.max_context_window,
            "supports_tools": self.supports_tools,
            "supports_vision": self.supports_vision,
            "priority": self.priority,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ProviderConfig":
        """Create from a dictionary."""
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# Alias for backward compatibility and semantic clarity
ModelConfig = ProviderConfig


# ================================================================
# Provider Presets (from Model-API.md V1.09)
# ================================================================

KIMI_K27_CODE = ProviderConfig(
    model_id="kimi-k2.7-code",
    provider="kimi",
    api_key_env="KIMI_API_KEY",
    label="kimi-k2.7-code",
    description="Moonshot Kimi 128K context window",
    temperature=1.0,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=1,
    tags=["kimi", "code", "reasoning"],
)

KIMI_K27_HIGHSPEED = ProviderConfig(
    model_id="kimi-k2.7-highspeed",
    provider="kimi",
    api_key_env="KIMI_API_KEY",
    label="Kimi K2.7 Highspeed",
    description="Moonshot Kimi K2.7 low-latency variant",
    temperature=1.0,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=2,
    tags=["kimi", "fast"],
)

GLM_52_CODE = ProviderConfig(
    model_id="glm-5.2-code",
    provider="glm",
    api_key_env="GLM_API_KEY",
    label="GLM 5.2 Code",
    description="Zhipu GLM 5.2 optimized for code generation",
    temperature=0.2,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=3,
    tags=["glm", "code"],
)

MINIMAX_M3 = ProviderConfig(
    model_id="MiniMax-M3",
    provider="minimax",
    api_key_env="MINIMAX_API_KEY",
    label="MiniMax M3",
    description="MiniMax M3 multimodal model",
    temperature=0.2,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=5,
    tags=["minimax", "multimodal"],
)

QWEN_37_MAX = ProviderConfig(
    model_id="qwen3.7-max",
    provider="qwen",
    api_key_env="QWEN_API_KEY",
    label="Qwen 3.7 Max",
    description="Alibaba Qwen 3.7 Max multimodal",
    temperature=0.2,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=4,
    tags=["qwen", "multimodal"],
)

DEEPSEEK_V4_PRO = ProviderConfig(
    model_id="deepseek-v4-pro",
    provider="deepseek",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Pro",
    description="DeepSeek V4 Pro multimodal model",
    temperature=0.2,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=3,
    tags=["deepseek", "reasoning"],
)

DEEPSEEK_V4_FLASH = ProviderConfig(
    model_id="deepseek-v4-flash",
    provider="deepseek",
    api_key_env="DEEPSEEK_API_KEY",
    label="DeepSeek V4 Flash",
    description="DeepSeek V4 fast/efficient variant",
    temperature=0.2,
    max_context_window=128_000,
    supports_tools=True,
    supports_vision=False,
    priority=4,
    tags=["deepseek", "fast"],
)

# ================================================================
# Default Collections
# ================================================================

DEFAULT_PROVIDER = KIMI_K27_CODE

DEFAULT_PROVIDERS = [
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    GLM_52_CODE,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    MINIMAX_M3,
    QWEN_37_MAX,
]


# ================================================================
# Harness Configuration
# ================================================================

@dataclass
class HarnessConfig:
    """Top-level configuration for the Model Harness.

    Fields:
        harness_name:    Display name for this harness instance
        debug:           Enable debug mode
        log_level:       Logging level (DEBUG, INFO, WARNING, ERROR)
        default_model:   Default model_id when none specified
        data_dir:        Directory for runtime data (databases, state)
        providers:       List of ProviderConfig objects
        default_routing_strategy: Default routing strategy name
    """
    harness_name: str = "Model Harness"
    debug: bool = False
    log_level: str = "INFO"
    default_model: str = "kimi-k2.7-code"
    default_routing_strategy: str = "priority"
    data_dir: str = "data"
    providers: list[ProviderConfig] = field(default_factory=lambda: list(DEFAULT_PROVIDERS))

    # Memory config
    stm_enabled: bool = True
    mtm_enabled: bool = True
    ltm_enabled: bool = True
    ltm_vector_store: str = "chromadb"
    ltm_embedding_model: str = "all-MiniLM-L6-v2"

    # Agent config
    agent_default_strategy: str = "react"
    agent_max_steps: int = 15
    agent_enable_planning: bool = True
    agent_enable_self_correction: bool = True

    # MCP config
    mcp_enabled: bool = False
    mcp_connection_timeout_sec: float = 30.0

    def __post_init__(self):
        if not os.path.exists(self.data_dir):
            os.makedirs(self.data_dir, exist_ok=True)

    def to_dict(self) -> dict:
        return {
            "harness_name": self.harness_name,
            "debug": self.debug,
            "log_level": self.log_level,
            "default_model": self.default_model,
            "default_routing_strategy": self.default_routing_strategy,
            "data_dir": self.data_dir,
            "providers": [p.to_dict() for p in self.providers],
        }

    @classmethod
    def from_yaml(cls, path: str) -> "HarnessConfig":
        """Load configuration from a YAML file (requires PyYAML)."""
        import yaml  # type: ignore
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        providers = []
        for p in data.pop("providers", []):
            providers.append(ProviderConfig.from_dict(p))
        data["providers"] = providers
        # Map known YAML keys to dataclass fields
        known_keys = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known_keys)
