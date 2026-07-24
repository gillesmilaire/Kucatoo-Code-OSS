"""
LLM-as-judge rubric grading for the eval harness.

Pointwise 1-5 scoring of free-text outcomes against a per-task rubric,
through the existing mesh adapter path (``chat_complete`` — the same
entry point BaseAgent._think uses). The judge is entirely optional and
mockable: it depends only on the small IJudgeAdapter protocol, so tests
(and the offline demo) inject a fake adapter.

Response parsing is robust by design: structured JSON extraction with
regex fallbacks, so a judge model that wraps its answer in prose or
code fences still yields a score instead of an exception.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional, Protocol, runtime_checkable

from model_harness.evals.dtos import JudgeResult

logger = logging.getLogger(__name__)


@runtime_checkable
class IJudgeAdapter(Protocol):
    """Minimal adapter contract for the judge (subset of the mesh adapter)."""

    async def chat_complete(
        self,
        messages: Optional[list[dict]] = None,
        **kwargs: Any,
    ) -> dict:
        """Return a dict with at least a 'content' string key."""
        ...


JUDGE_SYSTEM_PROMPT = """\
You are a strict evaluation judge for an AI agent harness. You grade the \
agent's final output against a rubric. Respond with ONLY a JSON object \
(no prose, no code fences) of the form:
{"score": <integer 1-5>, "rationale": "<one or two sentences>"}

Scoring anchors:
  5 = fully satisfies the rubric
  4 = satisfies the rubric with minor issues
  3 = partially satisfies the rubric
  2 = mostly fails the rubric
  1 = completely fails the rubric or no real answer
"""

JUDGE_USER_TEMPLATE = """\
TASK GIVEN TO THE AGENT:
{query}

RUBRIC:
{rubric}

AGENT'S FINAL OUTPUT:
{output}

Grade the output against the rubric. JSON only."""


def parse_judge_response(text: str) -> JudgeResult:
    """Extract (score, rationale) from a judge model's response.

    Fallback chain:
      1. the whole text (after code-fence stripping) is JSON
      2. the first {...} block embedded in prose is JSON
      3. a bare "score": N pair anywhere in the text
      4. an "N/5" pattern anywhere in the text

    Never raises; sets parse_ok=False when no score can be recovered.
    """
    result = JudgeResult(raw_response=text or "")
    if not text or not text.strip():
        return result

    cleaned = text.strip()
    # Strip markdown code fences if present.
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()

    def _from_dict(d: Any) -> Optional[JudgeResult]:
        if not isinstance(d, dict) or "score" not in d:
            return None
        try:
            score = int(d["score"])
        except (TypeError, ValueError):
            return None
        if not 1 <= score <= 5:
            return None
        return JudgeResult(
            score=score,
            rationale=str(d.get("rationale", "")),
            raw_response=text,
            parse_ok=True,
        )

    # 1. whole payload is JSON
    try:
        parsed = _from_dict(json.loads(cleaned))
        if parsed:
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. first {...} block is JSON
    block = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if block:
        try:
            parsed = _from_dict(json.loads(block.group(0)))
            if parsed:
                return parsed
        except json.JSONDecodeError:
            pass

    # 3. bare "score": N
    m = re.search(r'"?score"?\s*[:=]\s*([1-5])\b', cleaned)
    if m:
        return JudgeResult(
            score=int(m.group(1)), raw_response=text, parse_ok=True,
            rationale="(extracted via score-pattern fallback)",
        )

    # 4. "N/5"
    m = re.search(r"\b([1-5])\s*/\s*5\b", cleaned)
    if m:
        return JudgeResult(
            score=int(m.group(1)), raw_response=text, parse_ok=True,
            rationale="(extracted via N/5 fallback)",
        )

    return result


class RubricJudge:
    """Pointwise rubric judge over an IJudgeAdapter.

    Usage::

        judge = RubricJudge(adapter, threshold=4)
        result = await judge.grade(query, output, rubric)
        assert result.passed  # score >= threshold
    """

    def __init__(self, adapter: IJudgeAdapter, threshold: int = 4):
        if not 1 <= threshold <= 5:
            raise ValueError("judge threshold must be in 1..5")
        self.adapter = adapter
        self.threshold = threshold

    async def grade(self, query: str, output: str, rubric: str) -> JudgeResult:
        """Grade one output against a rubric. Never raises on judge failure —
        a broken judge yields JudgeResult(parse_ok=False, passed=False)."""
        messages = [
            {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
            {"role": "user", "content": JUDGE_USER_TEMPLATE.format(
                query=query, rubric=rubric, output=output or "(no output)",
            )},
        ]
        try:
            response = await self.adapter.chat_complete(messages=messages)
            content = str((response or {}).get("content", ""))
        except Exception as e:  # judge infra failure is not a task crash
            logger.warning("Judge adapter failed: %s", e)
            return JudgeResult(
                raw_response="", parse_ok=False, passed=False,
                rationale=f"judge adapter error: {type(e).__name__}: {e}",
            )
        result = parse_judge_response(content)
        result.passed = (
            (result.score >= self.threshold) if result.score is not None else False
        )
        return result
