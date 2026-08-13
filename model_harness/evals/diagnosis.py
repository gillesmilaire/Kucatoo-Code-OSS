"""
Diagnosis aggregation for the model-profile optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md, Stage B).

``diagnose()`` combines the two evidence feeds the loop has:

  1. Eval reports — ``<data_dir>/eval_runs/<stamp>_<model>[_profilev<N>].json``
     written by ``evals/report.py save_eval_report()`` (Stage A). Failing
     expectations, thrash events and low judge scores are pulled from the
     per-task rows of ``build_suite_report()``.
  2. Production trace scores — ``<data_dir>/analysis_log.jsonl``, one JSON
     record per analysis ``{ts, kind, workspace, model, subject, metrics,
     scores:{quality,efficiency,process}, analysis_chars}`` (written by the
     web trace-analysis routes). Reading mirrors the aggregation logic of
     ``GET /api/analysis/log`` in ``web/routes_trace.py``, duplicated here
     on purpose: this module must stay importable without Flask.

Both feeds are filtered to a time window (default 30 days). A small rule
set then maps the aggregates to named patterns with evidence refs (task
ids for eval evidence, trace subjects for trace evidence) — this list is
the input the optimizer model receives in the ``profile-optimize``
workflow. Everything here is deterministic and offline-testable; no LLM
is involved in the diagnosis.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── Thresholds (initial, tunable) ────────────────────────────────
#: A trace-analysis score below this flags the record as low.
LOW_SCORE_THRESHOLD = 6
#: A judge rubric score (1-5 scale) at or below this flags the task.
LOW_JUDGE_THRESHOLD = 2
#: A task is "low efficiency" when it used more than this many steps.
HIGH_STEP_THRESHOLD = 10
#: Evidence count at which a pattern's severity becomes "high".
HIGH_SEVERITY_COUNT = 3

ANALYSIS_LOG_NAME = "analysis_log.jsonl"
EVAL_RUNS_DIR = "eval_runs"


# ── Readers (fail-open; a corrupt line/file never breaks a run) ──

def _read_analysis_records(data_dir: Path) -> list[dict]:
    """All records from ``<data_dir>/analysis_log.jsonl``, oldest first."""
    path = Path(data_dir) / ANALYSIS_LOG_NAME
    if not path.is_file():
        return []
    records = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        logger.warning("Could not read %s", path, exc_info=True)
        return []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            records.append(rec)
    return records


def _read_eval_reports(data_dir: Path, model_id: str) -> list[dict]:
    """Eval reports for ``model_id`` from ``<data_dir>/eval_runs/``.

    Filename match: ``<stamp>_<model_id>.json`` or
    ``<stamp>_<model_id>_profilev<N>.json`` (see save_eval_report()).
    """
    run_dir = Path(data_dir) / EVAL_RUNS_DIR
    if not run_dir.is_dir():
        return []
    reports = []
    for path in sorted(run_dir.glob(f"*_{model_id}.json")) + \
            sorted(run_dir.glob(f"*_{model_id}_profilev*.json")):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Skipping unreadable eval report %s", path)
            continue
        if isinstance(report, dict):
            report["_file"] = path.name
            report["_stamp"] = _parse_run_stamp(path.name)
            reports.append(report)
    return reports


def _parse_run_stamp(filename: str) -> Optional[datetime]:
    """Parse the leading ``%Y%m%d_%H%M%S`` stamp of an eval-run filename."""
    try:
        return datetime.strptime(filename[:15], "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def _parse_ts(value) -> Optional[datetime]:
    """Parse an analysis-log ``ts`` (local ISO string) tolerantly."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


# ── Aggregates ────────────────────────────────────────────────────

def _aggregate_eval(reports: list[dict]) -> dict:
    """Failure-oriented aggregate over the per-task rows of each report."""
    failing_checks: dict[str, list[str]] = {}   # check name -> task ids
    thrash_tasks: list[str] = []
    low_judge_tasks: list[str] = []
    low_efficiency_tasks: list[str] = []
    failed_tasks: list[str] = []
    for report in reports:
        for task in report.get("tasks") or []:
            tid = task.get("id") or "?"
            if not task.get("passed"):
                failed_tasks.append(tid)
            for check, ok in (task.get("checks") or {}).items():
                if ok is False:
                    failing_checks.setdefault(check, []).append(tid)
            if task.get("thrash"):
                thrash_tasks.append(tid)
            score = task.get("judge_score")
            if isinstance(score, (int, float)) and score <= LOW_JUDGE_THRESHOLD:
                low_judge_tasks.append(tid)
            steps = task.get("steps")
            if isinstance(steps, int) and steps > HIGH_STEP_THRESHOLD:
                low_efficiency_tasks.append(tid)
    return {
        "report_count": len(reports),
        "reports": [r["_file"] for r in reports],
        "failed_tasks": failed_tasks,
        "failing_checks": failing_checks,
        "thrash_tasks": thrash_tasks,
        "low_judge_tasks": low_judge_tasks,
        "low_efficiency_tasks": low_efficiency_tasks,
    }


def _subject_str(rec: dict) -> str:
    """Normalize an analysis-log ``subject`` to a display string.

    Trace analyses log a plain string; response/series analyses log a dict
    like ``{"prompt_sha1": ..., "trace_path": ...}`` — use the trace
    filename when present, else the prompt hash.
    """
    subj = rec.get("subject")
    if isinstance(subj, str):
        return subj or "?"
    if isinstance(subj, dict):
        trace_path = subj.get("trace_path")
        if isinstance(trace_path, str) and trace_path:
            return trace_path.replace("\\", "/").rsplit("/", 1)[-1]
        sha = subj.get("prompt_sha1")
        if isinstance(sha, str) and sha:
            return f"prompt:{sha}"
    return "?"


def _workspace_str(rec: dict) -> str:
    """Normalize an analysis-log ``workspace`` to a display name.

    May be a plain name or a path — use the basename when it is a path.
    Empty/missing yields "".
    """
    ws = rec.get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        return ""
    return ws.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _aggregate_traces(records: list[dict]) -> dict:
    """Score aggregate over analysis-log records, grouped by kind and by
    workspace (same mean math for both; workspaces additionally carry a
    low-record count)."""
    by_kind: dict[str, dict] = {}
    by_workspace: dict[str, dict] = {}
    low_records: list[dict] = []
    for rec in records:
        kind = str(rec.get("kind") or "unknown")
        workspace = _workspace_str(rec)
        kind_bucket = by_kind.setdefault(kind, {"count": 0, "_sums": {}})
        ws_bucket = by_workspace.setdefault(
            workspace or "unknown", {"count": 0, "_sums": {}, "_low": 0})
        for bucket in (kind_bucket, ws_bucket):
            bucket["count"] += 1
        scores = rec.get("scores") or {}
        low = []
        for name, value in scores.items():
            if not isinstance(value, (int, float)):
                continue
            for bucket in (kind_bucket, ws_bucket):
                sums = bucket["_sums"].setdefault(name, [0.0, 0])
                sums[0] += value
                sums[1] += 1
            if value < LOW_SCORE_THRESHOLD:
                low.append(name)
        if low:
            ws_bucket["_low"] += 1
            low_records.append({
                "subject": _subject_str(rec),
                "kind": kind,
                "workspace": workspace,
                "low_scores": low,
            })

    def _means(buckets: dict[str, dict]) -> dict:
        return {
            key: {
                "count": b["count"],
                "mean_scores": {
                    name: round(total / n, 2)
                    for name, (total, n) in b["_sums"].items() if n
                },
            }
            for key, b in buckets.items()
        }

    ws_means = _means(by_workspace)
    for key, b in by_workspace.items():
        ws_means[key]["low_count"] = b["_low"]
    return {
        "record_count": len(records),
        "by_kind": _means(by_kind),
        "by_workspace": ws_means,
        "low_records": low_records,
    }


# ── Pattern rules ─────────────────────────────────────────────────
# Each rule maps the aggregates to evidence refs (task ids / trace
# subjects); an empty evidence list means the pattern does not fire.
# Trace-subject refs are prefixed with the workspace basename when known
# — "[workspace] subject" — so the evidence shows where failures happen.

def _trace_ref(entry: dict) -> str:
    """Evidence ref for a low trace record: ``[workspace] subject`` when
    the workspace is known, else the bare subject."""
    ws = entry.get("workspace") or ""
    return f"[{ws}] {entry['subject']}" if ws else entry["subject"]


def _rule_premature_completion(ev: dict, tr: dict) -> list[str]:
    """Claimed done without the goods: failed substring checks in evals,
    or production traces scored low on quality."""
    refs = list(ev["failing_checks"].get("substrings") or [])
    refs += [_trace_ref(r) for r in tr["low_records"]
             if "quality" in r["low_scores"]]
    return refs


def _rule_recon_drift(ev: dict, tr: dict) -> list[str]:
    """Wandering recon: production traces scored low on process, or eval
    tasks that blew the step-efficiency bar."""
    refs = [_trace_ref(r) for r in tr["low_records"]
            if "process" in r["low_scores"]]
    refs += list(ev["low_efficiency_tasks"])
    return refs


def _rule_coverage_gap(ev: dict, tr: dict) -> list[str]:
    """Skipped work: eval tasks that missed required tools (the PDF /
    multi-file coverage regression) or traces scored low on efficiency."""
    refs = list(ev["failing_checks"].get("tool_set") or [])
    refs += list(ev["failing_checks"].get("tool_alternatives") or [])
    refs += list(ev["failing_checks"].get("tool_sequence") or [])
    refs += [_trace_ref(r) for r in tr["low_records"]
             if "efficiency" in r["low_scores"]]
    return refs


def _rule_thrash(ev: dict, tr: dict) -> list[str]:
    """Repeated identical tool calls detected by trajectory grading."""
    return list(ev["thrash_tasks"])


def _rule_low_judge_rubric(ev: dict, tr: dict) -> list[str]:
    """Tasks the LLM judge scored at or below the rubric floor."""
    return list(ev["low_judge_tasks"])


PATTERN_RULES = {
    "premature-completion": _rule_premature_completion,
    "recon-drift": _rule_recon_drift,
    "coverage-gap": _rule_coverage_gap,
    "thrash": _rule_thrash,
    "low-judge-rubric": _rule_low_judge_rubric,
}


def _severity(evidence_count: int) -> str:
    return "high" if evidence_count >= HIGH_SEVERITY_COUNT else "medium"


# ── Entry point ───────────────────────────────────────────────────

def diagnose(model_id: str, data_dir, window_days: int = 30,
             *, now: Optional[datetime] = None) -> dict:
    """Aggregate recent eval + trace evidence for ``model_id``.

    Args:
        model_id: subject model (e.g. "deepseek-v4-flash").
        data_dir: harness DATA_DIR (holds eval_runs/ and
            analysis_log.jsonl).
        window_days: only reports/records newer than now - window count.
        now: injectable clock for tests (defaults to datetime.now()).

    Returns:
        ``{"model_id", "window", "eval", "traces", "patterns"}`` where
        each pattern is ``{"name", "evidence": [refs], "severity"}``.
        Patterns with no evidence are omitted.
    """
    now = now or datetime.now()
    since = now - timedelta(days=window_days)

    reports = [r for r in _read_eval_reports(Path(data_dir), model_id)
               if r["_stamp"] is None or r["_stamp"] >= since]

    records = []
    for rec in _read_analysis_records(Path(data_dir)):
        if rec.get("model") != model_id:
            continue
        ts = _parse_ts(rec.get("ts"))
        if ts is not None and ts < since:
            continue
        records.append(rec)

    eval_agg = _aggregate_eval(reports)
    trace_agg = _aggregate_traces(records)

    patterns = []
    for name, rule in PATTERN_RULES.items():
        # de-dupe while preserving order
        evidence = list(dict.fromkeys(rule(eval_agg, trace_agg)))
        if evidence:
            patterns.append({
                "name": name,
                "evidence": evidence,
                "severity": _severity(len(evidence)),
            })

    return {
        "model_id": model_id,
        "window": {
            "days": window_days,
            "since": since.isoformat(timespec="seconds"),
        },
        "eval": eval_agg,
        "traces": trace_agg,
        "patterns": patterns,
    }
