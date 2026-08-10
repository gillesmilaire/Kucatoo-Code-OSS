"""
Independent post-run review pass (Argus §3.2).

After an agent run terminates COMPLETED with ``stop_reason == "completed"``
(a self-claimed success), a fresh, independent reviewer LLM call inspects
only the *artifacts and typed trace summary* — never the executor's
system prompt or message history — and returns a verdict:

    done     — the mission's verification criteria are met by the evidence
    continue — more work is needed (the reviewer says exactly what)
    blocked  — unverifiable / underspecified (the reviewer says why)

This catches silent bad completions: runs where the agent claims done but
the artifact evidence does not back the claim.

The pass is strictly observational and fail-open: a ``continue`` verdict
does NOT resume the run, and any reviewer failure (no model, call error,
unparseable response) degrades to ``done`` with a ``review_error`` flag so
the review can never break or block the run it observes.

The single-completion call pattern follows context compaction
(``agents/compaction.py`` + ``BaseAgent._summarize_transcript``): one
non-agent ``chat_complete`` against the cheapest configured chat model,
with an optional explicit model override.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable, Optional

from model_harness.agents.dtos import AgentState

logger = logging.getLogger(__name__)


# Tool-action sets mirrored from BaseAgent (base.py): kept as local copies
# so this module stays importable without pulling in the full agent stack.
_WRITE_TOOL_ACTIONS = {
    "write_file", "create_file", "append_file",
    "append_to_file", "insert_lines", "replace_in_file",
    "apply_diff", "edit_file_line", "remove_line_range",
    "move_file", "copy_file",
}
_VERIFIER_TOOL_ACTIONS = {
    "run_tests", "run_python_script",
    "validate_python_syntax", "validate_code_quality",
    "validate_runtime",
}

# Bounds for the typed trace summary fed to the reviewer.
_REVIEW_INPUT_MAX_CHARS = 4000
_FINAL_ANSWER_MAX_CHARS = 800
_LIST_MAX_ITEMS = 20

VALID_VERDICTS = ("done", "continue", "blocked")

REVIEW_PROMPT = (
    "You are an independent reviewer of a completed AI agent run. You see "
    "ONLY the typed trace summary below — the goal, the mission contract's "
    "verification criteria, the artifacts written, and the verifier "
    "evidence. You do NOT see the agent's reasoning; judge only whether "
    "the EVIDENCE supports the completion claim.\n\n"
    "Respond with ONLY a JSON object (no prose, no markdown fences):\n"
    '{{"verdict": "done" | "continue" | "blocked", '
    '"issues": ["<specific problem>", ...], '
    '"next_action": "<one concrete grounded next action>"}}\n\n'
    "- done: the verification criteria are met by the evidence shown.\n"
    "- continue: more work is needed — say exactly what is missing.\n"
    "- blocked: the run is unverifiable or the goal underspecified — say "
    "why.\n\n"
    "Trace summary:\n{summary}\n\n"
    "JSON verdict:"
)

# An async callable turning the review prompt into the reviewer model's
# raw response text (None on failure), mirroring compaction's SummarizeFn.
ReviewFn = Callable[[str], Awaitable[Optional[str]]]


def _step_action_input_path(action_input: Any) -> str:
    """Best-effort path extraction from a write-tool's action input."""
    if isinstance(action_input, dict):
        for key in ("path", "file_path", "filename", "target_path", "source_path"):
            value = action_input.get(key)
            if isinstance(value, str) and value:
                return value
        return json.dumps(action_input, ensure_ascii=False, default=str)[:120]
    return str(action_input or "")[:120]


def build_review_input(state: AgentState) -> str:
    """Build the bounded (<= ~4000 chars) typed trace summary for the reviewer.

    Includes: goal, mission-contract verification criteria, stop reason,
    files written/modified (successful write-tool calls), verifier evidence
    (verifier-class tools + pass/fail), tool-error count, and a final
    answer excerpt. NEVER includes the system prompt or message history.
    """
    sections: list[str] = []

    sections.append(f"Goal: {getattr(state, 'goal', '') or ''}")

    mission = getattr(state, "mission", None)
    if mission is not None:
        lines = []
        objective = getattr(mission, "objective", "") or ""
        if objective and objective != getattr(state, "goal", ""):
            lines.append(f"Objective: {objective}")
        criteria = list(getattr(mission, "verification_criteria", []) or [])
        if criteria:
            lines.append("Verification criteria:")
            lines.extend(f"  - {c}" for c in criteria[:_LIST_MAX_ITEMS])
        constraints = list(getattr(mission, "constraints", []) or [])
        if constraints:
            lines.append("Constraints:")
            lines.extend(f"  - {c}" for c in constraints[:_LIST_MAX_ITEMS])
        if lines:
            sections.append("Mission contract:\n" + "\n".join(lines))

    sections.append(f"Stop reason: {getattr(state, 'stop_reason', None) or 'unknown'}")

    steps = list(getattr(state, "steps", []) or [])
    written: list[str] = []
    verifier: list[str] = []
    error_count = 0
    final_answer = ""
    for s in steps:
        action = getattr(s, "action", None)
        error = getattr(s, "error", None)
        if error:
            error_count += 1
        if action in _WRITE_TOOL_ACTIONS and not error:
            written.append(
                f"{action}: {_step_action_input_path(getattr(s, 'action_input', None))}"
            )
        if action in _VERIFIER_TOOL_ACTIONS:
            verdict = "FAIL" if error else "pass"
            verifier.append(f"{action}: {verdict}")
        out = getattr(s, "output", None)
        if isinstance(out, str) and out:
            final_answer = out  # last non-empty output wins

    if written:
        sections.append(
            "Files written/modified:\n"
            + "\n".join(f"  - {w}" for w in written[:_LIST_MAX_ITEMS])
        )
    else:
        sections.append("Files written/modified: none")

    if verifier:
        sections.append(
            "Verifier evidence:\n"
            + "\n".join(f"  - {v}" for v in verifier[:_LIST_MAX_ITEMS])
        )
    else:
        sections.append("Verifier evidence: none (no verifier-class tool ran)")

    sections.append(f"Tool errors: {error_count}")

    if final_answer:
        if len(final_answer) > _FINAL_ANSWER_MAX_CHARS:
            final_answer = final_answer[:_FINAL_ANSWER_MAX_CHARS] + "… [truncated]"
        sections.append(f"Final answer excerpt:\n{final_answer}")

    summary = "\n\n".join(sections)
    if len(summary) > _REVIEW_INPUT_MAX_CHARS:
        summary = summary[:_REVIEW_INPUT_MAX_CHARS] + "\n… [truncated]"
    return summary


def resolve_review_model_id(harness: Any, override: Optional[str] = None) -> Optional[str]:
    """Model used for the review pass.

    An explicit ``override`` (config ``review_model_id``) wins; otherwise
    the cheapest configured chat model by combined per-1K token cost is
    used — the same selection pattern as compaction
    (``BaseAgent._resolve_compaction_model_id``). Returns None when no
    registry is available; the caller then skips the review.
    """
    if override:
        return override
    registry = getattr(harness, "registry", None)
    if not registry:
        return None
    try:
        configs = list(registry.values())
    except AttributeError:
        return None
    if not configs:
        return None
    cheapest = min(
        configs,
        key=lambda c: getattr(c, "cost_per_1k_input", 0.0)
        + getattr(c, "cost_per_1k_output", 0.0),
    )
    return getattr(cheapest, "model_id", None)


def _extract_json(text: str) -> Optional[dict]:
    """Tolerantly extract the first JSON object from ``text``.

    Handles prose around the JSON and markdown fences. Returns None when
    no parseable object is found.
    """
    if not text:
        return None
    candidate = text.strip()
    # Strip a single wrapping markdown fence if present.
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1).strip()
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        pass
    # Prose-wrapped: take the outermost {...} span and try that.
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(candidate[start:end + 1])
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None
    return None


def _normalize_verdict(raw: dict) -> dict:
    """Coerce a parsed reviewer JSON object into the verdict contract."""
    verdict = str(raw.get("verdict", "")).strip().lower()
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"invalid verdict: {verdict!r}")
    issues_raw = raw.get("issues", [])
    if not isinstance(issues_raw, list):
        issues_raw = [issues_raw]
    issues = [str(i) for i in issues_raw if i is not None]
    next_action = str(raw.get("next_action", "") or "")
    return {"verdict": verdict, "issues": issues, "next_action": next_action}


async def run_review(
    state: AgentState,
    review: Any,
    *,
    model_id: Optional[str] = None,
) -> dict:
    """Run the independent review pass over a finished run's state.

    ``review`` is either an async callable taking the prompt text and
    returning the raw response text (compaction's ``SummarizeFn`` style),
    or an adapter exposing ``chat_complete(messages=..., temperature=...)``
    (the in-house single-call pattern). Fail-open: any failure — no
    response, call error, unparseable or contract-violating JSON — returns
    verdict ``done`` with a ``review_error`` flag so the review can never
    break the run it observes.
    """
    prompt = REVIEW_PROMPT.format(summary=build_review_input(state))

    raw_text: Optional[str] = None
    try:
        if hasattr(review, "chat_complete"):
            response = await review.chat_complete(
                messages=[
                    {
                        "role": "system",
                        "content": "You are a precise, skeptical reviewer.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
            )
            raw_text = (response.get("content") or "").strip()
        else:
            result = review(prompt)
            if hasattr(result, "__await__"):
                result = await result
            raw_text = (result or "").strip() or None
    except Exception as e:
        logger.warning("Review pass call failed: %s", e)
        raw_text = None

    result: dict[str, Any] = {"review_model": model_id}
    parsed = _extract_json(raw_text or "")
    if parsed is not None:
        try:
            result.update(_normalize_verdict(parsed))
            return result
        except (ValueError, TypeError) as e:
            logger.warning("Review pass verdict invalid: %s", e)

    # Fail-open: an unparseable/failed review must never mark a good run
    # as needing more work, nor break the run.
    result.update({
        "verdict": "done",
        "issues": ["review unparseable"],
        "next_action": "",
        "review_error": True,
    })
    return result
