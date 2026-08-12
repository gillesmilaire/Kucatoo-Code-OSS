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
import os
import sys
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
        default=False,
        help="Enable LLM-as-judge rubric grading (offline heuristic judge "
             "in --demo mode).",
    )
    p.add_argument(
        "--no-judge",
        dest="judge",
        action="store_false",
        help="Disable the judge even if tasks declare rubrics (default).",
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
    return p.parse_args(argv)


def _data_dir() -> Path:
    """DATA_DIR resolution matching the app (factory.py / web/app.py):
    DATA_DIR env, then HARNESS_DATA_DIR, then <project>/data."""
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (ROOT / "data")
    )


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

    return await run_demo(judge_enabled=args.judge, suite_path=args.suite,
                          split=args.split)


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
    harness = await create_agent_harness()
    framework = getattr(harness, "agent_framework", None)
    if framework is None:
        raise RuntimeError("agent_framework not wired on the harness")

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
    if args.judge:
        mesh = getattr(harness, "provider_mesh", None)
        if mesh is None:
            raise RuntimeError("provider_mesh not wired; cannot run the judge")
        judge = RubricJudge(_MeshJudgeShim(mesh, model_id))

    # ── Budget estimate + gate (optimization loop Stage A, §5) ──────
    from model_harness.core import profiles
    from model_harness.evals import budget

    effective_model = model_id or getattr(harness.config, "default_model", None)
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

    runner = EvalRunner(factory, judge=judge)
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
