"""
use_skill tool (§2.3 of the 2026-08-15 opportunities plan) — Test Suite.

Covers:
  - register_skill_tool: registration, idempotent re-register, disabled
    gate, missing dependencies (fail-open)
  - Tool schema: skill_id/params parameters, not read-only
  - Execution through a real ToolSystem + ToolExecutor:
      * TOOL skill dispatch (echo-style fixture tool)
      * params as JSON string / dict / empty
      * unknown skill → failed result with clear error
      * malformed params → failed result with clear error
      * skill failure → failed result carrying the skill's error

All tests run OFFLINE. Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_skill_tool.py -v
"""

from __future__ import annotations

import inspect
from typing import Any, Optional

import pytest

from model_harness.core.config import ProviderConfig
from model_harness.skills.agent_tool import (
    SKILL_TOOL_NAME,
    register_skill_tool,
)
from model_harness.skills.dtos import (
    SkillDefinition,
    SkillParameter,
    SkillType,
)
from model_harness.tools.system import ToolSystem


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture
def tool_system(tmp_path) -> ToolSystem:
    return ToolSystem(workspace_root=tmp_path)


def _register_echo_tool(ts: ToolSystem) -> str:
    """A read-only fixture tool the TOOL skill wraps."""

    def echo_text(text: str = "") -> str:
        """Echo the given text back."""
        return f"echo: {text}"

    ts.registry.register(fn=echo_text, name="echo_text", read_only=True)
    return "echo_text"


class StubSkillLibrary:
    """Minimal SkillLibrary stand-in exposing execute_skill."""

    def __init__(self, results: Optional[dict[str, Any]] = None):
        # skill_id -> SkillResult-like dict OR Exception
        self.results = results or {}
        self.calls: list[tuple[str, dict]] = []
        self.policies: list[Any] = []

    async def execute_skill(self, skill_id: str, params=None,
                            version=None, context=None, policy=None):
        from model_harness.skills.dtos import SkillResult

        self.calls.append((skill_id, dict(params or {})))
        self.policies.append(policy)
        outcome = self.results.get(skill_id)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is None:
            return SkillResult(
                success=False, error=f"Skill '{skill_id}' is not registered",
                skill_id=skill_id,
            )
        return SkillResult(
            success=True, output=outcome, skill_id=skill_id,
            skill_type="tool",
        )


def _stub_harness_config():
    class Config:
        default_model = "test-model"

    return Config()


# ================================================================
# Registration
# ================================================================


class TestRegistration:
    def test_registers_in_tool_system(self, tool_system):
        lib = StubSkillLibrary()
        name = register_skill_tool(tool_system, lib)
        assert name == SKILL_TOOL_NAME
        assert SKILL_TOOL_NAME in tool_system.registry
        tool = tool_system.registry.get(SKILL_TOOL_NAME)
        # Custom schema: skill_id + params.
        params = tool.spec.parameters
        assert set(params) == {"skill_id", "params"}
        assert tool.spec.required == ["skill_id"]
        # Not read-only: conservative for composite skills that write.
        assert tool.spec.read_only is False

    def test_disabled_gate_skips(self, tool_system):
        assert (
            register_skill_tool(tool_system, StubSkillLibrary(),
                                enabled=False) is None
        )
        assert SKILL_TOOL_NAME not in tool_system.registry

    def test_missing_dependencies_fail_open(self, tool_system):
        assert register_skill_tool(None, StubSkillLibrary()) is None
        assert register_skill_tool(tool_system, None) is None

    def test_re_register_replaces(self, tool_system):
        lib = StubSkillLibrary()
        register_skill_tool(tool_system, lib)
        register_skill_tool(tool_system, lib)
        names = [
            n for n in tool_system.registry.tool_names()
            if n == SKILL_TOOL_NAME
        ]
        assert names == [SKILL_TOOL_NAME]


# ================================================================
# Execution through the real ToolSystem
# ================================================================


class TestExecution:
    @pytest.mark.asyncio
    async def test_tool_skill_dispatch(self, tool_system):
        _register_echo_tool(tool_system)
        lib = StubSkillLibrary(results={
            "greeter": "echo: hello world",
        })
        register_skill_tool(tool_system, lib)

        result = await tool_system.execute_tool(
            SKILL_TOOL_NAME, skill_id="greeter",
            params={"text": "hello world"},
        )
        assert result.success, result.error
        assert result.output == "echo: hello world"
        assert lib.calls == [("greeter", {"text": "hello world"})]

    @pytest.mark.asyncio
    async def test_params_as_dict_and_empty(self, tool_system):
        lib = StubSkillLibrary(results={"s": "ok"})
        register_skill_tool(tool_system, lib)

        r1 = await tool_system.execute_tool(
            SKILL_TOOL_NAME, skill_id="s", params={"a": 1}
        )
        assert r1.success
        assert lib.calls[-1] == ("s", {"a": 1})

        r2 = await tool_system.execute_tool(SKILL_TOOL_NAME, skill_id="s")
        assert r2.success
        assert lib.calls[-1] == ("s", {})

    @pytest.mark.asyncio
    async def test_unknown_skill_clear_error(self, tool_system):
        register_skill_tool(tool_system, StubSkillLibrary())
        result = await tool_system.execute_tool(
            SKILL_TOOL_NAME, skill_id="nope", params={}
        )
        assert not result.success
        assert "nope" in result.error

    def test_parse_params_string_tolerance(self):
        """The schema declares ``object`` (the executor enforces it), but
        the handler still accepts JSON-object strings defensively — a
        model may emit one despite the schema."""
        from model_harness.skills.agent_tool import _parse_params

        assert _parse_params(None) == {}
        assert _parse_params("") == {}
        assert _parse_params({"a": 1}) == {"a": 1}
        assert _parse_params('{"a": 1}') == {"a": 1}
        with pytest.raises(ValueError):
            _parse_params("not json {{{")
        with pytest.raises(ValueError):
            _parse_params("[1, 2]")

    @pytest.mark.asyncio
    async def test_skill_failure_carries_error(self, tool_system):
        lib = StubSkillLibrary()
        register_skill_tool(tool_system, lib)
        result = await tool_system.execute_tool(
            SKILL_TOOL_NAME, skill_id="broken", params={}
        )
        assert not result.success
        assert "broken" in result.error

    @pytest.mark.asyncio
    async def test_missing_skill_id_clear_error(self, tool_system):
        register_skill_tool(tool_system, StubSkillLibrary())
        result = await tool_system.execute_tool(
            SKILL_TOOL_NAME, params={}
        )
        assert not result.success
        assert "skill_id" in result.error


# ================================================================
# Admission gate end-to-end (real registry + real executor path)
# ================================================================


class TestAdmissionGateEndToEnd:
    @pytest.mark.asyncio
    async def test_candidate_skills_not_executable_via_tool(
        self, tool_system, tmp_path
    ):
        """A candidate skill must not execute even if the model names it —
        the admission gate applies on the execution path too."""
        from model_harness.skills.catalog import register_builtin_skills
        from model_harness.skills.system import SkillLibrary

        _register_echo_tool(tool_system)
        lib = SkillLibrary(
            harness=None,
            tool_system=tool_system,
            storage_path=str(tmp_path / "skills"),
            load_builtins=False,
        )
        skill = SkillDefinition(
            id="candidate_skill",
            name="candidate_skill",
            description="unverified mined skill",
            skill_type=SkillType.TOOL,
            parameters=[SkillParameter(name="text", required=True)],
            tool_name="echo_text",
        )
        lib.register_skill(skill, persist=False, admission="candidate")
        register_skill_tool(tool_system, lib)

        result = await tool_system.execute_tool(
            SKILL_TOOL_NAME, skill_id="candidate_skill",
            params={"text": "hi"},
        )
        assert not result.success
        assert "candidate_skill" in result.error
