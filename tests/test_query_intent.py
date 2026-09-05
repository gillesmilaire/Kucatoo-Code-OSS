"""Offline tests for the pre-flight query intent classifier (query_intent.py)."""

from __future__ import annotations

import pytest

from model_harness.web import query_intent as qi


class TestHeuristicSuggest:
    def test_write_test_intent(self):
        r = qi.heuristic_suggest("Please fix the bug in the login flow and run the tests")
        assert r["mode"] == "write_test"
        assert r["use_agent"] is True
        assert r["model_tier"] == "code"

    def test_plan_intent_implies_agent(self):
        r = qi.heuristic_suggest("Plan how we should migrate the database before doing anything")
        assert r["mode"] == "plan"
        assert r["use_agent"] is True

    def test_leading_plan_verb_is_high_confidence(self):
        # Real-use Test 3: "Plan the changes needed to add a health check
        # endpoint…" — one keyword used to score 0.55 (below the suggestion
        # threshold, so no banner). A leading imperative is unambiguous.
        r = qi.heuristic_suggest(
            "Plan the changes needed to add a health check endpoint, "
            "and save the plan as a markdown document")
        assert r["mode"] == "plan"
        assert r["use_agent"] is True
        assert r["confidence"] >= qi.SUGGEST_THRESHOLD

    def test_leading_fix_verb_is_high_confidence(self):
        r = qi.heuristic_suggest("Fix the bug in the login handler")
        assert r["mode"] == "write_test"
        assert r["confidence"] >= qi.SUGGEST_THRESHOLD

    def test_direct_question(self):
        r = qi.heuristic_suggest("What is the difference between async and sync?")
        assert r["use_agent"] is False
        assert r["mode"] is None

    def test_write_no_test(self):
        r = qi.heuristic_suggest("Write the code for a user class but do not run any tests")
        assert r["mode"] == "write_no_test"
        assert r["use_agent"] is True

    def test_explore(self):
        r = qi.heuristic_suggest("Explain how the mesh adapter works in this repo")
        assert r["mode"] == "explore"

    def test_empty_prompt(self):
        r = qi.heuristic_suggest("   ")
        assert r["use_agent"] is None
        assert r["mode"] is None
        assert r["confidence"] == 0.0

    def test_confidence_bounded(self):
        r = qi.heuristic_suggest("fix the bug and run the tests fix the bug and run the tests")
        assert 0.0 <= r["confidence"] <= 1.0


class TestParseModelSuggestion:
    def test_plain_json(self):
        raw = '{"use_agent": true, "mode": "plan", "model_id": null, "confidence": 0.8}'
        p = qi.parse_model_suggestion(raw)
        assert p == {"use_agent": True, "mode": "plan", "model_id": None,
                     "confidence": 0.8}

    def test_fenced_json(self):
        raw = '```json\n{"use_agent": false, "mode": "explore", "confidence": 0.9}\n```'
        p = qi.parse_model_suggestion(raw)
        assert p["use_agent"] is False
        assert p["mode"] == "explore"

    def test_bad_input(self):
        assert qi.parse_model_suggestion("not json at all")["use_agent"] is None
        assert qi.parse_model_suggestion("")["mode"] is None

    def test_unknown_mode_rejected(self):
        p = qi.parse_model_suggestion('{"mode": "banana"}')
        assert p["mode"] is None


class TestClassify:
    @pytest.mark.asyncio
    async def test_heuristic_fast_path_skips_model(self):
        calls = []

        async def fake_model(text):
            calls.append(text)
            return '{"use_agent": true, "mode": "plan", "confidence": 0.9}'

        # Strong heuristic: model must NOT be called.
        r = await qi.classify(
            "fix the bug and run the tests now",
            call_model=fake_model,
        )
        assert calls == []
        assert r["mode"] == "write_test"

    @pytest.mark.asyncio
    async def test_ambiguous_prompt_uses_model(self):
        async def fake_model(text):
            return '{"use_agent": true, "mode": "plan", "confidence": 0.85}'

        r = await qi.classify(
            "something about the thing",
            call_model=fake_model,
        )
        assert r["use_agent"] is True
        assert r["mode"] == "plan"

    @pytest.mark.asyncio
    async def test_model_failure_fails_open_to_heuristic(self):
        async def boom(text):
            raise RuntimeError("no model available")

        r = await qi.classify("something about the thing", call_model=boom)
        assert r["mode"] is None  # heuristic had no signal
        assert r["confidence"] < qi.SUGGEST_THRESHOLD

    @pytest.mark.asyncio
    async def test_no_call_model_uses_heuristic_only(self):
        r = await qi.classify("fix the bug and run the tests")
        assert r["mode"] == "write_test"
