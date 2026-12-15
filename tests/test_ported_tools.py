"""
Ported Tools — Test Suite

Covers the 46 tools ported from the Kucatoo source app into
``model_harness.tools.ported``:

  - Registration smoke: all ported tools present on a default ToolSystem,
    with the expected read_only / requires_confirmation flags
  - Read-only mode enforcement: EXPLORE/PLAN reject write+execute tools,
    allow read tools; WRITE_TEST applies no mode restriction
  - Confirmation gate on write/execute tools
  - Functional tests for a representative sample: file ops, editing,
    search, validation, env detection, execution, and git operations
    (git tests skip gracefully when git is unavailable)
  - Path-traversal protection on ported write tools

All tests run OFFLINE against tmp_path workspaces. No API keys, network,
or Kucatoo code required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_ported_tools.py -v
"""

from __future__ import annotations

import shutil

import pytest

from model_harness.agents.modes import AgentMode
from model_harness.tools import builtin as builtin_module
from model_harness.tools.ported import common as ported_common
from model_harness.tools.ported import execution as execution_module
from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.system import ToolSystem


# ================================================================
# Expected registry contents (audited against the live registry)
# ================================================================

# tool_name -> (read_only, requires_confirmation)
EXPECTED_FLAGS = {
    # search.py / validation.py / envdetect.py — all read-only
    "analyze_stacktrace": (True, False),
    "check_permissions": (True, False),
    "check_structure": (True, False),
    "compare_file_content": (True, False),
    "detect_orphaned_code": (True, False),
    "detect_package_manager": (True, False),
    "detect_shell": (True, False),
    "detect_tech_stack": (True, False),
    "file_exists": (True, False),
    "file_tree": (True, False),
    "find_definition": (True, False),
    "find_files": (True, False),
    "find_references": (True, False),
    "git_branch": (True, False),
    "git_diff": (True, False),
    "git_log": (True, False),
    "git_status": (True, False),
    "grep_search": (True, False),
    "read_file_lines": (True, False),
    "run_linter": (True, False),
    "validate_code_quality": (True, False),
    "validate_python_syntax": (True, False),
    # fileops.py / editing.py — writes
    "append_to_file": (False, True),
    "copy_file": (False, True),
    "delete_file": (False, True),
    "insert_lines": (False, True),
    "move_file": (False, True),
    "replace_in_file": (False, True),
    "apply_diff": (False, True),
    "edit_file_line": (False, True),
    "remove_line_range": (False, True),
    "snapshot_file": (False, True),
    # gitops.py — mutations
    "git_add": (False, True),
    "git_commit": (False, True),
    "git_create_branch": (False, True),
    "git_revert_snapshot": (False, True),
    "git_snapshot": (False, True),
    # execution.py — command execution
    "run_command": (False, True),
    "run_python_code": (False, True),
    "run_python_script": (False, True),
    "run_script": (False, True),
    "run_tests": (False, True),
    # imagegen.py — DashScope media tools
    "generate_image": (False, True),
    "edit_image": (False, True),
    # lsp — language-server-backed tools (model_harness.lsp)
    "lsp_definition": (True, False),
    "lsp_references": (True, False),
    "lsp_diagnostics": (True, False),
}

READ_ONLY_TOOLS = [n for n, (ro, _) in EXPECTED_FLAGS.items() if ro]
WRITE_TOOLS = [n for n, (ro, _) in EXPECTED_FLAGS.items() if not ro]


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture(autouse=True)
def _restore_workspace_roots():
    """Snapshot/restore both tools modules' global WORKSPACE_ROOT."""
    old_builtin = builtin_module.WORKSPACE_ROOT
    old_ported = ported_common.WORKSPACE_ROOT
    yield
    builtin_module.WORKSPACE_ROOT = old_builtin
    ported_common.WORKSPACE_ROOT = old_ported


@pytest.fixture
def tool_system(tmp_path):
    """Real ToolSystem (builtins + ported) rooted at a tmp workspace."""
    return ToolSystem(workspace_root=tmp_path)


GIT_AVAILABLE = shutil.which("git") is not None
requires_git = pytest.mark.skipif(not GIT_AVAILABLE, reason="git not on PATH")


# ================================================================
# (a) Registration smoke
# ================================================================


class TestRegistration:
    def test_all_ported_tools_present(self, tool_system):
        names = set(tool_system.registry.tool_names())
        missing = set(EXPECTED_FLAGS) - names
        assert not missing, f"missing ported tools: {sorted(missing)}"

    def test_ported_tool_count(self, tool_system):
        ported = [
            n for n in tool_system.registry.tool_names()
            if "ported" in tool_system.registry.get(n).tags
        ]
        assert len(ported) == len(EXPECTED_FLAGS) == 47

    def test_reference_tools_are_read_only_and_not_ported(self, tool_system):
        names = {"reference_list", "reference_read", "reference_search", "reference_crawl"}
        assert names <= set(tool_system.registry.tool_names())
        for name in names:
            tool = tool_system.registry.get(name)
            assert tool.spec.read_only is True
            assert tool.requires_confirmation is False
            assert tool.tags == ["references"]
            assert "ported" not in tool.tags

    def test_builtins_still_present(self, tool_system):
        for name in ("read_file", "write_file", "list_files",
                     "web_search", "execute_python"):
            assert name in tool_system.registry

    @pytest.mark.parametrize("tool_name", sorted(EXPECTED_FLAGS))
    def test_flags(self, tool_system, tool_name):
        tool = tool_system.registry.get(tool_name)
        expected_ro, expected_rc = EXPECTED_FLAGS[tool_name]
        assert tool.spec.read_only is expected_ro, tool_name
        assert tool.requires_confirmation is expected_rc, tool_name

    def test_register_ported_opt_out(self, tmp_path):
        ts = ToolSystem(workspace_root=tmp_path, register_ported=False)
        assert set(ts.registry.tool_names()) == {
            "read_file", "read_pdf", "ocr_file", "write_file", "list_files",
            "web_search", "web_fetch", "live_login_and_fetch", "execute_python",
            "reference_list", "reference_read", "reference_search", "reference_crawl",
        }

    def test_every_ported_tool_has_schema_and_description(self, tool_system):
        for name in EXPECTED_FLAGS:
            tool = tool_system.registry.get(name)
            assert tool.spec.description, name
            oai = tool.spec.to_openai_tool()
            assert oai["function"]["name"] == name
            assert oai["function"]["parameters"]["type"] == "object"


# ================================================================
# (b) Read-only mode enforcement
# ================================================================


class TestModeEnforcement:
    async def test_explore_allows_read_tool(self, tool_system, tmp_path):
        (tmp_path / "note.txt").write_text("hello world", encoding="utf-8")
        result = await tool_system.execute_tool(
            "grep_search", mode=AgentMode.EXPLORE, pattern="hello",
        )
        assert result.success, result.error
        assert "note.txt" in result.output

    async def test_explore_rejects_write_tool(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("foo", encoding="utf-8")
        result = await tool_system.execute_tool(
            "replace_in_file", mode=AgentMode.EXPLORE, confirm=True,
            filepath="a.txt", old_string="foo", new_string="bar",
        )
        assert not result.success
        # a.txt is outside the EXPLORE scope (docs/explore), so the gate
        # names the confinement rather than blanket-banning the tool.
        assert "explore mode" in result.error
        assert "docs/explore" in result.error
        assert "outside those directories" in result.error
        # File must be untouched
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "foo"

    async def test_plan_rejects_execute_tool(self, tool_system):
        result = await tool_system.execute_tool(
            "run_command", mode=AgentMode.PLAN, confirm=True,
            cmd="echo hi",
        )
        assert not result.success
        assert "read-only" in result.error

    async def test_plan_rejects_git_mutation(self, tool_system):
        result = await tool_system.execute_tool(
            "git_commit", mode=AgentMode.PLAN, confirm=True, message="x",
        )
        assert not result.success
        assert "read-only" in result.error

    async def test_every_read_only_tool_allowed_in_explore(self, tool_system):
        # The mode gate must not reject any read_only tool (execution
        # itself may legitimately error on missing args/files — we only
        # assert the gate didn't fire).
        for name in READ_ONLY_TOOLS:
            tool = tool_system.registry.get(name)
            result = await tool_system.executor.execute(
                tool, {}, mode=AgentMode.EXPLORE,
            )
            assert result.error is None or "read-only" not in result.error, name

    async def test_write_test_allows_write_tool(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("foo", encoding="utf-8")
        result = await tool_system.execute_tool(
            "replace_in_file", mode=AgentMode.WRITE_TEST, confirm=True,
            filepath="a.txt", old_string="foo", new_string="bar",
        )
        assert result.success, result.error
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "bar"


# ================================================================
# (c) Confirmation gate
# ================================================================


class TestConfirmationGate:
    async def test_write_tool_requires_confirmation(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("foo", encoding="utf-8")
        result = await tool_system.execute_tool(
            "replace_in_file", filepath="a.txt",
            old_string="foo", new_string="bar",
        )
        assert not result.success
        assert result.confirmed is False
        assert "Confirmation required" in result.error
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "foo"

    async def test_confirmed_write_executes(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("foo", encoding="utf-8")
        result = await tool_system.execute_tool(
            "replace_in_file", confirm=True, filepath="a.txt",
            old_string="foo", new_string="bar",
        )
        assert result.success, result.error
        assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "bar"


# ================================================================
# (d) Functional — file operations
# ================================================================


class TestFileOps:
    async def test_read_file_lines_range(self, tool_system, tmp_path):
        (tmp_path / "f.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
        result = await tool_system.execute_tool(
            "read_file_lines", filepath="f.txt", start_line=2, end_line=3,
        )
        assert result.success, result.error
        assert "two" in result.output and "three" in result.output
        assert "one" not in result.output.split("two")[0]
        assert "four" not in result.output

    async def test_replace_in_file_count_mismatch_refuses(self, tool_system, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("foo foo", encoding="utf-8")
        result = await tool_system.execute_tool(
            "replace_in_file", confirm=True, filepath="a.txt",
            old_string="foo", new_string="bar", expected_replacements=1,
        )
        assert not result.success or "Error" in str(result.output)
        assert f.read_text(encoding="utf-8") == "foo foo"

    async def test_append_and_insert(self, tool_system, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("line1\nline3\n", encoding="utf-8")
        r1 = await tool_system.execute_tool(
            "append_to_file", confirm=True, filepath="a.txt", content="line4\n",
        )
        assert r1.success, r1.error
        r2 = await tool_system.execute_tool(
            "insert_lines", confirm=True, filepath="a.txt",
            line_number=2, content="line2",
        )
        assert r2.success, r2.error
        assert f.read_text(encoding="utf-8") == "line1\nline2\nline3\nline4\n"

    async def test_copy_move_delete(self, tool_system, tmp_path):
        (tmp_path / "src.txt").write_text("data", encoding="utf-8")
        r = await tool_system.execute_tool(
            "copy_file", confirm=True, source="src.txt", destination="dst.txt",
        )
        assert r.success, r.error
        assert (tmp_path / "dst.txt").read_text(encoding="utf-8") == "data"
        r = await tool_system.execute_tool(
            "move_file", confirm=True, source="dst.txt", destination="moved.txt",
        )
        assert r.success, r.error
        assert not (tmp_path / "dst.txt").exists()
        r = await tool_system.execute_tool(
            "delete_file", confirm=True, filepath="moved.txt",
        )
        assert r.success, r.error
        assert not (tmp_path / "moved.txt").exists()
        assert (tmp_path / "src.txt").exists()

    async def test_delete_refuses_directory(self, tool_system, tmp_path):
        (tmp_path / "adir").mkdir()
        result = await tool_system.execute_tool(
            "delete_file", confirm=True, filepath="adir",
        )
        assert not result.success or "Error" in str(result.output)
        assert (tmp_path / "adir").is_dir()

    async def test_file_exists_and_tree_and_find(self, tool_system, tmp_path):
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "junk.js").write_text("y\n", encoding="utf-8")

        r = await tool_system.execute_tool("file_exists", filepath="pkg/mod.py")
        assert r.success and "mod.py" in r.output
        r = await tool_system.execute_tool("file_tree", directory=".", max_depth=2)
        assert r.success and "mod.py" in r.output
        assert "junk.js" not in r.output
        r = await tool_system.execute_tool("find_files", pattern="*.js")
        assert r.success and "junk.js" not in r.output


# ================================================================
# (e) Functional — editing
# ================================================================


class TestEditing:
    async def test_apply_diff_clean(self, tool_system, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        diff = (
            "--- a/a.py\n"
            "+++ b/a.py\n"
            "@@ -1,3 +1,3 @@\n"
            " alpha\n"
            "-beta\n"
            "+BETA\n"
            " gamma\n"
        )
        result = await tool_system.execute_tool(
            "apply_diff", confirm=True, filepath="a.py", unified_diff=diff,
        )
        assert result.success, result.error
        assert "Error" not in result.output
        assert f.read_text(encoding="utf-8") == "alpha\nBETA\ngamma\n"

    async def test_apply_diff_mismatch_leaves_file_untouched(self, tool_system, tmp_path):
        f = tmp_path / "a.py"
        f.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        diff = (
            "@@ -1,3 +1,3 @@\n"
            " alpha\n"
            "-WRONG CONTEXT\n"
            "+BETA\n"
            " gamma\n"
        )
        result = await tool_system.execute_tool(
            "apply_diff", confirm=True, filepath="a.py", unified_diff=diff,
        )
        assert not result.success or "Error" in str(result.output)
        assert f.read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"

    async def test_edit_file_line_and_remove_range(self, tool_system, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "edit_file_line", confirm=True, filepath="a.txt",
            line_number=2, new_content="TWO",
        )
        assert r.success, r.error
        assert f.read_text(encoding="utf-8").splitlines()[1] == "TWO"
        r = await tool_system.execute_tool(
            "remove_line_range", confirm=True, filepath="a.txt",
            start_line=3, end_line=4,
        )
        assert r.success, r.error
        assert f.read_text(encoding="utf-8").splitlines() == ["one", "TWO"]

    async def test_compare_file_content(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("same\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "compare_file_content", filepath="a.txt", new_content="same\n",
        )
        assert r.success, r.error
        assert "identical" in r.output.lower()
        r = await tool_system.execute_tool(
            "compare_file_content", filepath="a.txt", new_content="different\n",
        )
        assert r.success, r.error
        assert "identical" not in r.output.lower()

    async def test_snapshot_file(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("v1\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "snapshot_file", confirm=True, filepath="a.txt", note="backup",
        )
        assert r.success, r.error
        versions = list((tmp_path / ".versions").glob("a.txt.*"))
        assert len(versions) == 1
        assert versions[0].read_text(encoding="utf-8") == "v1\n"


# ================================================================
# (f) Functional — search & validation
# ================================================================


class TestSearchAndValidation:
    async def test_grep_search_case_and_cap(self, tool_system, tmp_path):
        (tmp_path / "a.py").write_text("Hello\nhello\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "grep_search", pattern="hello", case_sensitive=False,
        )
        assert r.success, r.error
        assert r.output.count("a.py") == 2
        r = await tool_system.execute_tool(
            "grep_search", pattern="hello", case_sensitive=True,
        )
        assert r.success, r.error
        assert r.output.count("a.py") == 1

    async def test_grep_search_invalid_regex(self, tool_system):
        r = await tool_system.execute_tool("grep_search", pattern="([")
        assert not r.success or "Error" in str(r.output)

    async def test_find_definition_and_references(self, tool_system, tmp_path):
        (tmp_path / "mod.py").write_text(
            "def target():\n    return 1\n\nx = target()\n", encoding="utf-8",
        )
        r = await tool_system.execute_tool("find_definition", symbol="target")
        assert r.success, r.error
        assert "mod.py" in r.output and ":1:" in r.output
        r = await tool_system.execute_tool("find_references", symbol="target")
        assert r.success, r.error
        assert r.output.count("mod.py") >= 2  # def line + call site

    async def test_analyze_stacktrace(self, tool_system, tmp_path):
        (tmp_path / "app.py").write_text("raise ValueError()\n", encoding="utf-8")
        trace = (
            'Traceback (most recent call last):\n'
            '  File "app.py", line 1, in <module>\n'
            "ValueError\n"
        )
        r = await tool_system.execute_tool(
            "analyze_stacktrace", stacktrace_text=trace,
        )
        assert r.success, r.error
        assert "app.py" in r.output

    async def test_validate_python_syntax(self, tool_system):
        r = await tool_system.execute_tool(
            "validate_python_syntax", code="x = 1\n",
        )
        assert r.success, r.error
        assert "OK" in r.output
        r = await tool_system.execute_tool(
            "validate_python_syntax", code="def broken(:\n",
        )
        assert r.success, r.error
        assert "OK" not in r.output

    async def test_check_structure_outline(self, tool_system, tmp_path):
        (tmp_path / "m.py").write_text(
            "class A:\n    def m(self):\n        pass\n\ndef f():\n    pass\n",
            encoding="utf-8",
        )
        r = await tool_system.execute_tool("check_structure", filepath="m.py")
        assert r.success, r.error
        assert "A" in r.output and "f" in r.output

    async def test_validate_code_quality(self, tool_system):
        r = await tool_system.execute_tool(
            "validate_code_quality", code="x = 1  \n# TODO: fix\n",
        )
        assert r.success, r.error
        assert "TODO" in r.output or "trailing" in r.output.lower()


# ================================================================
# (g) Functional — environment & execution
# ================================================================


class TestEnvAndExecution:
    async def test_detect_package_manager(self, tool_system, tmp_path):
        (tmp_path / "requirements.txt").write_text("flask\n", encoding="utf-8")
        r = await tool_system.execute_tool("detect_package_manager")
        assert r.success, r.error
        assert "requirements.txt" in r.output

    async def test_detect_tech_stack(self, tool_system, tmp_path):
        (tmp_path / "requirements.txt").write_text(
            "flask\nsqlalchemy\n", encoding="utf-8",
        )
        (tmp_path / "main.py").write_text("print(1)\n", encoding="utf-8")
        r = await tool_system.execute_tool("detect_tech_stack")
        assert r.success, r.error
        assert "flask" in r.output.lower()

    async def test_detect_shell(self, tool_system):
        r = await tool_system.execute_tool("detect_shell")
        assert r.success, r.error
        assert r.output  # platform/shell report is non-empty everywhere

    async def test_check_permissions(self, tool_system, tmp_path):
        (tmp_path / "a.txt").write_text("x", encoding="utf-8")
        r = await tool_system.execute_tool(
            "check_permissions", path="a.txt", operation="read",
        )
        assert r.success, r.error

    async def test_run_command_and_dangerous_refusal(self, tool_system):
        r = await tool_system.execute_tool(
            "run_command", confirm=True, cmd="echo harness-ok",
        )
        assert r.success, r.error
        assert "harness-ok" in r.output
        r = await tool_system.execute_tool(
            "run_command", confirm=True, cmd="rm -rf /",
        )
        assert not r.success or "refused" in str(r.output).lower()

    async def test_run_python_script(self, tool_system, tmp_path):
        (tmp_path / "s.py").write_text("print('script-ok')\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "run_python_script", confirm=True, filepath="s.py",
        )
        assert r.success, r.error
        assert "script-ok" in r.output

    async def test_run_tests(self, tool_system, tmp_path):
        (tmp_path / "test_tiny.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8",
        )
        r = await tool_system.execute_tool(
            "run_tests", confirm=True, test_path="test_tiny.py", timeout=60,
        )
        assert r.success, r.error
        assert "1 passed" in r.output
        # Read-only hygiene: no pytest cache directory left behind
        assert not (tmp_path / ".pytest_cache").exists()


# ================================================================
# (h) Functional — git (skipped without git)
# ================================================================


@requires_git
class TestGitOps:
    async def test_status_outside_repo(self, tool_system):
        r = await tool_system.execute_tool("git_status")
        # tmp_path is not a repo — graceful error, not an exception
        assert "not a git repository" in str(r.output).lower() or not r.success

    async def test_snapshot_status_log_roundtrip(self, tool_system, tmp_path):
        (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "git_snapshot", confirm=True, message="initial",
        )
        assert r.success, r.error
        assert "Error" not in r.output

        r = await tool_system.execute_tool("git_status")
        assert r.success, r.error
        assert "clean" in r.output.lower()

        r = await tool_system.execute_tool("git_log", limit=5)
        assert r.success, r.error
        assert "initial" in r.output

        # Modify → status shows the change, diff shows the line
        (tmp_path / "f.txt").write_text("v2\n", encoding="utf-8")
        r = await tool_system.execute_tool("git_status")
        assert "f.txt" in r.output
        r = await tool_system.execute_tool("git_diff")
        assert r.success and "v2" in r.output

    async def test_add_commit_branch_and_revert(self, tool_system, tmp_path):
        (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
        r = await tool_system.execute_tool(
            "git_snapshot", confirm=True, message="c1",
        )
        assert r.success, r.error

        r = await tool_system.execute_tool(
            "git_create_branch", confirm=True, branch_name="feature-x", checkout=False,
        )
        assert r.success, r.error
        assert "Error" not in r.output
        r = await tool_system.execute_tool("git_branch")
        assert "feature-x" in r.output

        # Stage + commit a change manually
        (tmp_path / "g.txt").write_text("new\n", encoding="utf-8")
        r = await tool_system.execute_tool("git_add", confirm=True, paths=["g.txt"])
        assert r.success, r.error
        r = await tool_system.execute_tool(
            "git_commit", confirm=True, message="add g",
        )
        assert r.success, r.error
        assert "Error" not in r.output

        # Revert to the first snapshot
        r = await tool_system.execute_tool("git_log", limit=10)
        first_sha = r.output.splitlines()[-1].split()[0]
        r = await tool_system.execute_tool(
            "git_revert_snapshot", confirm=True, sha=first_sha,
        )
        assert r.success, r.error
        assert not (tmp_path / "g.txt").exists()

    async def test_revert_rejects_bad_sha(self, tool_system, tmp_path):
        (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
        await tool_system.execute_tool("git_snapshot", confirm=True, message="c1")
        r = await tool_system.execute_tool(
            "git_revert_snapshot", confirm=True, sha="not-a-sha!",
        )
        assert not r.success or "Error" in str(r.output)


# ================================================================
# (i) Path traversal protection
# ================================================================


class TestPathTraversal:
    async def test_write_tool_traversal_raises(self, tool_system):
        with pytest.raises(PathTraversalError):
            await tool_system.execute_tool(
                "replace_in_file", confirm=True, filepath="../outside.txt",
                old_string="a", new_string="b",
            )

    async def test_read_tool_traversal_raises(self, tool_system):
        with pytest.raises(PathTraversalError):
            await tool_system.execute_tool(
                "read_file_lines", filepath="../../etc/passwd",
            )

    async def test_git_add_traversal_raises(self, tool_system):
        with pytest.raises(PathTraversalError):
            await tool_system.execute_tool(
                "git_add", confirm=True, paths=["../secret.txt"],
            )


# ================================================================
# (i) Backgrounding guard on run_command (trace finding #5)
# ================================================================


class TestBackgroundGuard:
    """A bare '&' backgrounds the process: output is lost and the exit
    code never propagates, so agents misread the result. run_command
    refuses it and points at '&&' chaining or separate calls."""

    @pytest.mark.parametrize("cmd", [
        "sleep 5 &",
        "python -c \"import flask\" 2>&1 & python -c \"import x\" 2>&1 &",
        "echo one & echo two",
        "echo a&echo b",
        "curl http://example.com/?a=1&b=2",  # unquoted '&' in URL
        "echo &amp;",  # bare '&' mid-token is still an operator in
        # POSIX sh and cmd.exe — only quoting makes '&' literal
    ])
    def test_flagged(self, cmd):
        assert execution_module._has_background_operator(cmd)

    @pytest.mark.parametrize("cmd", [
        "echo one && echo two",               # '&&' chaining
        "python -c \"import flask\" 2>&1",    # fd redirect
        "echo hi >&2",                        # redirect to stderr
        "echo both &> out.txt",               # bash redirect-both
        "cmd 2>&1 | grep x",                  # redirect then pipe
        "echo out |& tee log.txt",            # bash pipe-both
        "echo \"a & b\"",                     # quoted ampersand
        "echo 'a & b'",
        "curl \"http://example.com/?a=1&b=2\"",  # quoted URL
    ])
    def test_allowed(self, cmd):
        assert not execution_module._has_background_operator(cmd)

    async def test_run_command_refusal(self, tool_system):
        r = await tool_system.execute_tool(
            "run_command", confirm=True, cmd="echo one & echo two",
        )
        out = str(r.output if r.success else r.error)
        assert not r.success or "refused" in out.lower()
        assert "&&" in out  # error message teaches the alternative

    async def test_run_command_chaining_still_works(self, tool_system):
        r = await tool_system.execute_tool(
            "run_command", confirm=True, cmd="echo one && echo two",
        )
        assert r.success, r.error
        assert "one" in r.output and "two" in r.output


# ================================================================
# read_pdf (builtin) — pypdf text extraction
# ================================================================

def _make_pdf(path, text):
    """Write a minimal text PDF (Helvetica Tj) that pypdf can read.

    ``text`` is a string (one page) or a list of strings (one per page).
    """
    pages = [text] if isinstance(text, str) else list(text)
    n = len(pages)
    font_id = 3 + 2 * n
    page_ids = [3 + 2 * i for i in range(n)]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
        font_id: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for i, t in enumerate(pages):
        pid, cid = page_ids[i], page_ids[i] + 1
        objs[pid] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                     f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                     f"/Contents {cid} 0 R >>").encode()
        stream = f"BT /F1 24 Tf 72 720 Td ({t}) Tj ET".encode()
        objs[cid] = (b"<< /Length %d >>\nstream\n" % len(stream)
                     + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for i in range(1, font_id + 1):
        offsets[i] = len(out)
        out += f"{i} 0 obj\n".encode() + objs[i] + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {font_id + 1}\n0000000000 65535 f \n".encode()
    for i in range(1, font_id + 1):
        out += f"{offsets[i]:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {font_id + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF").encode()
    path.write_bytes(bytes(out))


class TestReadPdf:
    async def test_extracts_text_with_page_markers(self, tool_system, tmp_path):
        _make_pdf(tmp_path / "doc.pdf", "Hello PDF world")
        r = await tool_system.execute_tool("read_pdf", filepath="doc.pdf")
        assert r.success, r.error
        assert "[page 1 of 1]" in r.output
        assert "--- page 1 ---" in r.output
        assert "Hello PDF world" in r.output

    async def test_missing_file(self, tool_system):
        r = await tool_system.execute_tool("read_pdf", filepath="nope.pdf")
        assert "not found" in r.output

    async def test_non_pdf_rejected(self, tool_system, tmp_path):
        (tmp_path / "x.txt").write_text("hi", encoding="utf-8")
        r = await tool_system.execute_tool("read_pdf", filepath="x.txt")
        assert "not a .pdf" in r.output

    async def test_path_traversal_blocked(self, tool_system):
        with pytest.raises(PathTraversalError):
            await tool_system.execute_tool(
                "read_pdf", filepath="../outside.pdf")

    async def test_start_page_reads_later_pages(self, tool_system, tmp_path):
        _make_pdf(tmp_path / "multi.pdf",
                  ["first page", "second page", "third page"])
        r = await tool_system.execute_tool(
            "read_pdf", filepath="multi.pdf", start_page=2)
        assert r.success, r.error
        assert "[pages 2-3 of 3]" in r.output
        assert "second page" in r.output and "third page" in r.output
        assert "first page" not in r.output

    async def test_truncation_note_names_next_start_page(
            self, tool_system, tmp_path):
        _make_pdf(tmp_path / "multi.pdf", ["first page", "second page"])
        r = await tool_system.execute_tool(
            "read_pdf", filepath="multi.pdf", max_pages=1)
        assert "first page" in r.output
        assert "start_page=2" in r.output

    async def test_start_page_past_end(self, tool_system, tmp_path):
        _make_pdf(tmp_path / "doc.pdf", "Hello PDF world")
        r = await tool_system.execute_tool(
            "read_pdf", filepath="doc.pdf", start_page=5)
        assert "past the end" in r.output
