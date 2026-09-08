"""Runtime feature flags persisted at <DATA_DIR>/feature_flags.json.

Settings-page toggles (fleet telemetry opt-in, memory recall, review pass)
persist here and are read at runtime by the relevant subsystems. A flag that is
absent from the file resolves to None so each reader can fall back to its own
env / config default. Fail-open throughout: a missing or corrupt file never
raises.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

#: The flags surfaced on the Settings page, with their default values.
DEFAULT_FLAGS = {
    "fleet_telemetry_opt_in": False,
    "memory_recall_enabled": True,
    "review_pass_enabled": False,
}


def _data_dir() -> Path:
    return Path(
        os.environ.get("HARNESS_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "data"
    )


def _flags_file() -> Path:
    return _data_dir() / "feature_flags.json"


def _read_raw() -> dict:
    """The raw stored flags dict, or {} when missing/corrupt (never raises)."""
    path = _flags_file()
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return stored if isinstance(stored, dict) else {}


def read_flags() -> dict:
    """All flags with defaults applied (used by the Settings page + API)."""
    data = dict(DEFAULT_FLAGS)
    stored = _read_raw()
    for key in DEFAULT_FLAGS:
        if key in stored:
            data[key] = bool(stored[key])
    return data


def get_flag(name: str) -> bool | None:
    """The persisted value for name, or None when never set."""
    stored = _read_raw()
    if name not in stored:
        return None
    return bool(stored[name])


def set_flag(name: str, value: bool) -> None:
    """Persist one flag. Unknown names are simply stored (fail-open)."""
    stored = _read_raw()
    stored[name] = bool(value)
    path = _flags_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stored, indent=2), encoding="utf-8")


def fleet_telemetry_opt_in() -> bool:
    """Fleet telemetry opt-in (Settings toggle wins; env is the fallback)."""
    flag = get_flag("fleet_telemetry_opt_in")
    if flag is not None:
        return flag
    return (os.environ.get("FLEET_TELEMETRY_OPT_IN") or "").strip().lower() in (
        "1", "true", "yes", "on")


def memory_recall_enabled(default: bool = True) -> bool:
    """Memory recall on/off (Settings toggle wins; env, then default)."""
    flag = get_flag("memory_recall_enabled")
    if flag is not None:
        return flag
    raw = (os.environ.get("DIRECT_CHAT_MEMORY_RECALL") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    return default


def review_pass_enabled(default: bool = False) -> bool:
    """Argus review pass on/off (Settings toggle wins; env, then default)."""
    flag = get_flag("review_pass_enabled")
    if flag is not None:
        return flag
    raw = (os.environ.get("REVIEW_PASS_ENABLED") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    return default
