"""Regression tests for the profile-optimize proposal writer.

Root cause this guards: the job agent's file tools are workspace-scoped
to the *active workspace* (``active_workspace.json``), not this repo, so
agent ``write_file`` calls for ``docs/plan/profile-proposals/`` were
denied and runs "completed" with an empty proposals dir. The fix makes
the agent RETURN the proposal as marked output and a deterministic
post-step (``write_proposal_from_output``) persist it — fail-closed:
parse failures write an ``.error.md`` artifact instead of partial files.

Also covers the read-only artifact routes ``/api/profile-proposals`` and
``/api/profile-proposals/<name>``.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_profile_proposal_write.py -v
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web.routes import register_routes
from model_harness.workflow import profile_job
from model_harness.workflow.profile_job import (
    MD_BEGIN,
    MD_END,
    write_proposal_from_output,
)

STAMP = "20260812_120000"
MODEL = "deepseek-v4-flash"

PATCH = {"version": 2, "temperature": 0.2, "notes": "evidence: task-x"}

GOOD_OUTPUT = (
    "Some analysis prose first.\n\n"
    f"{MD_BEGIN}\n"
    "# Proposal\n\n"
    "Patterns: thrash on `task-x`.\n\n"
    "```json\n"
    + json.dumps(PATCH) + "\n"
    "```\n\n"
    "Rationale: lower temperature reduces drift.\n"
    f"{MD_END}\n"
    "Summary: 1 pattern, 1 field, better pass_rate.\n"
)


def _vars(tmp_path: Path) -> dict:
    base = tmp_path / f"{STAMP}-{MODEL}"
    return {
        "proposal_md_path": str(base.with_suffix(".md")),
        "proposal_patch_path": str(base.with_suffix(".patch.json")),
    }


def _paths(tmp_path: Path):
    base = tmp_path / f"{STAMP}-{MODEL}"
    return (
        base.with_suffix(".md"),
        base.with_suffix(".patch.json"),
        base.with_name(base.name + ".error.md"),
    )


class TestWriteProposalFromOutput:
    def test_marked_output_writes_both_files(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        out = write_proposal_from_output(_vars(tmp_path), GOOD_OUTPUT)
        assert out == patch
        assert md.is_file() and patch.is_file()
        assert json.loads(patch.read_text(encoding="utf-8")) == PATCH
        body = md.read_text(encoding="utf-8")
        assert "# Proposal" in body and "```json" in body
        assert MD_BEGIN not in body  # markers are stripped
        assert not err.exists()

    def test_missing_markers_fail_closed(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        out = write_proposal_from_output(_vars(tmp_path), "no markers here")
        assert out == err
        assert not md.exists() and not patch.exists()
        text = err.read_text(encoding="utf-8")
        assert "markers missing" in text and "no markers here" in text

    def test_unparseable_patch_json_fail_closed(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        bad = GOOD_OUTPUT.replace(json.dumps(PATCH), "{not json")
        out = write_proposal_from_output(_vars(tmp_path), bad)
        assert out == err
        assert not md.exists() and not patch.exists()
        assert "does not parse" in err.read_text(encoding="utf-8")

    def test_missing_json_fence_fail_closed(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        body_only = f"{MD_BEGIN}\n# Proposal, no fence\n{MD_END}\n"
        out = write_proposal_from_output(_vars(tmp_path), body_only)
        assert out == err
        assert not md.exists() and not patch.exists()

    def test_template_echo_before_real_proposal(self, tmp_path):
        # The full transcript can echo the goal template, which contains
        # a BEGIN/END example pair with NO real fence; the parser must
        # skip it and find the later, genuine proposal.
        md, patch, err = _paths(tmp_path)
        template_echo = (
            "goal text...\n"
            f"{MD_BEGIN}\n"
            "...the full proposal markdown, including the fenced\n"
            "```json patch block (exactly one)...\n"
            f"{MD_END}\n"
            "more transcript...\n"
        )
        out = write_proposal_from_output(
            _vars(tmp_path), template_echo + GOOD_OUTPUT)
        assert out == patch
        assert json.loads(patch.read_text(encoding="utf-8")) == PATCH
        assert not err.exists()

    def test_last_valid_pair_wins(self, tmp_path):
        # A broken draft pair followed by a valid one: the valid pair is
        # used even though the broken one parses as markdown first.
        md, patch, err = _paths(tmp_path)
        broken = (f"{MD_BEGIN}\n# draft\n```json\n{{oops\n```\n{MD_END}\n")
        out = write_proposal_from_output(
            _vars(tmp_path), broken + GOOD_OUTPUT)
        assert out == patch
        assert not err.exists()

    def test_existing_bundle_left_alone(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        md.write_text("agent-written\n", encoding="utf-8")
        patch.write_text("{}\n", encoding="utf-8")
        out = write_proposal_from_output(_vars(tmp_path), "whatever")
        assert out == patch
        assert patch.read_text(encoding="utf-8") == "{}\n"

    def test_success_clears_stale_error_artifact(self, tmp_path):
        md, patch, err = _paths(tmp_path)
        err.write_text("old failure\n", encoding="utf-8")
        write_proposal_from_output(_vars(tmp_path), GOOD_OUTPUT)
        assert patch.is_file() and not err.exists()

    def test_no_paths_is_noop(self, tmp_path):
        assert write_proposal_from_output({}, GOOD_OUTPUT) is None
        assert write_proposal_from_output(None, GOOD_OUTPUT) is None


class TestExecutorToWriterContract:
    """The trigger paths feed ``ctx.step_results['propose']['output']``
    into the writer — lock that contract with a fake agent framework."""

    @pytest.mark.asyncio
    async def test_agent_output_flows_to_proposal_files(self, tmp_path):
        from dataclasses import dataclass, field

        from model_harness.workflow.dtos import (
            WFStep,
            WFStepType,
            WorkflowDefinition5,
        )
        from model_harness.workflow.executor import WorkflowExecutor

        @dataclass
        class _Result:
            output: str
            steps: list = field(default_factory=list)

        class _Framework:
            def create_agent(self, agent_type="react", model_id=None):
                return object()

            async def run_agent(self, agent, goal):
                return _Result(output=GOOD_OUTPUT)

        executor = WorkflowExecutor(agent_framework=_Framework())
        wf = WorkflowDefinition5(
            id="profile-optimize",
            name="Profile optimize",
            steps=[WFStep(id="propose", type=WFStepType.AGENT,
                          goal_template="do it")],
        )
        ctx = await executor.execute(wf, initial_vars=_vars(tmp_path))
        step_out = ctx.step_results.get("propose", {})
        md, patch, err = _paths(tmp_path)
        out = write_proposal_from_output(_vars(tmp_path),
                                         step_out.get("output"))
        assert out == patch and patch.is_file() and md.is_file()
        assert not err.exists()


# ── Artifact routes ──────────────────────────────────────────────

@pytest.fixture
def client(tmp_path, monkeypatch):
    proposals = tmp_path / "proposals"
    proposals.mkdir()
    (proposals / f"{STAMP}-{MODEL}.md").write_text(
        "# Proposal\n", encoding="utf-8")
    (proposals / f"{STAMP}-{MODEL}.eval.json").write_text(
        '{"baseline": {}, "candidate": {}}\n', encoding="utf-8")
    (proposals / "notes.txt").write_text("not served\n", encoding="utf-8")
    from model_harness.web import routes_scheduler
    monkeypatch.setattr(routes_scheduler, "_PROPOSALS_DIR", proposals)

    app = Flask("test_profile_proposal_write")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app.test_client()


class TestProposalRoutes:
    def test_list_shows_only_md_and_json(self, client):
        res = client.get("/api/profile-proposals")
        assert res.status_code == 200
        names = [f["name"] for f in res.get_json()["files"]]
        assert f"{STAMP}-{MODEL}.md" in names
        assert f"{STAMP}-{MODEL}.eval.json" in names
        assert "notes.txt" not in names

    def test_fetch_md_200(self, client):
        res = client.get(f"/api/profile-proposals/{STAMP}-{MODEL}.md")
        assert res.status_code == 200
        assert res.get_json()["content"] == "# Proposal\n"

    def test_fetch_missing_404(self, client):
        res = client.get("/api/profile-proposals/20990101_000000-nope.md")
        assert res.status_code == 404

    def test_bad_suffix_rejected(self, client):
        assert client.get("/api/profile-proposals/notes.txt") \
            .status_code == 400

    def test_traversal_rejected(self, client):
        # ".." passes the char whitelist, so it needs the explicit guard.
        assert client.get("/api/profile-proposals/..secret.md") \
            .status_code == 400
        assert client.get("/api/profile-proposals/..%2F..%2F.env") \
            .status_code in (400, 404)


class TestProposalStatusHints:
    def test_status_evaluated_and_unevaluated(self, client, tmp_path):
        proposals = tmp_path / "proposals"
        (proposals / f"{STAMP}-{MODEL}.patch.json").write_text(
            "{}\n", encoding="utf-8")
        (proposals / "20260101_000000-other.patch.json").write_text(
            "{}\n", encoding="utf-8")
        data = client.get("/api/profile-proposals").get_json()
        by_name = {f["name"]: f for f in data["files"]}
        # sibling .eval.json exists for STAMP-MODEL (fixture), not the other
        assert by_name[f"{STAMP}-{MODEL}.patch.json"]["status"] == "evaluated"
        assert by_name["20260101_000000-other.patch.json"]["status"] == \
            "unevaluated"
        # non-patch artifacts carry no status
        assert "status" not in by_name[f"{STAMP}-{MODEL}.md"]

    def test_status_adopted_from_adoptions_log(self, client, tmp_path,
                                               monkeypatch):
        import types as _t
        from model_harness.web import routes_scheduler
        proposals = tmp_path / "proposals"
        patch_name = f"{STAMP}-{MODEL}.patch.json"
        (proposals / patch_name).write_text("{}\n", encoding="utf-8")
        data_dir = tmp_path / "data"
        log = data_dir / "profile_adoptions" / "adoptions.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"patch_file": patch_name}) + "\n",
                       encoding="utf-8")
        monkeypatch.setattr(routes_scheduler, "_scheduler", lambda:
            _t.SimpleNamespace(storage_path=str(data_dir / "schedules")))
        data = client.get("/api/profile-proposals").get_json()
        by_name = {f["name"]: f for f in data["files"]}
        assert by_name[patch_name]["status"] == "adopted"

    def test_error_only_eval_is_unevaluated(self, client, tmp_path):
        proposals = tmp_path / "proposals"
        (proposals / "20260202_000000-x.patch.json").write_text(
            "{}\n", encoding="utf-8")
        (proposals / "20260202_000000-x.eval.json").write_text(
            '{"error": "patch file missing"}\n', encoding="utf-8")
        data = client.get("/api/profile-proposals").get_json()
        by_name = {f["name"]: f for f in data["files"]}
        assert by_name["20260202_000000-x.patch.json"]["status"] == \
            "unevaluated"

    def test_verdict_reject_on_regression(self, client, tmp_path):
        proposals = tmp_path / "proposals"
        (proposals / "20260303_000000-y.patch.json").write_text(
            "{}\n", encoding="utf-8")
        (proposals / "20260303_000000-y.eval.json").write_text(
            json.dumps({
                "baseline": {"pass_rate": 0.7, "cost_per_success": 100},
                "candidate": {"pass_rate": 0.6, "cost_per_success": 120},
                "deltas": {"pass_rate": -0.1, "cost_per_success": 20},
            }) + "\n", encoding="utf-8")
        data = client.get("/api/profile-proposals").get_json()
        by_name = {f["name"]: f for f in data["files"]}
        entry = by_name["20260303_000000-y.patch.json"]
        assert entry["verdict"] == "reject"
        assert "regressed" in entry["verdict_reason"]
        assert entry["status"] == "evaluated"

    def test_verdict_adopt_and_loop_summary(self, client, tmp_path):
        (tmp_path / "proposals" / f"{STAMP}-{MODEL}.patch.json").write_text(
            "{}\n", encoding="utf-8")
        data = client.get("/api/profile-proposals").get_json()
        by_name = {f["name"]: f for f in data["files"]}
        entry = by_name[f"{STAMP}-{MODEL}.patch.json"]
        assert entry["verdict"] == "adopt"
        assert "loop" in data
        for e in data["loop"]:
            assert {"model", "profile_version", "recommendation"} <= set(e)


class TestDismissLimbo:
    def test_dismiss_and_reactivate(self, client, tmp_path, monkeypatch):
        import types as _t
        from model_harness.web import routes_scheduler
        proposals = tmp_path / "proposals"
        patch_name = f"{STAMP}-{MODEL}.patch.json"
        (proposals / patch_name).write_text("{}\n", encoding="utf-8")
        data_dir = tmp_path / "data"
        monkeypatch.setattr(routes_scheduler, "_scheduler", lambda:
            _t.SimpleNamespace(storage_path=str(data_dir / "schedules")))

        res = client.post(f"/api/profile-proposals/{patch_name}/dismiss",
                          json={"dismissed": True, "reason": "stale evidence"})
        assert res.get_json()["ok"] is True
        data = client.get("/api/profile-proposals").get_json()
        entry = {f["name"]: f for f in data["files"]}[patch_name]
        assert entry["status"] == "dismissed"
        assert entry["verdict"] == "dismissed"
        assert "stale evidence" in entry["verdict_reason"]

        # re-activate: back in the pending queue
        res = client.post(f"/api/profile-proposals/{patch_name}/dismiss",
                          json={"dismissed": False})
        assert res.get_json()["ok"] is True
        data = client.get("/api/profile-proposals").get_json()
        entry = {f["name"]: f for f in data["files"]}[patch_name]
        # the fixture ships a valid sibling eval.json -> back to evaluated
        assert entry["status"] == "evaluated"

    def test_dismiss_404s(self, client):
        res = client.post("/api/profile-proposals/nope.patch.json/dismiss",
                          json={"dismissed": True})
        assert res.status_code == 404
        res = client.post("/api/profile-proposals/..%2Fnope/dismiss",
                          json={"dismissed": True})
        assert res.status_code in (400, 404)


class TestEvaluateExistingPatch:
    def test_evaluate_202_and_thread_runs(self, client, tmp_path,
                                          monkeypatch):
        import threading as _th
        from model_harness.web import routes_scheduler
        proposals = tmp_path / "proposals"
        patch_name = f"{STAMP}-{MODEL}.patch.json"
        (proposals / patch_name).write_text("{}", encoding="utf-8")
        called = []

        def fake_evaluate(patch_path, subject, budget_usd, repetitions):
            called.append((patch_path.name, subject, budget_usd,
                           repetitions))
            return {}

        monkeypatch.setattr(
            "model_harness.evals.proposal_eval.evaluate_proposal",
            fake_evaluate)
        res = client.post(
            f"/api/profile-proposals/{patch_name}/evaluate",
            json={"budget_usd": 3.5, "repetitions": 2})
        assert res.status_code == 202
        body = res.get_json()
        assert body["subject_model_id"] == MODEL
        # wait for the daemon thread
        for _ in range(100):
            if called:
                break
            _th.Event().wait(0.05)
        assert called == [(patch_name, MODEL, 3.5, 2)]

        # duplicate while in flight -> 409
        routes_scheduler._EVALS_IN_FLIGHT.add(patch_name)
        res = client.post(
            f"/api/profile-proposals/{patch_name}/evaluate", json={})
        assert res.status_code == 409
        routes_scheduler._EVALS_IN_FLIGHT.discard(patch_name)

    def test_evaluate_404(self, client):
        res = client.post("/api/profile-proposals/nope.patch.json/evaluate",
                          json={})
        assert res.status_code == 404
