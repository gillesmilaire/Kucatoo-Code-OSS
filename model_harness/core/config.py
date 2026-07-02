"""
Core configuration for the Model Harness.

Technology choices locked per Phase 0 PRD:
    - Python 3.11+
    - Pydantic for validation
    - JSON for serialization
    - ChromaDB for vector store (MVP)
    - APScheduler for task scheduling
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path


@dataclass
class ProviderConfig:
    """Configuration for an individual AI provider."""
    model_id: str
    provider: str
    api_base: str
    api_key_env: str                          # Env var name
    cost_per_1k_input: float = 0.0
    cost_per_1k_output: float = 0.0
    max_context_window: int = 128_000
    supports_tools: bool = True
    supports_vision: bool = False
    supports_structured_output: bool = False
    priority: int = 10
    rate_limit_rpm: int = 60
    tags: list[str] = field(default_factory=list)


@dataclass
class MemoryConfig:
    """Configuration for the three-tier memory system."""
    # STM
    stm_enabled: bool = True
    stm_max_messages: int = 100

    # MTM
    mtm_enabled: bool = True
    mtm_db_path: str = "data/mtm.db"          # SQLite path

    # LTM
    ltm_enabled: bool = True
    ltm_vector_store: str = "chromadb"        # chromadb | faiss | qdrant
    ltm_collection_name: str = "harness_ltm"
    ltm_embedding_provider: str = "local"     # local | openai | model_api
    ltm_embedding_model: str = "all-MiniLM-L6-v2"
    ltm_default_k: int = 10

    # General
    data_dir: str = "data"


@dataclass
class AgentConfig:
    """Configuration for the agent framework."""
    default_strategy: str = "react"           # react | plan_and_solve | cot
    max_steps: int = 15
    max_retries: int = 3
    enable_self_correction: bool = True
    enable_planning: bool = True
    tool_confirmation_threshold: str = "write"  # Tool category requiring approval


@dataclass
class WorkflowConfig:
    """Configuration for the workflow engine."""
    max_concurrent_steps: int = 10
    default_timeout_sec: float = 300.0
    state_backend: str = "file"               # file | sqlite | redis
    state_dir: str = "data/workflows"
    cron_timezone: str = "UTC"


@dataclass
class MCPClientConfig:
    """Configuration for the MCP client (connects to skill/domain servers)."""
    enabled: bool = True
    connection_timeout_sec: float = 30.0
    tool_cache_ttl_sec: float = 300.0         # How long to cache discovered tools
    max_reconnect_attempts: int = 3
    servers: list[dict] = field(default_factory=list)
    # servers: [{"name": "code_review", "transport": "stdio", "command": "python -m skills.code_review"}, ...]


@dataclass
class HarnessConfig:
    """Master configuration for the Model Harness."""

    # General
    harness_name: str = "Model Harness"
    debug: bool = False
    log_level: str = "INFO"

    # Providers (H1)
    providers: list[ProviderConfig] = field(default_factory=list)
    default_model: str = ""
    default_routing_strategy: str = "least_cost"   # least_cost | least_latency | round_robin

    # Tool System (H2)
    tool_sandbox_enabled: bool = True
    tool_default_timeout_sec: float = 30.0

    # MCP Client
    mcp: MCPClientConfig = field(default_factory=MCPClientConfig)

    # Memory (H4)
    memory: MemoryConfig = field(default_factory=MemoryConfig)

    # Agent (H3)
    agent: AgentConfig = field(default_factory=AgentConfig)

    # Workflow (H5)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)

    # User Profiles (H8)
    user_profiles_enabled: bool = True
    user_profiles_db_path: str = "data/users.db"

    # Data directory
    data_dir: str = "data"

    def ensure_directories(self) -> None:
        """Create required data directories."""
        dirs = [
            self.data_dir,
            str(Path(self.memory.mtm_db_path).parent),
            self.workflow.state_dir,
            str(Path(self.user_profiles_db_path).parent),
        ]
        for d in dirs:
            Path(d).mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_yaml(cls, path: str) -> "HarnessConfig":
        """Load configuration from a YAML file."""
        import yaml
        with open(path) as f:
            data = yaml.safe_load(f)
        return cls(**data)

    @classmethod
    def from_json(cls, path: str) -> "HarnessConfig":
        """Load configuration from a JSON file."""
        import json
        with open(path) as f:
            data = json.load(f)
        return cls(**data)


# ─── Pre-configured provider presets ───────────────────────────────

KIMI_K27_CODE = ProviderConfig(
    model_id="kimi-k2.7-code",
    provider="kimi",
    api_base="https://api.moonshot.cn/v1",
    api_key_env="KIMI_API_KEY",
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=128_000,
    supports_tools=True,
    priority=1,
)

KIMI_K27_HIGHSPEED = ProviderConfig(
    model_id="kimi-k2.7-highspeed",
    provider="kimi",
    api_base="https://api.moonshot.cn/v1",
    api_key_env="KIMI_API_KEY",
    cost_per_1k_input=0.0005,
    cost_per_1k_output=0.001,
    max_context_window=128_000,
    supports_tools=True,
    priority=2,
    tags=["fast", "cheap"],
)

DEEPSEEK_V4_PRO = ProviderConfig(
    model_id="deepseek-v4-pro",
    provider="deepseek",
    api_base="https://api.deepseek.com/v1",
    api_key_env="DEEPSEEK_API_KEY",
    cost_per_1k_input=0.002,
    cost_per_1k_output=0.004,
    max_context_window=128_000,
    supports_tools=True,
    priority=1,
)

DEEPSEEK_V4_FLASH = ProviderConfig(
    model_id="deepseek-v4-flash",
    provider="deepseek",
    api_base="https://api.deepseek.com/v1",
    api_key_env="DEEPSEEK_API_KEY",
    cost_per_1k_input=0.0003,
    cost_per_1k_output=0.0006,
    max_context_window=128_000,
    supports_tools=True,
    priority=3,
    tags=["fast", "cheap"],
)

GLM_52_CODE = ProviderConfig(
    model_id="glm-5.2-code",
    provider="glm",
    api_base="https://open.bigmodel.cn/api/paas/v4",
    api_key_env="GLM_API_KEY",
    cost_per_1k_input=0.001,
    cost_per_1k_output=0.002,
    max_context_window=128_000,
    supports_tools=True,
    priority=2,
)

# Default provider lineup
DEFAULT_PROVIDERS = [
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    GLM_52_CODE,
]
