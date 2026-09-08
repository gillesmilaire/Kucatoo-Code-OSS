"""
Process-level default guard runtime for the web layer.

Owns the shared CircuitBreaker, PolicyEngine, GuardIncidentLog, and a
GuardPipeline pre-wired with the LocalDenyListProvider. ``/api/guards``
and any web-layer guard checks go through ``get_guard_runtime()``.
"""
from __future__ import annotations

import os
from typing import Optional

from model_harness.guards.circuit_breaker import CircuitBreaker
from model_harness.guards.denylist import LocalDenyListProvider
from model_harness.guards.incidents import GuardIncidentLog
from model_harness.guards.pipeline import GuardPipeline
from model_harness.guards.policy import PolicyEngine


class GuardRuntime:
    """Bundles the guard subsystem's process-level singletons."""

    def __init__(self, incident_log_path: Optional[str] = None):
        self.breaker = CircuitBreaker()
        self.policy_engine = PolicyEngine(fail_open=True)
        self.incident_log = GuardIncidentLog(
            incident_log_path
            or os.path.join(os.getcwd(), "logs", "guard_incidents.json")
        )
        self.pipeline = GuardPipeline(
            [LocalDenyListProvider()],
            self.policy_engine,
            self.breaker,
            self.incident_log,
        )


_RUNTIME: Optional[GuardRuntime] = None


def get_guard_runtime() -> GuardRuntime:
    """Lazy process-level singleton."""
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = GuardRuntime()
    return _RUNTIME


def set_guard_runtime(rt: Optional[GuardRuntime]) -> None:
    """Override the process-level runtime (tests / admin)."""
    global _RUNTIME
    _RUNTIME = rt
