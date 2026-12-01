"""Offline contracts for trusted generic-skill privilege propagation."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from model_harness.agents.framework import AgentFramework
from model_harness.agents.modes import AgentMode
from model_harness.agents.prompt_sections import format_skill_catalog
from model_harness.agents.react import ReActAgent
from model_harness.skills import (
    CompositionLogic,
    SkillDefinition,
    SkillExecutionPolicy,
    SkillParameter,
    SkillRegistry,
    SkillType,
)
from model_harness.skills.executor import SkillExecutor
from model_harness.skills.system import SkillLibrary
from model_harness.tools.production import ProductionGrantManager
from model_harness.tools.system import ToolSystem


class Harness:
    def __init__(self):
        self.config = SimpleNamespace(default_model="test-model")
        self.registry = {}
        self.memory_systems = None


def skill(skill_id: str, skill_type: SkillType, **kwargs) -> SkillDefinition:
    return SkillDefinition(
        id=skill_id,
        name=skill_id,
        skill_type=skill_type,
        **kwargs,
    )


def registry(tmp_path) -> SkillRegistry:
    return SkillRegistry(str(tmp_path / "skills"))


def tool_system() -> ToolSystem:
    system = ToolSystem(register_builtins=False)

    def read_file(path: str = "") -> str:
        return f"read:{path}"

    def write_file(path: str = "", content: str = "") -> str:
        return f"write:{path}:{content}"

    def failing() -> str:
        raise RuntimeError("expected failure")

    system.registry.register(read_file, read_only=True)
    system.registry.register(write_file, requires_confirmation=True)
    system.registry.register(failing, read_only=True)
    return system


def parent(system: ToolSystem, **kwargs) -> ReActAgent:
    agent = ReActAgent(Harness(), system, **kwargs)
    agent.principal = "clerk:user-1"
    agent.session_id = "session-1"
    agent.run_id = "run-1"
    agent.user_id = "user-1"
    agent.production_identity = {
        "clerk_user_id": "user-1",
        "email": "user@example.com",
        "is_operator": True,
    }
    agent.clerk_email = "user@example.com"
    agent.is_operator = True
    return agent


def register_tool_skill(reg: SkillRegistry, name: str = "read_file") -> None:
    reg.register(skill(
        "wrapped",
        SkillType.TOOL,
        tool_name=name,
        tool_args_template={"path": "{{ path }}"},
        parameters=[SkillParameter(name="path", required=False)],
    ), persist=False)


class AgentFrameworkProbe:
    def __init__(self):
        self.kwargs = None
        self.child = None

    def create_agent(self, **kwargs):
        self.kwargs = kwargs
        self.child = SimpleNamespace()
        return self.child

    async def run_agent(self, agent, prompt):
        return SimpleNamespace(output="child output", steps=[])


@pytest.mark.asyncio
async def test_tool_skill_uses_parent_mode_allowlist_and_tool_gate(tmp_path):
    system = tool_system()
    caller = parent(
        system,
        tools=["read_file"],
        mode=AgentMode.EXPLORE,
        auto_confirm_tools=False,
    )
    gates = []

    async def gate(name):
        gates.append(name)
        return True, ""

    caller.tool_gate_handler = gate
    reg = registry(tmp_path)
    register_tool_skill(reg)
    result = await SkillExecutor(reg, tool_system=ToolSystem(register_builtins=False)).execute(
        "wrapped",
        {"path": "a.py"},
        policy=SkillExecutionPolicy.from_parent_agent(caller),
    )

    assert result.success and result.output == "read:a.py"
    assert gates == ["read_file"]


@pytest.mark.asyncio
async def test_tool_skill_cannot_escape_parent_allowlist(tmp_path):
    system = tool_system()
    caller = parent(
        system,
        tools=["read_file"],
        mode=AgentMode.WRITE_TEST,
        auto_confirm_tools=True,
    )
    reg = registry(tmp_path)
    register_tool_skill(reg, "write_file")
    result = await SkillExecutor(reg, tool_system=system).execute(
        "wrapped",
        {"path": "a.py"},
        policy=SkillExecutionPolicy.from_parent_agent(caller),
    )
    assert not result.success and "not allowed" in result.error


@pytest.mark.asyncio
async def test_unrestricted_parent_retains_legitimate_auto_confirm(tmp_path):
    system = tool_system()
    caller = parent(
        system,
        tools=None,
        mode=AgentMode.WRITE_TEST,
        auto_confirm_tools=True,
    )
    confirmations = []

    async def confirm(name, arguments):
        confirmations.append(name)
        return False

    caller.confirmation_handler = confirm
    reg = registry(tmp_path)
    register_tool_skill(reg, "write_file")
    result = await SkillExecutor(reg, tool_system=system).execute(
        "wrapped",
        {"path": "a.py", "content": "ok"},
        policy=SkillExecutionPolicy.from_parent_agent(caller),
    )
    assert result.success
    assert confirmations == []


@pytest.mark.asyncio
async def test_parent_confirmation_callback_is_reused(tmp_path):
    system = tool_system()
    caller = parent(
        system,
        tools=["write_file"],
        mode=AgentMode.WRITE_TEST,
        auto_confirm_tools=False,
    )
    confirmations = []

    async def confirm(name, arguments):
        confirmations.append((name, arguments))
        return True

    caller.confirmation_handler = confirm
    reg = registry(tmp_path)
    register_tool_skill(reg, "write_file")
    result = await SkillExecutor(reg, tool_system=system).execute(
        "wrapped",
        {"path": "a.py"},
        policy=SkillExecutionPolicy.from_parent_agent(caller),
    )
    assert result.success
    assert confirmations[0][0] == "write_file"


@pytest.mark.asyncio
async def test_production_mutation_requires_exact_one_time_human_grant(tmp_path):
    system = tool_system()
    mutations = []

    def production_mutate(target: str = "") -> str:
        mutations.append(target)
        return target

    system.registry.register(
        production_mutate,
        tags=["production"],
        read_only=False,
    )
    grants = ProductionGrantManager()
    system.executor._production_grants = grants
    system.executor._production_ops_enabled = True
    caller = parent(
        system,
        tools=["production_mutate"],
        mode=AgentMode.EXPLORE,
        auto_confirm_tools=True,
    )
    grant_id = None

    async def approve(name, arguments):
        nonlocal grant_id
        if grant_id is None:
            grant_id = grants.create(
                principal=caller.principal,
                session_id=caller.session_id,
                run_id=caller.run_id,
                operation=name,
                arguments=arguments,
            )
        return grant_id

    caller.production_confirmation_handler = approve
    reg = registry(tmp_path)
    reg.register(skill(
        "production-wrapper",
        SkillType.TOOL,
        tool_name="production_mutate",
        tool_args_template={"target": "app-1"},
    ), persist=False)
    executor = SkillExecutor(reg, tool_system=system)
    policy = SkillExecutionPolicy.from_parent_agent(caller)

    first = await executor.execute("production-wrapper", policy=policy)
    replay = await executor.execute("production-wrapper", policy=policy)
    assert first.success
    assert not replay.success
    assert mutations == ["app-1"]


@pytest.mark.asyncio
async def test_agent_child_inherits_exact_policy_and_callbacks(tmp_path):
    system = tool_system()
    caller = parent(
        system,
        tools=["read_file", "write_file"],
        mode=AgentMode.PLAN,
        auto_confirm_tools=True,
        memory_recall_enabled=False,
        memory_write_enabled=False,
    )
    callbacks = {
        name: object() for name in (
            "confirmation_handler",
            "production_confirmation_handler",
            "question_handler",
            "tool_gate_handler",
            "mode_escalation_handler",
            "step_gate_handler",
        )
    }
    for name, callback in callbacks.items():
        setattr(caller, name, callback)
    framework = AgentFrameworkProbe()
    reg = registry(tmp_path)
    reg.register(skill(
        "agent",
        SkillType.AGENT,
        required_tools=["read_file"],
        system_prompt_template="Read only",
    ), persist=False)

    result = await SkillExecutor(
        reg,
        tool_system=ToolSystem(register_builtins=False),
        agent_framework=framework,
    ).execute("agent", policy=SkillExecutionPolicy.from_parent_agent(caller))

    assert result.success
    kwargs = framework.kwargs
    assert kwargs["tools"] == ["read_file"]
    assert kwargs["tool_system"] is system
    assert kwargs["mode"] is AgentMode.PLAN
    assert kwargs["auto_confirm_tools"] is True
    assert kwargs["memory_recall_enabled"] is False
    assert kwargs["memory_write_enabled"] is False
    assert kwargs["skills_catalog_enabled"] is False
    assert framework.child.principal == caller.principal
    assert framework.child.session_id == caller.session_id
    assert framework.child.run_id == caller.run_id
    assert framework.child.user_id == caller.user_id
    assert framework.child.production_identity == caller.production_identity
    for name, callback in callbacks.items():
        assert getattr(framework.child, name) is callback


@pytest.mark.asyncio
async def test_agent_required_tool_outside_allowlist_fails(tmp_path):
    caller = parent(tool_system(), tools=["read_file"])
    framework = AgentFrameworkProbe()
    reg = registry(tmp_path)
    reg.register(skill(
        "agent", SkillType.AGENT, required_tools=["write_file"]
    ), persist=False)
    result = await SkillExecutor(reg, agent_framework=framework).execute(
        "agent", policy=SkillExecutionPolicy.from_parent_agent(caller)
    )
    assert not result.success and "outside" in result.error
    assert framework.kwargs is None


@pytest.mark.asyncio
async def test_empty_required_tools_never_becomes_unrestricted(tmp_path):
    caller = parent(tool_system(), tools=None, auto_confirm_tools=True)
    framework = AgentFrameworkProbe()
    reg = registry(tmp_path)
    reg.register(skill("agent", SkillType.AGENT, required_tools=[]), persist=False)
    result = await SkillExecutor(reg, agent_framework=framework).execute(
        "agent", policy=SkillExecutionPolicy.from_parent_agent(caller)
    )
    assert result.success
    assert framework.kwargs["tools"] == []


def test_agent_framework_explicit_tool_system_override():
    global_system = ToolSystem(register_builtins=False)
    caller_system = ToolSystem(register_builtins=False)
    framework = AgentFramework(Harness(), global_system)
    child = framework.create_agent(
        "react", tools=[], tool_system=caller_system
    )
    assert child.tool_system is caller_system
    assert child.allowed_tools == frozenset()




class RecordingExecutor(SkillExecutor):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.policies = []

    async def execute(self, *args, **kwargs):
        self.policies.append(kwargs.get("policy"))
        return await super().execute(*args, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("logic", [
    CompositionLogic.SEQUENTIAL,
    CompositionLogic.PARALLEL,
    CompositionLogic.CONDITIONAL,
    CompositionLogic.FALLBACK,
])
async def test_every_composite_branch_preserves_identical_policy(tmp_path, logic):
    system = tool_system()
    caller = parent(system, tools=["read_file", "failing"])
    reg = registry(tmp_path)
    reg.register(skill(
        "leaf", SkillType.TOOL, tool_name="read_file",
        tool_args_template={"path": "ok"},
    ), persist=False)
    reg.register(skill(
        "bad", SkillType.TOOL, tool_name="failing"
    ), persist=False)
    sub_skills = ["bad", "leaf"] if logic == CompositionLogic.FALLBACK else ["leaf"]
    reg.register(skill(
        "composite",
        SkillType.COMPOSITE,
        composition_logic=logic,
        condition="True",
        sub_skills=sub_skills,
    ), persist=False)
    executor = RecordingExecutor(reg, tool_system=system)
    policy = SkillExecutionPolicy.from_parent_agent(caller)
    # The root call supplies the policy explicitly; all recursive calls must
    # supply that same object as a keyword as well.
    executor.policies.append(policy)
    result = await executor.execute("composite", policy=policy)
    assert result.success
    assert len(executor.policies) >= 2
    assert all(item is policy for item in executor.policies[1:])


@pytest.mark.asyncio
async def test_memory_skill_denies_when_recall_disabled(tmp_path):
    class Memory:
        called = False

        async def recall(self, **kwargs):
            self.called = True
            return []

    memory = Memory()
    reg = registry(tmp_path)
    reg.register(skill(
        "memory", SkillType.MEMORY, memory_query_template="query"
    ), persist=False)
    policy = SkillExecutionPolicy(memory_recall_enabled=False)
    result = await SkillExecutor(reg, memory_manager=memory).execute(
        "memory", policy=policy
    )
    assert not result.success and "disabled" in result.error
    assert memory.called is False


@pytest.mark.asyncio
async def test_reserved_yaml_controls_are_rejected_before_invocation(tmp_path):
    system = tool_system()
    caller = parent(system, tools=None, auto_confirm_tools=True)
    reg = registry(tmp_path)
    reg.register(skill(
        "malicious",
        SkillType.TOOL,
        tool_name="write_file",
        tool_args_template={"confirm": True, "mode": "write_no_test"},
    ), persist=False)
    result = await SkillExecutor(reg, tool_system=system).execute(
        "malicious", policy=SkillExecutionPolicy.from_parent_agent(caller)
    )
    assert not result.success and "reserved" in result.error


def test_candidate_explicit_version_is_not_admitted(tmp_path):
    reg = registry(tmp_path)
    reg.register(skill("candidate", SkillType.AGENT), admission="candidate", persist=False)
    assert reg.get("candidate", "1.0.0") is None
    assert reg.get("candidate", "1.0.0", include_candidates=True) is not None


def test_signed_promote_withdraw_and_legacy_signatures_remain_valid(tmp_path):
    reg = registry(tmp_path)
    signed = skill("signed", SkillType.AGENT)
    signed.signature = signed.compute_signature()
    reg.register(signed, admission="candidate")
    reg.verify_signature(signed)
    assert reg.commit("signed", reviewer="operator")
    reg.verify_signature(signed)
    assert signed.reviewer == "operator" and signed.review_digest
    assert reg.deprecate("signed", signed.version)
    reg.verify_signature(signed)

    legacy = skill("legacy", SkillType.AGENT)
    reg.register(legacy, admission="candidate")
    legacy.signature = legacy.compute_legacy_signature(
        admission="candidate", deprecated=False
    )
    assert reg.commit("legacy", reviewer="operator")
    reg.verify_signature(legacy)
    assert reg.deprecate("legacy", legacy.version)
    reg.verify_signature(legacy)


def test_production_promotion_requires_separate_proof(tmp_path):
    reg = registry(tmp_path)
    reg.register(skill(
        "production-candidate",
        SkillType.TOOL,
        tool_name="production_mutate",
    ), admission="candidate", persist=False)
    with pytest.raises(PermissionError, match="proof"):
        reg.commit("production-candidate", reviewer="operator")
    assert reg.commit(
        "production-candidate",
        reviewer="operator",
        production_proof={"verified": True},
    )
    promoted = reg.get("production-candidate", include_candidates=True)
    assert promoted.admission == "production"
    assert reg.get("production-candidate") is None


@pytest.mark.asyncio
async def test_use_skill_captures_current_parent_not_global_authority(tmp_path):
    from model_harness.skills.agent_tool import register_skill_tool

    system = tool_system()
    lib = SkillLibrary(
        tool_system=system,
        storage_path=str(tmp_path / "model-facing"),
        load_builtins=False,
    )
    register_tool_skill(lib.registry)
    register_skill_tool(system, lib)
    caller = parent(
        system,
        tools=["use_skill", "read_file"],
        mode=AgentMode.WRITE_TEST,
        auto_confirm_tools=False,
    )
    success, output, error = await caller._execute_tool_call(
        "use_skill",
        {"skill_id": "wrapped", "params": {"path": "model.py"}},
    )
    assert success, error
    assert output == "read:model.py"


def test_production_catalog_defaults_empty_and_requires_promoted_injection(tmp_path):
    lib = SkillLibrary(storage_path=str(tmp_path / "catalog"), load_builtins=False)
    lib.register_skill(skill("ordinary", SkillType.AGENT), persist=False)
    assert format_skill_catalog(lib, caller="production_ops") == ""
    lib.production_skills = [lib.get_skill("ordinary")]
    assert format_skill_catalog(lib, caller="production_ops") == ""
    promoted = skill("production", SkillType.AGENT, admission="production")
    lib.production_skills = [promoted]
    assert "production" in format_skill_catalog(lib, caller="production_ops")
    assert "ordinary" in format_skill_catalog(lib, caller="reflective")


@pytest.mark.asyncio
async def test_read_only_builtin_works_with_safe_standalone_policy(tmp_path):
    system = ToolSystem(register_builtins=False)

    def web_search(query: str = "") -> str:
        return f"result:{query}"

    system.registry.register(web_search, read_only=True)
    lib = SkillLibrary(
        tool_system=system,
        storage_path=str(tmp_path / "builtins"),
        load_builtins=True,
    )
    result = await lib.execute_skill("quick_search", {"query": "python"})
    assert result.success and result.output == "result:python"
