"""Offline tests for plan-file persistence (_write_plan_file, agent_runs).

2026-09-04: a live Plan-mode run crashed with `NameError: _PLAN_FILE_RE is
not defined` — the regex had been orphaned in query_gates.py when
_write_plan_file moved to agent_runs.py, and no test covered it. These tests
pin the behavior (and the Plan-N numbering) down, the fix-2/fix-3 helpers
(the agent's own docs/plan write suppresses the auto-persist, and the
fallback text is cleaned of final-answer narration), and the fix-4/fix-5
helpers (the fallback self-labels as an unverified transcript and corrects
claims about docs/plan files that were never actually written; the streamed
answer gets the same correction; fabricated "[TOOL RESULT]" narration in
thoughts triggers a corrective nudge).
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import agent_runs


@pytest.fixture(autouse=True)
def _restore_workspace_root():
    old = ported_common.WORKSPACE_ROOT
    yield
    ported_common.set_workspace_root(old)


class TestWritePlanFile:
    def test_first_plan_is_plan_0(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        name = agent_runs._write_plan_file("# A plan")
        assert name == "Plan-0.md"
        assert (tmp_path / "Plan-0.md").read_text(encoding="utf-8") == "# A plan"

    def test_numbering_continues_after_highest(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "Plan-2.md").write_text("old", encoding="utf-8")
        (tmp_path / "Plan-0.md").write_text("old", encoding="utf-8")
        # Not a plan file — must be ignored by the numbering scan.
        (tmp_path / "README.md").write_text("readme", encoding="utf-8")
        name = agent_runs._write_plan_file("next")
        assert name == "Plan-3.md"

    def test_errors_fail_open(self, tmp_path, monkeypatch):
        ported_common.set_workspace_root(tmp_path)
        import model_harness.web.agent_runs as ar

        monkeypatch.setattr(ar.logger, "warning", lambda *a, **k: None)
        monkeypatch.setattr(ar, "_PLAN_FILE_RE", None)
        monkeypatch.setattr(
            "model_harness.tools.ported.common.get_workspace_root",
            lambda: (_ for _ in ()).throw(OSError("disk gone")),
        )
        # get_workspace_root raises -> fail-open None (no exception leaks).
        assert ar._write_plan_file("x") is None


class TestCleanPlanFallback:
    def test_plain_summary_unchanged(self):
        text = "## Plan\n1. Add a server\n2. Test it"
        assert agent_runs._clean_plan_fallback(text) == text

    def test_final_answer_wrapper_stripped(self):
        text = (
            "Some internal narration before the summary.\n"
            "**FINAL_ANSWER:**\n\n"
            "## Summary\nThe plan is to add a health server.\n\n"
            "Next time: Plan the changes needed to add a health check "
            "endpoint, save the plan as a markdown document."
        )
        cleaned = agent_runs._clean_plan_fallback(text)
        assert cleaned.startswith("## Summary")
        assert "internal narration" not in cleaned
        assert "Next time:" not in cleaned

    def test_plain_final_answer_marker(self):
        text = "FINAL_ANSWER:\nThe summary body."
        assert agent_runs._clean_plan_fallback(text) == "The summary body."

    def test_no_markers_returns_stripped_whole(self):
        text = "  \nJust a plan.\n\n"
        assert agent_runs._clean_plan_fallback(text) == "Just a plan."


class TestPlanDocPathFromStep:
    def test_write_file_under_docs_plan(self):
        step = SimpleNamespace(
            action="write_file",
            action_input={"filepath": "docs/plan/health-check-endpoint-plan.md"},
        )
        assert (
            agent_runs._plan_doc_path_from_step(step)
            == "docs/plan/health-check-endpoint-plan.md"
        )

    def test_write_outside_docs_plan_is_none(self):
        step = SimpleNamespace(
            action="write_file",
            action_input={"filepath": "notes.md"},
        )
        assert agent_runs._plan_doc_path_from_step(step) is None

    def test_non_write_tool_is_none(self):
        step = SimpleNamespace(
            action="execute_python",
            action_input={"code": "pass"},
        )
        assert agent_runs._plan_doc_path_from_step(step) is None

    def test_windows_separator_variant(self):
        step = SimpleNamespace(
            action="write_file",
            action_input={"filepath": "docs\\plan\\draft.md"},
        )
        assert agent_runs._plan_doc_path_from_step(step) == "docs\\plan\\draft.md"


class TestFallbackPlanContent:
    def test_transcript_header_added(self):
        content = agent_runs._fallback_plan_content("A plan summary.")
        assert content.startswith("> Auto-saved fallback")
        assert "UNVERIFIED" in content.split("\n\n", 1)[0]
        assert "A plan summary." in content

    def test_no_correction_when_no_claims(self):
        content = agent_runs._fallback_plan_content("Just a summary.")
        assert "Correction" not in content

    def test_correction_for_missing_claimed_doc(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        text = (
            "Plan complete and saved to **`docs/plan/health-plan.md`** "
            "(140 lines, 3718 bytes, written and read back for verification)."
        )
        content = agent_runs._fallback_plan_content(text)
        assert "Correction (harness)" in content
        assert "- `docs/plan/health-plan.md`" in content
        assert "was never written during this run" in content

    def test_no_correction_when_claimed_doc_exists(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "docs" / "plan").mkdir(parents=True)
        (tmp_path / "docs" / "plan" / "health-plan.md").write_text(
            "# plan", encoding="utf-8"
        )
        text = "Plan saved to docs/plan/health-plan.md."
        content = agent_runs._fallback_plan_content(text)
        assert "Correction" not in content

    def test_missing_check_ignores_claims_that_exist(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "docs" / "plan").mkdir(parents=True)
        (tmp_path / "docs" / "plan" / "real.md").write_text(
            "x", encoding="utf-8"
        )
        text = "Saved to docs/plan/real.md and docs/plan/phantom.md."
        missing = agent_runs._missing_claimed_plan_docs(text)
        assert missing == ["docs/plan/phantom.md"]


class TestPlanClaimCorrection:
    def test_empty_when_no_claims(self):
        assert agent_runs._plan_claim_correction("Just a summary.") == ""

    def test_empty_when_claimed_file_exists(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        (tmp_path / "docs" / "plan").mkdir(parents=True)
        (tmp_path / "docs" / "plan" / "p.md").write_text("x", encoding="utf-8")
        assert agent_runs._plan_claim_correction(
            "Saved to docs/plan/p.md."
        ) == ""

    def test_correction_lists_missing_claim(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        correction = agent_runs._plan_claim_correction(
            "Plan complete and saved to **`docs/plan/health-plan.md`**."
        )
        assert "Correction (harness)" in correction
        assert "`docs/plan/health-plan.md`" in correction
        assert "never written during this run" in correction

    def test_correction_dedupes_repeated_claims(self, tmp_path):
        # The 17:06 run's answer named the same path twice and the first
        # correction listed it twice — pin the dedup down.
        ported_common.set_workspace_root(tmp_path)
        text = (
            "Saved and verified at `docs/plan/health-check-endpoint-plan.md`"
            " and the plan file exists at `docs/plan/health-check-endpoint"
            "-plan.md`."
        )
        paths = agent_runs._claimed_plan_doc_paths(text)
        assert paths == ["docs/plan/health-check-endpoint-plan.md"]
        correction = agent_runs._plan_claim_correction(text)
        assert correction.count("health-check-endpoint-plan.md") == 1

    def test_confabulation_flag_without_missing_claims(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        correction = agent_runs._plan_claim_correction(
            "A clean summary.", confabulated=True
        )
        assert "fabricated '[TOOL RESULT]' narration" in correction

    def test_confabulation_flag_combines_with_missing(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        correction = agent_runs._plan_claim_correction(
            "Saved to docs/plan/phantom.md.", confabulated=True
        )
        assert "Also:" in correction
        assert "never written during this run" in correction
        assert "fabricated '[TOOL RESULT]' narration" in correction

    def test_fallback_does_not_double_note(self, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        amended = (
            "Summary."
            + agent_runs._plan_claim_correction(
                "Claimed docs/plan/phantom.md but it does not exist."
            )
        )
        content = agent_runs._fallback_plan_content(amended)
        assert content.count("Correction (harness)") == 1


class TestConfabulationNudge:
    def test_none_when_thought_is_clean(self):
        assert agent_runs._confabulation_nudge(
            "Just thinking about files."
        ) is None

    def test_nudge_on_fabricated_tool_result(self):
        nudge = agent_runs._confabulation_nudge(
            'I checked and "[TOOL RESULT]: wrote 3718 bytes" confirms it.'
        )
        assert nudge is not None
        assert "HARNESS CORRECTION" in nudge
        assert "tool-result channel" in nudge

    def test_nudge_includes_last_real_result(self):
        nudge = agent_runs._confabulation_nudge(
            "Fake [TOOL RESULT] here.", last_real="read_file: hello.py ok"
        )
        assert "read_file: hello.py ok" in nudge

    def test_nudge_truncates_long_real_result(self):
        nudge = agent_runs._confabulation_nudge(
            "[TOOL RESULT] fake", last_real="x" * 1000
        )
        assert "x" * 300 in nudge
        assert "x" * 400 not in nudge


class TestSanitizeOutput:
    def test_drops_trace_marker_lines(self):
        text = "Real answer.\n[TOOL RESULT]: wrote 3718 bytes\nMore text."
        assert agent_runs._sanitize_output(text) == "Real answer.\nMore text."

    def test_drops_final_answer_wrapper_lines(self):
        text = "**FINAL_ANSWER:**\nThe actual summary."
        assert agent_runs._sanitize_output(text) == "The actual summary."

    def test_strips_next_time_trailer(self):
        text = "Summary.\n\nNext time: plan something else."
        assert agent_runs._sanitize_output(text) == "Summary."

    def test_keeps_clean_text(self):
        text = "A normal answer."
        assert agent_runs._sanitize_output(text) == text

    def test_applies_markup_stripper(self):
        strip = lambda t: t.replace("<MARK>", "")
        assert agent_runs._sanitize_output("text <MARK>", strip) == "text"

    def test_all_markers_removed_yields_empty(self):
        text = "[TOOL RESULT]: fake\n[ASSIGNMENT]: fake"
        assert agent_runs._sanitize_output(text) == ""

    def test_does_not_trim_next_time_advice_mid_text(self):
        # "Next time" phrased as advice (comma, not the mission-format
        # colon trailer) survives untouched.
        text = "Try again; next time, use the linter first."
        assert agent_runs._sanitize_output(text) == text

