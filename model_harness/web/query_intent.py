"""
Pre-flight query intent classification — heuristic fast-path + cheap-model
fallback (plan: docs/plan/ux-mode-model-injection-plan-2026-09-03.md, Phase 1).

Suggests, with confidence, whether a prompt wants:

- ``use_agent``   — Direct vs Agent
- ``mode``        — explore | plan | write_test | write_no_test
- ``model_id``    — a better model than the currently selected one (may be None)

Design rules:

- **Reads only the user's prompt text.** Never touches files, never the app's
  own source — moat-safe by construction.
- **Heuristic fast-path first** (zero tokens, deterministic, testable): strong
  signals return immediately. The cheap-model call only runs for ambiguous
  prompts.
- **Cheap-model fallback** is one small completion with strict JSON output;
  on any error or timeout it fails open to "no suggestion". Never blocks a
  submission.
- **Suggest only above a confidence threshold**; the UI decides how to show
  suggestions and the caller logs outcomes for tuning.
- This module is dependency-free (stdlib only); the web layer supplies the
  model-calling callback so it stays unit-testable offline.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

# Confidence below which no suggestion is made at all.
SUGGEST_THRESHOLD = 0.65

#: Mode keywords per intent (lowercased prompt is matched).
_MODE_SIGNALS: dict[str, tuple[tuple[str, ...], ...]] = {
    "write_test": (
        ("fix", "bug"), ("implement",), ("refactor",), ("add a feature",),
        ("change the code",), ("modify", "code"), ("write", "test"),
        ("fix the tests",), ("make it pass",), ("build a",),
        ("create a", "script"), ("add", "endpoint"),
    ),
    "write_no_test": (
        ("write", "code"), ("write", "function"), ("write", "class"),
        ("implement", "no test"), ("just write",), ("code only",),
        ("without running",), ("draft", "code"),
    ),
    "plan": (
        ("plan",), ("roadmap",), ("how should we",), ("how would you",),
        ("design",), ("architecture",), ("approach",), ("steps to",),
        ("before doing",), ("what's the best way",), ("best way to",),
        ("investigate",), ("propose",), ("outline",),
    ),
    "explore": (
        ("explain",), ("what does",), ("how does",), ("why is",),
        ("find", "bug"), ("review", "code"), ("code review",),
        ("understand",), ("look at", "file"), ("summarize",),
        ("what's in",), ("investigate", "bug"),
    ),
}

#: Signals that the task is multi-step / tool-shaped → Agent rather than
#: Direct. Any match nudges toward Agent.
_AGENT_SIGNALS: tuple[tuple[str, ...], ...] = (
    ("across the repo",), ("for each file",), ("every file",),
    ("and run",), ("and test",), ("then run",), ("then commit",),
    ("search the code",), ("find all",), ("fix this",), ("in the codebase",),
    ("the whole project",), ("check and fix",), ("analyze and",),
    ("go through",), ("walk through the code",),
)

#: Direct-only signals (single-shot Q&A) that push toward Direct even if
#: other signals exist.
_DIRECT_SIGNALS: tuple[tuple[str, ...], ...] = (
    ("what is",), ("translate",), ("explain this",), ("summarize this text",),
    ("convert", "json"), ("what's the difference",), ("give me an example",),
)

#: Model tier hints — a coarse task→tier map. The caller cross-checks these
#: against the registry + per-model profile ``task_affinity`` (see
#: profiles.get_task_affinity) and only suggests a model that actually
#: exists. Tiers here are intentionally loose; profile data wins.
_TIER_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("implement",), "code"),
    (("fix",), "code"),
    (("refactor",), "code"),
    (("write", "test"), "code"),
    (("benchmark",), "code"),
    (("translate",), "general"),
    (("summarize",), "general"),
    (("generate", "image"), "vision"),
    (("video",), "video"),
)


def heuristic_suggest(prompt: str) -> dict:
    """Deterministic heuristic pass. Returns a partial suggestion dict.

    ``{"use_agent": bool|None, "mode": str|None, "model_tier": str|None,
    "confidence": float}`` — None fields mean "no signal"; confidence is
    0..1 (weakest evidence = lowest).
    """
    text = (prompt or "").lower()
    if not text.strip():
        return {"use_agent": None, "mode": None, "model_tier": None,
                "confidence": 0.0}

    mode_scores: dict[str, int] = {}
    for mode, groups in _MODE_SIGNALS.items():
        score = 0
        for group in groups:
            if all(kw in text for kw in group):
                score += 1
        if score:
            mode_scores[mode] = score

    agent_score = sum(
        1 for group in _AGENT_SIGNALS if all(kw in text for kw in group)
    )
    direct_score = sum(
        1 for group in _DIRECT_SIGNALS if all(kw in text for kw in group)
    )

    # Mode: pick the strongest signal; write_test beats write_no_test on
    # ties (safer default is the tested variant).
    mode = None
    if mode_scores:
        ordered = sorted(
            mode_scores.items(),
            key=lambda kv: (-kv[1], {"write_test": 0, "write_no_test": 1,
                                     "plan": 2, "explore": 3}.get(kv[0], 9)),
        )
        mode = ordered[0][0]

    use_agent = None
    if agent_score > direct_score:
        use_agent = True
    elif direct_score > agent_score:
        use_agent = False
    elif agent_score and not direct_score:
        use_agent = True
    # A plan/write mode is inherently agent-shaped work: planning documents
    # and code changes need tools (ask_user, file writes, execution).
    if use_agent is None and mode in ("plan", "write_test", "write_no_test"):
        use_agent = True

    # Leading imperative verbs are unambiguous intent — they OVERRIDE the
    # keyword scoring (real-use Test 3: "Plan the changes needed to add a
    # health check endpoint …" matched both ("plan",) and ("add","endpoint")
    # and the tie-break chose write_test; the run completed in EXPLORE and
    # the plan landed in docs/explore instead of Plan mode).
    leading_plan = text.startswith("plan ") or text.startswith("plan the")
    leading_fix = text.startswith("fix ") or text.startswith("fix the")
    if leading_plan:
        mode = "plan"
        use_agent = True
    elif leading_fix:
        mode = "write_test"
        use_agent = True

    model_tier = None
    for group, tier in _TIER_HINTS:
        if all(kw in text for kw in group):
            model_tier = tier
            break

    total_signals = max(agent_score, direct_score) + max(mode_scores.values(), default=0)
    confidence = min(0.9, 0.4 + 0.15 * total_signals)
    if leading_plan or leading_fix:
        confidence = max(confidence, 0.7)

    return {"use_agent": use_agent, "mode": mode, "model_tier": model_tier,
            "confidence": confidence}


def _strip_code_fences(raw: str) -> str:
    """Tolerate ```json fences and stray prose around the JSON object."""
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    return m.group(0) if m else raw


def parse_model_suggestion(raw: str) -> dict:
    """Parse the cheap model's strict JSON into a partial suggestion.

    Tolerant: missing keys become None; malformed JSON returns all-None.
    """
    out = {"use_agent": None, "mode": None, "model_id": None,
           "confidence": None}
    try:
        data = json.loads(_strip_code_fences(raw))
    except (ValueError, TypeError):
        return out
    if not isinstance(data, dict):
        return out
    ua = data.get("use_agent")
    if isinstance(ua, bool):
        out["use_agent"] = ua
    mode = data.get("mode")
    if mode in ("explore", "plan", "write_test", "write_no_test"):
        out["mode"] = mode
    mid = data.get("model_id")
    if isinstance(mid, str) and mid.strip():
        out["model_id"] = mid.strip()
    conf = data.get("confidence")
    if isinstance(conf, (int, float)):
        out["confidence"] = float(conf)
    return out


_CLASSIFY_PROMPT = """Classify this user prompt for an AI coding assistant UI.

Respond with ONLY a JSON object, no prose:
{"use_agent": true|false, "mode": "explore|plan|write_test|write_no_test",
 "model_id": null, "confidence": 0.0-1.0}

- use_agent: true when the task is multi-step tool work (search, edit, run);
  false for a single-shot question/answer.
- mode: explore = read-only investigation; plan = produce a structured plan
  (may ask questions); write_test = implement and verify with tests;
  write_no_test = implement without running tests.
- model_id: leave null (the UI already has model selection).
- confidence: how sure you are overall.

Prompt:
{text}"""


def classify_prompt(text: str) -> str:
    """Render the classifier prompt with the user text substituted.

    Uses ``replace`` rather than ``str.format`` because the template
    contains literal JSON braces that ``format`` would try to interpret
    as replacement fields.
    """
    return _CLASSIFY_PROMPT.replace("{text}", text)


async def classify(
    prompt: str,
    *,
    call_model: Optional[Callable[[str], Any]] = None,
    timeout: float = 5.0,
) -> dict:
    """Full hybrid classification.

    ``call_model`` is an awaitable ``(text) -> response_text`` supplied by
    the web layer (keeps this module offline-testable). Returns a complete
    suggestion dict:

        {"use_agent", "mode", "model_id", "model_tier", "confidence"}

    Heuristic fast-path always runs first; the model call happens only when
    the heuristics are inconclusive (confidence below threshold AND a
    ``call_model`` was provided). Any model-call failure keeps the
    heuristic result.
    """
    result = heuristic_suggest(prompt)

    if (result["confidence"] >= SUGGEST_THRESHOLD
            or call_model is None):
        return result

    try:
        import asyncio

        raw = await asyncio.wait_for(
            call_model(classify_prompt(prompt)),
            timeout=timeout,
        )
        parsed = parse_model_suggestion(raw)
    except Exception:
        parsed = {"use_agent": None, "mode": None, "model_id": None,
                  "confidence": None}

    # Merge: model output fills gaps, but never overrides a strong
    # heuristic signal.
    merged = dict(result)
    if parsed.get("use_agent") is not None and merged["use_agent"] is None:
        merged["use_agent"] = parsed["use_agent"]
    if parsed.get("mode") and merged["mode"] is None:
        merged["mode"] = parsed["mode"]
    if parsed.get("model_id") and merged["model_id"] is None:
        merged["model_id"] = parsed["model_id"]
    conf = parsed.get("confidence")
    if isinstance(conf, float):
        merged["confidence"] = max(merged["confidence"], min(conf, 0.95))
    return merged
