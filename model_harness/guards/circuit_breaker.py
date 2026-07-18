"""
Per-provider circuit breaker for guard providers.

Ported (nearly verbatim) from the source app's
``app/guards/circuit_breaker.py``. The only change: the module-level
``breaker`` singleton is NOT created here — ownership of the default
breaker moves to ``model_harness.guards.runtime.GuardRuntime``.

Rationale
---------
When an upstream guard provider has a traffic incident, every request
pays the full timeout budget before falling back. That amplifies latency
and burns quota. The breaker short-circuits provider calls after
``failure_threshold`` consecutive errors within ``failure_window_s``
seconds, stays OPEN for ``reset_after_s`` seconds, then transitions to
HALF_OPEN to probe recovery with a single request.

State machine
-------------
    CLOSED ──(N errors)──▶ OPEN ──(reset_after_s elapsed)──▶ HALF_OPEN
       ▲                                                         │
       └─────────────── (probe success) ─────────────────────────┘
                                                                 │
                              (probe failure) ──▶ OPEN ──────────┘

Scope
-----
Process-local, thread-safe, in-memory. Each process maintains its own
state; a Redis-backed version can be swapped in if we scale horizontally.

The breaker is consulted in ``GuardPipeline.run`` before invoking
``provider.scan_safely``. When OPEN, the pipeline synthesises an ERROR
result tagged with ``error='circuit_breaker_open'``, which the policy
engine treats the same as any provider failure (fail-open to LOG_ONLY
unless another provider returned a hard verdict).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional

logger = logging.getLogger(__name__)


# Breaker tuning. Kept conservative so a short blip (one or two 500s)
# does not disable a provider, but a sustained outage trips within a
# handful of requests.
DEFAULT_FAILURE_THRESHOLD = 5      # consecutive errors before opening
DEFAULT_FAILURE_WINDOW_S = 30.0    # window over which errors accumulate
DEFAULT_RESET_AFTER_S = 60.0       # how long to stay OPEN before probing


class State:
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _ProviderState:
    state: str = State.CLOSED
    consecutive_errors: int = 0
    first_error_at: float = 0.0
    opened_at: float = 0.0
    last_error_message: Optional[str] = None
    # Running counters for observability.
    total_errors: int = 0
    total_trips: int = 0
    total_successes: int = 0


class CircuitBreaker:
    """Thread-safe per-provider breaker."""

    def __init__(
        self,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        failure_window_s: float = DEFAULT_FAILURE_WINDOW_S,
        reset_after_s: float = DEFAULT_RESET_AFTER_S,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.failure_window_s = failure_window_s
        self.reset_after_s = reset_after_s
        self._states: Dict[str, _ProviderState] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Decision API
    # ------------------------------------------------------------------

    def allow(self, provider_id: str) -> bool:
        """
        Return True if the pipeline should call the provider. Side-effect:
        may transition OPEN → HALF_OPEN when the cool-down has elapsed.
        """
        with self._lock:
            st = self._states.get(provider_id)
            if st is None or st.state == State.CLOSED:
                return True
            now = time.monotonic()
            if st.state == State.OPEN:
                if (now - st.opened_at) >= self.reset_after_s:
                    st.state = State.HALF_OPEN
                    logger.warning(
                        "[CircuitBreaker] %s: OPEN -> HALF_OPEN after %.1fs",
                        provider_id,
                        now - st.opened_at,
                    )
                    return True  # let one probe through
                return False
            # HALF_OPEN: only permit one probe at a time. We approximate
            # "single probe" by allowing the call and relying on the next
            # record_* to transition state. Good enough for process-local.
            return True

    def record_success(self, provider_id: str) -> None:
        """Called after a successful (non-error) scan."""
        with self._lock:
            st = self._states.get(provider_id)
            if st is None:
                return  # nothing to clear
            st.total_successes += 1
            if st.state == State.HALF_OPEN:
                logger.warning(
                    "[CircuitBreaker] %s: HALF_OPEN -> CLOSED (probe succeeded)",
                    provider_id,
                )
            # Full reset on any success.
            st.state = State.CLOSED
            st.consecutive_errors = 0
            st.first_error_at = 0.0
            st.last_error_message = None

    def record_error(self, provider_id: str, message: Optional[str] = None) -> None:
        """Called after an errored / timed-out scan."""
        now = time.monotonic()
        with self._lock:
            st = self._states.setdefault(provider_id, _ProviderState())
            st.total_errors += 1
            st.last_error_message = (message or "")[:200]

            if st.state == State.HALF_OPEN:
                # Probe failed — re-open immediately.
                st.state = State.OPEN
                st.opened_at = now
                st.total_trips += 1
                logger.error(
                    "[CircuitBreaker] %s: HALF_OPEN -> OPEN (probe failed: %s)",
                    provider_id,
                    st.last_error_message,
                )
                return

            # CLOSED path: accumulate errors inside a sliding window.
            if st.consecutive_errors == 0 or (now - st.first_error_at) > self.failure_window_s:
                st.consecutive_errors = 1
                st.first_error_at = now
            else:
                st.consecutive_errors += 1

            if st.consecutive_errors >= self.failure_threshold:
                st.state = State.OPEN
                st.opened_at = now
                st.total_trips += 1
                logger.error(
                    "[CircuitBreaker] %s: CLOSED -> OPEN after %d errors in %.1fs (last: %s)",
                    provider_id,
                    st.consecutive_errors,
                    now - st.first_error_at,
                    st.last_error_message,
                )

    # ------------------------------------------------------------------
    # Introspection / admin API
    # ------------------------------------------------------------------

    def snapshot(self) -> Dict[str, dict]:
        """Return a JSON-serialisable dict of all tracked providers."""
        out: Dict[str, dict] = {}
        now = time.monotonic()
        with self._lock:
            for pid, st in self._states.items():
                remaining = 0.0
                if st.state == State.OPEN:
                    remaining = max(0.0, self.reset_after_s - (now - st.opened_at))
                out[pid] = {
                    "state": st.state,
                    "consecutive_errors": st.consecutive_errors,
                    "total_errors": st.total_errors,
                    "total_successes": st.total_successes,
                    "total_trips": st.total_trips,
                    "last_error_message": st.last_error_message,
                    "cooldown_remaining_s": round(remaining, 1),
                }
        return out

    def reset(self, provider_id: Optional[str] = None) -> None:
        """Clear breaker state (admin operation)."""
        with self._lock:
            if provider_id is None:
                self._states.clear()
                logger.warning("[CircuitBreaker] All provider states cleared by admin")
            else:
                self._states.pop(provider_id, None)
                logger.warning("[CircuitBreaker] Reset state for %s", provider_id)
