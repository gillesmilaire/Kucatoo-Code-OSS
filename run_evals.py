#!/usr/bin/env python3
"""
CLI entry point for the agent evaluation harness.

Run from the project root:

    venv\\Scripts\\python.exe run_evals.py --demo                 # offline demo
    venv\\Scripts\\python.exe run_evals.py --demo --judge         # + offline judge
    venv\\Scripts\\python.exe run_evals.py --suite path/to/suite.json --output json

--demo runs the bundled suite (model_harness/evals/suites/demo_suite.json)
against real ReActAgents wired to scripted fakes — fully offline, no API
keys needed.

Without --demo the CLI builds a real agent harness (provider mesh, tools)
and needs configured provider API keys; set EVAL_MODEL_ID to pick the
model and EVAL_AGENT_TYPE (default "react") to pick the agent type.

Real runs are workspace-isolated: the agent harness gets a fresh per-run
workspace under <DATA_DIR>/eval_workspace/<stamp>_<rand>/ (seeded with the
read-task fixtures from model_harness/evals/fixtures, the app-build fixture
projects under fixtures/projects/, plus a live copy of docs/wiki and one
docs/explore PDF), so agent file tools never write into
the repo root or the user's active workspace, and artifacts stay
inspectable after the run.

Real runs default to rubric judging ON for tasks that declare a rubric
(--no-judge to disable; --demo stays opt-in via --judge). EVAL_JUDGE_MODEL
picks the judge model; the default is deepseek-v4-flash when configured
(cheapest preset), else the harness default model — which may be the
subject itself (self-judging is acceptable for v1; noted on stderr). A
judge that cannot run (no API key, mesh missing, provider errors) degrades
gracefully: the report's judge_mean stays null with a stderr warning and
the run completes.

SkillDAG prompt enrichment (normally web-layer only, but the agent loop
also honors it via BaseAgent._think) is gated for evals by EVAL_SKILLDAG:
set EVAL_SKILLDAG=1 to run the enrichment arm; otherwise enrichment is
forced OFF for the run so the control arm stays clean even when the
ambient env or .env enables SkillDAG.

Exit code: 0 when every task passes, 1 otherwise (CI-gate friendly).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Ensure the project root is on sys.path so ``import model_harness`` works
# regardless of the current working directory (same pattern as run_webapp.py).
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Load provider keys / settings from the repo .env (same pattern as the web
# layer). The SkillDAG gate below runs afterwards, so EVAL_SKILLDAG always
# has the final say on SKILLDAG_ENABLED for the run.
from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

_TRUE_VALUES = ("1", "true", "yes", "on")


def _apply_skilldag_gate() -> bool:
    """Gate SkillDAG prompt enrichment for eval runs via EVAL_SKILLDAG.

    The agent loop enriches the system prompt whenever the SkillDAG config
    resolves to enabled (see BaseAgent._think and model_harness.skilldag).
    For evals the toggle is made explicit and deterministic: enrichment
    runs only when EVAL_SKILLDAG is truthy; otherwise SKILLDAG_ENABLED is
    forced off so the control arm stays clean even when the ambient env or
    .env enables SkillDAG.

    Returns True when enrichment is enabled for this run.
    """
    enabled = os.environ.get("EVAL_SKILLDAG", "").strip().lower() in _TRUE_VALUES
    os.environ["SKILLDAG_ENABLED"] = "true" if enabled else "false"
    return enabled


class _MeshJudgeShim:
    """Adapt the provider mesh's query_complete to the judge's chat_complete."""

    def __init__(self, mesh, model_id=None):
        self._mesh = mesh
        self._model_id = model_id

    async def chat_complete(self, messages=None, **kwargs):
        prompt = "\n\n".join(
            f"{m.get('role', 'user').upper()}:\n{m.get('content', '')}"
            for m in (messages or [])
        )
        resp = await self._mesh.query_complete(prompt, model_id=self._model_id)
        return {"content": resp.message.content}


def _parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run agent evaluation suites (golden tasks, trajectory "
                    "grading, optional LLM-as-judge).",
    )
    p.add_argument(
        "--suite",
        default=None,
        help="Path to a golden suite JSON file "
             "(default: the bundled demo suite).",
    )
    p.add_argument(
        "--demo",
        action="store_true",
        help="Run fully offline against scripted fake agents/tools.",
    )
    p.add_argument(
        "--judge",
        dest="judge",
        action="store_true",
        default=None,
        help="Enable LLM-as-judge rubric grading (offline heuristic judge "
             "in --demo mode). Default: ON for real runs when tasks declare "
             "rubrics, OFF for --demo.",
    )
    p.add_argument(
        "--no-judge",
        dest="judge",
        action="store_false",
        help="Disable the judge even if tasks declare rubrics.",
    )
    p.add_argument(
        "--split",
        choices=["visible", "heldout", "all"],
        default="all",
        help="Run only one suite split (optimization loop: visible for "
             "proposal evals, heldout for the adoption gate; default: all).",
    )
    p.add_argument(
        "--output",
        choices=["text", "json"],
        default="text",
        help="Report format (default: text).",
    )
    p.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="Refuse to run when the estimated cost exceeds this budget "
             "(default: no gate). Real (non-demo) runs only.",
    )
    p.add_argument(
        "--progress-file",
        default=None,
        help="Overwrite this file with a small progress JSON after every "
             "task ({completed, total, passed, last_task, last_passed, ts}). "
             "The Jobs page reads it to show live task counts on the "
             "run spinner. Best-effort: write failures never fail the run.",
    )
    return p.parse_args(argv)


def _data_dir() -> Path:
    """DATA_DIR resolution matching the app (factory.py / web/app.py):
    DATA_DIR env, then HARNESS_DATA_DIR, then <project>/data."""
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (ROOT / "data")
    )


# Authored fixtures seeded into every real-run workspace (pie notes,
# fibonacci.py) — the paths the suite tasks name.
EVAL_FIXTURES_DIR = ROOT / "model_harness" / "evals" / "fixtures"

#: Default judge model: the cheapest preset in DEFAULT_PROVIDERS.
DEFAULT_JUDGE_MODEL = "deepseek-v4-flash"


def _seed_eval_workspace(ws: Path) -> None:
    """Copy the read-task fixtures into a fresh eval workspace.

    Tool reads are workspace-scoped (resolve_path rejects paths outside the
    root), so without seeding every read task in the suites would fail with
    "file not found" once the workspace moved off the repo root.
    """
    import shutil

    if EVAL_FIXTURES_DIR.is_dir():
        for item in sorted(EVAL_FIXTURES_DIR.iterdir()):
            if item.is_file():
                shutil.copy2(item, ws / item.name)
    # app-build suite fixture projects (small self-contained apps/scripts
    # with seeded bugs) — copied as projects/<name>/ so the suite tasks can
    # reference stable workspace paths.
    projects_src = EVAL_FIXTURES_DIR / "projects"
    if projects_src.is_dir():
        shutil.copytree(projects_src, ws / "projects", dirs_exist_ok=True)
    # recon-* tasks consult the project wiki — copied live (not snapshotted
    # into fixtures/) so wiki-first answers track the real docs.
    wiki_src = ROOT / "docs" / "wiki"
    if wiki_src.is_dir():
        shutil.copytree(wiki_src, ws / "docs" / "wiki", dirs_exist_ok=True)
    # doc-pdf-* tasks expect one PDF in the workspace; take the first
    # explore PDF (live copy, so page counts track the repo).
    pdfs = sorted((ROOT / "docs" / "explore").glob("*.pdf"))
    if pdfs:
        shutil.copy2(pdfs[0], ws / pdfs[0].name)


def _make_eval_workspace() -> Path:
    """Create a per-run isolated workspace under DATA_DIR.

    ``<DATA_DIR>/eval_workspace/<stamp>_<rand>/`` — under DATA_DIR (not the
    system temp dir) so agent-produced artifacts stay inspectable after the
    run. Passed to create_agent_harness as the explicit workspace_root,
    which wins over active_workspace.json / WORKSPACE_DIR / the default.
    """
    import tempfile
    import time

    parent = _data_dir() / "eval_workspace"
    parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    ws = Path(tempfile.mkdtemp(prefix=f"{stamp}_", dir=parent))
    _seed_eval_workspace(ws)
    return ws


def _resolve_judge_model(harness, subject_model_id=None):
    """Pick the judge model: EVAL_JUDGE_MODEL > cheap preset > harness default.

    The preset default (deepseek-v4-flash) may coincide with the subject
    model — self-judging is accepted for v1 and noted on stderr by the
    caller.
    """
    env = os.environ.get("EVAL_JUDGE_MODEL")
    if env:
        return env
    configured = {p.model_id for p in getattr(harness.config, "providers", [])}
    if DEFAULT_JUDGE_MODEL in configured:
        return DEFAULT_JUDGE_MODEL
    return getattr(harness.config, "default_model", None) or subject_model_id


def _judge_unavailable_reason(harness, judge_model):
    """Preflight the judge model; return a warning string when unusable.

    Checks env var NAMES from the provider config only — never key values.
    """
    if not judge_model:
        return "no judge model resolved (set EVAL_JUDGE_MODEL)"
    cfg = next((p for p in getattr(harness.config, "providers", [])
                if p.model_id == judge_model), None)
    if cfg is None:
        return f"no provider config for judge model '{judge_model}'"
    key_envs = [k for k in (getattr(cfg, "api_key_env", None),
                            getattr(cfg, "api_key_env_fallback", None)) if k]
    if key_envs and not any(os.environ.get(k) for k in key_envs):
        return (f"no API key configured for judge model '{judge_model}' "
                f"(looked for env vars: {', '.join(key_envs)})")
    return None


def _seed_from_suite(suite) -> dict:
    """Cold-start seeds for the budget estimator from suite caps."""
    token_caps = [t.max_tokens for t in suite.tasks if t.max_tokens]
    step_caps = [t.max_steps for t in suite.tasks if t.max_steps]
    seeds: dict = {}
    if token_caps:
        seeds["seed_tokens_per_task"] = sum(token_caps) / len(token_caps)
    if step_caps:
        # ~2k tokens per allowed step when no token cap is declared.
        seeds.setdefault(
            "seed_tokens_per_task", sum(step_caps) / len(step_caps) * 2000
        )
        seeds["seed_seconds_per_task"] = sum(step_caps) / len(step_caps) * 10
    return seeds


def _format_estimate(est: dict, model_id: str) -> str:
    """One-line budget estimate for the CLI ("est. ~1.8M tokens, ...")."""
    from model_harness.evals import budget

    tokens = est["tokens"]
    if tokens >= 1_000_000:
        tokens_s = f"~{tokens / 1_000_000:.1f}M tokens"
    else:
        tokens_s = f"~{tokens / 1_000:.0f}K tokens"
    minutes = est["seconds"] / 60
    time_s = f"~{minutes:.0f} min" if minutes >= 1 else f"~{est['seconds']:.0f} s"
    if est["calibrated"]:
        report = budget.calibration_report(model_id)
        mean = report["mean_ratio"]
        deviation = abs(mean - 1.0) * 100 if mean is not None else None
        cal_s = (
            f"calibrated ±{deviation:.0f}%"
            if deviation is not None
            else f"calibrated ({est['observations']} obs)"
        )
    else:
        cal_s = "uncalibrated (cold start)"
    return f"est. {tokens_s}, ~${est['cost_usd']:.2f}, {time_s}, {cal_s}"


async def _run_demo(args) -> object:
    from model_harness.evals.demo import run_demo

    return await run_demo(judge_enabled=bool(args.judge), suite_path=args.suite,
                          split=args.split)


def _write_progress(path: Path, completed: int, total: int,
                    passed: int, result) -> None:
    """Atomically overwrite the progress JSON for the Jobs page spinner.

    Write-then-rename so a concurrent reader (/api/eval/runs polling every
    10s) never sees a half-written file. Best-effort: an OSError is
    reported once to stderr and never propagates into the run.
    """
    payload = {
        "completed": completed,
        "total": total,
        "passed": passed,
        "last_task": result.task_id,
        "last_passed": bool(result.passed),
        "ts": time.time(),
    }
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        print(f"progress file write failed: {exc}", file=sys.stderr)


def _make_task_reporter(args):
    """Build the EvalRunner on_task_done callback: one stderr line per
    task (live progress for terminal runs and the run log) plus the
    progress-file overwrite when --progress-file was given."""
    progress_path = Path(args.progress_file) if args.progress_file else None
    tally = {"passed": 0}

    def on_task_done(completed: int, total: int, result) -> None:
        if result.passed:
            tally["passed"] += 1
        verdict = "pass" if result.passed else "FAIL"
        print(
            f"[{completed}/{total}] {result.task_id} — {verdict} "
            f"({result.steps_used} steps, {result.tokens_used:,} tokens)",
            file=sys.stderr,
        )
        if progress_path is not None:
            _write_progress(progress_path, completed, total,
                            tally["passed"], result)

    return on_task_done


async def _run_real(args) -> object:
    """Best-effort real-harness run; requires configured provider keys."""
    from model_harness.evals import (
        DEFAULT_SUITE_PATH,
        EvalRunner,
        RubricJudge,
        load_suite,
        load_suite_split,
    )
    from model_harness.factory import create_agent_harness

    model_id = os.environ.get("EVAL_MODEL_ID")
    agent_type = os.environ.get("EVAL_AGENT_TYPE", "react")
    skilldag_enabled = _apply_skilldag_gate()

    # Workspace isolation: give the run its own seeded workspace under
    # DATA_DIR. The explicit workspace_root arg outranks the persisted
    # active workspace / WORKSPACE_DIR, so agent writes can no longer land
    # in the repo root (which the active workspace often points at).
    workspace = _make_eval_workspace()
    print(f"eval workspace: {workspace}", file=sys.stderr)
    harness = await create_agent_harness(workspace_root=workspace)
    framework = getattr(harness, "agent_framework", None)
    if framework is None:
        raise RuntimeError("agent_framework not wired on the harness")
    effective_model = model_id or getattr(harness.config, "default_model", None)

    def factory(example):
        return framework.create_agent(
            agent_type,
            model_id=model_id,
            max_steps=example.max_steps or 10,
            # Headless runs have no user to confirm write/execute tools;
            # auto-confirm them so such tasks can actually run.
            auto_confirm_tools=True,
        )

    suite_path = args.suite or DEFAULT_SUITE_PATH
    suite = (load_suite(suite_path) if args.split == "all"
             else load_suite_split(suite_path, args.split))

    if skilldag_enabled:
        # Report the enrichment overhead (chars of SkillDAG context that
        # will be prepended per task) before the run.
        from model_harness.skilldag import enrich_with_skilldag

        for example in suite.tasks:
            block = enrich_with_skilldag(example.query)
            print(
                f"skilldag enrichment: {example.id}: "
                f"{len(block)} chars injected",
                file=sys.stderr,
            )
    else:
        print("skilldag enrichment: OFF (control arm)", file=sys.stderr)

    judge = None
    # Real runs default to judge ON when any task declares a rubric;
    # --judge/--no-judge override either way. A judge that cannot run
    # degrades to judge_mean=null with a stderr warning — never a crash.
    judge_on = args.judge if args.judge is not None else True
    rubric_tasks = [t for t in suite.tasks if t.rubric]
    if not judge_on:
        print("judge: disabled (--no-judge)", file=sys.stderr)
    elif not rubric_tasks:
        print("judge: no tasks declare rubrics; judge skipped", file=sys.stderr)
    else:
        mesh = getattr(harness, "provider_mesh", None)
        judge_model = _resolve_judge_model(harness, model_id)
        unavailable = ("provider_mesh not wired" if mesh is None
                       else _judge_unavailable_reason(harness, judge_model))
        if unavailable:
            print(f"judge: {unavailable} — judge disabled "
                  f"(judge_mean will be null)", file=sys.stderr)
        else:
            judge = RubricJudge(_MeshJudgeShim(mesh, judge_model))
            self_note = (" (same as subject — self-judging, v1 default)"
                         if judge_model == effective_model else "")
            print(f"judge: rubric grading via {judge_model}{self_note} "
                  f"for {len(rubric_tasks)} rubric task(s)", file=sys.stderr)

    # ── Budget estimate + gate (optimization loop Stage A, §5) ──────
    from model_harness.core import profiles
    from model_harness.evals import budget

    task_kind = f"suite:{suite.name}"
    n_tasks = len(suite.tasks)
    cost_rates = next(
        (p for p in getattr(harness.config, "providers", [])
         if p.model_id == effective_model),
        None,
    )
    estimate = budget.estimate_run(
        effective_model, task_kind, n_tasks,
        cost_per_1k_input=getattr(cost_rates, "cost_per_1k_input", None),
        cost_per_1k_output=getattr(cost_rates, "cost_per_1k_output", None),
        **_seed_from_suite(suite),
    )
    print(f"budget: {_format_estimate(estimate, effective_model)}", file=sys.stderr)
    if args.budget_usd is not None and estimate["cost_usd"] > args.budget_usd:
        print(
            f"budget gate: estimated cost ${estimate['cost_usd']:.2f} exceeds "
            f"--budget-usd ${args.budget_usd:.2f}; refusing to run",
            file=sys.stderr,
        )
        return None

    runner = EvalRunner(factory, judge=judge,
                        on_task_done=_make_task_reporter(args))
    suite_result = await runner.run_suite(suite)

    # Record actuals so the estimator converges on reality.
    totals = {
        "tokens": sum(t.tokens_used for t in suite_result.task_results),
        "steps": sum(t.steps_used for t in suite_result.task_results),
    }
    budget.record_run(
        effective_model, task_kind, n_tasks,
        total_tokens=totals["tokens"],
        total_steps=totals["steps"],
        seconds=suite_result.wall_time_sec,
        estimated_tokens=estimate["tokens"],
    )

    meta = {
        "model_id": effective_model,
        "profile_version": profiles.get_version(effective_model),
    }
    return suite_result, meta


def main(argv=None) -> int:
    args = _parse_args(argv)
    try:
        outcome = asyncio.run(_run_demo(args) if args.demo else _run_real(args))
    except Exception as e:
        hint = "" if args.demo else " (hint: use --demo for a fully offline run)"
        print(f"eval run failed: {type(e).__name__}: {e}{hint}", file=sys.stderr)
        return 2

    if outcome is None:
        # Budget gate refused the run (message already printed).
        return 2

    # Real runs return (suite_result, run meta); demo runs return the bare
    # SuiteResult and are never persisted.
    meta = None
    if isinstance(outcome, tuple):
        suite_result, meta = outcome
    else:
        suite_result = outcome

    from model_harness.evals import build_suite_report, render_text, report_to_json

    report = build_suite_report(suite_result)
    if meta is not None:
        from model_harness.evals import save_eval_report

        saved = save_eval_report(
            report,
            meta["model_id"],
            _data_dir(),
            profile_version=meta["profile_version"],
        )
        print(f"eval run saved: {saved}", file=sys.stderr)
    if args.output == "json":
        print(report_to_json(report))
    else:
        print(render_text(report))
    return 0 if report["passed_tasks"] == report["total_tasks"] else 1


if __name__ == "__main__":
    sys.exit(main())
