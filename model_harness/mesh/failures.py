"""Which provider failures may trigger a cross-provider failover.

Failing over on the wrong error is worse than not failing over at all. It can
double-charge for an attempt that was never going to work, hide our own
misconfiguration behind an app that still appears to function, or route around a
safety outcome. So the classification is an allow-list, not a deny-list: an
unrecognised failure does **not** fail over.

Why this is its own module rather than a branch inside the mesh: the same
decision is needed on two paths that do not share code — the mesh (direct chat)
and ``agents/base.py`` (agent mode, which never calls the mesh). One classifier,
two callers, one place to fix.

The status codes come from the OpenAI SDK, which the adapter uses, so the
primary source is ``exc.status_code`` (falling back to
``exc.response.status_code``, the same way
``mesh/adapter.py:_classify_capability_400`` reads it).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: A transport-level failure: the provider never answered usefully.
TRANSPORT = "transport"
#: The provider answered, but is out of capacity for us right now.
RATE_LIMIT = "rate_limit"
#: The credential is valid but its plan/balance is spent.
QUOTA = "quota"
#: The model id is gone (retired, renamed, not served on this endpoint).
MODEL_MISSING = "model_missing"
#: The credential is wrong. NEVER fails over — see ``RETRYABLE``.
AUTH = "auth"
#: Our request was malformed. NEVER fails over: a substitute gets the same 400.
BAD_REQUEST = "bad_request"
#: A safety refusal. NEVER fails over.
CONTENT = "content"
#: The prompt does not fit the model's window. NEVER fails over silently.
CONTEXT = "context"
#: Anything else. Treated as non-retryable on purpose.
UNKNOWN = "unknown"

#: The classifications that justify trying another provider.
RETRYABLE = frozenset({TRANSPORT, RATE_LIMIT, QUOTA, MODEL_MISSING})

_QUOTA_HINTS = (
    "insufficient", "quota", "exhausted", "balance", "credit",
    "no resource", "arrears", "overdue", "usage limit", "billing",
    "out of funds", "top up", "topup", "recharge", "欠费", "余额",
)
_CONTEXT_HINTS = (
    "context length", "context_length", "maximum context", "too long",
    "context window", "max_tokens", "token limit",
)
_CONTENT_HINTS = (
    "content policy", "content_policy", "content filter", "safety",
    "moderation", "blocked by", "responsible ai", "prohibited",
)
_MODEL_MISSING_HINTS = (
    "model not found", "model_not_found", "no such model", "does not exist",
    "unknown model", "model is not available", "not supported by any provider",
)

_STATUS_DEFAULT = {
    400: BAD_REQUEST,
    401: AUTH,
    402: QUOTA,
    403: AUTH,
    404: MODEL_MISSING,
    408: TRANSPORT,
    409: TRANSPORT,
    413: CONTEXT,
    422: BAD_REQUEST,
    429: RATE_LIMIT,
    500: TRANSPORT,
    502: TRANSPORT,
    503: TRANSPORT,
    504: TRANSPORT,
    529: TRANSPORT,
}


@dataclass(frozen=True)
class Failure:
    """A classified provider failure."""

    kind: str
    status: int | None
    detail: str

    @property
    def retryable(self) -> bool:
        """True when another provider could plausibly serve this request."""
        return self.kind in RETRYABLE

    def as_dict(self) -> dict:
        return {"kind": self.kind, "status": self.status, "detail": self.detail}


def _status_of(exc: BaseException) -> int | None:
    try:
        status = getattr(exc, "status_code", None)
        if status is None:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        return int(status) if status is not None else None
    except Exception:
        # An exception whose status_code raises is not a reason to fail on the
        # failure path; treat it as "no status" and let the text decide.
        return None


def _text_of(exc: BaseException) -> str:
    parts: list[str] = []
    try:
        parts.append(str(exc))
    except Exception:
        parts.append(type(exc).__name__)
    try:
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            # OpenAI SDK puts the provider's own message here, which is often
            # the only place the real reason appears.
            parts.append(str(body.get("message") or ""))
        elif isinstance(body, str):
            parts.append(body)
    except Exception:
        pass
    return " ".join(p for p in parts if p)[:1000]


def _is_connection_error(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name in ("APITimeoutError", "APIConnectionError", "ConnectError",
                "ReadTimeout", "ConnectTimeout", "PoolTimeout",
                "RemoteProtocolError", "TimeoutException"):
        return True
    text = _text_of(exc).lower()
    return any(h in text for h in ("timed out", "timeout", "connection reset",
                                   "connection aborted", "temporary failure",
                                   "nodename nor servname", "getaddrinfo",
                                   "ssl", "connection error", "unreachable"))


def _matches(text: str, hints: tuple[str, ...]) -> bool:
    return any(h in text for h in hints)


def classify(exc: BaseException) -> Failure:
    """Classify a provider exception. Never raises.

    The interesting case is the 401/403 that is really an exhausted plan. Our
    own Qwen setup proves it is not hypothetical: a Bailian *coding-plan* key
    sent to the pay-per-token endpoint returns

        HTTP 401 Incorrect API key provided ... model-studio/error-code#apikey-error

    so "401 means our key is broken" is not a safe reading, and neither is
    "401 never fails over" — a customer whose subscription lapsed would be
    denied the failover that exists for exactly that moment. The body decides:
    quota language on a 401/403 is QUOTA, not AUTH.
    """
    status = _status_of(exc)
    text = _text_of(exc)
    lowered = text.lower()

    # Connection-level first: some SDK timeout errors carry a stale status.
    if _is_connection_error(exc) and status is None:
        return Failure(TRANSPORT, None, text[:200] or "connection error")

    # Credential-shaped failures need the body read before they are trusted.
    if status in (401, 403):
        if _matches(lowered, _QUOTA_HINTS):
            return Failure(QUOTA, status, text[:200])
        return Failure(AUTH, status, text[:200])

    if status == 402:
        return Failure(QUOTA, status, text[:200])

    if status == 429:
        # Encode the distinction that matters downstream: a rate limit clears
        # on its own, an exhausted quota does not. Both fail over.
        if _matches(lowered, _QUOTA_HINTS):
            return Failure(QUOTA, status, text[:200])
        return Failure(RATE_LIMIT, status, text[:200])

    if _matches(lowered, _CONTEXT_HINTS) and status in (400, 413, 422):
        return Failure(CONTEXT, status, text[:200])
    if _matches(lowered, _CONTENT_HINTS):
        return Failure(CONTENT, status, text[:200])
    if _matches(lowered, _MODEL_MISSING_HINTS):
        return Failure(MODEL_MISSING, status, text[:200])

    if status is not None:
        kind = _STATUS_DEFAULT.get(status, UNKNOWN)
        # An unmapped 4xx is a request problem; an unmapped 5xx is transport.
        if kind == UNKNOWN:
            kind = TRANSPORT if 500 <= status < 600 else BAD_REQUEST
        return Failure(kind, status, text[:200])

    if _is_connection_error(exc):
        return Failure(TRANSPORT, None, text[:200] or "connection error")

    return Failure(UNKNOWN, None, text[:200] or type(exc).__name__)


def should_failover(exc: BaseException) -> tuple[bool, Failure]:
    """``(may_failover, failure)`` — the one call the mesh and agent both need."""
    failure = classify(exc)
    if not failure.retryable:
        logger.info("no failover for %s failure: %s", failure.kind,
                    failure.detail[:160])
    return failure.retryable, failure


__all__ = [
    "AUTH", "BAD_REQUEST", "CONTENT", "CONTEXT", "Failure", "MODEL_MISSING",
    "QUOTA", "RATE_LIMIT", "RETRYABLE", "TRANSPORT", "UNKNOWN", "classify",
    "should_failover",
]
