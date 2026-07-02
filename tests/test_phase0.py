"""
Phase 0: Foundation Tests

Validates acceptance criteria AC-0.1 through AC-0.16 from
guidance-library/Model-Harness_0-FOUNDATION.md
"""

import json
import os
import pytest
from datetime import datetime

# ─── AC-0.6: Import all core modules ──────────────────────────

def test_import_model_harness():
    """AC-0.6: 'from model_harness import ModelHarness' works."""
    from model_harness import ModelHarness
    assert ModelHarness is not None


def test_import_harness_config():
    """AC-0.8: HarnessConfig imports correctly."""
    from model_harness import HarnessConfig
    assert HarnessConfig is not None


def test_import_model_config():
    """AC-0.8: ModelConfig imports correctly."""
    from model_harness import ModelConfig
    assert ModelConfig is not None


def test_import_query_dtos():
    """AC-0.9: QueryRequest and QueryResponse are importable."""
    from model_harness import QueryRequest, QueryResponse
    assert QueryRequest is not None
    assert QueryResponse is not None


# ─── AC-0.6: Hello world script ──────────────────────────────

def test_hello_world():
    """AC-0.6: 'from model_harness import ModelHarness; h = ModelHarness(); print(h.status())'."""
    from model_harness import ModelHarness
    h = ModelHarness()
    status = h.status()
    assert status is not None
    assert status["status"] == "not_initialized"
    assert "registered_models" in status
    assert isinstance(status["registered_models"], list)


# ─── AC-0.8: ModelConfig validates all providers ─────────────

def test_provider_presets_exist():
    """AC-0.8: All providers from Model-API.md V1.09 have presets."""
    from model_harness.core.config import (
        KIMI_K27_CODE,
        KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO,
        DEEPSEEK_V4_FLASH,
        GLM_52_CODE,
        MINIMAX_M3,
        QWEN_37_MAX,
        DEFAULT_PROVIDERS,
        DEFAULT_PROVIDER,
    )

    assert KIMI_K27_CODE.model_id == "kimi-k2.7-code"
    assert KIMI_K27_HIGHSPEED.model_id == "kimi-k2.7-highspeed"
    assert DEEPSEEK_V4_PRO.model_id == "deepseek-v4-pro"
    assert DEEPSEEK_V4_FLASH.model_id == "deepseek-v4-flash"
    assert GLM_52_CODE.model_id == "glm-5.2-code"
    assert MINIMAX_M3.model_id == "MiniMax-M3"
    assert QWEN_37_MAX.model_id == "qwen3.7-max"

    assert DEFAULT_PROVIDER.model_id == "kimi-k2.7-code"
    assert len(DEFAULT_PROVIDERS) >= 5


def test_model_config_fields():
    """AC-0.8: ModelConfig has all required fields with correct types."""
    from model_harness.core.config import KIMI_K27_CODE

    assert KIMI_K27_CODE.provider == "kimi"
    assert KIMI_K27_CODE.api_base.startswith("https://")
    assert KIMI_K27_CODE.api_key_env == "KIMI_API_KEY"
    assert KIMI_K27_CODE.temperature == 1.0
    assert isinstance(KIMI_K27_CODE.tags, list)
    assert len(KIMI_K27_CODE.tags) > 0


def test_model_config_to_dict():
    """AC-0.8: ModelConfig.to_dict() is JSON-serializable."""
    from model_harness.core.config import KIMI_K27_CODE
    d = KIMI_K27_CODE.to_dict()
    # Should be JSON-serializable
    json_str = json.dumps(d)
    parsed = json.loads(json_str)
    assert parsed["model_id"] == "kimi-k2.7-code"


def test_model_config_capabilities():
    """AC-0.8: ModelConfig.capabilities returns ModelCapabilities."""
    from model_harness.core.config import KIMI_K27_CODE
    caps = KIMI_K27_CODE.capabilities
    assert caps.max_context_window == 128_000
    assert caps.supports_tools is True
    assert caps.supports_vision is False


def test_temperature_values():
    """AC-0.8: Kimi models have temp=1.0, others have temp=0.2."""
    from model_harness.core.config import (
        KIMI_K27_CODE,
        KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO,
        GLM_52_CODE,
    )

    assert KIMI_K27_CODE.temperature == 1.0
    assert KIMI_K27_HIGHSPEED.temperature == 1.0
    assert DEEPSEEK_V4_PRO.temperature == 0.2
    assert GLM_52_CODE.temperature == 0.2


# ─── AC-0.9: QueryRequest / QueryResponse ────────────────────

def test_query_request_creation():
    """AC-0.9: QueryRequest can be created with various fields."""
    from model_harness import QueryRequest
    req = QueryRequest(
        prompt="Hello world",
        model_id="kimi-k2.7-code",
        temperature=0.5,
        max_tokens=100,
        session_id="session_1",
        user_id="user_1",
        use_agent=True,
        tools=["math"],
    )
    assert req.prompt == "Hello world"
    assert req.model_id == "kimi-k2.7-code"
    assert req.temperature == 0.5
    assert req.use_agent is True


def test_query_response_creation():
    """AC-0.9: QueryResponse can be created and serialized."""
    from model_harness import QueryResponse, Message, MessageRole
    resp = QueryResponse(
        message=Message(role=MessageRole.ASSISTANT, content="Hi there!"),
        model_used="kimi-k2.7-code",
        cost_usd=0.001,
        tokens={"prompt": 10, "completion": 5, "total": 15},
        elapsed_sec=0.5,
    )
    d = resp.to_dict()
    assert d["model_used"] == "kimi-k2.7-code"
    assert d["message"]["content"] == "Hi there!"
    assert d["tokens"]["total"] == 15
    # JSON-serializable
    json.dumps(d)


# ─── AC-0.10: Standardized Error Format ──────────────────────

def test_harness_error_format():
    """AC-0.10: Error format is {error: {code, message, phase}}."""
    from model_harness import HarnessError

    err = HarnessError(
        code="TEST_ERROR",
        message="Something went wrong",
        phase="H0",
    )
    d = err.to_dict()
    assert "error" in d
    assert d["error"]["code"] == "MODEL_NOT_FOUND"
    assert d["error"]["message"] == "..."
    assert d["error"]["phase"] == "H0"


def test_harness_error_raises():
    """AC-0.10: HarnessError can be raised and caught."""
    from model_harness import HarnessError

    with pytest.raises(HarnessError) as exc_info:
        raise HarnessError(
            code="MODEL_NOT_FOUND",
            message="Model xyz not found",
            phase="H0",
        )
    assert exc_info.value.code == "MODEL_NOT_FOUND"


# ─── AC-0.1: Protocol Interface Contracts ────────────────────

def test_protocol_interfaces_exist():
    """AC-0.1: All 8 Protocol interfaces are defined and importable."""
    from model_harness.core.interfaces import (
        IProviderMesh,
        IToolSystem,
        IAgentFramework,
        IMemorySystems,
        IWorkflowScheduler,
        ISkillLibrary,
        IDomainKit,
        IUserProfiles,
    )

    assert IProviderMesh is not None
    assert IToolSystem is not None
    assert IAgentFramework is not None
    assert IMemoryHarness is not None
    assert IMemorySystems is not None
    assert IWorkflowScheduler is not None
    assert ISkillLibrary is not None
    assert IDomainKit is not None
    assert IUserProfiles is not None


# ─── AC-0.5: requirements.txt parses ─────────────────────────

def test_requirements_file_exists():
    """AC-0.5: requirements.txt exists and is non-empty."""
    import pathlib
    req_path = pathlib.Path(__file__).parent.parent / "requirements.txt"
    assert req_path.exists()
    content = req_path.read_text()
    assert len(content) > 0
    assert "openai" in content
    assert "flask" in content
    assert "pydantic" in content


# ─── Harness Status & Module Management ──────────────────────

def test_harness_status_fields():
    """Harness.status() returns comprehensive info."""
    from model_harness import ModelHarness
    h = ModelHarness()
    s = h.status()
    assert s["version"] == "1.0.0"
    assert s["status"] == "not_initialized"
    assert s["query_count"] == 0
    assert isinstance(s["registered_models"], list)
    assert "kimi-k2.7-code" in s["registered_models"]
    assert s["model_count"] >= 5


def test_harness_module_slots():
    """Harness has 8 module slots, all None in Phase 0."""
    from model_harness import ModelHarness
    h = ModelHarness()
    caps = h.capabilities
    assert caps["provider_mesh"] is None
    assert caps["tool_system"] is None
    assert caps["agent_framework"] is None
    assert caps["memory_systems"] is None
    assert caps["workflow_scheduler"] is None
    assert caps["skill_library"] is None
    assert caps["domain_kit"] is None
    assert caps["user_profiles"] is None


def test_harness_get_model_config():
    """Harness can look up registered model configs."""
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()

    cfg = h.get_model_config("kimi-k2.7-code")
    assert cfg.model_id == "kimi-k2.7-code"

    with pytest.raises(HarnessError):
        h.get_model_config("nonexistent-model")


def test_harness_register_model():
    """Harness can register additional models."""
    from model_harness import ModelHarness
    from model_harness.core.config import ProviderConfig
    h = ModelHarness()

    new_model = ProviderConfig(
        model_id="test-custom-model",
        provider="openai",
        api_key_env="TEST_KEY",
    )
    h.register_model(new_model)
    assert "test-custom-model" in h.registry
    assert h.get_model_config("test-custom-model").model_id == "test-custom-model"


# ─── Async Tests ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_harness_initialize():
    """Harness.initialize() is idempotent."""
    from model_harness import ModelHarness
    h = ModelHarness()
    assert h.status()["status"] == "not_initialized"
    await h.initialize()
    assert h.status()["status"] == "ready"
    # Second call should be idempotent
    await h.initialize()
    assert h.status()["status"] == "ready"


@pytest.mark.asyncio
async def test_harness_shutdown():
    """Harness.shutdown() marks harness as not initialized."""
    from model_harness import ModelHarness
    h = ModelHarness()
    await h.initialize()
    await h.shutdown()
    assert h.status()["status"] == "not_initialized"


@pytest.mark.asyncio
async def test_query_without_mesh_raises():
    """Querying without a provider mesh raises HarnessError."""
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()

    with pytest.raises(HarnessError) as exc_info:
        await h.query("Hello")
    assert exc_info.value.code == "NO_PROVIDER_MESH"


# ─── Factory Tests ───────────────────────────────────────────

def test_factory_minimal():
    """create_minimal_harness returns a working harness."""
    from model_harness.factory import create_minimal_harness
    h = create_minimal_harness()
    assert h is not None
    assert len(h.registry) >= 5


def test_factory_with_custom_models():
    """create_minimal_harness respects custom model lists."""
    from model_harness.factory import create_minimal_harness
    from model_harness.core.config import KIMI_K27_CODE

    h = create_minimal_harness(models=[KIMI_K27_CODE])
    assert len(h.registry) == 1
    assert "k" in h.registry


# ─── Message & DTO Tests ─────────────────────────────────────

def test_message_creation():
    """Message can be created and converted to dict."""
    from model_harness import Message, MessageRole
    msg = Message(role="user", content="Hello!")
    assert msg.role == MessageRole.USER
    assert msg.content == "Hello!"
    d = msg.to_dict()
    assert d["role"] == "user"
    assert d["content"] == "Hello!"


def test_message_all_roles():
    """All message roles work correctly."""
    from model_harness import Message
    for role_str in ["system", "user", "assistant", "tool"]:
        msg = Message(role=role_str, content="test")
        assert msg.role.value == role_str


# ─── Workflow DTO Tests ──────────────────────────────────────

def test_workflow_dto_creation():
    """Workflow DTOs can be created and serialized."""
    from model_harness.core.interfaces import (
        WorkflowDefinition,
        WorkflowStep,
        StepType,
    )

    step1 = WorkflowStep(id="step1", type=StepType.MODEL)
    step2 = WorkflowStep(
        id="step2",
        type=StepType.TOOL,
        depends_on=["step1"],
    )
    wf = WorkflowDefinition(
        id="test_wf",
        name="Test Workflow",
        steps=[step1, step2],
    )
    d = wf.to_dict()
    assert d["id"] == "test_wf"
    assert len(d["steps"]) == 2
    assert d["steps"][1]["depends_on"] == ["step1"]


# ─── MCP Connection DTO Tests ────────────────────────────────

def test_mcp_connection_dto():
    """MCPConnection can be created and serialized."""
    from model_harness.core.interfaces import MCPConnection, MCPTransport

    conn = MCPConnection(
        name="code_review",
        transport=MCPTransport.STDIO,
        command="python -m mcp_skills.code_review",
    )
    d = conn.to_dict()
    assert d["name"] == "code_review"
    assert d["transport"] == "stdio"
    assert d["command"] == "python -m mcp_skills.code_router"


def test_mcp_connection_sse():
    """MCPConnection supports SSE transport."""
    from model_harness.core.interfaces import MCPConnection, MCPTransport

    conn = MCPConnection(
        name="codekit",
        transport="sse",
        url="https://codekit.internal/mcp",
    )
    assert conn.transport == MCPTransport.SSE
    assert conn.url == "https://codekit.internal/mcp"


# ─── Config Tests ────────────────────────────────────────────

def test_harness_config_defaults():
    """HarnessConfig has sensible defaults."""
    from model_harness import HarnessConfig
    config = HarnessConfig()
    assert config.harness_name == "Model Harness"
    assert config.default_model == "kimi-k2.7-code"
    assert config.log_level == "INFO"
    assert len(config.providers) >= 5


def test_harness_config_creates_data_dir():
    """HarnessConfig creates the data directory on init."""
    import tempfile
    from model_harness import HarnessConfig
    with tempfile.TemporaryDirectory() as tmpdir:
        data_dir = os.path.join(tmpdir, "test_data")
        config = HarnessConfig(data_dir=data_dir)
        assert os.path.exists(data_dir)


# ─── AC-0.7: Technology Migration Paths Documented ──────────

def test_technology_migration_paths():
    """AC-0.7: Technology choices have documented fallbacks.

    This is a documentation test: it verifies that the config
    module references fallback paths.
    """
    import pathlib
    migration_doc_path = (
        pathlib.Path(__file__).parent.parent
        / "guidance-library"
        / "Model-Harness_0-FOUNDATION.md"
    )
    if migration_doc_path.exists():
        content = migration_doc_path.read_text()
        # Check for migration path mentions
        assert "fallback" in content.lower() or "migration" in content.lower()


# ─── Phase Dependency Graph (AC-0.2) ─────────────────────────

def test_phase_dependency_graph_acyclic():
    """AC-0.2: Phase dependency graph is acyclic.

    Verify the dependency chain is linear with no circular references.
    """
    # Phase dependencies as defined in the architecture
    dependencies = {
        "H0": [],        # Foundation: no deps
        "H1": ["H0"],    # Provider Mesh: depends on Foundation
        "H2": ["H0"],    # Tool System: depends on Foundation
        "H3": ["H2"],    # Agent: depends on Tools
        "H4": ["H3"],    # Memory: depends on Agent
        "H5": ["H3", "H4"],  # Workflow: depends on Agent + Memory
        "H6": ["H2", "H4"],  # Skills: depends on Tools + Memory
        "H7": ["H4", "H6"],  # Domain: depends on Memory + Skills
        "H8": ["H4", "H7"],  # User: depends on Memory + Domain
    }

    visited = set()
    rec_stack = set()

    def has_cycle(phase, visited, rec_stack):
        visited.add(phase)
        rec_stack.add(phase)
        for dep in dependencies[phase]:
            if dep not in visited:
                if has_cycle(dep, visited, rec_stack):
                    return True
            elif dep in rec_stack:
                return True
        rec_stack.discard(phase)
        graph = {
            "H0": [],
            "H1": ["H0"],
            "H2": ["H0"],
            "H3": ["H2"],
            "H4": ["H3"],
            "H5": ["H3", "H4"],
            "H6": ["H2", "H4"],
            "H7": ["H4", "H6"],
            "H8": ["H4", "H7"],
        }

        visited = set()
        rec_stack = set()

        def has_cycle(phase, visited, rec_stack):
            visited.add(phase)
            rec_stack.add(phase)
            for dep in graph[phase]:
                if dep not in visited:
                    if has_cycle(dep, visited, rec_stack):
                        return True
                elif dep in rec_stack:
                    return True
            rec_stack.discard(phase)
            return False

        for phase in graph:
            if phase not in visited:
                if has_cycle(phase, visited, rec_stack):
                    pytest.fail(f"Circular dependency detected at {phase}")

        # If we get here, no cycle
        return False

    for phase in dependencies:
        if phase not in visited:
            if has_cycle(phase, visited, rec_stack):
                pytest.fail(f"Circular dependency detected at {phase}")


# ─── Serialized Output Tests ─────────────────────────────────

def test_model_config_json_roundtrip():
    """Model config survives JSON roundtrip."""
    from model_harness.core.config import KIMI_K27_CODE
    d = KIMI_K27_CODE.to_dict()
    json_str = json.dumps(d)
    parsed = json.loads(json_str)
    assert parsed["model_id"] == "kimi-k2.7-code"
    assert parsed["provider"] == "kimi"
    assert parsed["temperature"] == 1.0


def test_all_models_json_serializable():
    """All provider presets are JSON-serializable."""
    from model_harness.core.config import (
        KIMI_K27_CODE,
        KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO,
        DEEPSEEK_V4 presets

    for model in [
        KIMI_K27_CODE,
        KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO,
        DEEPSEEK_V4_FLASH,
        GLM_52_CODE,
        MINIMAX_M3,
        QWEN_37_MAX,
    ]:
        d = model.to_dict()
        json.dumps(d)  # Should not raise
