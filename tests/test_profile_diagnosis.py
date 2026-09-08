"""Tests for Stage B of the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md):

  - evals/diagnosis.py: pattern rules, window filtering, empty inputs
  - evals suite split: load_suite_split + the shipped flash_opt_suite.json
  - workflow/profile_job.py: registration shape, diagnosis pre-step,
    prompt-file requirements
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.evals.dataset import load_suite, load_suite_split
from model_harness.evals.diagnosis import diagnose
from model_harness.evals.dtos import DatasetError
from model_harness.workflow.executor import WorkflowExecutor
from model_harness.workflow.scheduler import WorkflowSchedulerEngine
from model_harness.workflow.profile_job import (
    DEFAULT_SCHEDULE_ID,
    DEFAULT_SUBJECT_MODEL,
    WORKFLOW_ID,
    prepare_run_vars,
    register_profile_optimize_job,
)

MODEL = "deepseek-v4-flash"
NOW = datetime(2026, 8, 12, 12, 0, 0)


# ── Fixtures ─────────────────────────────────────────────────────

def _write_report(data_dir: Path, stamp: str, tasks: list[dict],
                  model: str = MODEL) -> Path:
    run_dir = data_dir / "eval_runs"
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / f"{stamp}_{model}.json"
    path.write_text(json.dumps({
        "suite_name": "flash-opt-suite",
        "pass_rate": 0.5,
        "tasks": tasks,
    }), encoding="utf-8")
    return path


def _task(tid, *, passed=True, checks=None, thrash=False, judge=None,
          steps=3):
    return {
        "id": tid,
        "passed": passed,
        "checks": checks or {},
        "steps": steps,
        "tokens": 100,
        "thrash": thrash,
        "judge_score": judge,
        "error": None,
    }


def _write_log(data_dir: Path, records: list[dict]) -> Path:
    path = data_dir / "analysis_log.jsonl"
    path.write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _rec(subject, *, kind="trace", quality=8, efficiency=8, process=8,
         days_ago=1, model=MODEL, workspace="ws"):
    return {
        "ts": (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds"),
        "kind": kind,
        "workspace": workspace,
        "model": model,
        "subject": subject,
        "metrics": {"steps": 5, "failures": 0},
        "scores": {"quality": quality, "efficiency": efficiency,
                   "process": process},
        "analysis_chars": 500,
    }


# ── Diagnosis: pattern rules ─────────────────────────────────────

class TestDiagnosisPatterns:
    def test_premature_completion_from_failed_substrings(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("t-ok"),
            _task("t-bad", passed=False, checks={"substrings": False}),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert "premature-completion" in patterns
        assert patterns["premature-completion"]["evidence"] == ["t-bad"]

    def test_coverage_gap_from_failed_tool_checks(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("doc-a", passed=False, checks={"tool_set": False}),
            _task("doc-b", passed=False, checks={"tool_sequence": False}),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert sorted(patterns["coverage-gap"]["evidence"]) == [
            "doc-a", "doc-b"]

    def test_dict_subject_normalized_to_string(self, tmp_path):
        # response/series analyses log subject as a dict, not a string
        _write_log(tmp_path, [
            _rec({"prompt_sha1": "a2713eb7ee6d",
                  "trace_path": "D:\\saved\\t1.trace.txt"},
                 kind="response", quality=3),
            _rec({"prompt_sha1": "a43e7713e66f", "trace_path": ""},
                 kind="response", process=2),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["evidence"] == [
            "[ws] t1.trace.txt"]
        assert patterns["recon-drift"]["evidence"] == [
            "[ws] prompt:a43e7713e66f"]

    def test_thrash_and_low_judge(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("t-thrash", passed=False, thrash=True),
            _task("t-judge", judge=1),
            _task("t-judge-ok", judge=4),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["thrash"]["evidence"] == ["t-thrash"]
        assert patterns["low-judge-rubric"]["evidence"] == ["t-judge"]

    def test_recon_drift_from_trace_process_score(self, tmp_path):
        _write_log(tmp_path, [
            _rec("trace-1", process=4),
            _rec("trace-2", process=9),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["recon-drift"]["evidence"] == ["[ws] trace-1"]
        # quality 8 / efficiency 8 → no other pattern fires
        assert set(patterns) == {"recon-drift"}

    def test_trace_low_quality_maps_to_premature_completion(self, tmp_path):
        _write_log(tmp_path, [_rec("trace-q", quality=3)])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["evidence"] == [
            "[ws] trace-q"]

    def test_severity_high_at_three_evidence_refs(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task(f"t{i}", passed=False, checks={"substrings": False})
            for i in range(3)
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["severity"] == "high"

    def test_severity_medium_below_threshold(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("t0", passed=False, checks={"substrings": False}),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["severity"] == "medium"


# ── Diagnosis: window + filtering ────────────────────────────────

class TestDiagnosisWindow:
    def test_old_reports_excluded(self, tmp_path):
        old_stamp = (NOW - timedelta(days=60)).strftime("%Y%m%d_%H%M%S")
        new_stamp = (NOW - timedelta(days=2)).strftime("%Y%m%d_%H%M%S")
        _write_report(tmp_path, old_stamp, [
            _task("t-old", passed=False, checks={"substrings": False})])
        _write_report(tmp_path, new_stamp, [
            _task("t-new", passed=False, checks={"substrings": False})])
        result = diagnose(MODEL, tmp_path, window_days=30, now=NOW)
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["evidence"] == ["t-new"]
        assert result["eval"]["report_count"] == 1

    def test_old_trace_records_excluded(self, tmp_path):
        _write_log(tmp_path, [
            _rec("trace-old", process=3, days_ago=90),
            _rec("trace-new", process=3, days_ago=1),
        ])
        result = diagnose(MODEL, tmp_path, window_days=30, now=NOW)
        assert result["traces"]["record_count"] == 1
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["recon-drift"]["evidence"] == ["[ws] trace-new"]

    def test_other_models_excluded(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("t-other", passed=False, checks={"substrings": False})],
            model="other-model")
        _write_log(tmp_path, [_rec("trace-other", process=1,
                                   model="other-model")])
        result = diagnose(MODEL, tmp_path, now=NOW)
        assert result["patterns"] == []
        assert result["eval"]["report_count"] == 0
        assert result["traces"]["record_count"] == 0

    def test_profilev_filename_matched(self, tmp_path):
        run_dir = tmp_path / "eval_runs"
        run_dir.mkdir(parents=True)
        (run_dir / f"20260811_100000_{MODEL}_profilev3.json").write_text(
            json.dumps({"tasks": [
                _task("t-v3", passed=False, checks={"substrings": False})]}),
            encoding="utf-8")
        result = diagnose(MODEL, tmp_path, now=NOW)
        assert result["eval"]["report_count"] == 1

    def test_trace_aggregates_by_kind(self, tmp_path):
        _write_log(tmp_path, [
            _rec("a", kind="trace", quality=8),
            _rec("b", kind="trace", quality=4),
            _rec("c", kind="response", quality=10),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        by_kind = result["traces"]["by_kind"]
        assert by_kind["trace"]["count"] == 2
        assert by_kind["trace"]["mean_scores"]["quality"] == 6.0
        assert by_kind["response"]["count"] == 1

    def test_empty_inputs(self, tmp_path):
        result = diagnose(MODEL, tmp_path, now=NOW)
        assert result["model_id"] == MODEL
        assert result["patterns"] == []
        assert result["eval"]["report_count"] == 0
        assert result["traces"]["record_count"] == 0
        assert result["window"]["days"] == 30

    def test_corrupt_lines_and_files_tolerated(self, tmp_path):
        run_dir = tmp_path / "eval_runs"
        run_dir.mkdir(parents=True)
        (run_dir / f"20260811_100000_{MODEL}.json").write_text(
            "{not json", encoding="utf-8")
        _write_log(tmp_path, []).write_text(
            '{broken\n' + json.dumps(_rec("ok", process=9)) + "\n",
            encoding="utf-8")
        result = diagnose(MODEL, tmp_path, now=NOW)
        assert result["eval"]["report_count"] == 0
        assert result["traces"]["record_count"] == 1
        assert result["patterns"] == []


# ── Diagnosis: workspace stratification ──────────────────────────

class TestDiagnosisWorkspace:
    def test_trace_aggregates_by_workspace(self, tmp_path):
        _write_log(tmp_path, [
            _rec("a", quality=8, workspace="ws-a"),
            _rec("b", quality=4, workspace="ws-a"),
            _rec("c", quality=10, workspace="ws-b"),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        by_ws = result["traces"]["by_workspace"]
        assert by_ws["ws-a"]["count"] == 2
        assert by_ws["ws-a"]["mean_scores"]["quality"] == 6.0
        assert by_ws["ws-a"]["low_count"] == 1
        assert by_ws["ws-b"]["count"] == 1
        assert by_ws["ws-b"]["mean_scores"]["quality"] == 10.0
        assert by_ws["ws-b"]["low_count"] == 0

    def test_low_records_tagged_with_workspace(self, tmp_path):
        _write_log(tmp_path, [
            _rec("t1.trace.txt", quality=3,
                 workspace="F:\\Kucatoo\\Sites\\Kucatoo-Authoring-Assistant"),
        ])
        result = diagnose(MODEL, tmp_path, now=NOW)
        low = result["traces"]["low_records"]
        assert low[0]["workspace"] == "Kucatoo-Authoring-Assistant"
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["premature-completion"]["evidence"] == [
            "[Kucatoo-Authoring-Assistant] t1.trace.txt"]

    def test_missing_workspace_falls_back_to_unprefixed(self, tmp_path):
        _write_log(tmp_path, [
            _rec("trace-nows", process=3, workspace=""),
            _rec("trace-nofield", process=3),
        ])
        # strip the workspace field from the second record entirely
        log = tmp_path / "analysis_log.jsonl"
        records = [json.loads(line) for line in
                   log.read_text(encoding="utf-8").splitlines()]
        del records[1]["workspace"]
        log.write_text("".join(json.dumps(r) + "\n" for r in records),
                       encoding="utf-8")
        result = diagnose(MODEL, tmp_path, now=NOW)
        by_ws = result["traces"]["by_workspace"]
        assert by_ws["unknown"]["count"] == 2
        assert by_ws["unknown"]["low_count"] == 2
        patterns = {p["name"]: p for p in result["patterns"]}
        assert patterns["recon-drift"]["evidence"] == [
            "trace-nows", "trace-nofield"]


# ── Suite split ──────────────────────────────────────────────────

SUITE_PATH = (Path(__file__).resolve().parents[1]
              / "model_harness" / "evals" / "suites" / "flash_opt_suite.json")

CATEGORIES = ("seq", "doc", "recon", "plan")


class TestSuiteSplit:
    def test_load_suite_split_counts(self, tmp_path):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({"name": "s", "tasks": [
            {"id": "a", "query": "q", "max_steps": 2, "split": "visible"},
            {"id": "b", "query": "q", "max_steps": 2, "split": "heldout"},
            {"id": "c", "query": "q", "max_steps": 2, "split": "heldout"},
        ]}), encoding="utf-8")
        visible = load_suite_split(path, "visible")
        heldout = load_suite_split(path, "heldout")
        assert [t.id for t in visible.tasks] == ["a"]
        assert [t.id for t in heldout.tasks] == ["b", "c"]

    def test_unknown_split_rejected(self, tmp_path):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({"name": "s", "tasks": [
            {"id": "a", "query": "q", "max_steps": 2},
        ]}), encoding="utf-8")
        with pytest.raises(DatasetError):
            load_suite_split(path, "secret")

    def test_invalid_split_marker_rejected(self, tmp_path):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({"name": "s", "tasks": [
            {"id": "a", "query": "q", "max_steps": 2, "split": "hid den"},
        ]}), encoding="utf-8")
        with pytest.raises(DatasetError):
            load_suite(path)

    def test_unmarked_tasks_count_as_visible(self, tmp_path):
        path = tmp_path / "s.json"
        path.write_text(json.dumps({"name": "s", "tasks": [
            {"id": "a", "query": "q", "max_steps": 2},
        ]}), encoding="utf-8")
        assert len(load_suite_split(path, "visible").tasks) == 1
        assert len(load_suite_split(path, "heldout").tasks) == 0

    # ── The shipped suite itself ──────────────────────────────────

    def test_shipped_suite_loads_and_is_big_enough(self):
        suite = load_suite(SUITE_PATH)
        assert len(suite.tasks) >= 50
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

    def test_shipped_suite_both_splits_via_real_loader(self):
        visible = load_suite_split(SUITE_PATH, "visible")
        heldout = load_suite_split(SUITE_PATH, "heldout")
        assert len(visible.tasks) + len(heldout.tasks) == \
            len(load_suite(SUITE_PATH).tasks)
        assert all(t.split == "heldout" for t in heldout.tasks)

    def test_shipped_suite_uses_known_tools(self):
        known = {"read_file", "read_pdf", "write_file", "list_files",
                 "web_search", "execute_python", "ask_user"}
        suite = load_suite(SUITE_PATH)
        for t in suite.tasks:
            for tool in (t.expected_tool_set or []) + \
                    (t.expected_tool_sequence or []):
                assert tool in known, f"{t.id}: unknown tool {tool}"


# ── Workflow registration + pre-step ─────────────────────────────

def _engine(tmp_path) -> WorkflowSchedulerEngine:
    return WorkflowSchedulerEngine(
        WorkflowExecutor(), storage_path=str(tmp_path / "schedules"))


class TestProfileJob:
    def test_registration_shape(self, tmp_path):
        engine = _engine(tmp_path)
        register_profile_optimize_job(engine)
        wf = engine._workflows[WORKFLOW_ID]
        assert wf.name == "Profile optimize"
        assert len(wf.steps) == 1
        step = wf.steps[0]
        assert step.type.value == "agent"
        assert step.agent_type == "react"
        assert step.goal_template
        schedule = engine._schedules[DEFAULT_SCHEDULE_ID]
        assert schedule.workflow_id == WORKFLOW_ID
        # Manual handle only in Stage B — never fires on its own.
        assert schedule.enabled is False

    def test_registration_idempotent(self, tmp_path):
        engine = _engine(tmp_path)
        register_profile_optimize_job(engine)
        register_profile_optimize_job(engine)
        assert len(engine._workflows) == 1
        assert len(engine._schedules) == 1

    def test_prepare_run_vars_writes_diagnosis(self, tmp_path):
        _write_report(tmp_path, "20260811_100000", [
            _task("t-bad", passed=False, checks={"substrings": False})])
        out = prepare_run_vars(tmp_path, {"subject_model_id": MODEL})
        diag_path = Path(out["diagnosis_path"])
        assert diag_path.is_file()
        diagnosis = json.loads(diag_path.read_text(encoding="utf-8"))
        assert diagnosis["model_id"] == MODEL
        assert diagnosis["patterns"]
        assert out["subject_model_id"] == MODEL
        assert out["profile_path"].endswith(
            f"config\\model_profiles\\{MODEL}.json".replace("\\", os.sep))
        assert out["proposal_md_path"].endswith(".md")
        assert out["proposal_patch_path"].endswith(".patch.json")
        assert out["stamp"] in Path(out["proposal_md_path"]).name

    def test_prepare_run_vars_inlines_evidence(self, tmp_path):
        # The job agent cannot read either file (workspace-scoped tools),
        # so both documents are inlined into the goal vars.
        _write_report(tmp_path, "20260811_100000", [
            _task("t-bad", passed=False, checks={"substrings": False})])
        out = prepare_run_vars(tmp_path, {"subject_model_id": MODEL})
        inlined = json.loads(out["diagnosis_json"])
        assert inlined["model_id"] == MODEL
        assert inlined["patterns"]
        profile = json.loads(out["profile_json"])
        assert profile["model_id"] == MODEL  # shipped starter profile

    def test_prepare_run_vars_inlines_missing_profile(self, tmp_path):
        out = prepare_run_vars(tmp_path, {"subject_model_id": "no-such-model"})
        assert "no profile file" in out["profile_json"]

    def test_prepare_run_vars_defaults_subject(self, tmp_path):
        out = prepare_run_vars(tmp_path, None)
        assert out["subject_model_id"] == DEFAULT_SUBJECT_MODEL

    def test_dotted_model_id_not_mangled(self, tmp_path):
        # qwen3.8-max contains dots; with_suffix() would eat ".8-max".
        out = prepare_run_vars(tmp_path, {"subject_model_id": "qwen3.8-max"})
        assert out["proposal_md_path"].endswith("-qwen3.8-max.md")
        assert out["proposal_patch_path"].endswith("-qwen3.8-max.patch.json")

    def test_prompt_file_requirements(self):
        prompt = (Path(__file__).resolve().parents[1]
                  / "docs" / "plan" / "profile-optimize-prompt.md") \
            .read_text(encoding="utf-8")
        # Evidence discipline + held-out guard must be explicit.
        assert "NEVER invent evidence" in prompt
        assert "HELD-OUT" in prompt
        assert "OFF-LIMITS" in prompt
        # Template vars the pre-step provides must all be referenced.
        for var in ("diagnosis_path", "profile_path", "proposal_md_path",
                    "proposal_patch_path", "subject_model_id"):
            assert "{{ " + var + " }}" in prompt
