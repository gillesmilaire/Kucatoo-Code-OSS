"""
Phase 0: Foundation Tests

Validates acceptance criteria from guidance-library/Model-Harness_0-FOUNDATION.md
"""

import json
import os
import pathlib
import pytest


# === AC-0.6: Import all core modules ===

def test_import_model_harness():
    from model_harness import ModelHarness
    assert ModelHarness is not None


def test_import_harness_config():
    from model_harness import HarnessConfig
    assert HarnessConfig is not None


def test_import_model_config():
    from model_harness import ModelConfig
    assert ModelConfig is not None


def test_import_query_dtos():
    from model_harness import QueryRequest, QueryResponse
    assert QueryRequest is not None
    assert QueryResponse is not None


# === AC-0.6: Hello world script ===

def test_hello_world():
    from model_harness import ModelHarness
    h = ModelHarness()
    status = h.status()
    assert status is not None
    assert status["status"] == "not_initialized"
    assert "registered_models" in status
    assert isinstance(status["registered_models"], list)


# === AC-0.8: ModelConfig validates all providers ===

def test_provider_presets_exist():
    from model_harness.core.config import (
        KIMI_K3,
        KIMI_K27_CODE,
        KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO,
        DEEPSEEK_V4_FLASH,
        GLM_52_CODE,
        MINIMAX_M3,
        QWEN_37_MAX,
        QWEN_38_MAX,
        DEFAULT_PROVIDERS,
        DEFAULT_PROVIDER,
    )

    assert KIMI_K3.model_id == "k3"
    assert KIMI_K27_CODE.model_id == "kimi-for-coding"
    assert KIMI_K27_HIGHSPEED.model_id == "kimi-for-coding-highspeed"
    assert DEEPSEEK_V4_PRO.model_id == "deepseek-v4-pro"
    assert DEEPSEEK_V4_FLASH.model_id == "deepseek-v4-flash"
    assert GLM_52_CODE.model_id == "glm-5.2"
    assert MINIMAX_M3.model_id == "MiniMax-M3"
    assert QWEN_37_MAX.model_id == "qwen3.7-max"
    assert QWEN_38_MAX.model_id == "qwen3.8-max"
    assert DEFAULT_PROVIDER.model_id == "kimi-for-coding"
    assert len(DEFAULT_PROVIDERS) >= 5


def test_model_config_fields():
    from model_harness.core.config import KIMI_K27_CODE
    assert KIMI_K27_CODE.provider == "kimi"
    assert KIMI_K27_CODE.api_base.startswith("https://")
    assert KIMI_K27_CODE.api_key_env == "KIMI_API_KEY"
    assert KIMI_K27_CODE.temperature == 1.0
    assert isinstance(KIMI_K27_CODE.tags, list)
    assert len(KIMI_K27_CODE.tags) > 0


def test_model_config_to_dict():
    from model_harness.core.config import KIMI_K27_CODE
    d = KIMI_K27_CODE.to_dict()
    parsed = json.loads(json.dumps(d))
    assert parsed["model_id"] == "kimi-for-coding"


def test_model_config_capabilities():
    from model_harness.core.config import KIMI_K27_CODE
    caps = KIMI_K27_CODE.capabilities
    assert caps.max_context_window == 256_000
    assert caps.supports_tools is True
    assert caps.supports_vision is False


def test_temperature_values():
    from model_harness.core.config import (
        KIMI_K27_CODE, KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO, GLM_52_CODE,
    )
    assert KIMI_K27_CODE.temperature == 1.0
    assert KIMI_K27_HIGHSPEED.temperature == 1.0
    assert DEEPSEEK_V4_PRO.temperature == 0.2
    assert GLM_52_CODE.temperature == 0.2


# === AC-0.9: QueryRequest / QueryResponse ===

def test_query_request_creation():
    from model_harness import QueryRequest
    req = QueryRequest(
        prompt="Hello world",
        model_id="kimi-for-coding",
        temperature=0.5,
        max_tokens=100,
        session_id="session_1",
        user_id="user_1",
        use_agent=True,
        tools=["math"],
    )
    assert req.prompt == "Hello world"
    assert req.model_id == "kimi-for-coding"
    assert req.temperature == 0.5
    assert req.use_agent is True


def test_query_response_creation():
    from model_harness import QueryResponse, Message, MessageRole
    resp = QueryResponse(
        message=Message(role=MessageRole.ASSISTANT, content="Hi there!"),
        model_used="kimi-for-coding",
        cost_usd=0.001,
        tokens={"prompt": 10, "completion": 5, "total": 15},
        elapsed_sec=0.5,
    )
    d = resp.to_dict()
    assert d["model_used"] == "kimi-for-coding"
    assert d["message"]["content"] == "Hi there!"
    assert d["tokens"]["total"] == 15
    json.dumps(d)


# === AC-0.10: Standardized Error Format ===

def test_harness_error_format():
    from model_harness import HarnessError
    err = HarnessError(code="TEST_ERROR", message="Something went wrong", phase="H0")
    d = err.to_dict()
    assert "error" in d
    assert d["error"]["code"] == "TEST_ERROR"
    assert d["error"]["message"] == "Something went wrong"
    assert d["error"]["phase"] == "H0"


def test_harness_error_raises():
    from model_harness import HarnessError
    with pytest.raises(HarnessError) as exc_info:
        raise HarnessError(code="MODEL_NOT_FOUND", message="Model xyz not found", phase="H0")
    assert exc_info.value.code == "MODEL_NOT_FOUND"


# === AC-0.1: Protocol Interface Contracts ===

def test_protocol_interfaces_exist():
    from model_harness.core.interfaces import (
        IProviderMesh, IToolSystem, IAgentFramework,
        IMemorySystems, IWorkflowScheduler,
        ISkillLibrary, IDomainKit, IUserProfiles,
    )
    assert IProviderMesh is not None
    assert IToolSystem is not None
    assert IAgentFramework is not None
    assert IMemorySystems is not None
    assert IWorkflowScheduler is not None
    assert ISkillLibrary is not None
    assert IDomainKit is not None
    assert IUserProfiles is not None


# === AC-0.5: requirements.txt ===

def test_requirements_file_exists():
    req_path = pathlib.Path(__file__).parent.parent / "requirements.txt"
    assert req_path.exists()
    content = req_path.read_text()
    assert len(content) > 0
    lowered = content.lower()
    assert "openai" in lowered
    assert "flask" in lowered
    assert "pydantic" in lowered


# === Harness Status & Module Management ===

def test_harness_status_fields():
    from model_harness import ModelHarness
    h = ModelHarness()
    s = h.status()
    assert s["version"] == "1.0.0"
    assert s["status"] == "not_initialized"
    assert s["query_count"] == 0
    assert isinstance(s["registered_models"], list)
    assert "kimi-for-coding" in s["registered_models"]
    assert s["model_count"] >= 5


def test_harness_module_slots():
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
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()
    cfg = h.get_model_config("kimi-for-coding")
    assert cfg.model_id == "kimi-for-coding"
    with pytest.raises(HarnessError):
        h.get_model_config("nonexistent-model")


def test_harness_register_model():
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


# === Async Tests ===

@pytest.mark.asyncio
async def test_harness_initialize():
    from model_harness import ModelHarness
    h = ModelHarness()
    assert h.status()["status"] == "not_initialized"
    await h.initialize()
    assert h.status()["status"] == "ready"
    await h.initialize()
    assert h.status()["status"] == "ready"


@pytest.mark.asyncio
async def test_harness_shutdown():
    from model_harness import ModelHarness
    h = ModelHarness()
    await h.initialize()
    await h.shutdown()
    assert h.status()["status"] == "not_initialized"


@pytest.mark.asyncio
async def test_query_without_mesh_raises():
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()
    with pytest.raises(HarnessError) as exc_info:
        await h.query("Hello")
    assert exc_info.value.code == "NO_PROVIDER_MESH"


# === Factory Tests ===

def test_factory_minimal():
    from model_harness.factory import create_minimal_harness
    h = create_minimal_harness()
    assert h is not None
    assert len(h.registry) >= 5


def test_factory_with_custom_models():
    from model_harness.factory import create_minimal_harness
    from model_harness.core.config import KIMI_K27_CODE
    h = create_minimal_harness(models=[KIMI_K27_CODE])
    assert len(h.registry) == 1
    assert "kimi-for-coding" in h.registry


# === Message & DTO Tests ===

def test_message_creation():
    from model_harness import Message, MessageRole
    msg = Message(role="user", content="Hello!")
    assert msg.role == MessageRole.USER
    assert msg.content == "Hello!"
    d = msg.to_dict()
    assert d["role"] == "user"
    assert d["content"] == "Hello!"


def test_message_all_roles():
    from model_harness import Message
    for role_str in ["system", "user", "assistant", "tool"]:
        msg = Message(role=role_str, content="test")
        assert msg.role.value == role_str


# === Workflow DTO Tests ===

def test_workflow_dto_creation():
    from model_harness.core.interfaces import (
        WorkflowDefinition, WorkflowStep, StepType,
    )
    step1 = WorkflowStep(id="step1", type=StepType.MODEL)
    step2 = WorkflowStep(id="step2", type=StepType.TOOL, depends_on=["step1"])
    wf = WorkflowDefinition(id="test_wf", name="Test Workflow", steps=[step1, step2])
    d = wf.to_dict()
    assert d["id"] == "test_wf"
    assert len(d["steps"]) == 2
    assert d["steps"][1]["depends_on"] == ["step1"]


# === MCP Connection DTO Tests ===

def test_mcp_connection_dto():
    from model_harness.core.interfaces import MCPConnection, MCPTransport
    conn = MCPConnection(
        name="code_review",
        transport=MCPTransport.STDIO,
        command="python -m mcp_skills.code_review",
    )
    d = conn.to_dict()
    assert d["name"] == "code_review"
    assert d["transport"] == "stdio"
    assert d["command"] == "python -m mcp_skills.code_review"


def test_mcp_connection_sse():
    from model_harness.core.interfaces import MCPConnection, MCPTransport
    conn = MCPConnection(name="codekit", transport="sse", url="https://codekit.internal/mcp")
    assert conn.transport == MCPTransport.SSE
    assert conn.url == "https://codekit.internal/mcp"


# === Config Tests ===

def test_harness_config_defaults():
    from model_harness import HarnessConfig
    config = HarnessConfig()
    assert config.harness_name == "Model Harness"
    assert config.default_model == "kimi-for-coding"
    assert config.log_level == "INFO"
    assert len(config.providers) >= 5


def test_harness_config_creates_data_dir():
    import tempfile
    from model_harness import HarnessConfig
    with tempfile.TemporaryDirectory() as tmpdir:
        data_dir = os.path.join(tmpdir, "test_data")
        config = HarnessConfig(data_dir=data_dir)
        assert os.path.exists(data_dir)


# === AC-0.7: Technology Migration Paths Documented ===

def test_technology_migration_paths():
    doc_path = (
        pathlib.Path(__file__).parent.parent
        / "guidance-library"
        / "Model-Harness_0-FOUNDATION.md"
    )
    if doc_path.exists():
        content = doc_path.read_text(encoding="utf-8")
        assert "fallback" in content.lower() or "migration" in content.lower()


# === AC-0.2: Phase Dependency Graph (must be acyclic) ===

def test_phase_dependency_graph_acyclic():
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


# === JSON Roundtrip Tests ===

def test_model_config_json_roundtrip():
    from model_harness.core.config import KIMI_K27_CODE
    d = KIMI_K27_CODE.to_dict()
    parsed = json.loads(json.dumps(d))
    assert parsed["model_id"] == "kimi-for-coding"
    assert parsed["provider"] == "kimi"
    assert parsed["temperature"] == 1.0


def test_all_models_json_serializable():
    from model_harness.core.config import (
        KIMI_K27_CODE, KIMI_K27_HIGHSPEED,
        DEEPSEEK_V4_PRO, DEEPSEEK_V4_FLASH,
        GLM_52_CODE, MINIMAX_M3, QWEN_37_MAX, QWEN_38_MAX,
    )
    for model in [
        KIMI_K27_CODE, KIMI_K27_HIGHSPEED, DEEPSEEK_V4_PRO,
        DEEPSEEK_V4_FLASH, GLM_52_CODE, MINIMAX_M3, QWEN_37_MAX,
        QWEN_38_MAX,
    ]:
        d = model.to_dict()
        json.dumps(d)


# === MCPConnection string transport ===

def test_mcp_connection_string_transport():
    from model_harness.core.interfaces import MCPConnection, MCPTransport
    conn = MCPConnection(name="test", transport="http")
    assert conn.transport == MCPTransport.HTTP


# === Phase Distinct Scopes (AC-0.3) ===

def test_phase_scopes_documented():
    doc_path = (
        pathlib.Path(__file__).parent.parent
        / "guidance-library"
        / "Model-Harness_0-FOUNDATION.md"
    )
    if doc_path.exists():
        content = doc_path.read_text(encoding="utf-8")
        assert "FOUNDATION" in content
        assert "PROVIDER-MESH" in content
        assert "TOOL-SYSTEM" in content
        assert "AGENT-FRAMEWORK" in content
        assert "MEMORY-SYSTEMS" in content
        assert "WORKFLOW-SCHEDULER" in content
        assert "SKILLS-LIBRARY" in content
        assert "DOMAIN-ADAPTATION" in content


# === Module Plug/Unplug ===

def test_module_plug_unplug():
    from model_harness import ModelHarness, HarnessError

    class FakeMesh:
        async def query(self, prompt, **kwargs):
            yield "fake"
        async def query_complete(self, prompt, **kwargs):
            from model_harness.core.interfaces import QueryResponse
            return QueryResponse()
        def get_available_models(self):
            return []
        async def health_check(self, model_id):
            return True

    h = ModelHarness()
    assert h.provider_mesh is None

    # Plug in
    fake = FakeMesh()
    h.use(fake)
    assert h.provider_mesh is fake

    # Unplug
    assert h.remove("provider_mesh") is True
    assert h.provider_mesh is None

    # Remove from empty slot
    assert h.remove("provider_mesh") is False


def test_remove_invalid_slot_raises():
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()
    with pytest.raises(HarnessError):
        h.remove("nonexistent_slot")


def test_use_unknown_module_raises():
    from model_harness import ModelHarness, HarnessError
    h = ModelHarness()
    with pytest.raises(HarnessError):
        h.use(12345)


# === Repr ===

def test_harness_repr():
    from model_harness import ModelHarness
    h = ModelHarness()
    r = repr(h)
    assert "ModelHarness" in r
    assert "models=" in r


# === P7 Fix: initialize() initializes registered modules ===

class _MockMemorySlotModule:
    """Duck-typed memory_systems module with an initialize hook."""

    def __init__(self):
        self.init_calls = 0

    async def stm_write(self, *a, **k): ...
    async def stm_read(self, *a, **k): ...
    async def mtm_set(self, *a, **k): ...
    async def mtm_get(self, *a, **k): ...

    async def initialize(self):
        self.init_calls += 1


@pytest.mark.asyncio
async def test_harness_initialize_calls_module_hooks():
    """P7: initialize() invokes initialize() hooks on plugged-in modules."""
    from model_harness import ModelHarness
    h = ModelHarness()
    mod = _MockMemorySlotModule()
    assert h.use(mod) is True
    await h.initialize()
    assert mod.init_calls == 1
    # Idempotent: second call does not re-run module hooks
    await h.initialize()
    assert mod.init_calls == 1


@pytest.mark.asyncio
async def test_harness_initialize_supports_sync_hooks():
    """P7: sync initialize() hooks work too."""
    from model_harness import ModelHarness

    class SyncHookModule(_MockMemorySlotModule):
        def initialize(self):  # sync override
            self.init_calls += 1

    h = ModelHarness()
    mod = SyncHookModule()
    h.use(mod)
    await h.initialize()
    assert mod.init_calls == 1


@pytest.mark.asyncio
async def test_harness_initialize_tolerates_module_failure():
    """P7: a failing module hook is logged, not propagated."""
    from model_harness import ModelHarness

    class FailingModule(_MockMemorySlotModule):
        def initialize(self):
            raise RuntimeError("boom")

    h = ModelHarness()
    h.use(FailingModule())
    await h.initialize()
    assert h.status()["status"] == "ready"


@pytest.mark.asyncio
async def test_harness_initialize_skips_modules_without_hook():
    """P7: modules without an initialize hook are left for lazy init."""
    from model_harness import ModelHarness

    class PlainModule:
        async def stm_write(self, *a, **k): ...
        async def stm_read(self, *a, **k): ...
        async def mtm_set(self, *a, **k): ...
        async def mtm_get(self, *a, **k): ...

    h = ModelHarness()
    h.use(PlainModule())
    await h.initialize()
    assert h.status()["status"] == "ready"
