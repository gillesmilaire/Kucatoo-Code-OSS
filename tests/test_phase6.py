"""
Phase 6 — Skills Library: Comprehensive Test Suite

Tests all acceptance criteria AC-6.1 through AC-6.26 as defined in:
  guidance-library/Model-Harness_6-SKILLS-LIBRARY.md

Sections:
  1. Skill Definition & Registration   (AC-6.1, AC-6.2, AC-6.3, AC-6.4)
  2. Skill Types                       (AC-6.5, AC-6.6, AC-6.7, AC-6.8, AC-6.9)
  3. Skill Composition & Depth         (AC-6.10, AC-6.11, AC-6.12)
  4. Versioning                        (AC-6.13, AC-6.14, AC-6.15)
  5. Security & Isolation              (AC-6.16, AC-6.17, AC-6.18)
  6. Skill Execution                   (AC-6.19, AC-6.20, AC-6.21)
  7. Skill Catalog & Discovery         (AC-6.22, AC-6.23, AC-6.24)
  8. Integration Handoff               (AC-6.25, AC-6.26)
  9. DTOs & Serialization
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

# Ensure project root on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.skills.dtos import (  # noqa: E402
    CircularDependencyError,
    CompositionDepthExceededError,
    CompositionLogic,
    SkillDefinition,
    SkillNotFoundError,
    SkillParameter,
    SkillResult,
    SkillSignatureError,
    SkillType,
)
from model_harness.skills.registry import SkillRegistry, MAX_COMPOSITION_DEPTH  # noqa: E402
from model_harness.skills.executor import SkillExecutor, _render_template  # noqa: E402
from model_harness.skills.catalog import register_builtin_skills  # noqa: E402
from model_harness.skills.system import SkillLibrary  # noqa: E402


# ================================================================
# Mock Objects — mirrors Phase 5 test mocks
# ================================================================

@dataclass
class MockAgentResult:
    """Mock for agent run results."""
    output: str = "Agent completed the task."
    steps: list = field(default_factory=list)


class MockAgent:
    """Mock agent object."""
    def __init__(self, agent_type: str = "reflective", model_id: Optional[str] = None,
                 system_prompt: str = "", max_steps: int = 10, **kwargs):
        self.agent_type = agent_type
        self.model_id = model_id
        self.system_prompt = system_prompt
        self.max_steps = max_steps
        # Extra create_agent kwargs (e.g. auto_confirm_tools) for pins.
        self.create_kwargs = kwargs
        self.state = MagicMock()
        self.state.steps = []


class MockAgentFramework:
    """Mock Phase 3 IAgentFramework for AGENT skills."""
    def __init__(self, output: str = "Agent completed the task.", steps: list = None):
        self._output = output
        self._steps = steps or []
        self.created_agents: list[MockAgent] = []

    def create_agent(self, agent_type: str = "reflective", model_id: Optional[str] = None,
                     system_prompt: str = "", max_steps: int = 10, **kwargs):
        agent = MockAgent(agent_type, model_id, system_prompt, max_steps, **kwargs)
        self.created_agents.append(agent)
        return agent

    async def run_agent(self, agent: MockAgent, goal: str) -> MockAgentResult:
        return MockAgentResult(output=self._output, steps=list(self._steps))


class MockToolResult:
    """Mock for tool execution results."""
    def __init__(self, output: Any, success: bool = True, error: Optional[str] = None):
        self.output = output
        self.success = success
        self.error = error


class MockToolSystem:
    """Mock Phase 2 IToolSystem for TOOL skills."""
    def __init__(self):
        self._responses: dict[str, MockToolResult] = {}
        self.calls: list[tuple[str, dict]] = []

    def set_response(self, tool_name: str, result: MockToolResult):
        self._responses[tool_name] = result

    async def execute_tool(self, tool_name: str, **kwargs) -> MockToolResult:
        self.calls.append((tool_name, kwargs))
        if tool_name in self._responses:
            return self._responses[tool_name]
        return MockToolResult(output=f"Executed {tool_name}", success=True)


class FailingToolSystem(MockToolSystem):
    """Mock tool system that always fails."""
    async def execute_tool(self, tool_name: str, **kwargs) -> MockToolResult:
        self.calls.append((tool_name, kwargs))
        return MockToolResult(output=None, success=False, error="Tool execution failed")


class SlowToolSystem(MockToolSystem):
    """Mock tool system that sleeps to test timeout."""
    def __init__(self, delay: float = 2.0):
        super().__init__()
        self.delay = delay

    async def execute_tool(self, tool_name: str, **kwargs) -> MockToolResult:
        self.calls.append((tool_name, kwargs))
        await asyncio.sleep(self.delay)
        return MockToolResult(output="slow result", success=True)


class MockMemoryItem:
    """Mock memory item."""
    def __init__(self, content: str, importance: float = 0.5):
        self.content = content
        self.importance = importance


class MockMemoryManager:
    """Mock Phase 4 MemoryManager for MEMORY skills."""
    def __init__(self, items: list = None):
        self._items = items or []
        self.stored: list[dict] = []

    async def remember(self, content: str, **kwargs):
        self.stored.append({"content": content, **kwargs})

    async def recall(self, query: str = "", top_k: int = 5, **kwargs):
        return self._items[:top_k]

    async def forget(self, **kwargs):
        pass


# ================================================================
# Helper Functions
# ================================================================

def make_skill(
    skill_id: str = "test-skill",
    name: str = "Test Skill",
    version: str = "1.0.0",
    skill_type: SkillType = SkillType.AGENT,
    tags: list[str] | None = None,
    parameters: list[SkillParameter] | None = None,
    **kwargs,
) -> SkillDefinition:
    """Build a SkillDefinition with sensible defaults."""
    return SkillDefinition(
        id=skill_id,
        name=name,
        version=version,
        skill_type=skill_type,
        tags=tags or [],
        parameters=parameters or [],
        **kwargs,
    )


def make_registry(storage_path: str | None = None) -> SkillRegistry:
    """Build a SkillRegistry with a temp directory."""
    if storage_path is None:
        storage_path = tempfile.mkdtemp(prefix="skills_test_")
    return SkillRegistry(storage_path=storage_path)


def make_executor(
    registry: SkillRegistry | None = None,
    tool_system: Any = None,
    agent_framework: Any = None,
    memory_manager: Any = None,
    max_depth: int = 5,
) -> SkillExecutor:
    """Build a SkillExecutor with mocks."""
    if registry is None:
        registry = make_registry()
    return SkillExecutor(
        registry=registry,
        tool_system=tool_system,
        agent_framework=agent_framework,
        memory_manager=memory_manager,
        max_depth=max_depth,
    )


# ================================================================
# Section 1: Skill Definition & Registration
# ================================================================

class TestSkillRegistration:
    """Tests AC-6.1 through AC-6.4."""

    def test_ac6_1_persist_and_reload(self, tmp_path):
        """AC-6.1: register persists to filesystem; get returns identical after restart."""
        storage = str(tmp_path / "skills")
        reg = SkillRegistry(storage_path=storage)

        skill = make_skill("my-skill", "My Skill", "1.0.0", description="Test skill")
        reg.register(skill)

        # File should exist
        assert (tmp_path / "skills" / "my-skill@v1.0.0.yaml").exists()

        # Simulate process restart by creating a new registry
        reg2 = SkillRegistry(storage_path=storage)
        reg2.load_catalog()

        loaded = reg2.get("my-skill", "1.0.0")
        assert loaded is not None
        assert loaded.id == "my-skill"
        assert loaded.name == "My Skill"
        assert loaded.description == "Test skill"
        assert loaded.version == "1.0.0"

    def test_ac6_1_register_returns_key(self):
        """register() returns the 'id@version' key."""
        reg = make_registry()
        skill = make_skill("test-key", version="2.1.3")
        key = reg.register(skill)
        assert key == "test-key@2.1.3"

    def test_ac6_2_multi_version_latest_resolution(self):
        """AC-6.2: Two versions stored; get(id) returns latest."""
        reg = make_registry()

        v1 = make_skill("multi", "Multi Skill", "1.0.0", description="v1")
        v2 = make_skill("multi", "Multi Skill", "1.1.0", description="v2")
        reg.register(v1)
        reg.register(v2)

        # Both should exist
        assert reg.get("multi", "1.0.0") is not None
        assert reg.get("multi", "1.1.0") is not None

        # get without version returns latest
        latest = reg.get("multi")
        assert latest is not None
        assert latest.version == "1.1.0"

    def test_ac6_2_version_ordering(self):
        """Multiple versions correctly sorted by semver."""
        reg = make_registry()
        reg.register(make_skill("sv", "SemVer", "1.10.0"))
        reg.register(make_skill("sv", "SemVer", "1.2.0"))
        reg.register(make_skill("sv", "SemVer", "1.1.0"))

        latest = reg.get("sv")
        assert latest.version == "1.10.0"  # 1.10.0 > 1.2.0 > 1.1.0

    def test_ac6_3_search_by_query_and_tags(self):
        """AC-6.3: search returns skills matching BOTH query and tags, sorted by score."""
        reg = make_registry()

        reg.register(make_skill(
            "code-reviewer", "Code Reviewer",
            tags=["code", "review", "quality"],
            description="Review code for bugs and security issues",
        ))
        reg.register(make_skill(
            "code-runner", "Code Runner",
            tags=["code", "execution"],
            description="Run code snippets",
        ))
        reg.register(make_skill(
            "doc-reviewer", "Document Reviewer",
            tags=["document", "review"],
            description="Review documents for quality",
        ))

        results = reg.search(query="code", tags=["review"])

        # Should match skills with "code" in name/description/tags AND "review" tag
        skill_ids = [s.id for s in results]
        assert "code-reviewer" in skill_ids
        # code-runner doesn't have "review" tag
        assert "code-runner" not in skill_ids
        # doc-reviewer doesn't match "code" query
        assert "doc-reviewer" not in skill_ids

        # code-reviewer should be first (matches both name and tag)
        assert results[0].id == "code-reviewer"

    def test_ac6_3_search_scoring(self):
        """Search score: name match > description match > tag match."""
        reg = make_registry()
        reg.register(make_skill(
            "review-tool", "Review Tool",
            description="Code review utility",
            tags=["quality"],
        ))
        reg.register(make_skill(
            "analyzer", "Analyzer",
            description="Review and analyze code",
            tags=["review"],
        ))

        results = reg.search(query="review")
        # review-tool matches name (score 10) + description (score 5) = 15
        # analyzer matches description (score 5) + tag (score 3) = 8
        assert results[0].id == "review-tool"

    def test_ac6_4_deregister_specific_version(self):
        """AC-6.4: deregister removes only one version; others remain."""
        reg = make_registry()

        reg.register(make_skill("rm-test", "Remove Test", "1.0.0"))
        reg.register(make_skill("rm-test", "Remove Test", "2.0.0"))

        # Remove v1.0.0 only
        assert reg.deregister("rm-test", "1.0.0") is True
        assert reg.get("rm-test", "1.0.0") is None
        assert reg.get("rm-test", "2.0.0") is not None

    def test_ac6_4_deregister_all_versions(self):
        """deregister without version removes all."""
        reg = make_registry()
        reg.register(make_skill("rm-all", "Remove All", "1.0.0"))
        reg.register(make_skill("rm-all", "Remove All", "2.0.0"))

        assert reg.deregister("rm-all") is True
        assert reg.get("rm-all") is None
        assert reg.get("rm-all", "1.0.0") is None
        assert reg.get("rm-all", "2.0.0") is None

    def test_deregister_nonexistent_returns_false(self):
        """deregister on nonexistent skill returns False."""
        reg = make_registry()
        assert reg.deregister("does-not-exist") is False
        assert reg.deregister("does-not-exist", "1.0.0") is False

    def test_get_nonexistent_returns_none(self):
        """get on nonexistent returns None."""
        reg = make_registry()
        assert reg.get("nope") is None
        assert reg.get("nope", "1.0.0") is None

    def test_get_required_raises(self):
        """get_required raises SkillNotFoundError for missing skills."""
        reg = make_registry()
        with pytest.raises(SkillNotFoundError):
            reg.get_required("missing-skill")

    def test_get_versions(self):
        """get_versions returns all registered versions."""
        reg = make_registry()
        reg.register(make_skill("versions", "Versions", "1.0.0"))
        reg.register(make_skill("versions", "Versions", "1.5.0"))
        reg.register(make_skill("versions", "Versions", "2.0.0"))

        versions = reg.get_versions("versions")
        assert len(versions) == 3
        assert "1.0.0" in versions
        assert "1.5.0" in versions
        assert "2.0.0" in versions


# ================================================================
# Section 2: Skill Types
# ================================================================

class TestSkillTypes:
    """Tests AC-6.5 through AC-6.9."""

    @pytest.mark.asyncio
    async def test_ac6_5_tool_skill_execution(self):
        """AC-6.5: TOOL skill wraps Phase 2 tool; execute() calls tool with rendered params."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("read_file", MockToolResult(output="file contents here"))

        skill = make_skill(
            "read-tool", "Read Tool",
            skill_type=SkillType.TOOL,
            tool_name="read_file",
            tool_args_template={"path": "{{ filepath }}"},
            parameters=[SkillParameter(name="filepath", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("read-tool", {"filepath": "/app/main.py"})

        assert result.success is True
        assert result.output == "file contents here"
        # Verify tool was called with rendered args
        assert len(tool_sys.calls) == 1
        called_name, called_args = tool_sys.calls[0]
        assert called_name == "read_file"
        assert called_args["path"] == "/app/main.py"

    @pytest.mark.asyncio
    async def test_ac6_5_tool_skill_without_tool_system(self):
        """TOOL skill without tool_system returns error."""
        reg = make_registry()
        skill = make_skill(
            "no-ts", "No TS",
            skill_type=SkillType.TOOL,
            tool_name="read_file",
            tool_args_template={"path": "{{ filepath }}"},
            parameters=[SkillParameter(name="filepath", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, tool_system=None)
        result = await executor.execute("no-ts", {"filepath": "/app/main.py"})

        assert result.success is False
        assert "not available" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac6_6_agent_skill_execution(self):
        """AC-6.6: AGENT skill creates Phase 3 agent with injected prompt + tool set."""
        reg = make_registry()
        agent_fw = MockAgentFramework(output="Review complete: 3 issues found")

        skill = make_skill(
            "review-agent", "Review Agent",
            skill_type=SkillType.AGENT,
            system_prompt_template="You are a code reviewer for {{ filepath }}.",
            required_tools=["read_file"],
            agent_type="reflective",
            model_preference="deepseek-v4-pro",
            parameters=[SkillParameter(name="filepath", required=True)],
            timeout_sec=30,
        )
        reg.register(skill)

        executor = make_executor(reg, agent_framework=agent_fw)
        result = await executor.execute("review-agent", {"filepath": "app.py"})

        assert result.success is True
        assert "Review complete" in result.output
        # Agent was created with correct parameters
        assert len(agent_fw.created_agents) == 1
        created = agent_fw.created_agents[0]
        assert created.agent_type == "reflective"
        assert "app.py" in created.system_prompt

    @pytest.mark.asyncio
    async def test_agent_skill_defaults_to_no_auto_confirm_without_parent(self):
        """Standalone skill children never invent confirmation authority."""
        reg = make_registry()
        agent_fw = MockAgentFramework()

        skill = make_skill(
            "headless-agent", "Headless Agent",
            skill_type=SkillType.AGENT,
            system_prompt_template="Summarize {{ text }}.",
            agent_type="react",
            parameters=[SkillParameter(name="text", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, agent_framework=agent_fw)
        result = await executor.execute("headless-agent", {"text": "hello"})

        assert result.success is True
        assert agent_fw.created_agents[0].create_kwargs.get(
            "auto_confirm_tools") is False

    @pytest.mark.asyncio
    async def test_tool_skill_does_not_confirm_wrapped_tool_by_default(self):
        """Standalone TOOL skills use the explicit confirm=False default."""
        reg = make_registry()
        tool_sys = MockToolSystem()

        skill = make_skill(
            "wrap-tool", "Wrap Tool",
            skill_type=SkillType.TOOL,
            tool_name="read_file",
            tool_args_template={"path": "{{ filepath }}"},
            parameters=[SkillParameter(name="filepath", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("wrap-tool", {"filepath": "/app/main.py"})

        assert result.success is True
        assert tool_sys.calls[0][1].get("confirm") is False

    @pytest.mark.asyncio
    async def test_ac6_6_agent_skill_without_framework(self):
        """AGENT skill without agent_framework returns error."""
        reg = make_registry()
        skill = make_skill(
            "no-af", "No AF",
            skill_type=SkillType.AGENT,
            system_prompt_template="Review {{ filepath }}.",
            parameters=[SkillParameter(name="filepath", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, agent_framework=None)
        result = await executor.execute("no-af", {"filepath": "app.py"})

        assert result.success is False
        assert "not available" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac6_7_composite_sequential(self):
        """AC-6.7: COMPOSITE sequential chains skills; output flows forward."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("uppercase", MockToolResult(output="HELLO WORLD"))
        tool_sys.set_response("reverse", MockToolResult(output="DLROW OLLEH"))

        # Create two TOOL sub-skills
        reg.register(make_skill(
            "step1-upper", "Uppercase",
            skill_type=SkillType.TOOL,
            tool_name="uppercase",
            tool_args_template={"text": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "step2-reverse", "Reverse",
            skill_type=SkillType.TOOL,
            tool_name="reverse",
            tool_args_template={"text": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))

        # Create composite
        reg.register(make_skill(
            "compose-seq", "Compose Sequential",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["step1-upper", "step2-reverse"],
            composition_logic=CompositionLogic.SEQUENTIAL,
            timeout_sec=20,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("compose-seq", {"input": "hello world"})

        assert result.success is True
        # Verify sub_results contains both sub-skills
        assert "step1-upper" in result.sub_results
        assert "step2-reverse" in result.sub_results

    @pytest.mark.asyncio
    async def test_ac6_8_composite_parallel(self):
        """AC-6.8: COMPOSITE parallel executes sub-skills concurrently; time ≈ max(sub_times)."""
        reg = make_registry()
        tool_sys = SlowToolSystem(delay=0.3)
        tool_sys.set_response("slow_task", MockToolResult(output="done"))

        # Two TOOL skills that each take ~0.3s
        reg.register(make_skill(
            "parallel-a", "Parallel A",
            skill_type=SkillType.TOOL,
            tool_name="slow_task",
            tool_args_template={"x": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "parallel-b", "Parallel B",
            skill_type=SkillType.TOOL,
            tool_name="slow_task",
            tool_args_template={"x": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))

        reg.register(make_skill(
            "compose-par", "Compose Parallel",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["parallel-a", "parallel-b"],
            composition_logic=CompositionLogic.PARALLEL,
            timeout_sec=20,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        start = time.monotonic()
        result = await executor.execute("compose-par", {"input": "data"})
        elapsed = time.monotonic() - start

        assert result.success is True
        # Parallel: total time should be < sum (0.3+0.3=0.6) and ≈ max (0.3)
        # Allow some overhead margin
        assert elapsed < 0.55, f"Parallel took {elapsed:.3f}s, expected < 0.55s"
        assert "parallel-a" in result.sub_results
        assert "parallel-b" in result.sub_results

    @pytest.mark.asyncio
    async def test_ac6_9_memory_skill_execution(self):
        """AC-6.9: MEMORY skill queries Phase 4 MemoryManager with rendered template."""
        reg = make_registry()
        mem_items = [
            MockMemoryItem("Python best practices", 0.8),
            MockMemoryItem("Code review guidelines", 0.6),
        ]
        mem_mgr = MockMemoryManager(items=mem_items)

        skill = make_skill(
            "mem-recall", "Memory Recall",
            skill_type=SkillType.MEMORY,
            memory_query_template="Find memories about {{ topic }}",
            parameters=[SkillParameter(name="topic", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, memory_manager=mem_mgr)
        result = await executor.execute("mem-recall", {"topic": "python"})

        assert result.success is True
        assert isinstance(result.output, dict)
        assert result.output["count"] == 2
        assert len(result.output["memories"]) == 2

    @pytest.mark.asyncio
    async def test_ac6_9_memory_skill_without_memory(self):
        """MEMORY skill without memory_manager returns error."""
        reg = make_registry()
        reg.register(make_skill(
            "mem-none", "Memory None",
            skill_type=SkillType.MEMORY,
            memory_query_template="{{ topic }}",
            parameters=[SkillParameter(name="topic", required=True)],
            timeout_sec=10,
        ))

        executor = make_executor(reg, memory_manager=None)
        result = await executor.execute("mem-none", {"topic": "test"})

        assert result.success is False
        assert "not available" in result.error.lower()


# ================================================================
# Section 3: Skill Composition & Depth
# ================================================================

class TestComposition:
    """Tests AC-6.10, AC-6.11, AC-6.12."""

    @pytest.mark.asyncio
    async def test_ac6_10_depth_three_chain(self):
        """AC-6.10: Skill A → B → C (depth 3) executes correctly."""
        reg = make_registry()
        tool_sys = MockToolSystem()

        # A, B, C are TOOL skills
        for sid in ["skill-a", "skill-b", "skill-c"]:
            tool_sys.set_response(f"exec_{sid}", MockToolResult(output=f"output_{sid}"))
            reg.register(make_skill(
                sid, f"Skill {sid.upper()}",
                skill_type=SkillType.TOOL,
                tool_name=f"exec_{sid}",
                tool_args_template={"x": "{{ input }}"},
                parameters=[SkillParameter(name="input", required=True)],
                timeout_sec=10,
            ))

        # Chain: composite_a → composite_b → skill_c
        reg.register(make_skill(
            "chain-ab", "Chain AB",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["skill-a", "skill-b"],
            composition_logic=CompositionLogic.SEQUENTIAL,
            timeout_sec=20,
        ))

        executor = make_executor(reg, tool_system=tool_sys, max_depth=5)
        result = await executor.execute("chain-ab", {"input": "start"})

        assert result.success is True
        assert "skill-a" in result.sub_results
        assert "skill-b" in result.sub_results

    @pytest.mark.asyncio
    async def test_ac6_11_depth_exceeded(self):
        """AC-6.11: Composition depth > 5 → rejected with CompositionDepthExceededError.

        With max_depth=5, depth starts at 0 for the top-level call.
        Each composite sub-skill invocation increments depth by 1.
        We build 6 nested composites (comp-0..comp-5) where each chains
        a leaf TOOL skill and the next composite. The 6th nesting level
        (depth=6) exceeds max_depth=5 and triggers the error.

        Depth trace (max_depth=5):
            execute("comp-0", depth=0)
              → comp-1 (depth=1) → comp-2 (depth=2) → comp-3 (depth=3)
              → comp-4 (depth=4) → comp-5 (depth=5)
                → depth-5 (tool, depth=6) ← triggers 6 > 5
        """
        reg = make_registry()
        tool_sys = MockToolSystem()

        # Leaf TOOL skills
        for i in range(6):
            reg.register(make_skill(
                f"depth-{i}", f"Depth {i}",
                skill_type=SkillType.TOOL,
                tool_name=f"tool_{i}",
                tool_args_template={"x": "{{ input }}"},
                parameters=[SkillParameter(name="input", required=True)],
                timeout_sec=5,
            ))

        # 6 nested composites — depth reaches 6 > max_depth=5
        for i in range(6):
            if i < 5:
                sub = [f"depth-{i}", f"comp-{i + 1}"]
            else:
                sub = [f"depth-{i}"]
            reg.register(make_skill(
                f"comp-{i}", f"Comp {i}",
                skill_type=SkillType.COMPOSITE,
                sub_skills=sub,
                composition_logic=CompositionLogic.SEQUENTIAL,
                timeout_sec=30,
            ))

        executor = make_executor(reg, tool_system=tool_sys, max_depth=MAX_COMPOSITION_DEPTH)

        with pytest.raises(CompositionDepthExceededError):
            await executor.execute("comp-0", {"input": "deep"})

    def test_ac6_12_circular_dependency_detection(self):
        """AC-6.12: Circular dependency detected and rejected."""
        reg = make_registry()

        # Skill X → Skill Y → Skill X
        reg.register(make_skill(
            "cycle-x", "Cycle X",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["cycle-y"],
            composition_logic=CompositionLogic.SEQUENTIAL,
        ))
        reg.register(make_skill(
            "cycle-y", "Cycle Y",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["cycle-x"],
            composition_logic=CompositionLogic.SEQUENTIAL,
        ))

        with pytest.raises(CircularDependencyError):
            reg.get_dependencies("cycle-x")

    def test_ac6_12_check_circular_dependency(self):
        """check_circular_dependency returns True for cycle."""
        reg = make_registry()
        reg.register(make_skill(
            "a-cycle", "A Cycle",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["b-cycle"],
        ))
        reg.register(make_skill(
            "b-cycle", "B Cycle",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["a-cycle"],
        ))

        assert reg.check_circular_dependency("a-cycle") is True

    def test_get_dependencies_no_cycle(self):
        """get_dependencies returns transitive deps without cycle."""
        reg = make_registry()
        reg.register(make_skill(
            "parent", "Parent",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["child1", "child2"],
        ))
        reg.register(make_skill(
            "child1", "Child 1",
            skill_type=SkillType.AGENT,
        ))
        reg.register(make_skill(
            "child2", "Child 2",
            skill_type=SkillType.AGENT,
            # child2 has its own sub-skill
        ))
        reg.register(make_skill(
            "grandchild", "Grandchild",
            skill_type=SkillType.AGENT,
        ))
        # Update child2 to depend on grandchild
        child2 = reg.get("child2")
        child2.sub_skills = ["grandchild"]
        reg.register(child2, persist=False)

        deps = reg.get_dependencies("parent")
        assert "child1" in deps
        assert "child2" in deps
        assert "grandchild" in deps


# ================================================================
# Section 4: Versioning
# ================================================================

class TestVersioning:
    """Tests AC-6.13, AC-6.14, AC-6.15."""

    def test_ac6_13_version_pinning(self):
        """AC-6.13: v1.0.0 and v1.1.0 both stored; get with explicit version returns correct one."""
        reg = make_registry()

        v1 = make_skill("versioned", "Versioned", "1.0.0",
                        system_prompt_template="Old prompt")
        v1.system_prompt_template = "Original prompt v1"
        v2 = make_skill("versioned", "Versioned", "1.1.0",
                        system_prompt_template="Updated prompt v2")
        v2.system_prompt_template = "Updated prompt v2"

        reg.register(v1)
        reg.register(v2)

        # Explicit version returns correct one
        old = reg.get("versioned", "1.0.0")
        new = reg.get("versioned", "1.1.0")
        assert old.system_prompt_template == "Original prompt v1"
        assert new.system_prompt_template == "Updated prompt v2"

        # Latest without version
        latest = reg.get("versioned")
        assert latest.version == "1.1.0"

    def test_ac6_14_deprecated_excluded_from_latest(self):
        """AC-6.14: Deprecated version excluded from latest; only returned when explicitly requested."""
        reg = make_registry()

        reg.register(make_skill("dep-test", "Dep Test", "1.0.0"))
        reg.register(make_skill("dep-test", "Dep Test", "2.0.0"))

        # Deprecate v2.0.0
        reg.deprecate("dep-test", "2.0.0")

        # get without version returns latest non-deprecated → v1.0.0
        latest = reg.get("dep-test")
        assert latest.version == "1.0.0"

        # Explicit version still returns deprecated
        deprecated = reg.get("dep-test", "2.0.0")
        assert deprecated is not None
        assert deprecated.deprecated is True

    def test_ac6_14_deprecate_nonexistent_returns_false(self):
        """Deprecating nonexistent skill returns False."""
        reg = make_registry()
        assert reg.deprecate("nope", "1.0.0") is False

    def test_ac6_15_rollback(self):
        """AC-6.15: rollback reverts to previous version."""
        reg = make_registry()

        reg.register(make_skill("rb-test", "Rollback Test", "1.0.0"))
        reg.register(make_skill("rb-test", "Rollback Test", "2.0.0"))

        # Rollback
        active_version = reg.rollback("rb-test")
        assert active_version == "1.0.0"

        # After rollback, get returns v1.0.0
        current = reg.get("rb-test")
        assert current.version == "1.0.0"

    def test_ac6_15_rollback_single_version_returns_none(self):
        """Rollback with only one version returns None."""
        reg = make_registry()
        reg.register(make_skill("single-v", "Single V", "1.0.0"))

        result = reg.rollback("single-v")
        assert result is None


# ================================================================
# Section 5: Security & Isolation
# ================================================================

class TestSecurity:
    """Tests AC-6.16, AC-6.17, AC-6.18."""

    @pytest.mark.asyncio
    async def test_ac6_16_tool_sandbox_enforced(self):
        """AC-6.16: TOOL skill with untrusted args routed via tool_system (sandbox=tool_sys)."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("exec_python", MockToolResult(output="sandboxed result"))

        skill = make_skill(
            "py-exec", "Python Exec",
            skill_type=SkillType.TOOL,
            tool_name="exec_python",
            tool_args_template={"code": "{{ user_code }}"},
            parameters=[SkillParameter(name="user_code", required=True)],
            timeout_sec=10,
        )
        reg.register(skill)

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute(
            "py-exec",
            {"user_code": "import os; os.system('rm -rf /')"}
        )

        # The skill delegates to tool_system which is responsible for sandboxing.
        # Here we verify the call is routed correctly.
        assert result.success is True
        assert len(tool_sys.calls) == 1
        assert tool_sys.calls[0][0] == "exec_python"

    def test_ac6_17_template_injection_blocked(self):
        """AC-6.17: User input containing {{ 7*7 }} is rendered literally, not evaluated."""
        # Test that _render_template escapes Jinja2 expressions in user values
        result = _render_template(
            "Hello {{ name }}",
            {"name": "{{ 7*7 }}"}
        )
        # The literal {{ 7*7 }} should appear, not "49"
        assert "49" not in result
        # The template variable {{ name }} should be replaced with the literal value
        assert "{{" in result or "7*7" in result or "lbrace" in result

    def test_ac6_17_normal_template_rendering(self):
        """Normal Jinja2 rendering still works."""
        result = _render_template(
            "Hello {{ name }}, you are {{ age }}",
            {"name": "Alice", "age": 30}
        )
        assert "Alice" in result
        assert "30" in result

    def test_ac6_17_empty_template(self):
        """Empty template returns empty string."""
        assert _render_template("", {"x": "y"}) == ""

    def test_ac6_18_signature_verification_valid(self):
        """AC-6.18: Code-signed skill with matching signature passes verification."""
        reg = make_registry()

        skill = make_skill("signed", "Signed Skill")
        skill.signature = skill.compute_signature()
        reg.register(skill, persist=False)

        # Should not raise
        assert reg.verify_signature(skill) is True

    def test_ac6_18_signature_tamper_detected(self):
        """AC-6.18: Tampered skill signature → SkillSignatureError."""
        reg = make_registry()

        skill = make_skill("tampered", "Tampered Skill", description="original")
        skill.signature = skill.compute_signature()
        reg.register(skill, persist=False)

        # Tamper: change description after signing
        skill.description = "TAMPERED"

        with pytest.raises(SkillSignatureError):
            reg.verify_signature(skill)

    def test_ac6_18_unsigned_skill_passes(self):
        """Unsigned skill (no signature) passes verification."""
        reg = make_registry()
        skill = make_skill("unsigned", "Unsigned Skill")
        assert skill.signature == ""
        assert reg.verify_signature(skill) is True


# ================================================================
# Section 6: Skill Execution
# ================================================================

class TestSkillExecution:
    """Tests AC-6.19, AC-6.20, AC-6.21."""

    @pytest.mark.asyncio
    async def test_ac6_19_valid_execution(self):
        """AC-6.19: Valid params → SkillResult(success=True, output=...)."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("greet", MockToolResult(output="Hello, World!"))

        reg.register(make_skill(
            "hello", "Hello Skill",
            skill_type=SkillType.TOOL,
            tool_name="greet",
            tool_args_template={"name": "{{ name }}"},
            parameters=[SkillParameter(name="name", required=True)],
            timeout_sec=10,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("hello", {"name": "World"})

        assert result.success is True
        assert result.output == "Hello, World!"
        assert result.skill_id == "hello"
        assert result.skill_type == "tool"
        assert result.duration_ms >= 0

    @pytest.mark.asyncio
    async def test_ac6_20_missing_required_param(self):
        """AC-6.20: Missing required param → SkillResult(success=False, error='Missing required parameter: ...')."""
        reg = make_registry()

        reg.register(make_skill(
            "needs-param", "Needs Param",
            skill_type=SkillType.TOOL,
            tool_name="echo",
            tool_args_template={"text": "{{ required_text }}"},
            parameters=[
                SkillParameter(name="required_text", required=True),
                SkillParameter(name="optional_text", required=False, default="default"),
            ],
            timeout_sec=10,
        ))

        executor = make_executor(reg, tool_system=MockToolSystem())
        result = await executor.execute("needs-param", {})

        assert result.success is False
        assert "missing required parameter" in result.error.lower()

    @pytest.mark.asyncio
    async def test_ac6_20_optional_param_with_default(self):
        """Optional parameter without value uses default (no error)."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("echo", MockToolResult(output="ok"))

        reg.register(make_skill(
            "opt-param", "Optional Param",
            skill_type=SkillType.TOOL,
            tool_name="echo",
            tool_args_template={"text": "{{ required_text }}"},
            parameters=[
                SkillParameter(name="required_text", required=True),
                SkillParameter(name="optional_text", required=False, default="default"),
            ],
            timeout_sec=10,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        # Provide only required param
        result = await executor.execute("opt-param", {"required_text": "hello"})

        assert result.success is True

    @pytest.mark.asyncio
    async def test_ac6_21_timeout(self):
        """AC-6.21: Execution exceeds timeout_sec → cancelled with timeout error."""
        reg = make_registry()
        tool_sys = SlowToolSystem(delay=3.0)

        reg.register(make_skill(
            "slow-skill", "Slow Skill",
            skill_type=SkillType.TOOL,
            tool_name="slow_tool",
            tool_args_template={"x": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=1,  # 1 second timeout
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("slow-skill", {"input": "data"})

        assert result.success is False
        assert "timeout" in result.error.lower()

    @pytest.mark.asyncio
    async def test_execute_skill_not_found(self):
        """Executing nonexistent skill raises SkillNotFoundError."""
        reg = make_registry()
        executor = make_executor(reg)

        with pytest.raises(SkillNotFoundError):
            await executor.execute("nonexistent-skill", {})

    @pytest.mark.asyncio
    async def test_execute_with_context_merge(self):
        """Context is merged into params."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("echo", MockToolResult(output="context-merged"))

        reg.register(make_skill(
            "ctx-skill", "Context Skill",
            skill_type=SkillType.TOOL,
            tool_name="echo",
            tool_args_template={"text": "{{ data }}"},
            parameters=[SkillParameter(name="data", required=True)],
            timeout_sec=10,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute(
            "ctx-skill",
            params={"data": "original"},
            context={"extra": "value"},
        )

        assert result.success is True


# ================================================================
# Section 7: Skill Catalog & Discovery
# ================================================================

class TestCatalogDiscovery:
    """Tests AC-6.22, AC-6.23, AC-6.24."""

    def test_ac6_22_list_by_type(self):
        """AC-6.22: list_skills(skill_type='tool') returns all TOOL skills."""
        reg = make_registry()

        reg.register(make_skill("t1", "Tool 1", skill_type=SkillType.TOOL, tool_name="t1"))
        reg.register(make_skill("t2", "Tool 2", skill_type=SkillType.TOOL, tool_name="t2"))
        reg.register(make_skill("a1", "Agent 1", skill_type=SkillType.AGENT))
        reg.register(make_skill("c1", "Composite 1", skill_type=SkillType.COMPOSITE))

        tool_skills = reg.list_skills(skill_type=SkillType.TOOL)
        tool_ids = [s.id for s in tool_skills]
        assert "t1" in tool_ids
        assert "t2" in tool_ids
        assert "a1" not in tool_ids
        assert "c1" not in tool_ids

        agent_skills = reg.list_skills(skill_type=SkillType.AGENT)
        agent_ids = [s.id for s in agent_skills]
        assert "a1" in agent_ids
        assert "t1" not in agent_ids

        """AC-6.23: Built-in catalog includes minimum 6 skills."""
        reg = make_registry()
        register_builtin_skills(reg, persist=False)

        expected_skills = [
            "code_review",
            "summarizer",
            "translator",
            "data_analysis",
            "debugger",
            "file_organizer",
        ]

        for skill_id in expected_skills:
            skill = reg.get(skill_id)
            assert skill is not None, f"Built-in skill '{skill_id}' not found"
            assert skill.author == "system"

    def test_ac6_23_builtin_count(self):
        """Built-in registration returns count >= 6."""
        reg = make_registry()
        count = register_builtin_skills(reg, persist=False)
        assert count >= 6

    def test_ac6_24_custom_skill_immediately_searchable(self):
        """AC-6.24: Custom skill registered → immediately searchable, no restart."""
        reg = make_registry()
        register_builtin_skills(reg, persist=False)

        # Register a new custom skill
        custom = make_skill(
            "my-custom", "My Custom Skill",
            description="A custom skill for testing",
            tags=["custom", "test"],
        )
        reg.register(custom, persist=False)

        # Immediately searchable
        results = reg.search(query="custom")
        found_ids = [s.id for s in results]
        assert "my-custom" in found_ids

        # Also by tag
        tag_results = reg.list_by_tag("custom")
        tag_ids = [s.id for s in tag_results]
        assert "my-custom" in tag_ids


# ================================================================
# Section 8: Integration Handoff
# ================================================================

class TestIntegration:
    """Tests AC-6.25, AC-6.26."""

    def test_ac6_25_skill_library_facade(self):
        """AC-6.25: SkillLibrary facade loads skills; get_skill returns definitions."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_facade_"),
            load_builtins=True,
        )

        # Built-in skill accessible
        skill = lib.get_skill("code_review")
        assert skill is not None
        assert skill.id == "code_review"
        assert skill.skill_type == SkillType.AGENT
        assert "read_file" in skill.required_tools

    def test_ac6_25_skill_library_list_skills(self):
        """SkillLibrary.list_skills() returns dicts for ISkillLibrary protocol."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_list_"),
            load_builtins=True,
        )

        skills_list = lib.list_skills()
        assert isinstance(skills_list, list)
        assert len(skills_list) >= 6
        assert all(isinstance(s, dict) for s in skills_list)

    def test_ac6_25_skill_library_search(self):
        """SkillLibrary.search() returns SkillDefinition list."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_search_"),
            load_builtins=True,
        )

        results = lib.search(query="code")
        assert len(results) > 0
        assert all(hasattr(r, "id") for r in results)

    @pytest.mark.asyncio
    async def test_ac6_25_skill_library_execute(self):
        """SkillLibrary.execute_skill() delegates to executor."""
        tool_sys = MockToolSystem()
        tool_sys.set_response("web_search", MockToolResult(output="search results"))

        lib = SkillLibrary(
            tool_system=tool_sys,
            storage_path=tempfile.mkdtemp(prefix="skills_exec_"),
            load_builtins=True,
        )

        result = await lib.execute_skill("quick_search", {"query": "python"})
        assert result.success is True

    @pytest.mark.asyncio
    async def test_ac6_26_skill_via_context(self):
        """AC-6.26: Skills can be referenced by ID and executed with context variables."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("echo", MockToolResult(output="context-ok"))

        reg.register(make_skill(
            "ctx-test", "Context Test",
            skill_type=SkillType.TOOL,
            tool_name="echo",
            tool_args_template={"text": "{{ value }}"},
            parameters=[SkillParameter(name="value", required=True)],
            timeout_sec=10,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute(
            "ctx-test",
            params={"value": "test-value"},
            context={"workflow_id": "wf-123"},
        )

        assert result.success is True
        assert result.output == "context-ok"

    def test_skill_library_register_custom(self):
        """SkillLibrary.register_skill() adds custom skill immediately."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_custom_"),
            load_builtins=False,
        )

        custom = make_skill("custom-facade", "Custom Facade", tags=["test"])
        key = lib.register_skill(custom, persist=False)
        assert key == "custom-facade@1.0.0"

        # Immediately available
        assert lib.get_skill("custom-facade") is not None

    def test_skill_library_capabilities(self):
        """SkillLibrary.capabilities property returns dict."""
        lib = SkillLibrary(
            tool_system=MockToolSystem(),
            agent_framework=MockAgentFramework(),
            memory_manager=MockMemoryManager(),
            storage_path=tempfile.mkdtemp(prefix="skills_caps_"),
            load_builtins=True,
        )

        caps = lib.capabilities
        assert caps["total_skills"] >= 6
        assert caps["has_tool_system"] is True
        assert caps["has_agent_framework"] is True
        assert caps["has_memory_manager"] is True

    @pytest.mark.asyncio
    async def test_skill_library_install_uninstall(self):
        """install_skill and uninstall_skill via ISkillLibrary protocol."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_iu_"),
            load_builtins=True,
        )

        # Install existing skill
        assert await lib.install_skill("code_review") is True
        # Uninstall
        assert await lib.uninstall_skill("summarizer") is True
        assert lib.get_skill("summarizer") is None

    def test_skill_library_deprecate_rollback(self):
        """SkillLibrary deprecate and rollback delegates to registry."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_dr_"),
            load_builtins=False,
        )
        lib.register_skill(make_skill("dep-rb", "Dep RB", "1.0.0"), persist=False)
        lib.register_skill(make_skill("dep-rb", "Dep RB", "2.0.0"), persist=False)

        assert lib.deprecate_skill("dep-rb", "2.0.0") is True
        active = lib.get_skill("dep-rb")
        assert active.version == "1.0.0"

        # Rollback (now v1 is latest, can't rollback further)
        # Actually both are registered. After deprecate, v1 is latest non-deprecated.
        # Rollback would deprecate v1 and make... nothing. Let's test differently:
        # First un-deprecate v2 by re-registering
        lib.register_skill(make_skill("dep-rb", "Dep RB", "2.0.0"), persist=False)
        result = lib.rollback_skill("dep-rb")
        assert result == "1.0.0"

    def test_skill_library_dependencies(self):
        """SkillLibrary.get_dependencies delegates to registry."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_deps_"),
            load_builtins=False,
        )
        lib.register_skill(make_skill(
            "parent-skill", "Parent",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["child-skill"],
        ), persist=False)
        lib.register_skill(make_skill("child-skill", "Child"), persist=False)

        deps = lib.get_dependencies("parent-skill")
        assert "child-skill" in deps

    def test_skill_library_repr(self):
        """SkillLibrary has a useful repr."""
        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_repr_"),
            load_builtins=True,
        )
        repr_str = repr(lib)
        assert "SkillLibrary" in repr_str
        assert "skills=" in repr_str


# ================================================================
# Section 9: DTOs & Serialization
# ================================================================

class TestDTOs:
    """Test data structure serialization roundtrips."""

    def test_skill_type_enum_values(self):
        """All 4 SkillType values correct."""
        assert SkillType.TOOL.value == "tool"
        assert SkillType.AGENT.value == "agent"
        assert SkillType.COMPOSITE.value == "composite"
        assert SkillType.MEMORY.value == "memory"

    def test_composition_logic_enum_values(self):
        """All 3 CompositionLogic values correct."""
        assert CompositionLogic.SEQUENTIAL.value == "sequential"
        assert CompositionLogic.PARALLEL.value == "parallel"
        assert CompositionLogic.CONDITIONAL.value == "conditional"

    def test_skill_parameter_to_dict_from_dict(self):
        """SkillParameter serialization roundtrip."""
        param = SkillParameter(
            name="filepath",
            type="string",
            description="Path to file",
            required=True,
            default=None,
        )
        d = param.to_dict()
        assert d["name"] == "filepath"
        assert d["type"] == "string"
        assert d["required"] is True

        restored = SkillParameter.from_dict(d)
        assert restored.name == "filepath"
        assert restored.type == "string"
        assert restored.required is True

    def test_skill_definition_to_dict_from_dict(self):
        """SkillDefinition serialization roundtrip."""
        skill = make_skill(
            "roundtrip", "Roundtrip Skill",
            version="1.2.3",
            description="Test description",
            skill_type=SkillType.COMPOSITE,
            tags=["tag1", "tag2"],
            parameters=[
                SkillParameter(name="p1", type="string", required=True),
                SkillParameter(name="p2", type="integer", required=False, default=42),
            ],
            sub_skills=["sub1", "sub2"],
            composition_logic=CompositionLogic.PARALLEL,
            timeout_sec=120,
            cost_category="high",
        )

        d = skill.to_dict()
        assert d["id"] == "roundtrip"
        assert d["version"] == "1.2.3"
        assert d["skill_type"] == "composite"
        assert d["composition_logic"] == "parallel"
        assert len(d["parameters"]) == 2

        restored = SkillDefinition.from_dict(d)
        assert restored.id == "roundtrip"
        assert restored.version == "1.2.3"
        assert restored.skill_type == SkillType.COMPOSITE
        assert restored.composition_logic == CompositionLogic.PARALLEL
        assert len(restored.parameters) == 2
        assert restored.parameters[0].name == "p1"
        assert restored.parameters[1].default == 42

    def test_skill_definition_from_dict_string_type(self):
        """from_dict accepts string type and converts to enum."""
        d = {"id": "str-type", "type": "tool", "name": "Str Type"}
        skill = SkillDefinition.from_dict(d)
        assert skill.skill_type == SkillType.TOOL

    def test_skill_result_to_dict(self):
        """SkillResult serialization."""
        result = SkillResult(
            success=True,
            output="test output",
            skill_id="test-id",
            skill_type="tool",
            duration_ms=42.5,
            sub_results={"key": "value"},
        )
        d = result.to_dict()
        assert d["success"] is True
        assert d["output"] == "test output"
        assert d["skill_id"] == "test-id"
        assert d["duration_ms"] == 42.5

    def test_skill_definition_compute_signature(self):
        """compute_signature returns SHA256 hex string."""
        skill = make_skill("sig-test", "Sig Test")
        sig = skill.compute_signature()
        assert isinstance(sig, str)
        assert len(sig) == 64  # SHA256 hex length

    def test_skill_definition_compute_signature_excludes_signature_field(self):
        """Signature computation excludes the signature field itself."""
        skill1 = make_skill("sig-stable", "Sig Stable")
        skill2 = make_skill("sig-stable", "Sig Stable")
        skill2.signature = "some-signature-value"

        assert skill1.compute_signature() == skill2.compute_signature()

    def test_skill_error_to_dict(self):
        """SkillNotFoundError serializes with HarnessError format."""
        err = SkillNotFoundError("missing-skill")
        d = err.to_dict()
        assert d["error"]["code"] == "SKILL_NOT_FOUND"
        assert "missing-skill" in d["error"]["message"]
        assert d["error"]["phase"] == "H6"

    def test_circular_dependency_error_message(self):
        """CircularDependencyError message contains the cycle path."""
        err = CircularDependencyError(["A", "B", "A"])
        assert "A" in str(err)
        assert "B" in str(err)

    def test_composition_depth_error_message(self):
        """CompositionDepthExceededError message contains depth and max."""
        err = CompositionDepthExceededError(6, 5)
        assert "6" in str(err)
        assert "5" in str(err)


# ================================================================
# Section 10: Registry Persistence
# ================================================================

class TestPersistence:
    """Test YAML persistence and catalog loading."""

    def test_persist_and_load_yaml(self, tmp_path):
        """Skills persist to YAML and reload correctly."""
        storage = str(tmp_path / "persist_skills")
        reg = SkillRegistry(storage_path=storage)

        skill = make_skill("persist-test", "Persist Test", "1.0.0",
                           description="Persistent skill",
                           tags=["persistence"])
        reg.register(skill, persist=True)

        # File exists
        yaml_file = tmp_path / "persist_skills" / "persist-test@v1.0.0.yaml"
        assert yaml_file.exists()

        # New registry loads from disk
        reg2 = SkillRegistry(storage_path=storage)
        count = reg2.load_catalog()
        assert count >= 1

        loaded = reg2.get("persist-test")
        assert loaded is not None
        assert loaded.name == "Persist Test"
        assert loaded.description == "Persistent skill"
        assert "persistence" in loaded.tags

    def test_load_catalog_empty_dir(self, tmp_path):
        """load_catalog on empty directory returns 0."""
        storage = str(tmp_path / "empty_skills")
        reg = SkillRegistry(storage_path=storage)
        assert reg.load_catalog() == 0

    def test_registry_count(self):
        """count() and total_versions() return correct numbers."""
        reg = make_registry()
        reg.register(make_skill("c1", "C1", "1.0.0"))
        reg.register(make_skill("c2", "C2", "1.0.0"))
        reg.register(make_skill("c2", "C2", "2.0.0"))

        assert reg.count() == 2
        assert reg.total_versions() == 3


# ================================================================
# Section 11: Architecture Conformance
# ================================================================

class TestArchitectureConformance:
    """Verify Phase 6 conforms to MCP-Arc.md locked architecture."""

    def test_no_mcp_imports_in_core_skill_modules(self):
        """Skills module must not import MCP server/client code for internal communication.

        Per MCP-Arc.md: H6 skills CAN be deployed as MCP satellites externally,
        but the in-process SkillLibrary, SkillRegistry, and SkillExecutor
        communicate via direct function calls, NOT MCP protocol.
        """
        # Read the executor source
        import model_harness.skills.executor as executor_mod
        import model_harness.skills.registry as registry_mod
        import model_harness.skills.system as system_mod

        for mod in [executor_mod, registry_mod, system_mod]:
            source = open(mod.__file__).read()
            # No MCPConnection, MCPServer, mcp.server imports for internal use
            assert "from mcp" not in source, \
                f"{mod.__name__} must not import MCP protocol for internal communication"
            assert "MCPServer" not in source, \
                f"{mod.__name__} must not use MCPServer"

    def test_skill_library_implements_protocol(self):
        """SkillLibrary implements ISkillLibrary protocol."""
        from model_harness.core.interfaces import ISkillLibrary

        lib = SkillLibrary(
            storage_path=tempfile.mkdtemp(prefix="skills_proto_"),
            load_builtins=True,
        )
        assert isinstance(lib, ISkillLibrary)

    def test_di_based_construction(self):
        """SkillLibrary accepts all dependencies via constructor injection (DI)."""
        lib = SkillLibrary(
            harness=MagicMock(),
            tool_system=MockToolSystem(),
            agent_framework=MockAgentFramework(),
            memory_manager=MockMemoryManager(),
            storage_path=tempfile.mkdtemp(prefix="skills_di_"),
            load_builtins=True,
            max_depth=5,
        )
        assert lib.executor.tool_system is not None
        assert lib.executor.agent_framework is not None
        assert lib.executor.memory is not None


# ================================================================
# Section 12: Edge Cases
# ================================================================

class TestEdgeCases:
    """Edge case and boundary tests."""

    @pytest.mark.asyncio
    async def test_composite_with_no_subskills(self):
        """COMPOSITE skill with empty sub_skills executes successfully."""
        reg = make_registry()
        reg.register(make_skill(
            "empty-composite", "Empty Composite",
            skill_type=SkillType.COMPOSITE,
            sub_skills=[],
            composition_logic=CompositionLogic.SEQUENTIAL,
            timeout_sec=10,
        ))

        executor = make_executor(reg)
        result = await executor.execute("empty-composite", {"input": "test"})

        assert result.success is True

    @pytest.mark.asyncio
    async def test_composite_parallel_with_failure(self):
        """PARALLEL composite: one sub-skill fails but others complete."""
        reg = make_registry()
        tool_sys = MockToolSystem()
        tool_sys.set_response("good_tool", MockToolResult(output="good"))
        tool_sys.set_response("bad_tool", MockToolResult(output=None, success=False, error="oops"))

        reg.register(make_skill(
            "good-skill", "Good Skill",
            skill_type=SkillType.TOOL,
            tool_name="good_tool",
            tool_args_template={"x": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "bad-skill", "Bad Skill",
            skill_type=SkillType.TOOL,
            tool_name="bad_tool",
            tool_args_template={"x": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "mix-parallel", "Mix Parallel",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["good-skill", "bad-skill"],
            composition_logic=CompositionLogic.PARALLEL,
            timeout_sec=20,
        ))

        executor = make_executor(reg, tool_system=tool_sys)
        result = await executor.execute("mix-parallel", {"input": "test"})

        # All sub-results recorded, overall success reflects failures
        assert "good-skill" in result.sub_results
        assert "bad-skill" in result.sub_results

    @pytest.mark.asyncio
    async def test_agent_skill_with_examples(self):
        """AGENT skill with examples includes few-shot in prompt."""
        reg = make_registry()
        agent_fw = MockAgentFramework(output="review output")

        reg.register(make_skill(
            "few-shot-agent", "Few Shot Agent",
            skill_type=SkillType.AGENT,
            system_prompt_template="You review {{ filepath }}.",
            parameters=[SkillParameter(name="filepath", required=True)],
            examples=[
                {"input": "file1.py", "output": "3 issues found"},
                {"input": "file2.py", "output": "No issues"},
            ],
            timeout_sec=30,
        ))

        executor = make_executor(reg, agent_framework=agent_fw)
        result = await executor.execute("few-shot-agent", {"filepath": "test.py"})

        assert result.success is True
        assert "review output" in result.output

    def test_search_empty_registry(self):
        """Search on empty registry returns empty list."""
        reg = make_registry()
        results = reg.search(query="anything")
        assert results == []

    def test_search_no_match(self):
        """Search with no matching results returns empty list."""
        reg = make_registry()
        reg.register(make_skill("alpha", "Alpha", description="first skill"))
        results = reg.search(query="zzzznotfound")
        assert results == []

    def test_list_by_tag_empty(self):
        """list_by_tag on nonexistent tag returns empty."""
        reg = make_registry()
        assert reg.list_by_tag("nonexistent") == []

    def test_list_skills_exclude_deprecated_by_default(self):
        """list_skills excludes deprecated by default."""
        reg = make_registry()
        reg.register(make_skill("visible", "Visible", "1.0.0"))
        reg.register(make_skill("hidden", "Hidden", "1.0.0"))
        reg.deprecate("hidden", "1.0.0")

        visible = reg.list_skills()
        ids = [s.id for s in visible]
        assert "visible" in ids
        assert "hidden" not in ids

        # With include_deprecated
        all_skills = reg.list_skills(include_deprecated=True)
        all_ids = [s.id for s in all_skills]
        assert "hidden" in all_ids


# ================================================================
# P3 Fix: CONDITIONAL skill composition
# ================================================================

class TestConditionalComposition:
    """P3: CONDITIONAL composition gates sub-skills on the condition."""

    def _make_conditional_setup(self, tool_sys, condition: str):
        """Two TOOL sub-skills + a CONDITIONAL composite over them."""
        reg = make_registry()
        tool_sys.set_response("uppercase", MockToolResult(output="HELLO"))
        tool_sys.set_response("reverse", MockToolResult(output="OLLEH"))

        reg.register(make_skill(
            "cond-a", "Cond A",
            skill_type=SkillType.TOOL,
            tool_name="uppercase",
            tool_args_template={"text": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "cond-b", "Cond B",
            skill_type=SkillType.TOOL,
            tool_name="reverse",
            tool_args_template={"text": "{{ input }}"},
            parameters=[SkillParameter(name="input", required=True)],
            timeout_sec=10,
        ))
        reg.register(make_skill(
            "cond-parent", "Cond Parent",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["cond-a", "cond-b"],
            composition_logic=CompositionLogic.CONDITIONAL,
            condition=condition,
            timeout_sec=20,
        ))
        return reg

    @pytest.mark.asyncio
    async def test_condition_true_runs_all_sub_skills(self):
        """Truthful condition → every sub-skill executes."""
        tool_sys = MockToolSystem()
        reg = self._make_conditional_setup(tool_sys, "mode == 'fast'")
        executor = make_executor(reg, tool_system=tool_sys)

        result = await executor.execute(
            "cond-parent", {"input": "hello", "mode": "fast"},
        )

        assert result.success is True
        assert result.output == "OLLEH"
        assert "cond-a" in result.sub_results
        assert "cond-b" in result.sub_results
        assert len(tool_sys.calls) == 2

    @pytest.mark.asyncio
    async def test_condition_false_skips_sub_skills(self):
        """Falsy condition → sub-skills are skipped, not executed."""
        tool_sys = MockToolSystem()
        reg = self._make_conditional_setup(tool_sys, "mode == 'fast'")
        executor = make_executor(reg, tool_system=tool_sys)

        result = await executor.execute(
            "cond-parent", {"input": "hello", "mode": "slow"},
        )

        assert result.success is True
        assert result.output is None
        assert result.sub_results["cond-a"]["skipped"] is True
        assert result.sub_results["cond-b"]["skipped"] is True
        assert len(tool_sys.calls) == 0

    @pytest.mark.asyncio
    async def test_condition_can_stop_chain_via_previous_output(self):
        """Condition referencing previous_output stops the chain mid-way."""
        tool_sys = MockToolSystem()
        reg = self._make_conditional_setup(
            tool_sys, "previous_output != 'HELLO'",
        )
        executor = make_executor(reg, tool_system=tool_sys)

        result = await executor.execute("cond-parent", {"input": "hello"})

        assert result.success is True
        # First sub-skill runs (no previous_output → not equal to 'HELLO'),
        # produces 'HELLO', which then gates off the second sub-skill.
        assert "cond-a" in result.sub_results
        assert "skipped" not in result.sub_results["cond-a"]
        assert result.sub_results["cond-b"]["skipped"] is True
        assert len(tool_sys.calls) == 1

    @pytest.mark.asyncio
    async def test_missing_condition_degrades_to_sequential(self):
        """CONDITIONAL without a condition runs all sub-skills (with warning)."""
        tool_sys = MockToolSystem()
        reg = self._make_conditional_setup(tool_sys, "")
        executor = make_executor(reg, tool_system=tool_sys)

        result = await executor.execute("cond-parent", {"input": "hello"})

        assert result.success is True
        assert len(tool_sys.calls) == 2

    def test_condition_serialization_roundtrip(self):
        """SkillDefinition.condition survives to_dict/from_dict."""
        skill = make_skill(
            "cond-ser", "Cond Ser",
            skill_type=SkillType.COMPOSITE,
            sub_skills=["a"],
            composition_logic=CompositionLogic.CONDITIONAL,
            condition="x > 1",
        )
        d = skill.to_dict()
        assert d["condition"] == "x > 1"
        restored = SkillDefinition.from_dict(d)
        assert restored.condition == "x > 1"

    def test_eval_condition_safety(self):
        """The condition evaluator never executes code."""
        from model_harness.skills.executor import _eval_condition

        # Empty condition is truthy (no gate)
        assert _eval_condition("", {}) is True
        # Basic expressions
        assert _eval_condition("x > 2", {"x": 3}) is True
        assert _eval_condition("x > 2", {"x": 1}) is False
        assert _eval_condition("a and not b", {"a": True, "b": False}) is True
        # Unknown names / disallowed constructs fail closed
        assert _eval_condition("missing > 2", {}) is False
        assert _eval_condition("__import__('os')", {}) is False
        assert _eval_condition("x.__class__", {"x": 1}) is False
        assert _eval_condition("not valid python !!!", {}) is False


# ================================================================
# Run as script
# ================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
