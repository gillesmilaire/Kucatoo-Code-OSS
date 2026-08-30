"""Fleet telemetry push — opt-in, fail-open, periodic.

A daemon thread POSTs the aggregate payload to the control plane when enabled.
Every step is fail-open: a network/serialize failure is logged and returns;
telemetry must never affect the running app. Disabled unless both
``FLEET_TELEMETRY_OPT_IN`` and ``FLEET_TELEMETRY_URL`` are set.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import requests

from model_harness.fleet.collector import collect

logger = logging.getLogger(__name__)

_DEFAULT_INTERVAL_SECONDS = 6 * 60 * 60  # 6 hours
_MIN_INTERVAL_SECONDS = 300  # never push more often than every 5 minutes


def _enabled() -> bool:
    return (os.environ.get("FLEET_TELEMETRY_OPT_IN") or "").lower() in (
        "1", "true", "yes", "on")


def _url() -> str:
    return (os.environ.get("FLEET_TELEMETRY_URL") or "").strip()


def _token() -> str:
    return (os.environ.get("FLEET_TELEMETRY_TOKEN") or "").strip()


def _interval_seconds() -> int:
    try:
        return max(
            _MIN_INTERVAL_SECONDS,
            int(os.environ.get("FLEET_TELEMETRY_INTERVAL_SECONDS")
                or _DEFAULT_INTERVAL_SECONDS),
        )
    except (TypeError, ValueError):
        return _DEFAULT_INTERVAL_SECONDS


def _instance_id() -> str:
    return (os.environ.get("FLY_APP_NAME")
            or os.environ.get("FLEET_INSTANCE_ID")
            or "unknown")


def push_once() -> bool:
    """Collect + POST once. True on 2xx, False otherwise (never raises)."""
    if not _enabled() or not _url():
        return False
    payload = collect(_instance_id())
    if payload is None:
        return False
    headers = {"Content-Type": "application/json"}
    if _token():
        headers["Authorization"] = "Bearer " + _token()
    try:
        resp = requests.post(_url(), json=payload, headers=headers, timeout=15.0)
    except Exception as exc:
        logger.warning("fleet telemetry push failed: %s", exc)
        return False
    if resp.status_code >= 400:
        logger.warning("fleet telemetry rejected: %s %s",
                       resp.status_code, resp.text[:200])
        return False
    logger.info("fleet telemetry pushed (%d models)",
                len(payload.get("models", {})))
    return True


def start_background_push() -> None:
    """Start a daemon thread that pushes periodically (no-op when disabled)."""
    if not _enabled() or not _url():
        return

    def _loop() -> None:
        while True:
            try:
                push_once()
            except Exception:
                logger.warning("fleet telemetry loop error", exc_info=True)
            time.sleep(_interval_seconds())

    thread = threading.Thread(target=_loop, name="fleet-telemetry", daemon=True)
    thread.start()
    logger.info("fleet telemetry push started (interval %ds)", _interval_seconds())
