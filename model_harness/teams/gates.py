"""
Team HITL Gates — approval-gate abstraction between pipeline stages.

A gate sits between orchestrator stages (after planning, on retry
exhaustion, before integration) and answers one question: *may the run
proceed with this artifact?*

The seam is deliberately minimal and mirrors the workflow layer's
HUMAN_GATE intent (``workflow/executor.py``) but callback-driven instead of
poll-driven, so the web layer can later hook its SSE permission rendezvous
without this package importing or editing ``web/``:

    # Web wiring sketch (later — no web/ edits required by teams/):
    async def sse_rendezvous(request: GateRequest) -> GateDecision:
        # push request.to_dict() over SSE, await the user's decision,
        # map approve/reject + comment into a GateDecision
        ...
    gates = {"plan": CallbackGate(sse_rendezvous, decided_by="human")}

For unattended runs and tests, ``AutoApproveGate`` approves everything and
records itself as the decider. ``CallbackGate`` adapts any sync or async
callable returning a ``GateDecision`` or a plain bool.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional, Union

logger = logging.getLogger(__name__)


@dataclass
class GateRequest:
    """Everything a human (or auto-policy) needs to decide a gate.

    Attributes:
        run_id: Team run identifier.
        stage: Gate point — "plan", "escalation", "integrate", or any
            stage name a preset marks as gated.
        role: Role whose artifact is under review ("" for run-level gates).
        artifact: The artifact under review (plan dict, change report,
            escalation bundle). Kept as-is; ``to_dict`` renders it
            generically so it survives JSON serialization.
        attempt: Retry attempt count when this gate fired (0 = first pass).
        summary: One-line human-readable description of the decision asked.
        metadata: Extra context (e.g. reviewer feedback on escalation).
        created_at: ISO timestamp.
    """

    run_id: str
    stage: str
    role: str
    artifact: Any
    attempt: int = 0
    summary: str = ""
    metadata: dict = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now().isoformat()
    )

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "stage": self.stage,
            "role": self.role,
            "artifact": self.artifact,
            "attempt": self.attempt,
            "summary": self.summary,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
        }


@dataclass
class GateDecision:
    """Outcome of a gate.

    Attributes:
        approved: True → pipeline proceeds; False → stage-specific handling
            (plan gate rejection fails the run; escalation rejection ends it
            in ESCALATED).
        feedback: Optional human feedback routed back into the pipeline.
        decided_by: Who decided — "auto", "callback", "human", ...
    """

    approved: bool
    feedback: str = ""
    decided_by: str = "auto"

    def to_dict(self) -> dict:
        return {
            "approved": self.approved,
            "feedback": self.feedback,
            "decided_by": self.decided_by,
        }


# Callback contract: GateRequest → GateDecision | bool (sync or async).
GateCallback = Callable[
    [GateRequest],
    Union[GateDecision, bool, Awaitable[GateDecision], Awaitable[bool]],
]


class ApprovalGate:
    """Base class for approval gates. Subclass and override
    :meth:`request_approval`, or use ``AutoApproveGate`` / ``CallbackGate``
    for the common cases."""

    async def request_approval(self, request: GateRequest) -> GateDecision:
        raise NotImplementedError


class AutoApproveGate(ApprovalGate):
    """Explicit unattended gate: approves every request when injected.

    ``decided_by`` is "auto" so reports distinguish machine approvals from
    human ones. It is never selected implicitly for an omitted gate.
    """

    async def request_approval(self, request: GateRequest) -> GateDecision:
        logger.info(
            "Gate '%s' auto-approved (run=%s, role=%s, attempt=%d)",
            request.stage, request.run_id, request.role, request.attempt,
        )
        return GateDecision(approved=True, decided_by="auto")


class CallbackGate(ApprovalGate):
    """Pluggable gate backed by a caller-supplied callback.

    The callback receives the :class:`GateRequest` and returns either a
    :class:`GateDecision` or a bool (True = approve). Both sync and async
    callables are accepted. This is the seam where the web layer hooks its
    SSE permission rendezvous later — the orchestrator only ever sees the
    ``ApprovalGate`` interface.
    """

    def __init__(self, callback: GateCallback, decided_by: str = "callback"):
        self._callback = callback
        self._decided_by = decided_by

    async def request_approval(self, request: GateRequest) -> GateDecision:
        result = self._callback(request)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, GateDecision):
            decision = result
        else:
            decision = GateDecision(approved=bool(result))
        if not decision.decided_by or decision.decided_by == "auto":
            decision.decided_by = self._decided_by
        logger.info(
            "Gate '%s' %s by %s (run=%s, attempt=%d)",
            request.stage,
            "approved" if decision.approved else "rejected",
            decision.decided_by, request.run_id, request.attempt,
        )
        return decision


class DenyGate(ApprovalGate):
    """Fail-closed floor used when no gate was explicitly configured."""

    async def request_approval(self, request: GateRequest) -> GateDecision:
        logger.warning(
            "Gate '%s' denied because no gate was configured (run=%s)",
            request.stage, request.run_id,
        )
        return GateDecision(
            approved=False,
            feedback=f"No approval gate configured for stage '{request.stage}'",
            decided_by="missing",
        )


def resolve_gate(
    gates: Optional[dict[str, ApprovalGate]],
    stage: str,
    default: Optional[ApprovalGate] = None,
) -> ApprovalGate:
    """Pick per-stage mapping → explicit default → fail-closed denial.

    ``AutoApproveGate`` is intentionally never implicit: unattended callers
    must inject it as either a stage gate or ``default``.
    """
    if gates and stage in gates:
        return gates[stage]
    if default is not None:
        return default
    return DenyGate()
