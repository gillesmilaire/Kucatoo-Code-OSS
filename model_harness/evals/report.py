"""
Suite-level reporting for the eval harness.

build_suite_report() aggregates a SuiteResult into a JSON-friendly
dict: pass rate, per-expectation breakdown, trajectory stats, and
cost-per-success (tokens are used as the cost proxy — they are what the
offline runner can measure; multiply by the model's per-1k rates from
ProviderConfig for dollars).

render_text() produces a compact human-readable summary for the CLI.
"""

from __future__ import annotations

import json

from model_harness.evals.dtos import SuiteResult
from model_harness.evals.trajectory import suite_trajectory_stats


def build_suite_report(suite_result: SuiteResult) -> dict:
    """Aggregate a SuiteResult into the suite-level report dict."""
    tasks = suite_result.task_results
    total = len(tasks)
    passed = sum(1 for t in tasks if t.passed)

    # Per-expectation breakdown across the tasks that declared each one.
    breakdown: dict[str, dict] = {}
    for t in tasks:
        for name, ok in t.checks.items():
            entry = breakdown.setdefault(name, {"checked": 0, "passed": 0})
            entry["checked"] += 1
            entry["passed"] += int(ok)
    for entry in breakdown.values():
        entry["rate"] = (
            round(entry["passed"] / entry["checked"], 4) if entry["checked"] else None
        )

    total_tokens = sum(t.tokens_used for t in tasks)
    total_steps = sum(t.steps_used for t in tasks)

    judged = [t.judge for t in tasks if t.judge is not None]
    scored = [j.score for j in judged if j.score is not None]
    judge_summary = {
        "graded": len(judged),
        "parse_failures": sum(1 for j in judged if not j.parse_ok),
        "mean_score": round(sum(scored) / len(scored), 3) if scored else None,
    }

    return {
        "suite_name": suite_result.suite_name,
        "suite_version": suite_result.suite_version,
        "total_tasks": total,
        "passed_tasks": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "per_expectation": breakdown,
        "trajectory": suite_trajectory_stats([t.trajectory for t in tasks]),
        "totals": {
            "tokens": total_tokens,
            "steps": total_steps,
            "wall_time_sec": round(suite_result.wall_time_sec, 4),
        },
        # Cost-per-success: tokens spent per passing task. None when
        # nothing passed (cost is unbounded for zero successes).
        "cost_per_success": {
            "metric": "tokens",
            "tokens_per_pass": round(total_tokens / passed, 2) if passed else None,
            "total_tokens": total_tokens,
        },
        "judge": judge_summary,
        "tasks": [
            {
                "id": t.task_id,
                "passed": t.passed,
                "checks": dict(t.checks),
                "steps": t.steps_used,
                "tokens": t.tokens_used,
                "wall_time_sec": round(t.wall_time_sec, 4),
                "thrash": t.trajectory.thrash_detected,
                "judge_score": t.judge.score if t.judge else None,
                "error": t.error,
            }
            for t in tasks
        ],
    }


def report_to_json(report: dict, indent: int = 2) -> str:
    return json.dumps(report, indent=indent, ensure_ascii=False)


def save_eval_report(
    report: dict,
    model_id: str,
    data_dir,
    *,
    profile_version=None,
) -> "Path":
    """Persist a suite report under ``<data_dir>/eval_runs/``.

    Filename: ``<UTCstamp>_<model_id>[_profilev<N>].json`` — the profile
    segment is included only when the model had a versioned profile loaded
    (Stage A of the optimization loop; gives the A/B diff trail the loop
    needs). Returns the written path.
    """
    import time
    from pathlib import Path

    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    suffix = f"_profilev{profile_version}" if profile_version is not None else ""
    out_dir = Path(data_dir) / "eval_runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{stamp}_{model_id}{suffix}.json"
    path.write_text(report_to_json(report), encoding="utf-8")
    return path


def render_text(report: dict) -> str:
    """Human-readable suite summary for terminal output."""
    lines = [
        f"Eval suite: {report['suite_name']} (v{report['suite_version']})",
        f"Pass rate:  {report['passed_tasks']}/{report['total_tasks']}"
        f" ({report['pass_rate'] * 100:.1f}%)",
        "",
        "Per-expectation breakdown:",
    ]
    for name, entry in sorted(report["per_expectation"].items()):
        rate = entry["rate"]
        rate_str = f"{rate * 100:.0f}%" if rate is not None else "n/a"
        lines.append(
            f"  {name:<16} {entry['passed']}/{entry['checked']} ({rate_str})"
        )

    traj = report["trajectory"]
    eff = traj.get("mean_efficiency")
    lines += [
        "",
        "Trajectory:",
        f"  tool calls:       {traj['total_tool_calls']}",
        f"  thrash tasks:     {traj['thrash_tasks']}"
        f" ({traj['thrash_rate'] * 100:.0f}%)",
        f"  mean efficiency:  {eff if eff is not None else 'n/a'}",
        "",
        "Cost per success:",
        f"  total tokens:     {report['cost_per_success']['total_tokens']}",
        f"  tokens per pass:  {report['cost_per_success']['tokens_per_pass'] or 'n/a (no passes)'}",
    ]

    judge = report["judge"]
    if judge["graded"]:
        lines += [
            "",
            "Judge:",
            f"  graded:           {judge['graded']}",
            f"  mean score:       {judge['mean_score']}",
            f"  parse failures:   {judge['parse_failures']}",
        ]

    lines += ["", "Tasks:"]
    for t in report["tasks"]:
        mark = "PASS" if t["passed"] else "FAIL"
        detail = f"steps={t['steps']} tokens={t['tokens']}"
        if t["judge_score"] is not None:
            detail += f" judge={t['judge_score']}/5"
        if t["thrash"]:
            detail += " THRASH"
        if t["error"]:
            detail += f" error={t['error']}"
        failed = [k for k, v in t["checks"].items() if not v]
        if failed:
            detail += f" failed_checks={','.join(failed)}"
        lines.append(f"  [{mark}] {t['id']:<24} {detail}")
    return "\n".join(lines)
