"""
Agent Modes (explore / plan / write&test / write-no-test) — Test Suite

Covers:
  - parse_mode tolerant parsing
  - Mode policy enforcement matrix in the ToolExecutor (read-only modes
    reject write/execute tools; WRITE_TEST unchanged)
  - PermissionManager create/wait/respond/timeout/cancel
  - PLAN-mode ask_user tool-schema filtering
  - AgentConfig.mode plumbing through the framework into agents
  - /api/permissions/respond endpoint (404 for unknown ids, waiter release)

All tests run OFFLINE using stubs and the real ToolSystem with a tmp
workspace. No API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_modes.py -v
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

import pytest
from flask import Flask

from model_harness.agents.base import BaseAgent
from model_harness.agents.dtos import AgentConfig
from model_harness.agents.framework import AgentFramework
from model_harness.agents.modes import AgentMode, ModePolicy, POLICIES, parse_mode
from model_harness.agents.react import ReActAgent
from model_harness.tools import builtin as builtin_module
from model_harness.tools.builtin import ASK_USER_TOOL_SPEC, get_ask_user_openai_tool
from model_harness.tools.system import ToolSystem
from model_harness.web.permissions import PermissionManager, permission_manager
from model_harness.web.routes import register_routes


# ================================================================
# Fixtures / stubs
# ================================================================


@pytest.fixture(autouse=True)
def _restore_workspace_root():
    """Snapshot/restore the builtin tools' global WORKSPACE_ROOT.

    ToolSystem(workspace_root=...) sets a module-level global; without
    restore, later tests that rely on cwd-based resolution would break.
    """
    old = builtin_module.WORKSPACE_ROOT
    yield
    builtin_module.WORKSPACE_ROOT = old


@pytest.fixture
def tool_system(tmp_path):
    """Real ToolSystem with builtins rooted at a tmp workspace."""
    return ToolSystem(workspace_root=tmp_path)


class StubHarness:
    """Minimal harness stub — agents only read config.default_model."""

    def __init__(self, model_id: str = "test-model") -> None:
        class _Config:
            default_model = model_id

        self.config = _Config()


# ================================================================
# (a) parse_mode
# ================================================================


class TestParseMode:
    def test_exact_values(self):
        assert parse_mode("explore") == AgentMode.EXPLORE
        assert parse_mode("plan") == AgentMode.PLAN
        assert parse_mode("write_test") == AgentMode.WRITE_TEST
        assert parse_mode("write_no_test") == AgentMode.WRITE_NO_TEST

    def test_case_and_separator_tolerant(self):
        assert parse_mode("EXPLORE") == AgentMode.EXPLORE
        assert parse_mode("Plan") == AgentMode.PLAN
        assert parse_mode("WRITE_TEST") == AgentMode.WRITE_TEST
        assert parse_mode("write-test") == AgentMode.WRITE_TEST
        assert parse_mode(" write_test ") == AgentMode.WRITE_TEST
        assert parse_mode("WRITE_NO_TEST") == AgentMode.WRITE_NO_TEST
        assert parse_mode("write-no-test") == AgentMode.WRITE_NO_TEST
        assert parse_mode(" write_no_test ") == AgentMode.WRITE_NO_TEST

    def test_aliases(self):
        assert parse_mode("write") == AgentMode.WRITE_TEST
        assert parse_mode("writenotest") == AgentMode.WRITE_NO_TEST
        assert parse_mode("read") == AgentMode.EXPLORE

    def test_enum_passthrough(self):
        assert parse_mode(AgentMode.PLAN) == AgentMode.PLAN

    def test_bad_input_defaults_to_explore(self):
        assert parse_mode("garbage") == AgentMode.EXPLORE
        assert parse_mode("") == AgentMode.EXPLORE
        assert parse_mode(None) == AgentMode.EXPLORE
        assert parse_mode(42) == AgentMode.EXPLORE

    def test_policies_cover_every_mode(self):
        assert set(POLICIES) == set(AgentMode)
        for policy in POLICIES.values():
            assert isinstance(policy, ModePolicy)
            assert policy.system_prompt_addendum


# ================================================================
# (b) Mode policy matrix (executor enforcement)
# ================================================================


class TestModePolicyMatrix:
    async def test_read_only_tools_allowed_in_explore(self, tool_system, tmp_path):
        (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
        result = await tool_system.execute_tool(
            "read_file", filepath="note.txt", mode=AgentMode.EXPLORE
        )
        assert result.success is True
        assert result.output == "hello"

    async def test_read_only_tools_allowed_in_plan(self, tool_system):
        result = await tool_system.execute_tool(
            "list_files", directory=".", mode=AgentMode.PLAN
        )
        assert result.success is True

    @pytest.mark.parametrize("mode", [AgentMode.EXPLORE, AgentMode.PLAN])
    async def test_write_file_rejected_outside_scoped_dirs(self, tool_system, mode):
        # 'x.txt' is outside the read-only mode's scoped write directory,
        # so the scoped-write gate still rejects it — even when confirmed.
        scoped = POLICIES[mode].scoped_write_dirs[0]
        result = await tool_system.execute_tool(
            "write_file",
            filepath="x.txt",
            content="nope",
            confirm=True,  # even confirmed, the mode gate wins
            mode=mode,
        )
        assert result.success is False
        assert mode.value in result.error
        assert scoped in result.error  # names the confinement directory
        assert "outside those directories" in result.error

    # ── Phase 2 escalation signal (blocked_by_mode / escalation_target) ──
    @pytest.mark.parametrize("mode", [AgentMode.EXPLORE, AgentMode.PLAN])
    async def test_mode_block_sets_escalation_target_write_test(self, tool_system, mode):
        result = await tool_system.execute_tool(
            "write_file", filepath="x.txt", content="nope",
            confirm=True, mode=mode,
        )
        assert result.success is False
        assert result.blocked_by_mode == mode.value
        assert result.escalation_target == "write_test"

    async def test_explore_block_of_plan_doc_sets_target_plan(self, tool_system):
        # A write into docs/plan is blocked in EXPLORE but would be allowed
        # in PLAN — the minimal escalation is "plan", not "write_test".
        result = await tool_system.execute_tool(
            "write_file", filepath="docs/plan/draft.md", content="# plan",
            confirm=True, mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert result.blocked_by_mode == "explore"
        assert result.escalation_target == "plan"

    async def test_explore_markdown_outside_docs_plan_targets_plan(self, tool_system):
        # A markdown document written OUTSIDE docs/plan (e.g. the workspace
        # root) is still a plan document by intent: escalate to PLAN, whose
        # addendum steers the file into docs/plan (real-use Test 3 case).
        result = await tool_system.execute_tool(
            "write_file", filepath="health-plan.md", content="# plan",
            confirm=True, mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert result.blocked_by_mode == "explore"
        assert result.escalation_target == "plan"

    async def test_explore_non_markdown_write_targets_write_test(self, tool_system):
        result = await tool_system.execute_tool(
            "write_file", filepath="hello.py", content="print('hi')",
            confirm=True, mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert result.escalation_target == "write_test"

    async def test_success_result_has_no_escalation_fields(self, tool_system, tmp_path):
        (tmp_path / "note.txt").write_text("hi", encoding="utf-8")
        result = await tool_system.execute_tool(
            "read_file", filepath="note.txt", mode=AgentMode.EXPLORE,
        )
        assert result.success is True
        assert result.blocked_by_mode is None
        assert result.escalation_target is None

    @pytest.mark.parametrize("mode", [AgentMode.EXPLORE, AgentMode.PLAN])
    async def test_execute_python_rejected_in_read_only_modes(self, tool_system, mode):
        result = await tool_system.execute_tool(
            "execute_python",
            code="print(1)",
            confirm=True,
            mode=mode,
        )
        assert result.success is False
        assert f"not available in {mode.value} mode (read-only)" in result.error

    async def test_builtin_read_only_flags(self, tool_system):
        assert tool_system.get_tool("read_file").spec.read_only is True
        assert tool_system.get_tool("list_files").spec.read_only is True
        assert tool_system.get_tool("web_search").spec.read_only is True
        assert tool_system.get_tool("write_file").spec.read_only is False
        assert tool_system.get_tool("execute_python").spec.read_only is False

    def test_write_no_test_policy_flags(self):
        policy = POLICIES[AgentMode.WRITE_NO_TEST]
        assert policy.allowed_read_only_only is False
        assert policy.requires_approval_for_writes is True
        assert "Do NOT run tests" in policy.system_prompt_addendum

    def test_read_only_modes_declare_scoped_write_dirs(self):
        # The whole point of the feature: read-only modes now carve out a
        # directory the agent may still write notes/plans into.
        assert POLICIES[AgentMode.EXPLORE].scoped_write_dirs == ("docs/explore",)
        assert POLICIES[AgentMode.PLAN].scoped_write_dirs == ("docs/plan",)
        # Write modes keep the strict default (empty = no scope carving).
        assert POLICIES[AgentMode.WRITE_TEST].scoped_write_dirs == ()
        assert POLICIES[AgentMode.WRITE_NO_TEST].scoped_write_dirs == ()


# ================================================================
# (b2) Scoped writes inside read-only modes (docs/explore, docs/plan)
# ================================================================


class TestScopedWritesInReadOnlyModes:
    """The read-only modes now allow writing into ONE workspace-relative
    directory (docs/explore in EXPLORE, docs/plan in PLAN). Everything
    else stays blocked as before."""

    async def test_explore_can_write_into_docs_explore(self, tool_system, tmp_path):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/explore/findings.md",
            content="# Findings\n",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is True, result.error
        written = (tmp_path / "docs" / "explore" / "findings.md").read_text("utf-8")
        assert written == "# Findings\n"

    async def test_plan_can_write_into_docs_plan(self, tool_system, tmp_path):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/plan/plan.md",
            content="# Plan\n",
            confirm=True,
            mode=AgentMode.PLAN,
        )
        assert result.success is True, result.error
        assert (tmp_path / "docs" / "plan" / "plan.md").exists()

    async def test_explore_cannot_write_into_docs_plan(self, tool_system):
        # Cross-mode leakage: the EXPLORE scope is docs/explore only, so a
        # path under docs/plan is just as outside the scope as x.txt.
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/plan/plan.md",
            content="nope",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert "docs/explore" in result.error
        assert "outside those directories" in result.error

    async def test_plan_cannot_write_into_docs_explore(self, tool_system):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/explore/note.md",
            content="nope",
            confirm=True,
            mode=AgentMode.PLAN,
        )
        assert result.success is False
        assert "docs/plan" in result.error
        assert "outside those directories" in result.error

    async def test_nested_path_inside_scope_allowed(self, tool_system, tmp_path):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/explore/sub/dir/notes.md",
            content="deep",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is True, result.error
        assert (tmp_path / "docs" / "explore" / "sub" / "dir" / "notes.md").exists()

    async def test_append_to_file_scoped(self, tool_system, tmp_path):
        # Pre-seed a scoped file, then append to it through a different
        # vetted write tool.
        d = tmp_path / "docs" / "plan"
        d.mkdir(parents=True)
        (d / "scratch.txt").write_text("a\n", encoding="utf-8")
        result = await tool_system.execute_tool(
            "append_to_file",
            filepath="docs/plan/scratch.txt",
            content="b\n",
            confirm=True,
            mode=AgentMode.PLAN,
        )
        assert result.success is True, result.error
        assert (d / "scratch.txt").read_text("utf-8") == "a\nb\n"

    async def test_move_file_confined_when_both_paths_scoped(
        self, tool_system, tmp_path
    ):
        src_dir = tmp_path / "docs" / "explore"
        src_dir.mkdir(parents=True)
        (src_dir / "a.md").write_text("x", encoding="utf-8")
        # Both source and destination inside docs/explore → allowed.
        result = await tool_system.execute_tool(
            "move_file",
            source="docs/explore/a.md",
            destination="docs/explore/b.md",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is True, result.error
        assert not (src_dir / "a.md").exists()
        assert (src_dir / "b.md").exists()

    async def test_move_file_blocked_when_destination_outside_scope(
        self, tool_system, tmp_path
    ):
        src_dir = tmp_path / "docs" / "explore"
        src_dir.mkdir(parents=True)
        (src_dir / "a.md").write_text("x", encoding="utf-8")
        # Destination escapes docs/explore → blocked (the source check
        # passes, the destination check fails).
        result = await tool_system.execute_tool(
            "move_file",
            source="docs/explore/a.md",
            destination="elsewhere/b.md",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert "docs/explore" in result.error
        # Source untouched because the gate ran before execution.
        assert (src_dir / "a.md").exists()

    async def test_scoped_write_traversal_is_blocked(self, tool_system, tmp_path):
        # A traversal attempt that would land outside docs/explore must be
        # rejected by the scoped-write gate before the tool ever runs.
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/explore/../../secret.md",
            content="escape",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert "docs/explore" in result.error
        assert not (tmp_path / "secret.md").exists()

    @pytest.mark.parametrize("mode", [AgentMode.EXPLORE, AgentMode.PLAN])
    async def test_execute_python_still_blocked(self, tool_system, mode):
        # execute_python has no path argument → not a vetted scoped-write
        # tool → stays fully blocked in read-only modes.
        result = await tool_system.execute_tool(
            "execute_python",
            code="print(1)",
            confirm=True,
            mode=mode,
        )
        assert result.success is False
        assert f"not available in {mode.value} mode (read-only)" in result.error

    async def test_snapshot_file_still_blocked_even_into_scope(
        self, tool_system, tmp_path
    ):
        # snapshot_file is non-read-only but writes to .versions/, NOT to
        # the supplied path — so it is intentionally absent from the
        # vetted allowlist and stays blocked regardless of the path arg.
        d = tmp_path / "docs" / "explore"
        d.mkdir(parents=True)
        (d / "note.md").write_text("x", encoding="utf-8")
        result = await tool_system.execute_tool(
            "snapshot_file",
            filepath="docs/explore/note.md",
            confirm=True,
            mode=AgentMode.EXPLORE,
        )
        assert result.success is False
        assert "not available in explore mode (read-only)" in result.error
        assert not (tmp_path / ".versions").exists()

    async def test_scoped_write_unconfirmed_requires_confirmation(
        self, tool_system
    ):
        # The scoped-write gate passes, then the normal confirmation gate
        # applies (write_file declares requires_confirmation).
        result = await tool_system.execute_tool(
            "write_file",
            filepath="docs/plan/draft.md",
            content="x",
            mode=AgentMode.PLAN,  # no confirm=
        )
        assert result.success is False
        assert result.error == "Confirmation required"
        assert result.confirmed is False

    async def test_write_modes_unaffected_by_scope(self, tool_system, tmp_path):
        # WRITE_TEST/​WRITE_NO_TEST ignore the scope entirely and can write
        # anywhere — the read-only-mode gate never runs for them.
        for mode in (AgentMode.WRITE_TEST, AgentMode.WRITE_NO_TEST):
            result = await tool_system.execute_tool(
                "write_file",
                filepath="anywhere/outside.md",
                content="ok",
                confirm=True,
                mode=mode,
            )
            assert result.success is True, result.error
        assert (tmp_path / "anywhere" / "outside.md").exists()


# ================================================================
# (c) WRITE_TEST unchanged behavior
# ================================================================


class TestWriteTestMode:
    async def test_write_file_still_requires_confirmation(self, tool_system):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="a.txt",
            content="data",
            mode=AgentMode.WRITE_TEST,
        )
        assert result.success is False
        assert result.error == "Confirmation required"
        assert result.confirmed is False

    async def test_write_file_confirmed_runs(self, tool_system, tmp_path):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="a.txt",
            content="data",
            confirm=True,
            mode=AgentMode.WRITE_TEST,
        )
        assert result.success is True
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "data"

    async def test_no_mode_behaves_as_before(self, tool_system):
        # mode=None (non-agent callers): no mode restriction applied.
        result = await tool_system.execute_tool(
            "execute_python", code="print(40 + 2)", confirm=True
        )
        assert result.success is True
        assert "42" in result.output


# ================================================================
# (c2) WRITE_NO_TEST: same tool permissions as WRITE_TEST
# ================================================================


class TestWriteNoTestMode:
    async def test_write_file_still_requires_confirmation(self, tool_system):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="a.txt",
            content="data",
            mode=AgentMode.WRITE_NO_TEST,
        )
        assert result.success is False
        assert result.error == "Confirmation required"
        assert result.confirmed is False

    async def test_write_file_confirmed_runs(self, tool_system, tmp_path):
        result = await tool_system.execute_tool(
            "write_file",
            filepath="a.txt",
            content="data",
            confirm=True,
            mode=AgentMode.WRITE_NO_TEST,
        )
        assert result.success is True
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "data"


# ================================================================
# (d) PermissionManager
# ================================================================


class TestPermissionManager:
    def test_create_returns_unique_ids(self):
        pm = PermissionManager()
        rid1 = pm.create(kind="permission", action="write_file", detail={})
        rid2 = pm.create(kind="question", action="ask_user", detail="q?")
        assert rid1 != rid2
        assert pm.pending_count() == 2

    def test_respond_releases_waiter(self):
        pm = PermissionManager()
        rid = pm.create(kind="permission", action="write_file")
        assert pm.respond(rid, {"approved": True}) is True
        assert pm.wait(rid, timeout=1.0) == {"approved": True}
        # Entry consumed
        assert pm.pending_count() == 0

    def test_wait_blocks_until_respond_from_another_thread(self):
        pm = PermissionManager()
        rid = pm.create(kind="question", action="ask_user")
        received: list[Optional[dict]] = []

        def _waiter():
            received.append(pm.wait(rid, timeout=5.0))

        t = threading.Thread(target=_waiter)
        t.start()
        time.sleep(0.1)  # let the waiter park on the event
        pm.respond(rid, {"answer": "option B"})
        t.join(timeout=2.0)
        assert received == [{"answer": "option B"}]

    def test_wait_timeout_returns_none_and_cleans_up(self):
        pm = PermissionManager()
        rid = pm.create(kind="permission", action="write_file")
        assert pm.wait(rid, timeout=0.1) is None
        assert pm.pending_count() == 0
        # Late respond on expired id fails
        assert pm.respond(rid, {"approved": True}) is False

    def test_wait_unknown_id_returns_none(self):
        pm = PermissionManager()
        assert pm.wait("does-not-exist", timeout=0.01) is None

    def test_respond_unknown_id_returns_false(self):
        pm = PermissionManager()
        assert pm.respond("does-not-exist", {"approved": True}) is False

    def test_cancel_all_releases_waiters_with_none(self):
        pm = PermissionManager()
        rid = pm.create(kind="permission", action="write_file")
        received: list[Optional[dict]] = []

        def _waiter():
            received.append(pm.wait(rid, timeout=30.0))

        t = threading.Thread(target=_waiter)
        t.start()
        time.sleep(0.1)
        assert pm.cancel_all() == 1
        t.join(timeout=2.0)
        assert received == [None]
        assert pm.pending_count() == 0


# ================================================================
# (e) ask_user registration filtering (handler-gated, all modes)
# ================================================================


class TestAskUserFiltering:
    def _tool_names(self, agent: BaseAgent) -> list[str]:
        return [
            t.get("function", {}).get("name", "")
            for t in agent._get_available_tools()
        ]

    @pytest.mark.parametrize("mode", list(AgentMode))
    def test_ask_user_present_with_question_handler(self, tool_system, mode):
        """ask_user is exposed in EVERY mode once a question handler is
        installed (the web layer installs one) — agents in write modes
        may also need to ask clarifying questions."""
        async def handler(question, choices, multi):
            return None

        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=mode
        )
        agent.question_handler = handler
        assert "ask_user" in self._tool_names(agent)

    @pytest.mark.parametrize("mode", list(AgentMode))
    def test_ask_user_absent_without_question_handler(self, tool_system, mode):
        """Headless runs (no question handler) never see ask_user — it
        would have nothing to route to."""
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=mode
        )
        assert "ask_user" not in self._tool_names(agent)

    def test_ask_user_not_in_tool_registry(self, tool_system):
        # ask_user is schema-only; it never lives in the ToolRegistry.
        assert tool_system.get_tool("ask_user") is None
        assert "ask_user" not in [
            t["function"]["name"] for t in tool_system.get_openai_tools()
        ]

    def test_ask_user_spec_is_read_only(self):
        assert ASK_USER_TOOL_SPEC.read_only is True
        schema = get_ask_user_openai_tool()
        fn = schema["function"]
        assert fn["name"] == "ask_user"
        props = fn["parameters"]["properties"]
        assert set(props) == {"question", "choices", "multi"}
        assert fn["parameters"]["required"] == ["question"]


# ================================================================
# (f) AgentConfig.mode plumbing
# ================================================================


class TestModePlumbing:
    def test_agent_config_default_mode(self):
        assert AgentConfig().mode == AgentMode.WRITE_TEST

    def test_agent_config_roundtrip(self):
        cfg = AgentConfig(mode=AgentMode.PLAN)
        d = cfg.to_dict()
        assert d["mode"] == "plan"
        assert AgentConfig.from_dict(d).mode == AgentMode.PLAN
        # Absent key keeps the full-access default
        assert AgentConfig.from_dict({}).mode == AgentMode.WRITE_TEST

    def test_agent_config_roundtrip_write_no_test(self):
        cfg = AgentConfig(mode=AgentMode.WRITE_NO_TEST)
        d = cfg.to_dict()
        assert d["mode"] == "write_no_test"
        assert AgentConfig.from_dict(d).mode == AgentMode.WRITE_NO_TEST

    def test_framework_create_agent_carries_mode(self, tool_system):
        af = AgentFramework(harness=StubHarness(), tool_system=tool_system)
        agent = af.create_agent("react", model_id="test-model", mode=AgentMode.EXPLORE)
        assert agent.mode == AgentMode.EXPLORE

    async def test_agent_executor_enforces_mode(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=AgentMode.EXPLORE
        )
        success, _, error = await agent._execute_tool_call(
            "write_file", {"filepath": "z.txt", "content": "x"}
        )
        assert success is False
        # z.txt is outside the scoped write dir, so the message names the
        # confinement rather than blanket-banning the tool.
        assert "explore mode" in error
        assert "docs/explore" in error
        assert "outside those directories" in error

        # Read-only tools still work through the agent
        ok, out, err = await agent._execute_tool_call("list_files", {"directory": "."})
        assert ok is True
        assert err is None

    async def test_confirmation_handler_approval_reruns_confirmed(
        self, tool_system, tmp_path
    ):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model",
            mode=AgentMode.WRITE_TEST, auto_confirm_tools=False,
        )

        async def approve(tool_name, arguments):
            return True

        agent.confirmation_handler = approve
        success, _, error = await agent._execute_tool_call(
            "write_file", {"filepath": "approved.txt", "content": "yes"}
        )
        assert success is True
        assert error is None
        assert (tmp_path / "approved.txt").read_text(encoding="utf-8") == "yes"

    async def test_confirmation_handler_denial_feeds_observation(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model",
            mode=AgentMode.WRITE_TEST, auto_confirm_tools=False,
        )

        async def deny(tool_name, arguments):
            return False

        agent.confirmation_handler = deny
        success, _, error = await agent._execute_tool_call(
            "write_file", {"filepath": "denied.txt", "content": "no"}
        )
        assert success is False
        assert error == "User denied 'write_file'"

    async def test_tool_gate_handler_blocks_tool(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model",
            mode=AgentMode.WRITE_TEST, auto_confirm_tools=True,
        )

        async def gate(tool_name):
            return False, "bandwidth allowance is used up"

        agent.tool_gate_handler = gate
        success, _, error = await agent._execute_tool_call(
            "list_files", {"directory": "."}
        )
        assert success is False
        assert "bandwidth allowance is used up" in error

    async def test_tool_gate_handler_allows_when_ok(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model",
            mode=AgentMode.WRITE_TEST, auto_confirm_tools=True,
        )

        async def gate(tool_name):
            return True, ""

        agent.tool_gate_handler = gate
        success, _, error = await agent._execute_tool_call(
            "list_files", {"directory": "."}
        )
        assert success is True
        assert error is None

    async def test_ask_user_routes_through_question_handler(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=AgentMode.PLAN
        )
        seen: list[dict] = []

        async def handler(question, choices, multi):
            seen.append({"question": question, "choices": choices, "multi": multi})
            return "option A"

        agent.question_handler = handler
        success, output, error = await agent._execute_tool_call(
            "ask_user",
            {"question": "Which approach?", "choices": ["option A", "option B"]},
        )
        assert success is True
        assert output == "option A"
        assert seen[0]["choices"] == ["option A", "option B"]
        assert seen[0]["multi"] is False

    async def test_ask_user_without_handler_reports_unavailable(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=AgentMode.PLAN
        )
        success, _, error = await agent._execute_tool_call(
            "ask_user", {"question": "Hello?"}
        )
        assert success is False
        assert "not available" in error

    def test_mode_prompt_addendum_applied(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model", mode=AgentMode.EXPLORE
        )
        prompt = agent._system_prompt_with_mode()
        assert "MODE: EXPLORE" in prompt
        assert POLICIES[AgentMode.EXPLORE].system_prompt_addendum in prompt

    def test_mode_prompt_addendum_applied_write_no_test(self, tool_system):
        agent = ReActAgent(
            StubHarness(), tool_system, model_id="test-model",
            mode=AgentMode.WRITE_NO_TEST,
        )
        prompt = agent._system_prompt_with_mode()
        assert "MODE: WRITE (NO TEST)" in prompt
        assert POLICIES[AgentMode.WRITE_NO_TEST].system_prompt_addendum in prompt


# ================================================================
# Endpoint: /api/permissions/respond
# ================================================================


@pytest.fixture
def client():
    app = Flask(__name__)
    app.secret_key = "test"
    register_routes(app)
    return app.test_client()


class TestPermissionsRespondEndpoint:
    def test_unknown_request_id_returns_404(self, client):
        resp = client.post(
            "/api/permissions/respond",
            json={"request_id": "no-such-id", "approved": True},
        )
        assert resp.status_code == 404

    def test_missing_request_id_returns_400(self, client):
        resp = client.post("/api/permissions/respond", json={"approved": True})
        assert resp.status_code == 400

    def test_missing_payload_returns_400(self, client):
        rid = permission_manager.create(kind="permission", action="write_file")
        try:
            resp = client.post("/api/permissions/respond", json={"request_id": rid})
            assert resp.status_code == 400
        finally:
            permission_manager.cancel_all()

    def test_respond_releases_waiter(self, client):
        rid = permission_manager.create(kind="permission", action="write_file")
        received: list[Optional[dict]] = []

        def _waiter():
            received.append(permission_manager.wait(rid, timeout=5.0))

        t = threading.Thread(target=_waiter)
        t.start()
        try:
            time.sleep(0.1)
            resp = client.post(
                "/api/permissions/respond",
                json={"request_id": rid, "approved": False},
            )
            assert resp.status_code == 200
            assert resp.get_json() == {"ok": True}
            t.join(timeout=2.0)
            assert received == [{"approved": False}]
        finally:
            if t.is_alive():
                permission_manager.cancel_all()
                t.join(timeout=2.0)

    def test_question_answer_roundtrip(self, client):
        rid = permission_manager.create(
            kind="question", action="ask_user", detail="Pick one",
            choices=["a", "b"], multi=False,
        )
        resp = client.post(
            "/api/permissions/respond", json={"request_id": rid, "answer": "a"}
        )
        assert resp.status_code == 200
        assert permission_manager.wait(rid, timeout=1.0) == {"answer": "a"}
