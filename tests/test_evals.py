"""
Agent Evaluation Harness (model_harness.evals) — Test Suite

Covers:
  - dataset: valid load, malformed entries rejected, bundled demo suite
  - runner: capture of output/trajectory/steps/tokens against a scripted
    fake agent, per-expectation pass/fail, crash isolation
  - trajectory: sequence/set grading, missing tools, thrash detection,
    step efficiency
  - judge: rubric parsing (clean JSON, code fence, embedded JSON, N/5
    fallback, garbage), adapter failure handling, threshold pass/fail
  - report: aggregation (pass rate, per-expectation breakdown,
    cost-per-success), text rendering
  - demo: bundled suite runs end-to-end offline

All tests run OFFLINE — agents and judge adapters are scripted fakes.
No API keys or network access required.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_evals.py -v
"""

from __future__ import annotations

import json
import os

import pytest

from model_harness.agents.dtos import AgentStatus, AgentStep
from model_harness.evals import (
    DatasetError,
    DatasetNotFoundError,
    EvalRunner,
    GoldenExample,
    RubricJudge,
    SuiteResult,
    TaskResult,
    build_suite_report,
    detect_thrash,
    grade_trajectory,
    load_suite,
    load_suite_from_dict,
    make_record,
    parse_judge_response,
    render_text,
)
from model_harness.evals.dataset import DEFAULT_SUITE_PATH
from model_harness.evals.demo import run_demo


# ================================================================
# Fixtures / fakes
# ================================================================

def _suite_dict(tasks: list[dict]) -> dict:
    return {"name": "test-suite", "version": "1.0", "tasks": tasks}


class ScriptedFakeAgent:
    """Agent-like stand-in: yields pre-scripted AgentSteps.

    Satisfies the runner's agent protocol (``run(goal)`` async iterator
    of step objects with action/action_input/output/token_usage).
    """

    def __init__(self, script: list[dict]):
        self.script = script
        self.state = None

    async def run(self, goal: str):
        for i, spec in enumerate(self.script, start=1):
            yield AgentStep(
                step_number=i,
                action=spec.get("action"),
                action_input=spec.get("args"),
                output=spec.get("output"),
                status=(
                    AgentStatus.COMPLETED if spec.get("output")
                    else AgentStatus.OBSERVING
                ),
                token_usage={"total_tokens": spec.get("tokens", 10)},
            )


def _factory(script: list[dict]):
    return lambda example: ScriptedFakeAgent(script)


class FakeJudgeAdapter:
    """Offline judge adapter: returns a canned (or scripted) response."""

    def __init__(self, content: str = '{"score": 5, "rationale": "great"}'):
        self.content = content
        self.calls: list[list[dict]] = []

    async def chat_complete(self, messages=None, **kwargs) -> dict:
        self.calls.append(list(messages or []))
        return {"content": self.content, "tool_calls": [], "token_usage": {}}


# ================================================================
# (a) Dataset loading + validation
# ================================================================

class TestDataset:
    def test_load_valid_suite(self, tmp_path):
        path = tmp_path / "suite.json"
        path.write_text(json.dumps(_suite_dict([
            {
                "id": "t1",
                "query": "do something",
                "expected_tool_sequence": ["a", "b"],
                "required_substrings": ["done"],
                "max_steps": 5,
            }
        ])), encoding="utf-8")
        suite = load_suite(path)
        assert suite.name == "test-suite"
        assert len(suite.tasks) == 1
        task = suite.tasks[0]
        assert task.id == "t1"
        assert task.expected_tool_sequence == ["a", "b"]
        assert task.expectation_names() == ["tool_sequence", "substrings", "max_steps"]

    def test_input_alias_for_query(self):
        suite = load_suite_from_dict(_suite_dict([
            {"id": "t1", "input": "aliased query", "required_substrings": ["x"]}
        ]))
        assert suite.tasks[0].query == "aliased query"

    def test_missing_file_rejected(self, tmp_path):
        with pytest.raises(DatasetNotFoundError):
            load_suite(tmp_path / "nope.json")

    def test_invalid_json_rejected(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(DatasetError):
            load_suite(path)

    def test_tasks_must_be_nonempty_list(self):
        with pytest.raises(DatasetError):
            load_suite_from_dict({"name": "x", "tasks": []})
        with pytest.raises(DatasetError):
            load_suite_from_dict({"name": "x"})

    @pytest.mark.parametrize("task", [
        # missing / empty id
        {"query": "q", "required_substrings": ["x"]},
        {"id": "", "query": "q", "required_substrings": ["x"]},
        # missing / empty query
        {"id": "t1", "required_substrings": ["x"]},
        {"id": "t1", "query": "  ", "required_substrings": ["x"]},
        # no expectations at all
        {"id": "t1", "query": "q"},
        # wrong types
        {"id": "t1", "query": "q", "expected_tool_sequence": "search"},
        {"id": "t1", "query": "q", "expected_tool_set": ["a", 42]},
        {"id": "t1", "query": "q", "expected_tool_set": []},
        {"id": "t1", "query": "q", "rubric": ""},
        {"id": "t1", "query": "q", "max_steps": 0},
        {"id": "t1", "query": "q", "max_tokens": -3},
        {"id": "t1", "query": "q", "max_steps": "five"},
    ])
    def test_malformed_entries_rejected(self, task):
        with pytest.raises(DatasetError):
            load_suite_from_dict(_suite_dict([task]))

    def test_duplicate_ids_rejected(self):
        with pytest.raises(DatasetError):
            load_suite_from_dict(_suite_dict([
                {"id": "t1", "query": "a", "max_steps": 2},
                {"id": "t1", "query": "b", "max_steps": 2},
            ]))

    def test_bundled_demo_suite_loads(self):
        suite = load_suite(DEFAULT_SUITE_PATH)
        assert suite.name == "demo-suite"
        assert len(suite.tasks) == 4
        assert all(t.query for t in suite.tasks)


# ================================================================
# (b) Runner against a scripted fake agent
# ================================================================

class TestRunner:
    def _example(self, **kwargs) -> GoldenExample:
        return GoldenExample(id="t1", query="do it", **kwargs)

    async def test_captures_run_facts(self):
        script = [
            {"action": "search", "args": {"q": "x"}, "tokens": 30},
            {"action": "read", "args": {"p": "y"}, "tokens": 20},
            {"output": "all done here", "tokens": 10},
        ]
        runner = EvalRunner(_factory(script))
        result = await runner.run_task(self._example(max_steps=5))

        assert result.final_output == "all done here"
        assert result.steps_used == 3
        assert result.tokens_used == 60
        assert [r.name for r in result.trajectory.tool_calls] == ["search", "read"]
        assert result.trajectory.tool_calls[0].args_summary == '{"q": "x"}'
        assert result.error is None

    async def test_all_expectations_pass(self):
        script = [
            {"action": "search", "args": {"q": "x"}},
            {"output": "done with results"},
        ]
        runner = EvalRunner(_factory(script))
        result = await runner.run_task(self._example(
            expected_tool_sequence=["search"],
            required_substrings=["DONE"],  # case-insensitive
            max_steps=3,
            max_tokens=100,
        ))
        assert result.passed is True
        assert result.checks == {
            "completed": True,
            "tool_sequence": True,
            "substrings": True,
            "max_steps": True,
            "max_tokens": True,
        }

    async def test_failing_expectations_reported_per_check(self):
        script = [
            {"action": "wrong_tool", "args": {}},
            {"output": "partial"},
        ]
        runner = EvalRunner(_factory(script))
        result = await runner.run_task(self._example(
            expected_tool_set=["search", "read"],
            required_substrings=["absent-string"],
            max_steps=1,
        ))
        assert result.passed is False
        assert result.checks["tool_set"] is False
        assert result.trajectory.missing_tools == ["search", "read"]
        assert result.checks["substrings"] is False
        assert result.checks["max_steps"] is False

    async def test_agent_crash_isolated_as_task_failure(self):
        class ExplodingAgent:
            async def run(self, goal):
                raise RuntimeError("boom")
                yield  # pragma: no cover

        runner = EvalRunner(lambda example: ExplodingAgent())
        result = await runner.run_task(self._example(max_steps=5))
        assert result.passed is False
        assert "boom" in result.error

    async def test_run_suite_aggregates(self):
        example = self._example(max_steps=5)
        suite = load_suite_from_dict(_suite_dict([
            {"id": "a", "query": "q1", "max_steps": 5},
            {"id": "b", "query": "q2", "max_steps": 1},
        ]))
        script = [{"output": "ok"}]
        runner = EvalRunner(_factory(script))
        result = await runner.run_suite(suite)
        assert isinstance(result, SuiteResult)
        assert result.total_count == 2
        assert result.passed_count == 2  # one step each, budgets 5 and 1

    async def test_judge_check_runs_when_rubric_declared(self):
        script = [{"output": "a fine answer"}]
        judge = RubricJudge(FakeJudgeAdapter('{"score": 5, "rationale": "ok"}'))
        runner = EvalRunner(_factory(script), judge=judge)
        result = await runner.run_task(self._example(rubric="grade it"))
        assert result.judge is not None
        assert result.judge.score == 5
        assert result.checks["judge"] is True
        assert result.passed is True

    async def test_judge_skipped_without_judge_or_rubric(self):
        script = [{"output": "answer"}]
        judge = RubricJudge(FakeJudgeAdapter())
        # rubric declared but no judge injected -> no judge check
        runner = EvalRunner(_factory(script))
        result = await runner.run_task(self._example(
            rubric="grade it", required_substrings=["answer"],
        ))
        assert result.judge is None
        assert "judge" not in result.checks
        assert result.passed is True
        # judge injected but no rubric -> no judge call
        runner2 = EvalRunner(_factory(script), judge=judge)
        result2 = await runner2.run_task(self._example(required_substrings=["answer"]))
        assert result2.judge is None


# ================================================================
# (c) Trajectory grading
# ================================================================

class TestTrajectory:
    def _records(self, spec: list[tuple[str, dict]]):
        return [make_record(i, name, args) for i, (name, args) in enumerate(spec)]

    def test_sequence_subsequence_match(self):
        recs = self._records([("a", {}), ("x", {}), ("b", {})])
        grade = grade_trajectory(recs, expected_sequence=["a", "b"])
        assert grade.sequence_match is True

    def test_sequence_order_violation(self):
        recs = self._records([("b", {}), ("a", {})])
        grade = grade_trajectory(recs, expected_sequence=["a", "b"])
        assert grade.sequence_match is False

    def test_set_match_and_missing_tools(self):
        recs = self._records([("a", {}), ("b", {})])
        grade = grade_trajectory(recs, expected_set=["a", "b", "c"])
        assert grade.set_match is False
        assert grade.missing_tools == ["c"]
        grade2 = grade_trajectory(recs, expected_set=["b", "a"])
        assert grade2.set_match is True

    def test_thrash_detection_same_args(self):
        recs = self._records([("search", {"q": "x"})] * 3)
        detected, tool, max_run = detect_thrash(recs, threshold=3)
        assert detected is True
        assert tool == "search"
        assert max_run == 3

    def test_no_thrash_when_args_differ(self):
        recs = self._records([
            ("search", {"q": "x"}),
            ("search", {"q": "y"}),
            ("search", {"q": "z"}),
        ])
        detected, _, max_run = detect_thrash(recs, threshold=3)
        assert detected is False
        assert max_run == 1

    def test_no_thrash_below_threshold(self):
        recs = self._records([("search", {"q": "x"})] * 2)
        detected, _, max_run = detect_thrash(recs, threshold=3)
        assert detected is False
        assert max_run == 2

    def test_thrash_resets_on_different_call(self):
        recs = self._records([
            ("search", {"q": "x"}),
            ("search", {"q": "x"}),
            ("read", {}),
            ("search", {"q": "x"}),
            ("search", {"q": "x"}),
            ("search", {"q": "x"}),
        ])
        detected, tool, max_run = detect_thrash(recs, threshold=3)
        assert detected is True
        assert max_run == 3

    def test_efficiency_scoring(self):
        recs = self._records([("a", {})])
        grade = grade_trajectory(recs, expected_steps=4, actual_steps=2)
        assert grade.efficiency == 1.0  # under budget caps at 1.0
        grade2 = grade_trajectory(recs, expected_steps=2, actual_steps=4)
        assert grade2.efficiency == 0.5
        grade3 = grade_trajectory(recs)
        assert grade3.efficiency is None  # no budget declared


# ================================================================
# (d) Judge with a fake adapter
# ================================================================

class TestJudgeParsing:
    def test_clean_json(self):
        r = parse_judge_response('{"score": 4, "rationale": "solid"}')
        assert r.parse_ok and r.score == 4 and r.rationale == "solid"

    def test_code_fenced_json(self):
        r = parse_judge_response('```json\n{"score": 3, "rationale": "meh"}\n```')
        assert r.parse_ok and r.score == 3

    def test_json_embedded_in_prose(self):
        r = parse_judge_response(
            'Here is my grade: {"score": 2, "rationale": "weak"} — done.'
        )
        assert r.parse_ok and r.score == 2

    def test_bare_score_pair_fallback(self):
        r = parse_judge_response('I would say "score": 5 for this one')
        assert r.parse_ok and r.score == 5

    def test_n_over_5_fallback(self):
        r = parse_judge_response("This deserves a 4/5 overall.")
        assert r.parse_ok and r.score == 4

    def test_garbage_not_parsed(self):
        r = parse_judge_response("I have no idea what to say here.")
        assert r.parse_ok is False
        assert r.score is None

    def test_out_of_range_score_rejected(self):
        r = parse_judge_response('{"score": 9, "rationale": "off scale"}')
        assert r.parse_ok is False

    def test_empty_response(self):
        r = parse_judge_response("")
        assert r.parse_ok is False


class TestRubricJudge:
    async def test_grade_passes_at_threshold(self):
        judge = RubricJudge(FakeJudgeAdapter('{"score": 4, "rationale": "ok"}'))
        result = await judge.grade("q", "some output", "the rubric")
        assert result.score == 4
        assert result.passed is True

    async def test_grade_fails_below_threshold(self):
        judge = RubricJudge(FakeJudgeAdapter('{"score": 2, "rationale": "bad"}'))
        result = await judge.grade("q", "some output", "the rubric")
        assert result.passed is False

    async def test_unparseable_response_fails_closed(self):
        judge = RubricJudge(FakeJudgeAdapter("total garbage"))
        result = await judge.grade("q", "some output", "the rubric")
        assert result.parse_ok is False
        assert result.passed is False

    async def test_adapter_exception_fails_closed(self):
        class BrokenAdapter:
            async def chat_complete(self, messages=None, **kwargs):
                raise ConnectionError("judge unavailable")

        judge = RubricJudge(BrokenAdapter())
        result = await judge.grade("q", "some output", "the rubric")
        assert result.passed is False
        assert "judge unavailable" in result.rationale

    async def test_prompt_contains_rubric_and_output(self):
        adapter = FakeJudgeAdapter()
        judge = RubricJudge(adapter)
        await judge.grade("the query", "the output", "the rubric")
        user_msg = adapter.calls[0][1]["content"]
        assert "the rubric" in user_msg
        assert "the output" in user_msg
        assert "the query" in user_msg
        assert adapter.calls[0][0]["role"] == "system"


# ================================================================
# (e) Report aggregation
# ================================================================

def _task_result(task_id: str, passed: bool, checks: dict, tokens: int,
                 steps: int = 1, judge_score=None, thrash=False) -> TaskResult:
    from model_harness.evals.dtos import JudgeResult

    tr = TaskResult(
        task_id=task_id,
        query="q",
        passed=passed,
        final_output="out",
        steps_used=steps,
        tokens_used=tokens,
        checks=checks,
    )
    tr.trajectory.thrash_detected = thrash
    if judge_score is not None:
        tr.judge = JudgeResult(score=judge_score, parse_ok=True, passed=judge_score >= 4)
    return tr


class TestReport:
    def _suite_result(self) -> SuiteResult:
        return SuiteResult(
            suite_name="report-suite",
            suite_version="1.0",
            wall_time_sec=1.5,
            task_results=[
                _task_result("t1", True, {"substrings": True, "max_steps": True},
                             tokens=100, judge_score=5),
                _task_result("t2", False, {"substrings": False, "max_steps": True},
                             tokens=200, thrash=True),
                _task_result("t3", True, {"substrings": True, "judge": True},
                             tokens=300, judge_score=4),
            ],
        )

    def test_aggregation(self):
        report = build_suite_report(self._suite_result())
        assert report["total_tasks"] == 3
        assert report["passed_tasks"] == 2
        assert report["pass_rate"] == pytest.approx(2 / 3, abs=1e-3)

        sub = report["per_expectation"]["substrings"]
        assert sub == {"checked": 3, "passed": 2, "rate": pytest.approx(2 / 3, abs=1e-3)}
        assert report["per_expectation"]["max_steps"]["passed"] == 2

        assert report["totals"]["tokens"] == 600
        # cost per success: 600 tokens / 2 passes
        assert report["cost_per_success"]["tokens_per_pass"] == 300.0

        assert report["trajectory"]["thrash_tasks"] == 1
        assert report["judge"]["graded"] == 2
        assert report["judge"]["mean_score"] == 4.5

    def test_cost_per_success_none_when_zero_passes(self):
        sr = SuiteResult(
            suite_name="s",
            task_results=[_task_result("t1", False, {"max_steps": False}, tokens=50)],
        )
        report = build_suite_report(sr)
        assert report["cost_per_success"]["tokens_per_pass"] is None
        assert report["pass_rate"] == 0.0

    def test_render_text_smoke(self):
        text = render_text(build_suite_report(self._suite_result()))
        assert "report-suite" in text
        assert "Pass rate:  2/3" in text
        assert "substrings" in text
        assert "[PASS] t1" in text
        assert "[FAIL] t2" in text
        assert "THRASH" in text
        assert "tokens per pass" in text


# ================================================================
# (f) Bundled demo suite end-to-end (offline)
# ================================================================

class TestDemoSuite:
    async def test_demo_runs_offline(self):
        result = await run_demo(judge_enabled=False)
        by_id = {r.task_id: r for r in result.task_results}
        assert set(by_id) == {
            "t1-weather-lookup", "t2-notes-summary",
            "t3-thrashy-pricing", "t4-step-budget",
        }
        assert by_id["t1-weather-lookup"].passed is True
        assert by_id["t2-notes-summary"].passed is True
        # t3: thrashing agent that never answers the actual question
        t3 = by_id["t3-thrashy-pricing"]
        assert t3.passed is False
        assert t3.trajectory.thrash_detected is True
        assert t3.checks["substrings"] is False
        # t4: blows the declared step budget
        t4 = by_id["t4-step-budget"]
        assert t4.passed is False
        assert t4.checks["max_steps"] is False
        assert t4.steps_used > 2

    async def test_demo_with_judge(self):
        result = await run_demo(judge_enabled=True)
        t2 = next(r for r in result.task_results if r.task_id == "t2-notes-summary")
        assert t2.judge is not None
        assert t2.judge.parse_ok is True
        assert t2.checks.get("judge") is True


class TestEvalSkilldagGate:
    """Offline tests for run_evals._apply_skilldag_gate (EVAL_SKILLDAG)."""

    def test_default_off_forces_skilldag_disabled(self, monkeypatch):
        import run_evals

        monkeypatch.delenv("EVAL_SKILLDAG", raising=False)
        monkeypatch.setenv("SKILLDAG_ENABLED", "true")  # ambient enable
        assert run_evals._apply_skilldag_gate() is False
        assert os.environ["SKILLDAG_ENABLED"] == "false"

    def test_truthy_eval_skilldag_enables(self, monkeypatch):
        import run_evals

        monkeypatch.setenv("EVAL_SKILLDAG", "1")
        monkeypatch.setenv("SKILLDAG_ENABLED", "false")
        assert run_evals._apply_skilldag_gate() is True
        assert os.environ["SKILLDAG_ENABLED"] == "true"

    def test_falsy_values_stay_off(self, monkeypatch):
        import run_evals

        for value in ("0", "false", "no", ""):
            monkeypatch.setenv("EVAL_SKILLDAG", value)
            monkeypatch.setenv("SKILLDAG_ENABLED", "true")
            assert run_evals._apply_skilldag_gate() is False
            assert os.environ["SKILLDAG_ENABLED"] == "false"


# ================================================================
# (g) Real-run workspace isolation (run_evals, offline)
# ================================================================

class TestEvalWorkspace:
    """run_evals._make_eval_workspace / _seed_eval_workspace."""

    def test_workspace_under_data_dir_and_unique(self, tmp_path, monkeypatch):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        ws1 = run_evals._make_eval_workspace()
        ws2 = run_evals._make_eval_workspace()
        assert ws1 != ws2
        for ws in (ws1, ws2):
            assert ws.is_dir()
            assert ws.parent == tmp_path / "eval_workspace"

    def test_workspace_seeded_with_fixtures(self, tmp_path, monkeypatch):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        ws = run_evals._make_eval_workspace()
        # Flat authored fixtures the suite tasks name directly.
        assert (ws / "fibonacci.py").is_file()
        for name in ("4-Fruit-Pie-1.txt", "4-Fruit-Pie-2.txt", "4-Fruit-Pie-3.txt"):
            assert (ws / name).is_file()
        # recon-* tasks read the project wiki.
        assert (ws / "docs" / "wiki" / "INDEX.md").is_file()
        # doc-pdf-* tasks expect one PDF in the workspace (mirrors the
        # docs/explore source — only asserted when the source exists).
        explore_pdfs = sorted((run_evals.ROOT / "docs" / "explore").glob("*.pdf"))
        ws_pdfs = list(ws.glob("*.pdf"))
        assert len(ws_pdfs) == (1 if explore_pdfs else 0)

    def test_fixture_contents_satisfy_suite_substrings(self, tmp_path, monkeypatch):
        """Guard: the seeded files must carry what the suites grep for."""
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        ws = run_evals._make_eval_workspace()
        pie1 = (ws / "4-Fruit-Pie-1.txt").read_text(encoding="utf-8").lower()
        for sub in ("strawberr", "blueberr", "raspberr", "blackberr"):
            assert sub in pie1
        pie2 = (ws / "4-Fruit-Pie-2.txt").read_text(encoding="utf-8").lower()
        for sub in ("mango", "pineapple", "coconut", "banana"):
            assert sub in pie2
        pie3 = (ws / "4-Fruit-Pie-3.txt").read_text(encoding="utf-8").lower()
        assert "autumn orchard harvest" in pie3
        fib_src = (ws / "fibonacci.py").read_text(encoding="utf-8")
        assert "def fib" in fib_src

    def test_seeding_writes_nothing_outside_workspace(self, tmp_path, monkeypatch):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        run_evals._make_eval_workspace()
        assert list(elsewhere.iterdir()) == []


# ================================================================
# (h) Judge model resolution + preflight (run_evals, offline)
# ================================================================

def _fake_provider(model_id, api_key_env=None, fallback=None):
    from types import SimpleNamespace

    return SimpleNamespace(
        model_id=model_id,
        api_key_env=api_key_env,
        api_key_env_fallback=fallback,
        cost_per_1k_input=None,
        cost_per_1k_output=None,
    )


def _fake_harness(providers=(), default_model="fake-model", mesh=None,
                  framework=None):
    from types import SimpleNamespace

    return SimpleNamespace(
        config=SimpleNamespace(default_model=default_model,
                               providers=list(providers)),
        provider_mesh=mesh,
        agent_framework=framework,
    )


class TestJudgeModelResolution:
    def test_env_override_wins(self, monkeypatch):
        import run_evals

        monkeypatch.setenv("EVAL_JUDGE_MODEL", "glm-5.2")
        harness = _fake_harness([_fake_provider("deepseek-v4-flash")])
        assert run_evals._resolve_judge_model(harness, "subject-x") == "glm-5.2"

    def test_default_is_cheap_preset_when_configured(self, monkeypatch):
        import run_evals

        monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)
        harness = _fake_harness([_fake_provider("deepseek-v4-flash")])
        assert run_evals._resolve_judge_model(harness, "subject-x") == "deepseek-v4-flash"

    def test_falls_back_to_harness_default(self, monkeypatch):
        import run_evals

        monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)
        harness = _fake_harness([_fake_provider("other-model")],
                                default_model="other-model")
        assert run_evals._resolve_judge_model(harness, "subject-x") == "other-model"

    def test_preflight_flags_missing_key_by_env_name(self, monkeypatch):
        import run_evals

        monkeypatch.delenv("EVAL_TEST_MISSING_KEY", raising=False)
        harness = _fake_harness([
            _fake_provider("judge-m", api_key_env="EVAL_TEST_MISSING_KEY"),
        ])
        reason = run_evals._judge_unavailable_reason(harness, "judge-m")
        assert reason is not None
        assert "EVAL_TEST_MISSING_KEY" in reason  # name only, never a value

    def test_preflight_accepts_fallback_key_env(self, monkeypatch):
        import run_evals

        monkeypatch.delenv("EVAL_TEST_PRIMARY_KEY", raising=False)
        monkeypatch.setenv("EVAL_TEST_FALLBACK_KEY", "dummy-not-a-real-key")
        harness = _fake_harness([
            _fake_provider("judge-m", api_key_env="EVAL_TEST_PRIMARY_KEY",
                           fallback="EVAL_TEST_FALLBACK_KEY"),
        ])
        assert run_evals._judge_unavailable_reason(harness, "judge-m") is None

    def test_preflight_flags_unknown_model(self):
        import run_evals

        harness = _fake_harness([_fake_provider("some-model")])
        reason = run_evals._judge_unavailable_reason(harness, "nope")
        assert reason is not None
        assert "nope" in reason


class TestMeshJudgeShim:
    """The shim + RubricJudge against a fake provider mesh (offline)."""

    async def test_shim_response_feeds_judge_score(self):
        import run_evals
        from types import SimpleNamespace

        class FakeMesh:
            def __init__(self):
                self.calls = []

            async def query_complete(self, prompt, model_id=None):
                self.calls.append({"prompt": prompt, "model_id": model_id})
                return SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"score": 5, "rationale": "on rubric"}'))

        mesh = FakeMesh()
        judge = RubricJudge(run_evals._MeshJudgeShim(mesh, "judge-model"))
        result = await judge.grade("q", "some output", "the rubric")
        assert result.parse_ok is True
        assert result.score == 5
        assert result.passed is True
        # The shim must route to the judge model, not the subject model.
        assert mesh.calls[0]["model_id"] == "judge-model"
        assert "the rubric" in mesh.calls[0]["prompt"]

    async def test_mesh_failure_degrades_without_raising(self):
        import run_evals

        class BrokenMesh:
            async def query_complete(self, prompt, model_id=None):
                raise RuntimeError("provider down")

        judge = RubricJudge(run_evals._MeshJudgeShim(BrokenMesh(), "m"))
        result = await judge.grade("q", "out", "rubric")
        assert result.parse_ok is False
        assert result.passed is False
        assert result.score is None


# ================================================================
# (i) _run_real end-to-end with fakes (offline)
# ================================================================

def _write_rubric_suite(tmp_path) -> "Path":
    from pathlib import Path as _P

    suite = _suite_dict([
        {
            "id": "rj-1",
            "query": "Compute and report the answer.",
            "required_substrings": ["42"],
            "rubric": "Score 5 only if the answer is reported.",
            "max_steps": 4,
        },
    ])
    path = _P(tmp_path) / "rubric_suite.json"
    path.write_text(json.dumps(suite), encoding="utf-8")
    return path


def _install_fake_harness(monkeypatch, mesh, script):
    """Monkeypatch create_agent_harness; return the capture dict."""
    captured = {}

    class FakeFramework:
        def __init__(self):
            self.created = []

        def create_agent(self, agent_type, model_id=None, max_steps=10,
                         auto_confirm_tools=False):
            self.created.append({
                "agent_type": agent_type,
                "model_id": model_id,
                "auto_confirm_tools": auto_confirm_tools,
            })
            return ScriptedFakeAgent(script)

    harness = _fake_harness(
        providers=[_fake_provider("deepseek-v4-flash",
                                  api_key_env="DEEPSEEK_API_KEY")],
        default_model="fake-model",
        mesh=mesh,
        framework=FakeFramework(),
    )

    async def fake_create_agent_harness(*args, **kwargs):
        captured["workspace_root"] = kwargs.get("workspace_root")
        captured["harness"] = harness
        return harness

    monkeypatch.setattr(
        "model_harness.factory.create_agent_harness", fake_create_agent_harness)
    return captured


class TestRunRealOffline:
    async def test_isolated_workspace_and_judge_scores(self, tmp_path,
                                                       monkeypatch):
        import run_evals
        from types import SimpleNamespace

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-not-a-real-key")
        monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)

        class FakeMesh:
            async def query_complete(self, prompt, model_id=None):
                return SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"score": 5, "rationale": "complete"}'))

        captured = _install_fake_harness(
            monkeypatch, FakeMesh(),
            script=[{"output": "The answer is 42.", "tokens": 10}],
        )
        suite_path = _write_rubric_suite(tmp_path)
        args = run_evals._parse_args(["--suite", str(suite_path)])
        suite_result, meta = await run_evals._run_real(args)

        # Workspace isolation: explicit root, per-run dir under DATA_DIR,
        # fixtures seeded — nothing points at the repo.
        ws = captured["workspace_root"]
        assert ws is not None
        assert ws.parent == tmp_path / "eval_workspace"
        assert (ws / "fibonacci.py").is_file()
        assert ws != run_evals.ROOT

        # Judge: default-ON for real runs; score lands per task + summary.
        task = suite_result.task_results[0]
        assert task.judge is not None
        assert task.judge.score == 5
        assert task.checks["judge"] is True
        report = build_suite_report(suite_result)
        assert report["judge"]["graded"] == 1
        assert report["judge"]["mean_score"] == 5.0
        assert report["tasks"][0]["judge_score"] == 5
        assert meta["model_id"] == "fake-model"

    async def test_judge_disabled_without_api_key(self, tmp_path, monkeypatch,
                                                  capsys):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)

        captured = _install_fake_harness(
            monkeypatch, mesh=object(),  # mesh exists; key does not
            script=[{"output": "The answer is 42.", "tokens": 10}],
        )
        suite_path = _write_rubric_suite(tmp_path)
        args = run_evals._parse_args(["--suite", str(suite_path)])
        suite_result, meta = await run_evals._run_real(args)

        task = suite_result.task_results[0]
        assert task.judge is None  # judge never wired
        assert "judge" not in task.checks  # and does not fail the task
        assert task.passed is True
        report = build_suite_report(suite_result)
        assert report["judge"]["graded"] == 0
        assert report["judge"]["mean_score"] is None
        err = capsys.readouterr().err
        assert "judge" in err and "DEEPSEEK_API_KEY" in err
        assert captured["workspace_root"] is not None

    async def test_judge_provider_error_never_crashes(self, tmp_path,
                                                      monkeypatch):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-not-a-real-key")
        monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)

        class BrokenMesh:
            async def query_complete(self, prompt, model_id=None):
                raise RuntimeError("provider down")

        _install_fake_harness(
            monkeypatch, BrokenMesh(),
            script=[{"output": "The answer is 42.", "tokens": 10}],
        )
        suite_path = _write_rubric_suite(tmp_path)
        args = run_evals._parse_args(["--suite", str(suite_path)])
        suite_result, meta = await run_evals._run_real(args)

        task = suite_result.task_results[0]
        assert task.judge is not None
        assert task.judge.parse_ok is False
        assert task.judge.score is None
        report = build_suite_report(suite_result)
        assert report["judge"]["graded"] == 1
        assert report["judge"]["parse_failures"] == 1
        assert report["judge"]["mean_score"] is None

    async def test_no_judge_flag_disables(self, tmp_path, monkeypatch):
        import run_evals

        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.delenv("HARNESS_DATA_DIR", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-not-a-real-key")

        class ExplodingMesh:
            async def query_complete(self, prompt, model_id=None):
                raise AssertionError("judge must not be called")

        _install_fake_harness(
            monkeypatch, ExplodingMesh(),
            script=[{"output": "The answer is 42.", "tokens": 10}],
        )
        suite_path = _write_rubric_suite(tmp_path)
        args = run_evals._parse_args(["--suite", str(suite_path), "--no-judge"])
        suite_result, meta = await run_evals._run_real(args)
        assert suite_result.task_results[0].judge is None
        assert suite_result.task_results[0].passed is True


class TestToolAlternatives:
    def test_dto_parse_and_validate(self):
        from model_harness.evals.dtos import GoldenExample
        ex = GoldenExample.from_dict({
            "id": "t1", "query": "q",
            "expected_tool_alternatives": [["list_files", "file_tree"]]})
        assert ex.expected_tool_alternatives == [["list_files", "file_tree"]]
        assert "tool_alternatives" in ex.expectation_names()
        for bad in ([], [[]], [["a", 1]], "list_files"):
            with pytest.raises(DatasetError):
                GoldenExample.from_dict({
                    "id": "t1", "query": "q",
                    "expected_tool_alternatives": bad})

    async def test_runner_check_pass_and_fail(self):
        script = [{"action": "file_tree", "args": {}},
                  {"output": "done"}]
        runner = EvalRunner(_factory(script))
        result = await runner.run_task(GoldenExample(
            id="t1", query="q",
            expected_tool_alternatives=[
                ["list_files", "file_tree", "find_files"], ["read_pdf"]]))
        assert result.checks["tool_alternatives"] is False  # no read_pdf

        result2 = await runner.run_task(GoldenExample(
            id="t1", query="q",
            expected_tool_alternatives=[["list_files", "file_tree"]]))
        assert result2.checks["tool_alternatives"] is True

    def test_flash_suite_loads_with_alternatives(self):
        from model_harness.evals.dataset import load_suite
        suite = load_suite(
            "model_harness/evals/suites/flash_opt_suite.json")
        alt_tasks = [t for t in suite.tasks
                     if t.expected_tool_alternatives]
        assert len(alt_tasks) == 3
        assert all(t.expected_tool_set is None for t in alt_tasks)
