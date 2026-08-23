"""Per-VM egress metering (bandwidth allowance, hosting plan §7).

fly.io exposes no per-machine bandwidth API/CLI, so the client VM meters
its own egress by reading the Linux interface transmit counters and
accumulating deltas into ``clients.db`` (``subscriber_egress``). This is
the closest app-side proxy to fly's actual bill — it counts everything
leaving the VM: model traffic, tool downloads (git/pip/curl/huggingface),
file serving, SSE streams. Ingress is free and ignored.

Design:
- ``vm_tx_bytes()`` sums ``tx_bytes`` across ``/sys/class/net/*``; it
  returns 0 where those files don't exist (local dev, Windows), so the
  meter is a no-op off-fly.
- Sampling is throttled (once per 30 s) and keeps the last counter value
  in-memory. A counter reset (machine restart) shows up as a non-monotonic
  value and is treated as a fresh baseline — the bytes lost in the gap are
  undercounted, which is fine for calibration. Monthly totals persist in
  the database, so they survive restarts.
"""
from __future__ import annotations

import glob
import logging
import time

from model_harness.web import clients as clients_store

logger = logging.getLogger(__name__)

#: Minimum wall-clock gap between samples (one DB write per interval).
_SAMPLE_INTERVAL_SEC = 30.0

_last_value: int | None = None
_last_sample_monotonic: float = 0.0


def vm_tx_bytes() -> int:
    """Total transmit bytes across the VM's network interfaces (0 if N/A)."""
    total = 0
    try:
        for path in glob.glob("/sys/class/net/*/statistics/tx_bytes"):
            with open(path, "r", encoding="ascii") as fh:
                total += int(fh.read().strip())
    except (OSError, ValueError):
        pass
    return total


def unsampled_delta() -> int:
    """Egress bytes since the last persisted sample (0 if never sampled).

    Used by the tool gate for a live read: the stored monthly total plus
    this delta is the up-to-the-second egress, so a download that is
    already in flight counts before the next 30 s sample lands.
    """
    global _last_value
    if _last_value is None:
        return 0
    current = vm_tx_bytes()
    return max(0, current - _last_value)


def _reset() -> None:
    """Reset in-memory sample state (tests only)."""
    global _last_value, _last_sample_monotonic
    _last_value = None
    _last_sample_monotonic = 0.0


def sample_egress(clerk_user_id: str) -> None:
    """Accumulate this VM's egress since the last sample into the user's month.

    Throttled and fail-open: never raises and never blocks a request. Only
    meaningful on a client VM (one tenant) where ``clerk_user_id`` is that
    tenant; elsewhere it accumulates harmless totals against whoever is
    signed in.
    """
    global _last_value, _last_sample_monotonic
    if not clerk_user_id:
        return
    now = time.monotonic()
    if now - _last_sample_monotonic < _SAMPLE_INTERVAL_SEC:
        return
    _last_sample_monotonic = now
    current = vm_tx_bytes()
    if _last_value is None:
        _last_value = current
        return
    # Non-monotonic = counter reset (machine restart): take the new value
    # as the delta since the reset (the pre-reset gap is intentionally lost).
    delta = current - _last_value if current >= _last_value else current
    _last_value = current
    if delta > 0:
        clients_store.record_subscriber_egress(clerk_user_id, delta)
