"""
Prompt-section pipeline (§2.1 of the 2026-08-15 opportunities plan) —
Test Suite.

Covers:
  - Assembler: ordering, per-section token budgets, fail-open on provider
    exceptions, empty-section omission
  - Migrated providers preserve the pre-pipeline contracts:
      * project rules block (cached, PROJECT_RULES_PATH override)
      * mission contract block
      * dead-end recall: once-per-run gate + dead_ends_cited record
      * memory recall: state.context["memory_recall"] record shape,
        notice surfacing, token cap, once-per-run gate, fail-open
  - New providers:
      * skills catalog: committed-only listing, config gate, cap
      * domain context: confidence gate, config gate, detection record
      * user profile: user_id gate, config gate
  - BaseAgent._think integration: system message = base + sections in
    order; memory_notice still surfaced on the result

All tests run OFFLINE (stub harness, fake adapters, monkeypatched
sidecars). Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_prompt_sections.py -v
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from model_harness.agents.dtos import AgentState, MissionContract
from model_harness.agents.modes import AgentMode
from model_harness.agents.prompt_sections import (
    DeadEndRecallSection,
    DomainContextSection,
    MemoryRecallSection,
    MissionContractSection,
    ProjectRulesSection,
    PromptSectionAssembler,
    ReferencesSection,
    RunContext,
    SkillsCatalogSection,
    SkillDagSection,
    UserProfileSection,
    WorkspaceCensusSection,
    build_default_assembler,
    format_skill_catalog,
    reset_project_rules_cache,
    truncate_to_tokens,
)
from model_harness.core.config import ProviderConfig
from model_harness.memory.dtos import MemoryItem
from model_harness.skills.dtos import (
    SkillDefinition,
    SkillParameter,
    SkillType,
)


# ================================================================
# Stubs
# ================================================================


def _provider(model_id: str) -> ProviderConfig:
    return ProviderConfig(
        model_id=model_id,
        provider="test",
        cost_per_1k_input=0.001,
        cost_per_1k_output=0.002,
        max_context_window=128_000,
    )


class _Config:
    """Harness-config stand-in with the §2.1/§2.3 toggle fields."""

    def __init__(self, **overrides: Any) -> None:
        self.default_model = "test-model"
        self.skills_agent_enabled = overrides.get("skills_agent_enabled", True)
        self.domain_context_enabled = overrides.get(
            "domain_context_enabled", True
        )
        self.user_profile_context_enabled = overrides.get(
            "user_profile_context_enabled", True
        )


class StubHarness:
    def __init__(self, config: Optional[_Config] = None, **slots: Any):
        self.config = config or _Config()
        self.registry = {"test-model": _provider("test-model")}
        for name, value in slots.items():
            setattr(self, name, value)


class FakeMemorySystems:
    """MemorySystems facade stand-in (retrieve API)."""

    def __init__(self, items: Optional[list[MemoryItem]] = None,
                 error: Optional[Exception] = None):
        self.items = items or []
        self.error = error
        self.calls: list[dict] = []

    async def retrieve(self, query: str, top_k: int = 5):
        self.calls.append({"query": query, "top_k": top_k})
        if self.error:
            raise self.error
        return self.items[:top_k]


class FakeSkillLibrary:
    def __init__(self, skills: Optional[list[SkillDefinition]] = None):
        import tempfile

        from model_harness.skills.registry import SkillRegistry

        self.registry = SkillRegistry(
            storage_path=tempfile.mkdtemp(prefix="skills-test-")
        )
        for skill in skills or []:
            # register() overwrites skill.admission with its own kwarg —
            # pass the skill's admission through explicitly.
            self.registry.register(
                skill, persist=False, admission=skill.admission
            )


class FakeDomainKit:
    def __init__(self, domain_id: Optional[str] = None,
                 confidence: float = 0.0, context: str = ""):
        self.domain_id = domain_id
        self.confidence = confidence
        self.context = context
        self.detect_calls: list[str] = []

    async def detect_domain(self, query: str, **kwargs):
        self.detect_calls.append(query)
        return type("Detection", (), {
            "domain_id": self.domain_id,
            "confidence": self.confidence,
        })()

    async def get_prompt_context(self, domain_id: str, query: str,
                                 **kwargs) -> str:
        return self.context


class FakeUserProfiles:
    def __init__(self, context: str = ""):
        self.context = context
        self.calls: list[str] = []

    async def get_system_prompt_context(self, user_id: str) -> str:
        self.calls.append(user_id)
        return self.context


def _ctx(harness: Any = None, state: Any = None, **kw) -> RunContext:
    return RunContext(
        goal=kw.pop("goal", "test goal"),
        model_id="test-model",
        mode=AgentMode.WRITE_TEST,
        state=state,
        harness=harness,
        **kw,
    )


def _state(goal: str = "test goal") -> AgentState:
    state = AgentState(goal=goal, agent_type="react")
    state.mission = MissionContract(
        intent=goal, objective=goal,
        constraints=["read-only mode: no file writes"],
        verification_criteria=["findings cite file:line evidence"],
        open_questions=[],
    )
    return state


# ================================================================
# Assembler
# ================================================================


class TestAssembler:
    async def test_orders_by_order_field(self):
        class Late:
            name, order, token_budget = "late", 90, 0

            async def build_section(self, ctx):
                return "LATE"

        class Early:
            name, order, token_budget = "early", 10, 0

            async def build_section(self, ctx):
                return "EARLY"

        asm = PromptSectionAssembler([Late(), Early()])
        content, outcomes = await asm.assemble("BASE", _ctx())
        # Registered out of order; assembled by `order`.
        assert content == "BASE\n\nEARLY\n\nLATE"
        assert outcomes["early"].status == "built"
        assert outcomes["late"].status == "built"

    async def test_empty_sections_omitted(self):
        class Empty:
            name, order, token_budget = "empty", 10, 0

            async def build_section(self, ctx):
                return None

        class Real:
            name, order, token_budget = "real", 20, 0

            async def build_section(self, ctx):
                return "PRESENT"

        asm = PromptSectionAssembler([Empty(), Real()])
        content, outcomes = await asm.assemble("BASE", _ctx())
        assert content == "BASE\n\nPRESENT"
        assert outcomes["empty"].status == "empty"

    async def test_fail_open_on_provider_exception(self):
        class Boom:
            name, order, token_budget = "boom", 10, 0

            async def build_section(self, ctx):
                raise RuntimeError("sidecar down")

        class Real:
            name, order, token_budget = "real", 20, 0

            async def build_section(self, ctx):
                return "STILL HERE"

        asm = PromptSectionAssembler([Boom(), Real()])
        content, outcomes = await asm.assemble("BASE", _ctx())
        assert "STILL HERE" in content
        assert outcomes["boom"].status == "failed"
        assert "RuntimeError" in outcomes["boom"].error

    async def test_budget_truncates_section(self):
        class Huge:
            name, order, token_budget = "huge", 10, 10  # 10-token budget

            async def build_section(self, ctx):
                return "word " * 500

        asm = PromptSectionAssembler([Huge()])
        content, outcomes = await asm.assemble("BASE", _ctx())
        assert "... (truncated)" in content
        # Budget + truncation-marker slack.
        assert outcomes["huge"].tokens <= 20

    def test_add_remove_providers(self):
        class P:
            def __init__(self, name, order=10):
                self.name, self.order, self.token_budget = name, order, 0

            async def build_section(self, ctx):
                return None

        asm = PromptSectionAssembler([P("b", 20)])
        asm.add(P("a", 10))
        assert asm.names() == ["a", "b"]
        assert asm.remove("a") is True
        assert asm.names() == ["b"]
        assert asm.remove("missing") is False

    def test_truncate_to_tokens_passthrough(self):
        assert truncate_to_tokens("short", 100) == "short"
        long_text = "x" * 4000
        out = truncate_to_tokens(long_text, 10)
        assert out.endswith("... (truncated)")


# ================================================================
# Migrated providers — behavior preservation
# ================================================================


class TestProjectRulesSection:
    async def test_loads_rules_from_env_path(self, tmp_path, monkeypatch):
        rules = tmp_path / "RULES.md"
        rules.write_text("Rule one: be kind.", encoding="utf-8")
        reset_project_rules_cache()
        monkeypatch.setenv("PROJECT_RULES_PATH", str(rules))
        try:
            section = await ProjectRulesSection().build_section(_ctx())
            assert section is not None
            assert section.startswith("=== Project Rules ===")
            assert "Rule one" in section
            assert section.endswith("=== End Project Rules ===")
        finally:
            reset_project_rules_cache()

    async def test_missing_rules_file_yields_none(self, tmp_path,
                                                  monkeypatch):
        reset_project_rules_cache()
        monkeypatch.setenv(
            "PROJECT_RULES_PATH", str(tmp_path / "nope.md")
        )
        try:
            assert await ProjectRulesSection().build_section(_ctx()) is None
        finally:
            reset_project_rules_cache()


class TestMissionContractSection:
    async def test_formats_contract(self):
        state = _state("ship the feature")
        text = await MissionContractSection().build_section(_ctx(state=state))
        assert text is not None
        assert "=== Mission contract ===" in text
        assert "Objective: ship the feature" in text
        assert "read-only mode: no file writes" in text
        assert "findings cite file:line evidence" in text
        assert "Open questions (pre-registered): none" in text
        assert "Clarification policy" in text
        assert "ask_user" in text

    async def test_no_state_yields_none(self):
        assert await MissionContractSection().build_section(_ctx()) is None


class TestWorkspaceCensusSection:
    @staticmethod
    def _restore_root():
        from model_harness.tools.ported import common as ported_common

        ported_common.set_workspace_root(None)

    async def test_census_lists_grounded_facts(self, tmp_path):
        from model_harness.tools.ported import common as ported_common

        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "hello.py").write_text(
            'print("hello world")', encoding="utf-8"
        )
        (tmp_path / "login_handler.py").write_text(
            "def login(u, p):\n    return False\n", encoding="utf-8"
        )
        try:
            text = await WorkspaceCensusSection().build_section(_ctx())
        finally:
            self._restore_root()
        assert text is not None
        assert "=== Workspace census" in text
        assert f"Root: {tmp_path}" in text
        assert "Top-level entries: hello.py, login_handler.py" in text
        assert "Package manifests: none" in text
        assert "Python files at root: 2" in text
        assert "Web-framework markers in root .py files: none" in text

    async def test_census_detects_framework_markers(self, tmp_path):
        from model_harness.tools.ported import common as ported_common

        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "app.py").write_text(
            "from flask import Flask\napp = Flask(__name__)\n",
            encoding="utf-8",
        )
        try:
            text = await WorkspaceCensusSection().build_section(_ctx())
        finally:
            self._restore_root()
        assert "Web-framework markers in root .py files: flask" in text

    async def test_census_notes_manifests(self, tmp_path):
        from model_harness.tools.ported import common as ported_common

        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "requirements.txt").write_text("flask==3.0\n")
        (tmp_path / "package.json").write_text("{}")
        try:
            text = await WorkspaceCensusSection().build_section(_ctx())
        finally:
            self._restore_root()
        assert (
            "Package manifests: requirements.txt, package.json" in text
        )

    async def test_census_empty_workspace(self, tmp_path):
        from model_harness.tools.ported import common as ported_common

        ported_common.set_workspace_root(tmp_path)
        try:
            text = await WorkspaceCensusSection().build_section(_ctx())
        finally:
            self._restore_root()
        assert "Top-level entries: (workspace is empty)" in text

    async def test_census_fails_open_on_os_error(self, monkeypatch):
        def _boom():
            raise OSError("no root")

        monkeypatch.setattr(
            "model_harness.tools.ported.common.get_workspace_root", _boom
        )
        assert await WorkspaceCensusSection().build_section(_ctx()) is None


class TestDeadEndRecallSection:
    async def test_injects_and_records_citations(self, monkeypatch):
        import model_harness.agents.deadends as deadends_mod

        monkeypatch.setattr(
            deadends_mod, "find_relevant_deadends",
            lambda goal: [{"goal": goal, "verdict": "failed"}],
        )
        monkeypatch.setattr(
            deadends_mod, "format_deadend_block",
            lambda entries: "=== Past failed approaches ===\n- old",
        )
        state = _state()
        text = await DeadEndRecallSection().build_section(_ctx(state=state))
        assert text is not None
        assert "Past failed approaches" in text
        assert state.context["dead_end_recall"] is True
        assert state.context["dead_ends_cited"] == 1

    async def test_once_per_run_gate(self, monkeypatch):
        import model_harness.agents.deadends as deadends_mod

        monkeypatch.setattr(
            deadends_mod, "find_relevant_deadends", lambda goal: []
        )
        state = _state()
        assert await DeadEndRecallSection().build_section(
            _ctx(state=state)
        ) is None
        assert state.context["dead_end_recall"] is True
        # Second call: gated.
        monkeypatch.setattr(
            deadends_mod, "find_relevant_deadends",
            lambda goal: [{"goal": goal}],
        )
        assert await DeadEndRecallSection().build_section(
            _ctx(state=state)
        ) is None


class TestMemoryRecallSection:
    def _item(self, content: str) -> MemoryItem:
        return MemoryItem(content=content, importance=0.8)

    async def test_record_shape_matches_legacy_contract(self):
        memory = FakeMemorySystems([self._item("Deploy via flyctl")])
        harness = StubHarness(memory_systems=memory)
        state = _state("deploy the app")
        ctx = _ctx(harness=harness, state=state)
        text = await MemoryRecallSection().build_section(ctx)
        assert text is not None
        assert "=== Relevant memory" in text
        assert "Deploy via flyctl" in text
        record = state.context["memory_recall"]
        assert record["count"] == 1
        assert record["query"] == "deploy the app"
        assert record["available"] is True
        assert record["notice"] == "recalled 1 memories"
        assert ctx.notices["memory"] == "recalled 1 memories"

    async def test_no_memory_system(self):
        state = _state()
        text = await MemoryRecallSection().build_section(
            _ctx(harness=StubHarness(), state=state)
        )
        assert text is None
        assert state.context["memory_recall"]["available"] is False

    async def test_disabled_flag(self):
        state = _state()
        text = await MemoryRecallSection().build_section(
            _ctx(harness=StubHarness(), state=state,
                 memory_recall_enabled=False)
        )
        assert text is None
        assert "memory_recall" not in state.context

    async def test_token_cap_bounds_block(self):
        long_items = [
            self._item(f"memory {i} " + "detail " * 100)
            for i in range(20)
        ]
        memory = FakeMemorySystems(long_items[:5])
        ctx = _ctx(
            harness=StubHarness(memory_systems=memory),
            state=_state(),
            memory_recall_max_tokens=50,
        )
        text = await MemoryRecallSection().build_section(ctx)
        assert text is not None
        lines = [l for l in text.splitlines() if l.startswith("- ")]
        assert 0 < len(lines) < 5  # capped well below the item count

    async def test_fail_open_on_memory_error(self):
        memory = FakeMemorySystems(error=RuntimeError("db locked"))
        state = _state()
        text = await MemoryRecallSection().build_section(
            _ctx(harness=StubHarness(memory_systems=memory), state=state)
        )
        assert text is None
        assert "error" in state.context["memory_recall"]


class TestSkillDagSection:
    async def test_disabled_integration_yields_none(self, monkeypatch):
        monkeypatch.setenv("SKILLDAG_ENABLED", "false")
        # SkillDagConfig.load() reads the env; integration returns "".
        text = await SkillDagSection().build_section(_ctx())
        assert text in (None, "")


# ================================================================
# New providers — §2.3 skills catalog, H7 domains, H8 user profiles
# ================================================================


def _skill(skill_id: str, description: str = "", *,
           admission: str = "committed",
           params: Optional[list[SkillParameter]] = None,
           ) -> SkillDefinition:
    return SkillDefinition(
        id=skill_id,
        name=skill_id,
        description=description or f"{skill_id} skill",
        skill_type=SkillType.TOOL,
        admission=admission,
        parameters=params or [],
    )


class TestSkillsCatalogSection:
    async def test_lists_committed_skills_with_params(self):
        lib = FakeSkillLibrary([
            _skill("code_review", "Review code for quality issues.",
                   params=[SkillParameter(name="filepath",
                                          description="file to review")]),
        ])
        harness = StubHarness(skill_library=lib)
        text = await SkillsCatalogSection().build_section(
            _ctx(harness=harness, state=_state("review my code"))
        )
        assert text is not None
        assert "=== Available skills ===" in text
        assert "code_review" in text
        assert "filepath" in text
        assert "use_skill" in text

    async def test_candidates_excluded(self):
        lib = FakeSkillLibrary([
            _skill("committed_skill", "ok"),
            _skill("mined_candidate", "unverified",
                   admission="candidate"),
        ])
        harness = StubHarness(skill_library=lib)
        text = await SkillsCatalogSection().build_section(
            _ctx(harness=harness)
        )
        assert text is not None
        assert "committed_skill" in text
        assert "mined_candidate" not in text

    async def test_config_gate_off(self):
        lib = FakeSkillLibrary([_skill("code_review")])
        harness = StubHarness(
            config=_Config(skills_agent_enabled=False),
            skill_library=lib,
        )
        assert await SkillsCatalogSection().build_section(
            _ctx(harness=harness)
        ) is None

    async def test_no_skill_library(self):
        assert await SkillsCatalogSection().build_section(
            _ctx(harness=StubHarness())
        ) is None

    async def test_empty_library_yields_none(self):
        harness = StubHarness(skill_library=FakeSkillLibrary([]))
        assert await SkillsCatalogSection().build_section(
            _ctx(harness=harness)
        ) is None

    def test_format_catalog_token_cap(self):
        many = [
            _skill(f"skill_{i}", f"Skill number {i} " + "qualifiers " * 40)
            for i in range(40)
        ]
        text = format_skill_catalog(FakeSkillLibrary(many))
        from model_harness.memory.dtos import estimate_tokens

        assert estimate_tokens(text) <= 320  # cap + marker slack
        assert "skill_0" in text


class TestDomainContextSection:
    async def test_confident_detection_injects_context(self):
        dk = FakeDomainKit(
            domain_id="coding", confidence=0.9,
            context="Use pytest conventions.",
        )
        harness = StubHarness(domain_kit=dk)
        state = _state("write some tests")
        text = await DomainContextSection().build_section(
            _ctx(harness=harness, state=state)
        )
        assert text is not None
        assert "=== Domain context (coding) ===" in text
        assert "pytest conventions" in text
        assert state.context["domain_detection"]["domain"] == "coding"

    async def test_low_confidence_omitted(self):
        dk = FakeDomainKit(domain_id="coding", confidence=0.1,
                           context="should not appear")
        harness = StubHarness(domain_kit=dk)
        state = _state()
        text = await DomainContextSection().build_section(
            _ctx(harness=harness, state=state)
        )
        assert text is None
        # Detection still recorded for the audit trail.
        assert state.context["domain_detection"]["confidence"] == 0.1

    async def test_no_domain_omitted(self):
        dk = FakeDomainKit(domain_id=None, confidence=0.9)
        harness = StubHarness(domain_kit=dk)
        assert await DomainContextSection().build_section(
            _ctx(harness=harness)
        ) is None

    async def test_config_gate_off(self):
        dk = FakeDomainKit(domain_id="coding", confidence=0.9,
                           context="ctx")
        harness = StubHarness(
            config=_Config(domain_context_enabled=False), domain_kit=dk,
        )
        assert await DomainContextSection().build_section(
            _ctx(harness=harness)
        ) is None


class TestUserProfileSection:
    async def test_known_user_gets_preferences(self):
        up = FakeUserProfiles("Preferences:\n  - verbosity: concise")
        harness = StubHarness(user_profiles=up)
        text = await UserProfileSection().build_section(
            _ctx(harness=harness, user_id="user_1")
        )
        assert text is not None
        assert "=== User preferences ===" in text
        assert "concise" in text
        assert up.calls == ["user_1"]

    async def test_anonymous_run_omitted(self):
        up = FakeUserProfiles("Preferences: …")
        harness = StubHarness(user_profiles=up)
        assert await UserProfileSection().build_section(
            _ctx(harness=harness, user_id="")
        ) is None
        assert up.calls == []

    async def test_empty_profile_omitted(self):
        harness = StubHarness(user_profiles=FakeUserProfiles(""))
        assert await UserProfileSection().build_section(
            _ctx(harness=harness, user_id="user_1")
        ) is None

    async def test_config_gate_off(self):
        harness = StubHarness(
            config=_Config(user_profile_context_enabled=False),
            user_profiles=FakeUserProfiles("verbosity: concise"),
        )
        assert await UserProfileSection().build_section(
            _ctx(harness=harness, user_id="user_1")
        ) is None


class TestReferencesSection:
    async def test_lists_only_available_grants_and_tool_ids(self, monkeypatch, tmp_path):
        from model_harness import references
        from model_harness.tools.ported import common

        records = [
            {"name": "Docs", "type": "local", "id": "ref-local",
             "available": True, "source": {"path": "F:/docs"}},
            {"name": "Disabled", "type": "web", "id": "ref-web",
             "available": False, "source": {"url": "https://example.com"}},
        ]
        seen = {}

        def _list_records(*, active_workspace):
            seen["workspace"] = active_workspace
            return records

        monkeypatch.setattr(references, "list_records", _list_records)
        monkeypatch.setattr(common, "get_workspace_root", lambda: tmp_path)

        text = await ReferencesSection().build_section(_ctx())

        assert "Read-only references" in text
        assert "reference_list, reference_read, and reference_search" in text
        assert "reference_crawl" in text
        assert "robots.txt" in text
        assert "reference_id=ref-local" in text
        assert "F:/docs" in text
        assert "ref-web" not in text
        assert seen["workspace"] == tmp_path

    async def test_empty_or_unauthorized_registry_is_omitted(self, monkeypatch):
        from model_harness import references

        monkeypatch.setattr(references, "list_records", lambda **kwargs: [])
        assert await ReferencesSection().build_section(_ctx()) is None

        def _denied(**kwargs):
            raise references.ReferenceError("unauthorized", 401)

        monkeypatch.setattr(references, "list_records", _denied)
        assert await ReferencesSection().build_section(_ctx()) is None


# ================================================================
# Default assembler + BaseAgent integration
# ================================================================


class TestDefaultAssembler:
    def test_composition_order_preserves_legacy_sequence(self):
        asm = build_default_assembler()
        assert asm.names() == [
            "project_rules", "census", "mission", "deadends", "memory",
            "skilldag", "references", "skills_catalog", "domain_context",
            "user_profile",
        ]


class TestBaseAgentIntegration:
    """_think assembles base + sections and still surfaces the
    memory notice (the pre-pipeline step-log contract)."""

    @staticmethod
    def _agent(harness: Any) -> Any:
        from model_harness.agents.react import ReActAgent

        return ReActAgent(harness=harness, model_id="test-model")

    async def test_system_message_contains_sections_and_notice(self):
        memory = FakeMemorySystems([MemoryItem(content="prefer pytest")])
        lib = FakeSkillLibrary([_skill("code_review", "Review code.")])
        dk = FakeDomainKit(domain_id="coding", confidence=0.9,
                           context="pytest conventions")
        harness = StubHarness(
            memory_systems=memory, skill_library=lib, domain_kit=dk,
        )
        agent = self._agent(harness)
        agent._init_state("write tests for the parser")
        agent.state.status = type(
            "S", (), {"value": "running"}
        )()  # not compared by _think

        calls: list[list[dict]] = []

        class Adapter:
            async def chat_complete(self, messages=None, **kwargs):
                calls.append(messages)
                return {
                    "content": "FINAL_ANSWER: done",
                    "tool_calls": [],
                    "token_usage": {},
                }

        agent._get_adapter = lambda model_id: Adapter()

        result = await agent._think(
            [{"role": "user", "content": "write tests"}]
        )

        system = calls[0][0]
        assert system["role"] == "system"
        content = system["content"]
        # Base prompt first.
        assert content.startswith(agent._default_system_prompt()[:40])
        # Sections in order.
        assert content.index("Mission contract") < content.index(
            "Relevant memory"
        )
        assert "Available skills" in content
        assert "Domain context (coding)" in content
        # Legacy state records preserved.
        assert agent.state.context["memory_recall"]["count"] == 1
        assert agent.state.context["domain_detection"]["domain"] == "coding"
        # Memory notice surfaced on the think result (step-log contract).
        assert result["memory_notice"] == "recalled 1 memories"

    async def test_headless_harness_still_builds_minimal_system(self):
        agent = self._agent(StubHarness())
        agent._init_state("do a thing")
        calls: list[list[dict]] = []

        class Adapter:
            async def chat_complete(self, messages=None, **kwargs):
                calls.append(messages)
                return {
                    "content": "ok",
                    "tool_calls": [],
                    "token_usage": {},
                }

        agent._get_adapter = lambda model_id: Adapter()
        await agent._think([{"role": "user", "content": "hi"}])
        content = calls[0][0]["content"]
        # Mission contract is always present (state exists); optional
        # slots (memory/skills/domain) absent without the subsystems.
        assert "Mission contract" in content
        assert "Relevant memory" not in content
        assert "Available skills" not in content
