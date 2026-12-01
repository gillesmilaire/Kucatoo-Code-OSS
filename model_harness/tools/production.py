"""Independent, exact, one-time grants for future production operations."""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Any, Optional

from model_harness.core.permission_security import (
    authoritative_target,
    normalize_target,
    normalized_argument_digest,
)


PRODUCTION_OPS_ENABLED = os.environ.get(
    "PRODUCTION_OPS_ENABLED", ""
).strip().lower() in {"1", "true", "yes", "on"}
_INITIAL_PRODUCTION_OPS_ENABLED = PRODUCTION_OPS_ENABLED
DEFAULT_PRODUCTION_GRANT_TIMEOUT_SEC = 300.0


def production_ops_enabled() -> bool:
    """Read the production-mutation gate dynamically, defaulting to disabled.

    ``PRODUCTION_OPS_ENABLED`` remains a supported test/deployment override:
    changing it after import takes precedence over the environment. Otherwise
    environment changes take effect without rebuilding executors.
    """
    if PRODUCTION_OPS_ENABLED != _INITIAL_PRODUCTION_OPS_ENABLED:
        return bool(PRODUCTION_OPS_ENABLED)
    return os.environ.get(
        "PRODUCTION_OPS_ENABLED", ""
    ).strip().lower() in {"1", "true", "yes", "on"}


def production_ops_read_enabled() -> bool:
    """Resolve the read-only gate dynamically, including the Settings toggle."""
    from model_harness import feature_flags
    return feature_flags.production_ops_read_state()[0]


_OPERATION_FLAG_NAMES = {
    "restart": "PRODUCTION_OPS_RESTART_ENABLED",
    "runtime": "PRODUCTION_OPS_RUNTIME_ENABLED",
    "config": "PRODUCTION_OPS_CONFIG_ENABLED",
    "publish": "PRODUCTION_OPS_PUBLISH_ENABLED",
    "rollback": "PRODUCTION_OPS_ROLLBACK_ENABLED",
}


def production_operation_enabled(operation_class: str) -> bool:
    """Gate each reviewed mutation slice independently behind the global flag."""
    flag = _OPERATION_FLAG_NAMES.get(operation_class)
    if not flag or not production_ops_enabled():
        return False
    return os.environ.get(flag, "").strip().lower() in {"1", "true", "yes", "on"}


class ProductionGrantManager:
    """Thread-safe registry of exact production-operation grants.

    A grant is removed atomically on its first successful consumption. Any
    mismatch, expiry, or replay fails closed. Ordinary tool confirmation and
    skill auto-confirmation have no access to this registry.
    """

    def __init__(self, clock: Any = None) -> None:
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._grants: dict[str, dict] = {}

    def create(
        self,
        *,
        principal: str,
        run_id: str,
        operation: str,
        arguments: Any,
        session_id: Optional[str] = None,
        target: Any = None,
        expires_in: float = DEFAULT_PRODUCTION_GRANT_TIMEOUT_SEC,
    ) -> str:
        """Issue a grant for one exact call and return its opaque ID."""
        if not principal or not run_id or not operation:
            raise ValueError("production grants require principal, run, and operation")
        bound_target = (
            normalize_target(target)
            if target is not None
            else authoritative_target(operation, arguments)
        )
        grant = {
            "principal": principal,
            "session_id": session_id,
            "run_id": run_id,
            "operation": operation,
            "target": bound_target,
            "argument_digest": normalized_argument_digest(arguments),
            "expires_at": self._clock() + float(expires_in),
        }
        grant_id = uuid.uuid4().hex
        with self._lock:
            self._grants[grant_id] = grant
        return grant_id

    def consume(
        self,
        grant_id: str,
        *,
        principal: str,
        run_id: str,
        operation: str,
        arguments: Any,
        session_id: Optional[str] = None,
        target: Any = None,
    ) -> bool:
        """Atomically consume ``grant_id`` only for its exact bound call."""
        try:
            argument_digest = normalized_argument_digest(arguments)
        except (TypeError, ValueError, RecursionError):
            return False
        bound_target = (
            normalize_target(target)
            if target is not None
            else authoritative_target(operation, arguments)
        )
        with self._lock:
            grant = self._grants.get(grant_id)
            if grant is None:
                return False
            if self._clock() >= grant["expires_at"]:
                self._grants.pop(grant_id, None)
                return False
            exact = (
                grant["principal"] == principal
                and grant["session_id"] == session_id
                and grant["run_id"] == run_id
                and grant["operation"] == operation
                and grant["target"] == bound_target
                and grant["argument_digest"] == argument_digest
            )
            if not exact:
                return False
            self._grants.pop(grant_id, None)
            return True

    def cancel_all(self) -> int:
        with self._lock:
            count = len(self._grants)
            self._grants.clear()
        return count


production_grants = ProductionGrantManager()
