"""
Circuit Breaker & Health Checker for Provider Mesh (Phase 1).

Implements the circuit breaker pattern to prevent cascading failures
and proactive health checking for all providers.

AC coverage:
  AC-1.8:  Provider 503 → fallback chain activates
  AC-1.9:  All providers fail → ALL_PROVIDERS_EXHAUSTED
  AC-1.10: Exponential backoff retry
  AC-1.11: Circuit breaker after 5 failures marks unhealthy for 30s
  AC-1.23: Provider health status queryable
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from model_harness.mesh.dtos import CircuitBreakerState

logger = logging.getLogger(__name__)


class CircuitBreaker:
    """Per-model circuit breaker.

    States:
      CLOSED    → Normal operation (allow all requests)
      OPEN      → Failing, reject requests
      HALF_OPEN → Testing recovery (allow limited requests)

    AC-1.11
    """

    def __init__(
        self,
        model_id: str,
        failure_threshold: int = 5,
        recovery_timeout_sec: int = 30,
        half_open_max_requests: int = 3,
    ):
        self.model_id = model_id
        self.failure_threshold = failure_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self.half_open_max_requests = half_open_max_requests
        self.failure_count: int = 0
        self.success_count: int = 0
        self.state: CircuitBreakerState = CircuitBreakerState.CLOSED
        self.last_failure_time: Optional[float] = None
        self._half_open_requests: int = 0

    def record_success(self) -> None:
        """Record a successful request."""
        self.failure_count = 0
        if self.state == CircuitBreakerState.HALF_OPEN:
            self.success_count += 1
            if self.success_count >= self.half_open_max_requests:
                self._set_state(CircuitBreakerState.CLOSED)
                logger.info(
                    "Circuit breaker for %s moved to CLOSED (recovered)",
                    self.model_id,
                )

    def record_failure(self) -> None:
        """Record a failed request."""
        self.failure_count += 1
        self.last_failure_time = time.monotonic()

        if self.state == CircuitBreakerState.HALF_OPEN:
            self._set_state(CircuitBreakerState.OPEN)
            logger.warning(
                "Circuit breaker for %s moved back to OPEN (half-open failed)",
                self.model_id,
            )
        elif self.failure_count >= self.failure_threshold:
            self._set_state(CircuitBreakerState.OPEN)
            logger.warning(
                "Circuit breaker for %s moved to OPEN "
                "(%d failures ≥ threshold %d)",
                self.model_id, self.failure_count, self.failure_threshold,
            )

    def allow_request(self) -> bool:
        """Check if a request should be allowed.

        Returns:
            True if the request should proceed.
        """
        if self.state == CircuitBreakerState.CLOSED:
            return True

        if self.state == CircuitBreakerState.OPEN:
            elapsed = time.monotonic() - (self.last_failure_time or 0)
            if elapsed >= self.recovery_timeout_sec:
                self._set_state(CircuitBreakerState.HALF_OPEN)
                self._half_open_requests = 0
                self.success_count = 0
                logger.info(
                    "Circuit breaker for %s moved to HALF_OPEN "
                    "(after %ds recovery timeout)",
                    self.model_id, self.recovery_timeout_sec,
                )
                return True
            return False

        # HALF_OPEN
        if self._half_open_requests < self.half_open_max_requests:
            self._half_open_requests += 1
            return True
        return False

    def _set_state(self, state: CircuitBreakerState) -> None:
        self.state = state
        if state == CircuitBreakerState.CLOSED:
            self.failure_count = 0
            self.success_count = 0
            self._half_open_requests = 0
        elif state == CircuitBreakerState.HALF_OPEN:
            self._half_open_requests = 0
            self.success_count = 0

    def to_dict(self) -> dict:
        """Return a serializable representation."""
        return {
            "model_id": self.model_id,
            "state": self.state.value,
            "failure_count": self.failure_count,
            "failure_threshold": self.failure_threshold,
            "last_failure_time": self.last_failure_time,
        }


class HealthChecker:
    """Proactive health checks for all providers.

    Runs a background asyncio task that periodically pings each provider
    to verify reachability and responsiveness.

    AC-1.23
    """

    def __init__(
        self,
        mesh: Any,  # ProviderMesh (avoid circular import)
        interval_sec: int = 60,
    ):
        self.mesh = mesh
        self.interval_sec = interval_sec
        self.circuit_breakers: dict[str, CircuitBreaker] = {}
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._failure_threshold = 5
        self._recovery_timeout_sec = 30
        self._half_open_max = 3

    def configure(
        self,
        failure_threshold: int = 5,
        recovery_timeout_sec: int = 30,
        half_open_max_requests: int = 3,
    ) -> None:
        """Configure circuit breaker parameters."""
        self._failure_threshold = failure_threshold
        self._recovery_timeout_sec = recovery_timeout_sec
        self._half_open_max = half_open_max_requests

    def get_circuit_breaker(self, model_id: str) -> CircuitBreaker:
        """Get or create a circuit breaker for a model."""
        if model_id not in self.circuit_breakers:
            self.circuit_breakers[model_id] = CircuitBreaker(
                model_id=model_id,
                failure_threshold=self._failure_threshold,
                recovery_timeout_sec=self._recovery_timeout_sec,
                half_open_max_requests=self._half_open_max,
            )
        return self.circuit_breakers[model_id]

    def record_success(self, model_id: str) -> None:
        """Record a successful request to a model."""
        cb = self.get_circuit_breaker(model_id)
        cb.record_success()

    def record_failure(self, model_id: str) -> None:
        """Record a failed request to a model."""
        cb = self.get_circuit_breaker(model_id)
        cb.record_failure()

    def is_healthy(self, model_id: str) -> bool:
        """Check if a model is healthy enough to route to.

        Returns:
            True if the circuit breaker allows requests.
        """
        cb = self.circuit_breakers.get(model_id)
        if cb is None:
            return True
        return cb.allow_request()

    def health_status(self) -> dict[str, str]:
        """Return health status for all known models.

        AC-1.23: returns {"model_id": "healthy"|"degraded"|"down"}
        """
        result = {}
        for cfg in self.mesh.get_available_models():
            model_id = cfg.model_id
            cb = self.circuit_breakers.get(model_id)
            if cb is None or cb.state == CircuitBreakerState.CLOSED:
                result[model_id] = "healthy"
            elif cb.state == CircuitBreakerState.HALF_OPEN:
                result[model_id] = "degraded"
            else:
                result[model_id] = "down"
        return result

    async def start(self) -> None:
        """Start the background health check loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Health checker started (interval=%ds)", self.interval_sec)

    async def stop(self) -> None:
        """Stop the background health check loop."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Health checker stopped")

    async def _run_loop(self) -> None:
        """Main health check loop."""
        while self._running:
            try:
                for model_id in list(self.mesh.harness.registry.keys()):
                    await self._ping(model_id)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Error in health check loop")
            await asyncio.sleep(self.interval_sec)

    async def _ping(self, model_id: str) -> None:
        """Send a minimal ping to verify provider responsiveness.

        ``_raw_query`` is an *async generator* (it yields streamed chunks),
        so we must iterate it — awaiting it directly is a TypeError and was
        the cause of every ping recording a spurious failure.
        """
        try:
            async for _chunk in self.mesh._raw_query(
                model_id=model_id,
                prompt="Respond with only the word 'ok'.",
                max_tokens=5,
            ):
                pass  # we only care that the stream completes
            self.record_success(model_id)
        except Exception:
            self.record_failure(model_id)
            logger.debug("Health ping failed for %s", model_id)
