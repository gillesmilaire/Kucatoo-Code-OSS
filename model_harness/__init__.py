"""
Model Harness - Unified AI Orchestration Layer

Public API exports for plug-and-play model middleware.

Usage:
    from model_harness import ModelHarness, HarnessConfig
    h = ModelHarness()
    print(h.status())
"""

from model_harness.core.config import (
    HarnessConfig,
    ModelConfig,
    ProviderConfig,
    ModelCapabilities,
    DEFAULT_PROVIDERS,
    DEFAULT_PROVIDER,
)
from model_harness.core.harness import ModelHarness
from model_harness.core.interfaces import (
    # DTOs
    Message,
    MessageRole,
    QueryRequest,
    QueryResponse,
    HarnessError,
    MCPConnection,
    MCPTransport,
    WorkflowDefinition,
    WorkflowStep,
    StepType,
    # Protocol interfaces
    IProviderMesh,
    IToolSystem,
    IAgentFramework,
    IMemorySystems,
    IWorkflowScheduler,
    ISkillLibrary,
    IDomainKit,
    IUserProfiles,
)

__version__ = "1.0.0"
__all__ = [
    # Core
    "ModelHarness",
    "HarnessConfig",
    "ProviderConfig",
    "ModelConfig",
    "ModelCapabilities",
    "DEFAULT_PROVIDERS",
    "DEFAULT_PROVIDER",
    # DTOs
    "Message",
    "MessageRole",
    "QueryRequest",
    "QueryResponse",
    "HarnessError",
    "MCPConnection",
    "MCPTransport",
    "WorkflowDefinition",
    "WorkflowStep",
    "StepType",
    # Interfaces
    "IProviderMesh",
    "IToolSystem",
    "IAgentFramework",
    "IMemorySystems",
    "IWorkflowScheduler",
    "ISkillLibrary",
    "IDomainKit",
    "IUserProfiles",
]
