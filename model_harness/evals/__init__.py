"""
Agent Evaluation Harness — golden datasets, trajectory grading,
LLM-as-judge, and suite reporting for the Model Harness agents.

Offline-first: the runner depends only on an injected agent factory and
an optional injected judge adapter, so everything is testable without
network or API keys (see model_harness.evals.demo and tests/test_evals.py).

Public API::

    from model_harness.evals import (
        GoldenExample, GoldenSuite,
        load_suite, load_suite_from_dict, DEFAULT_SUITE_PATH,
        EvalRunner,
        grade_trajectory, detect_thrash, suite_trajectory_stats,
        RubricJudge, parse_judge_response, IJudgeAdapter,
        build_suite_report, render_text, report_to_json,
        TaskResult, SuiteResult, TrajectoryGrade, ToolCallRecord, JudgeResult,
    )

    suite = load_suite("path/to/suite.json")
    runner = EvalRunner(agent_factory, judge=RubricJudge(adapter))
    result = await runner.run_suite(suite)
    print(render_text(build_suite_report(result)))
"""

# ── DTOs / errors ─────────────────────────────────────────────────
from model_harness.evals.dtos import (
    AgentRunError,
    DatasetError,
    DatasetNotFoundError,
    EvalError,
    GoldenExample,
    GoldenSuite,
    JudgeResult,
    SuiteResult,
    TaskResult,
    ToolCallRecord,
    TrajectoryGrade,
)

# ── Dataset ───────────────────────────────────────────────────────
from model_harness.evals.dataset import (
    DEFAULT_SUITE_PATH,
    SUITES_DIR,
    load_suite,
    load_suite_from_dict,
    load_suite_split,
)

# ── Runner ────────────────────────────────────────────────────────
from model_harness.evals.runner import AgentFactory, EvalRunner

# ── Trajectory ────────────────────────────────────────────────────
from model_harness.evals.trajectory import (
    detect_thrash,
    grade_trajectory,
    make_record,
    suite_trajectory_stats,
)

# ── Judge ─────────────────────────────────────────────────────────
from model_harness.evals.judge import (
    IJudgeAdapter,
    RubricJudge,
    parse_judge_response,
)

# ── Report ────────────────────────────────────────────────────────
from model_harness.evals.report import (
    build_suite_report,
    render_text,
    report_to_json,
    save_eval_report,
)

__all__ = [
    # DTOs
    "GoldenExample",
    "GoldenSuite",
    "ToolCallRecord",
    "TrajectoryGrade",
    "JudgeResult",
    "TaskResult",
    "SuiteResult",
    # Errors
    "EvalError",
    "DatasetError",
    "DatasetNotFoundError",
    "AgentRunError",
    # Dataset
    "load_suite",
    "load_suite_from_dict",
    "load_suite_split",
    "DEFAULT_SUITE_PATH",
    "SUITES_DIR",
    # Runner
    "EvalRunner",
    "AgentFactory",
    # Trajectory
    "grade_trajectory",
    "detect_thrash",
    "make_record",
    "suite_trajectory_stats",
    # Judge
    "RubricJudge",
    "IJudgeAdapter",
    "parse_judge_response",
    # Report
    "build_suite_report",
    "render_text",
    "report_to_json",
    "save_eval_report",
]
