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
        "--output",
        choices=["text", "json"],
        default="text",
        help="Report format (default: text).",
    )
    return p.parse_args(argv)


async def _run_demo(args) -> object:
    from model_harness.evals.demo import run_demo

    return await run_demo(judge_enabled=args.judge, suite_path=args.suite)


async def _run_real(args) -> object:
    """Best-effort real-harness run; requires configured provider keys."""
    from model_harness.evals import (
        DEFAULT_SUITE_PATH,
        EvalRunner,
        RubricJudge,
        load_suite,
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

    suite = load_suite(args.suite or DEFAULT_SUITE_PATH)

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

    runner = EvalRunner(factory, judge=judge)
    return await runner.run_suite(suite)


def main(argv=None) -> int:
    args = _parse_args(argv)
    try:
        suite_result = asyncio.run(_run_demo(args) if args.demo else _run_real(args))
    except Exception as e:
        hint = "" if args.demo else " (hint: use --demo for a fully offline run)"
        print(f"eval run failed: {type(e).__name__}: {e}{hint}", file=sys.stderr)
        return 2

    from model_harness.evals import build_suite_report, render_text, report_to_json

    report = build_suite_report(suite_result)
    if args.output == "json":
        print(report_to_json(report))
    else:
        print(render_text(report))
    return 0 if report["passed_tasks"] == report["total_tasks"] else 1


if __name__ == "__main__":
    sys.exit(main())
