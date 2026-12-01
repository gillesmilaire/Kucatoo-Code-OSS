"""Runtime feature flags persisted at <DATA_DIR>/feature_flags.json.

Settings-page toggles (fleet telemetry opt-in, memory recall, review pass)
persist here and are read at runtime by the relevant subsystems. A flag that is
absent from the file resolves to None so each reader can fall back to its own
env / config default. Fail-open throughout: a missing or corrupt file never
raises.

Fleet-slot *offers* are NOT a flag here: each slot tier has its own on/off
switch in Settings, stored per tier in clients.db ``tier_config`` exactly like
the hosting plans (see ``model_harness/web/fleet_tiers.py``) — one mechanism,
one source of truth, per-tier marketing control.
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
    "acceptance_review_enabled": False,
    #: Operator reliability memory: capture review findings + operator
    #: corrections into the defect ledger (local, operator-only store). Capture
    #: is cheap and always-on by default; the *proposals* still need a human.
    "defect_ledger_enabled": True,
    #: Operator "intense session": arms a live supervision session that may
    #: pause and steer a running query. Off by default — authority is granted
    #: per session, never standing.
    "supervisor_authority_enabled": False,
    #: OpenRouter BYOK models. On by default: the integration is inert without
    #: the customer's own key (BYOK only), so it cannot spend our money.
    #: Kill switch: DISABLE_OPENROUTER=1 forces the whole package off.
    "openrouter_enabled": True,
    #: Expose the long tail (every tool-capable model, ~380) instead of the
    #: curated set plus free models. Off by default — a 400-row picker is not a
    #: feature for a novice. Operators can also use OPENROUTER_SETS.
    "openrouter_all_models": False,
    #: Read-only production diagnosis. Operator-only Settings toggle; the env
    #: boot default and DISABLE_PRODUCTION_OPS_READ kill switch remain available.
    "production_ops_read_enabled": False,
    #: Fleet orchestrator: arms the multi-CLI worker API on THIS instance.
    #: Authority-granting (dispatches work; the Fly provisioner can create
    #: machines), so OFF by default, operator-only, and the env kill switch
    #: beats it. A deployment that wants it from boot sets
    #: KUCATOO_ORCHESTRATOR_ENABLED=1 (see fly.pilot.toml); an operator can then
    #: arm or disarm live from Settings without a redeploy.
    "orchestrator_enabled": False,
    #: Cross-provider failover: when the model you picked stops answering, the
    #: query continues on a substitute — the same model via OpenRouter (only
    #: with YOUR funded key, we never hold one) or a same-class Chinese
    #: provider. Kill switch: DISABLE_FAILOVER=1, which beats this flag.
    #: See docs/plan/cross-provider-failover-2026-09-12.md.
    "failover_enabled": True,
}

_TRUTHY = ("1", "true", "yes", "on")


def _resolve(
    flag: str,
    enable_env: str,
    kill_env: str,
    default: bool,
) -> tuple[bool, str]:
    """(effective value, where it came from) for a flag with an env override.

    Precedence, most authoritative first:

    1. ``kill_env`` — a hard OFF that beats everything, so a capability can
       always be shut off without touching the UI or the flag file.
    2. the stored flag — the operator's live decision, which is what makes a
       Settings toggle meaningful on a deployment whose environment says "on".
    3. ``enable_env`` — the boot/deploy default (strictly ``"1"``, matching the
       historical reading of KUCATOO_ORCHESTRATOR_ENABLED).
    4. ``default`` — off unless a caller says otherwise.

    The SOURCE is returned because a bare boolean cannot be shown honestly in a
    UI: displaying "off" while the environment forces it on is a lie the
    operator would act on.
    """
    raw_kill = (os.environ.get(kill_env) or "").strip().lower()
    if raw_kill in _TRUTHY:
        return False, "kill-switch"
    stored = get_flag(flag)
    if stored is not None:
        return stored, "settings"
    raw = (os.environ.get(enable_env) or "").strip()
    if raw:
        return raw == "1", "environment"
    return default, "default"


def production_ops_read_state() -> tuple[bool, str]:
    """Resolve the read-only production diagnosis gate and its source."""
    raw_kill = (os.environ.get("DISABLE_PRODUCTION_OPS_READ") or "").strip().lower()
    if raw_kill in _TRUTHY:
        return False, "kill-switch"
    stored = get_flag("production_ops_read_enabled")
    if stored is not None:
        return stored, "settings"
    raw = (os.environ.get("PRODUCTION_OPS_READ_ENABLED") or "").strip().lower()
    if raw:
        return raw in _TRUTHY, "environment"
    return DEFAULT_FLAGS["production_ops_read_enabled"], "default"


def orchestrator_enabled() -> tuple[bool, str]:
    """Whether the fleet orchestrator is armed, and why.

    Kill switch ``DISABLE_ORCHESTRATOR=1`` wins, so the surface can always be
    shut off without a UI or a flag-file edit.
    """
    return _resolve("orchestrator_enabled", "KUCATOO_ORCHESTRATOR_ENABLED",
                    "DISABLE_ORCHESTRATOR", DEFAULT_FLAGS["orchestrator_enabled"])


def failover_enabled() -> tuple[bool, str]:
    """Whether cross-provider failover is armed, and why.

    On by default — unlike the orchestrator it grants no authority and creates
    no machines; its worst case is a query that finishes instead of failing.
    Kill switch ``DISABLE_FAILOVER=1`` wins over the stored flag, so an operator
    can always stop substitutions without a redeploy.
    """
    return _resolve("failover_enabled", "KUCATOO_FAILOVER_ENABLED",
                    "DISABLE_FAILOVER", DEFAULT_FLAGS["failover_enabled"])


def effective_snapshot() -> dict:
    """Effective value + source for the flags that have an env override.

    Lets the Settings page say "on (from the environment)" instead of showing a
    checkbox that contradicts what the instance is actually doing.
    """
    orchestrator, orch_source = orchestrator_enabled()
    failover, fail_source = failover_enabled()
    production_read, production_read_source = production_ops_read_state()
    return {
        "production_ops_read_enabled": {
            "effective": production_read,
            "source": production_read_source,
            "stored": get_flag("production_ops_read_enabled"),
        },
        "orchestrator_enabled": {
            "effective": orchestrator,
            "source": orch_source,
            "stored": get_flag("orchestrator_enabled"),
        },
        "failover_enabled": {
            "effective": failover,
            "source": fail_source,
            "stored": get_flag("failover_enabled"),
        },
    }


def data_dir() -> Path:
    """The harness data directory (``HARNESS_DATA_DIR`` → ``DATA_DIR`` → data)."""
    return Path(
        os.environ.get("HARNESS_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "data"
    )


def _data_dir() -> Path:
    return data_dir()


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


def acceptance_review_enabled(default: bool = False) -> bool:
    """Post-success acceptance review on/off (Settings, env, then default)."""
    flag = get_flag("acceptance_review_enabled")
    if flag is not None:
        return flag
    raw = (os.environ.get("ACCEPTANCE_REVIEW_ENABLED") or "").strip().lower()
    if raw:
        return raw in _TRUTHY
    return default


def defect_ledger_enabled(default: bool = True) -> bool:
    """Defect-ledger capture on/off (Settings toggle wins; env, then default).

    Capture only: recording a review finding or an operator correction never
    changes a run. The miner's proposals remain operator-gated regardless.
    """
    flag = get_flag("defect_ledger_enabled")
    if flag is not None:
        return flag
    raw = (os.environ.get("DEFECT_LEDGER_ENABLED") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    return default


def supervisor_authority_enabled(default: bool = False) -> bool:
    """Live-supervision authority on/off (Settings toggle wins; env, default).

    Env revert: ``DISABLE_SUPERVISOR_AUTHORITY=1`` wins over the stored flag so
    a runaway session can always be shut off without touching the UI.
    """
    raw = (os.environ.get("DISABLE_SUPERVISOR_AUTHORITY") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return False
    flag = get_flag("supervisor_authority_enabled")
    if flag is not None:
        return flag
    raw = (os.environ.get("SUPERVISOR_AUTHORITY_ENABLED") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    return default
