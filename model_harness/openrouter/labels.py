"""Agentic labels for OpenRouter models — earned, dated, never assumed.

A model is only offered for agent work when the label says so. Four states:

    agentic-verified   passed the probe (P2 writes these, with a date)
    agentic-asserted   curated by the operator/AI with a stated rationale and
                       a date, pending its first probe (bootstrap only)
    utility            can't drive an agent loop (no tool support, or the probe
                       failed) — usable for direct chat and the harness's own
                       single-call roles, never for agent runs
    unprobed           seen in the catalogue, not yet judged — not offered

The store is a small JSON map at ``<DATA_DIR>/openrouter_agentic.json``; the
probe (``operator/openrouter_probe.py``, P2) writes it and everything else
reads it, so a label can never drift from the evidence that produced it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STORE_NAME = "openrouter_agentic.json"

VERIFIED = "agentic-verified"
ASSERTED = "agentic-asserted"
UTILITY = "utility"
UNPROBED = "unprobed"
LABELS = (VERIFIED, ASSERTED, UTILITY, UNPROBED)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()[:10]


def store_path() -> Path:
    from model_harness import feature_flags

    return feature_flags.data_dir() / STORE_NAME


def load() -> dict[str, dict]:
    """The label store (fail-open: a corrupt file reads as empty)."""
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def save(entries: dict[str, dict]) -> bool:
    try:
        path = store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries, indent=2, sort_keys=True),
                        encoding="utf-8")
        return True
    except OSError as exc:
        logger.warning("openrouter label store write failed: %s", exc)
        return False


def set_label(model_id: str, label: str, **fields) -> dict:
    """Record one model's label (merging with anything already stored)."""
    if label not in LABELS:
        raise ValueError(f"unknown label: {label}")
    entries = load()
    entry = dict(entries.get(model_id) or {})
    entry.update({"label": label, "updated_at": _now_iso(), **fields})
    entries[model_id] = entry
    save(entries)
    return entry


def label_for(model_id: str, *, asserted_ids: tuple[str, ...] = (),
              entries: Optional[dict[str, dict]] = None) -> str:
    """The effective label for a model id.

    Explicit store entries win; otherwise a curated/asserted id is ``asserted``
    and everything else is ``unprobed``. Note the store can *demote* a curated
    model (a failed probe writes ``utility``), which is the point: evidence
    beats the list.
    """
    entries = entries if entries is not None else load()
    entry = entries.get(model_id) or {}
    label = str(entry.get("label") or "")
    if label in LABELS:
        return label
    if model_id in asserted_ids:
        return ASSERTED
    return UNPROBED


def is_agentic(label: str) -> bool:
    """True when a label permits agent runs (fleet, workers, agent queries)."""
    return label in (VERIFIED, ASSERTED)


def describe(label: str) -> str:
    """Short customer-facing meaning for a label."""
    return {
        VERIFIED: "agentic verified",
        ASSERTED: "agentic (operator-asserted, pending probe)",
        UTILITY: "chat only — not for agent work",
        UNPROBED: "not yet verified for agent work",
    }.get(label, label)
