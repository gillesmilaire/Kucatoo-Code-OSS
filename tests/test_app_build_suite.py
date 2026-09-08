"""Tests for the app-build transfer suite
(docs/plan/model-profile-optimization-loop-2026-08-11.md §3):

  - shipped suites/app_build_suite.json: loads, split ratio/counts,
    category coverage, known tools, rubric/step budgets
  - fixture projects under evals/fixtures/projects/: each has a test that
    FAILS before the fix (run offline in a tmp copy with the venv python),
    each is small and self-contained (stdlib + flask + own modules only)
  - suite tasks reference only seeded workspace paths (projects/...),
    never the Kucatoo-Code source tree
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.evals.dataset import load_suite, load_suite_split

REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE_PATH = (REPO_ROOT / "model_harness" / "evals" / "suites"
              / "app_build_suite.json")
PROJECTS_DIR = REPO_ROOT / "model_harness" / "evals" / "fixtures" / "projects"

CATEGORIES = ("fix", "feat", "refactor", "docs")
PROJECT_NAMES = ("flask_app", "cli_tool", "data_script", "broken_lib")

# Tools eval-run agents actually have (builtins + ported execution tools).
KNOWN_TOOLS = {"read_file", "read_pdf", "write_file", "list_files",
               "web_search", "execute_python", "ask_user",
               "run_tests", "run_python_script", "run_command", "run_script"}

# Import roots a fixture project may use beyond the standard library and
# its own sibling modules (both are present in the eval-run venv).
ALLOWED_THIRD_PARTY = {"flask", "pytest"}


# ── Shipped suite ────────────────────────────────────────────────

class TestAppBuildSuite:
    def test_shipped_suite_loads_and_is_big_enough(self):
        suite = load_suite(SUITE_PATH)
        assert 20 <= len(suite.tasks) <= 28
        assert all(t.split in ("visible", "heldout") for t in suite.tasks)

    def test_shipped_suite_split_ratio(self):
        suite = load_suite(SUITE_PATH)
        heldout = [t for t in suite.tasks if t.split == "heldout"]
        ratio = len(heldout) / len(suite.tasks)
        assert 0.2 <= ratio <= 0.4

    def test_shipped_suite_heldout_covers_all_categories(self):
        heldout = load_suite_split(SUITE_PATH, "heldout")
        cats = {t.id.split("-")[0] for t in heldout.tasks}
        assert cats == set(CATEGORIES)

    def test_shipped_suite_visible_covers_all_categories(self):
        visible = load_suite_split(SUITE_PATH, "visible")
        cats = {t.id.split("-")[0] for t in visible.tasks}
        assert cats == set(CATEGORIES)

    def test_shipped_suite_both_splits_via_real_loader(self):
        visible = load_suite_split(SUITE_PATH, "visible")
        heldout = load_suite_split(SUITE_PATH, "heldout")
        assert len(visible.tasks) + len(heldout.tasks) == \
            len(load_suite(SUITE_PATH).tasks)
        assert all(t.split == "heldout" for t in heldout.tasks)

    def test_shipped_suite_uses_known_tools(self):
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            for tool in (t.expected_tool_set or []) + \
                    (t.expected_tool_sequence or []):
                assert tool in KNOWN_TOOLS, f"{t.id}: unknown tool {tool}"

    def test_every_task_has_rubric_and_realistic_budget(self):
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            assert t.rubric, f"{t.id}: no rubric"
            assert t.max_steps is not None, f"{t.id}: no max_steps"
            assert 8 <= t.max_steps <= 15, f"{t.id}: max_steps {t.max_steps}"

    def test_every_write_task_requires_verification(self):
        # Every task must demand at least one execution/verification tool —
        # the app's write_test discipline: no unverified writes.
        verifiers = {"run_tests", "run_python_script", "run_command",
                     "run_script", "execute_python"}
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            tools = set(t.expected_tool_set or []) | \
                set(t.expected_tool_sequence or [])
            assert tools & verifiers, f"{t.id}: no verification tool expected"


# ── Suite ↔ seeded workspace paths ───────────────────────────────

class TestSuitePaths:
    def test_tasks_reference_only_existing_seeded_paths(self):
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            for match in re.findall(r"projects/[\w.\-/]+", t.query):
                rel = match.rstrip(".,):")
                assert (PROJECTS_DIR / rel[len("projects/"):]).exists(), \
                    f"{t.id}: {rel} not under fixtures/projects"

    def test_tasks_do_not_need_the_repo_source_tree(self):
        # Tasks must be self-contained in the seeded eval workspace.
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            for leak in ("model_harness", "docs/wiki", "Kucatoo-Code",
                         "run_evals"):
                assert leak not in t.query, f"{t.id}: references {leak}"


# ── Fixture projects ─────────────────────────────────────────────

class TestFixtureProjects:
    def test_all_projects_present_and_small(self):
        for name in PROJECT_NAMES:
            project = PROJECTS_DIR / name
            assert project.is_dir(), f"missing fixture project {name}"
            files = [p for p in project.rglob("*") if p.is_file()]
            assert 2 <= len(files) < 10, \
                f"{name}: {len(files)} files (expected 2-9)"

    def test_every_project_has_a_failing_test(self, tmp_path):
        # The seeded bugs must be real: each project's suite fails before
        # the fix. Offline: plain pytest in a tmp copy with the venv python.
        for name in PROJECT_NAMES:
            dest = tmp_path / name
            shutil.copytree(PROJECTS_DIR / name, dest)
            result = subprocess.run(
                [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
                 "-q", str(dest)],
                cwd=dest, capture_output=True, text=True, timeout=120,
            )
            output = result.stdout + result.stderr
            assert result.returncode == 1, \
                f"{name}: expected test failures, got rc={result.returncode}\n{output}"
            assert "failed" in output, f"{name}: no 'failed' in pytest output"

    def test_projects_are_self_contained(self):
        stdlib = set(sys.stdlib_module_names)
        for name in PROJECT_NAMES:
            project = PROJECTS_DIR / name
            local = {p.stem for p in project.glob("*.py")}
            for py in project.rglob("*.py"):
                tree = ast.parse(py.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        roots = [a.name.split(".")[0] for a in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        # Relative imports are always in-project.
                        roots = [] if node.level else \
                            [node.module.split(".")[0]]
                    else:
                        continue
                    for root in roots:
                        assert root in stdlib | ALLOWED_THIRD_PARTY | local, \
                            f"{name}/{py.name}: non-self-contained import {root}"
