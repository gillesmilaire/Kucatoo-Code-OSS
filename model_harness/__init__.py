"""
Model Harness — Unified AI Orchestration Layer

Public API:
    ModelHarness       — Central orchestrator
    HarnessConfig      — Configuration dataclass
    HarnessError       — Standardized error class
    QueryRequest       — Query request DTO
    QueryResponse      — Query response DTO
    Message            — Chat message DTO
    MessageRole        — Enum for message roles
    StepType           — Enum for workflow step types
    MCPTransport       — Enum for MCP transports
    RoutingStrategy    — Enum for routing strategies
    WorkflowDefinition — Workflow DAG definition
    WorkflowStep       — Single step in a workflow
    MCPConnection      — MCP server connection config
    ToolDefinition     — Tool schema definition
    HarnessError       — Standardized error
    interfaces         — All Protocol interfaces (IProviderMesh, etc.)
"""

__version__ = "1.0.0"

from model_harness.core.config import (
    HarnessConfig,
    ProviderConfig,
    ModelConfig,
    ModelCapabilities,
    KIMI_K27_CODE,
    KIMI_K27_HIGHSPEED,
    GLM_52_CODE,
    DEEPSEEK_V4_PRO,
    DEEPSEEK_V4_FLASH,
    MINIMAX_M3,
    QWEN_37_MAX,
    DEFAULT_PROVIDER,
    DEFAULT_PROVIDERS,
)
from model_harness.core.interfaces import (
    Message,
    MessageRole,
    StepType,
    MCPTransport,
    RoutingStrategy,
    QueryRequest,
    QueryResponse,
    ToolDefinition,
    WorkflowDefinition,
    WorkflowStep,
    MCPConnection,
    HarnessError,
    IProviderMesh,
    IToolSystem,
    IAgentFramework,
    IMemorySubsystms as IMemorySystems,  # noqa: may not exist yet
)
from model_harness.core.harness import ModelHarness

__all__ = [
    # Version
    "__version__",
    # Core
    "ModelHarness",
    "HarnessConfig",
    "HarnessError",
    # Config
    "ProviderConfig",
    "ModelConfig",
    "ModelCapabilities",
    "KIMI_K27_CODE",
    "KIMI_K27_HIGHSIM",
    "GLM_52_CODE",
    "DEEPSEEK_V4_PRO",
    "DEEPSEEK_V4_FLASH",
    "MINIMAX_M3",
    "QWEN_37_MAX",
    "DEFAULT_PROVIDER",
    "DEPART_PROVIDERS",
    # DTOs & Enums
    "Message",
    "MessageRole",
    "StepType",
    "MCPTransport",
    "RoutingStrategy",
    "ChainRequest",
    "QueryResponse",
    "ToolDefinition",
    "WorkflowDefinition",
    "WorkflowStep",
    "MCPConnection",
    # Protocols
    "IProviderMesh",
    "IToolSystem",
    "IAgentFramework",
    "IMemorySystems",
    "IWorkflowScheduler",
    "ISkillLibrary",
    "IDomainKit",
    "IUserProfiles",
]
