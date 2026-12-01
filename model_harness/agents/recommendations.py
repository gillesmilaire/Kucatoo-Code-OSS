"""Bounded evidence handoffs and approval-only anti-duplication guidance."""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from typing import Any

from model_harness.agents.base import BaseAgent
from model_harness.core.redaction import redact_text

_HANDOFF_KEY = "evidence_handoff"
_RECOMMENDATIONS_KEY = "recommendations"
_VERIFIER_ACTIONS = {
    "run_tests", "run_python_script", "run_python_code", "run_linter",
    "validate_python_syntax",
}
_ARTIFACT_WORDS = re.compile(
    r"\b(snapshot|backup|create|write|implement|build|produce|save)\b",
    re.IGNORECASE,
)
_TARGET_KEYS = (
    "filepath", "file_path", "path", "directory", "query", "pattern",
    "code", "cmd", "command",
)


def _bounded(value: Any, limit: int = 240) -> str:
    return redact_text(str(value or ""))[:limit]


def _handoff(agent: BaseAgent) -> dict:
    state = agent.state
    if state is None:
        raise RuntimeError("agent state is not initialized")
    handoff = state.context.setdefault(_HANDOFF_KEY, {
        "version": 1,
        "objective": _bounded(state.goal, 400),
        "evidence": [],
        "consulted": [],
        "artifacts": [],
        "research_streak": 0,
        "next_action": "Produce the smallest usable primary artifact.",
        "blocker": "",
    })
    handoff["objective"] = _bounded(state.goal, 400)
    return handoff


def _target(step: Any) -> str:
    arguments = getattr(step, "action_input", None) or {}
    if isinstance(arguments, dict):
        for key in _TARGET_KEYS:
            value = arguments.get(key)
            if isinstance(value, str) and value:
                return _bounded(value, 180)
    return _bounded(arguments, 180)


def _revision(step: Any) -> str:
    observation = getattr(step, "observation", "") or ""
    return hashlib.sha256(observation.encode("utf-8")).hexdigest()[:12]


def _append_limited(items: list[dict], record: dict, limit: int) -> None:
    items.append(record)
    if len(items) > limit:
        del items[:-limit]


def _artifact_required(agent: BaseAgent, objective: str) -> bool:
    return agent._needs_file_action(objective) or bool(_ARTIFACT_WORDS.search(objective))


def maybe_recommend(agent: BaseAgent) -> dict | None:
    """Offer one outcome-first recommendation after unproductive research."""
    handoff = _handoff(agent)
    if handoff["research_streak"] < 3 or handoff["artifacts"]:
        return None
    if not _artifact_required(agent, handoff["objective"]):
        return None
    signature = hashlib.sha256(
        (handoff["objective"] + "\0" + handoff["next_action"]).encode("utf-8")
    ).hexdigest()[:20]
    existing = agent.state.context.get(_RECOMMENDATIONS_KEY, [])
    if any(item.get("signature") == signature for item in existing):
        return None
    recommendation = {
        "request_id": uuid.uuid4().hex,
        "signature": signature,
        "title": "Suggested outcome-first instruction",
        "reason": (
            f"{handoff['research_streak']} research steps have not produced "
            "the primary artifact. Avoid broader tooling and repeated research."
        ),
        "proposed_instruction": (
            "Stop further reconnaissance. Identify the specific information still "
            "missing and obtain only that, or produce the smallest usable primary "
            "artifact now. Do not write broader tooling or repeat established research. "
            + handoff["next_action"]
        ),
        "next_action": handoff["next_action"],
        "status": "pending",
        "created_at": time.time(),
    }
    pending = getattr(agent, "_pending_recommendations", None)
    if pending is None:
        pending = agent._pending_recommendations = {}
    pending[recommendation["request_id"]] = recommendation
    _append_limited(existing, dict(recommendation), 10)
    agent.state.context[_RECOMMENDATIONS_KEY] = existing
    return recommendation


def record_committed_step(agent: BaseAgent, step: Any) -> dict | None:
    """Record real tool evidence and optionally create a recommendation."""
    action = getattr(step, "action", None)
    if not action:
        return None
    handoff = _handoff(agent)
    target = _target(step)
    error = getattr(step, "error", None)
    if error:
        handoff["blocker"] = _bounded(error, 300)

    if action in BaseAgent._MUTATING_TOOL_ACTIONS:
        if not error:
            if action in BaseAgent._WRITE_TOOL_ACTIONS:
                _append_limited(handoff["artifacts"], {
                    "path": target, "status": "created",
                }, 8)
            handoff["research_streak"] = 0
            _append_limited(handoff["evidence"], {
                "kind": "artifact", "ref": target,
                "summary": _bounded(getattr(step, "observation", ""), 300),
            }, 8)
    elif action in _VERIFIER_ACTIONS:
        if not error:
            handoff["research_streak"] = 0
            _append_limited(handoff["evidence"], {
                "kind": "test", "ref": target,
                "summary": _bounded(getattr(step, "observation", ""), 300),
            }, 8)
    elif action in BaseAgent._READ_TOOL_ACTIONS:
        revision = _revision(step)
        consulted = next(
            (item for item in handoff["consulted"]
             if item["action"] == action and item["target"] == target),
            None,
        )
        if consulted is None:
            consulted = {"action": action, "target": target, "revision": revision}
            handoff["consulted"].append(consulted)
            if len(handoff["consulted"]) > 20:
                del handoff["consulted"][:-20]
        else:
            consulted["revision"] = revision
        handoff["research_streak"] += 1
        _append_limited(handoff["evidence"], {
            "kind": "research", "ref": target,
            "summary": _bounded(getattr(step, "observation", ""), 300),
        }, 8)
    else:
        return None
    return maybe_recommend(agent)


def restore_recommendations(agent: BaseAgent) -> None:
    """Restore pending cards after a checkpoint resume."""
    pending = getattr(agent, "_pending_recommendations", None)
    if pending is None:
        pending = agent._pending_recommendations = {}
    pending.clear()
    if agent.state is None:
        return
    for record in agent.state.context.get(_RECOMMENDATIONS_KEY, []):
        if record.get("status") == "pending":
            pending[record["request_id"]] = dict(record)


def respond_to_recommendation(
    agent: BaseAgent, request_id: str, approved: bool, text: str = "",
) -> tuple[dict | None, str]:
    """Apply or dismiss a card once; never infer approval from auto-approve."""
    pending = getattr(agent, "_pending_recommendations", {})
    record = pending.get(request_id)
    if record is None:
        if agent.state is not None:
            record = next(
                (item for item in agent.state.context.get(_RECOMMENDATIONS_KEY, [])
                 if item.get("request_id") == request_id),
                None,
            )
        if record is None:
            return None, "recommendation not found"
    if record.get("status") != "pending":
        return record, ""
    if approved and not text.strip():
        return None, "accepted instruction must not be empty"
    record["status"] = "accepted" if approved else "dismissed"
    record["responded_at"] = time.time()
    if approved:
        record["accepted_text"] = text.strip()
        agent.pending_instructions.append(record["accepted_text"])
    if agent.state is not None:
        for saved in agent.state.context.get(_RECOMMENDATIONS_KEY, []):
            if saved.get("request_id") == request_id:
                saved.update(record)
    return record, ""


def resume_brief(agent_state: dict | None) -> str:
    """Render a compact anti-duplication brief from a serialized child state."""
    handoff = (agent_state or {}).get("context", {}).get(_HANDOFF_KEY)
    if not handoff:
        return ""
    consulted = handoff.get("consulted") or []
    artifacts = handoff.get("artifacts") or []
    if not consulted and not artifacts:
        return ""
    evidence = handoff.get("evidence") or []
    lines = [
        "[PRIOR WORK — do not repeat]",
        "Primary objective: " + _bounded(handoff.get("objective"), 300),
    ]
    if consulted:
        targets = ", ".join(
            f"{item['action']}:{item['target']}" for item in consulted[-6:]
        )
        lines.append("Already consulted: " + _bounded(targets, 600))
    if artifacts:
        paths = ", ".join(
            f"{item['path']} ({item['status']})" for item in artifacts[-4:]
        )
        lines.append("Existing artifacts: " + _bounded(paths, 400))
    if evidence:
        lines.append(
            "Latest evidence: " + _bounded(evidence[-1].get("summary"), 350)
        )
    if handoff.get("blocker"):
        lines.append("Blocker: " + _bounded(handoff["blocker"], 250))
    lines.append("Next action: " + _bounded(handoff.get("next_action"), 250))
    lines.append("Inspect only current state needed for that action; do not repeat established research.")
    return "\n".join(lines)
