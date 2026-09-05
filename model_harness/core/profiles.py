"""
Model profiles — per-model data overlays for the optimization loop
(docs/plan/model-profile-optimization-loop-2026-08-11.md, Stage A).

A profile is a versioned JSON file in git at
``config/model_profiles/<model_id>.json`` (override the directory with the
``MODEL_PROFILES_DIR`` env var, used by tests). All fields are optional;
absent means "harness default". Unknown keys are ignored (lenient
validation) so newer profile versions stay readable by older harnesses.

Schema::

    {
      "model_id": "deepseek-v4-flash",
      "version": 1,
      "system_prompt_suffix": "...",          # appended to the system prompt
      "temperature": 0.2,                     # default temperature override
      "agent": {"max_steps": 40},             # agent budget override
      "mode_addenda": {"explore": "...",      # appended after the mode policy
                       "plan": "...", "write_test": "...",
                       "write_no_test": "..."},
      "task_affinity": ["code", "plan"],      # biases pre-flight model
                                               # suggestions (query_intent.py)
      "tool_hints": {"<tool_name>": "..."},   # RESERVED — parsed but not
                                              # applied (no clean seam yet)
      "notes": "provenance / rationale"
    }

Application rules (documented here because they are policy, not mechanics):

- ``system_prompt_suffix``: appended after ``ProviderConfig.system_prompt``
  on the direct request path (mesh/adapter.py) and at the very end of the
  composed agent system prompt (agents/base.py ``_system_prompt_with_mode``).
- ``temperature``: wins over ``ProviderConfig.temperature`` when the caller
  did not pass an explicit temperature. ``lock_temperature`` models ignore
  it (their mandated value always wins); ``omit_temperature`` models never
  send any temperature, profile or otherwise.
- ``agent.max_steps``: overrides the caller's value only when the caller
  left it at the harness default (``BaseAgent`` default 10; the web query
  route's default 60). An explicitly chosen budget always wins over the
  profile.
- ``mode_addenda``: appended after ``POLICIES[mode].system_prompt_addendum``
  in ``BaseAgent._system_prompt_with_mode()``.

Profiles are global per model (unlike BYOK user keys), so a plain
module-level cache keyed by model_id is enough — no contextvar. The cache
re-reads the file when its mtime changes, so edits take effect on the next
run without a restart (adapters cache clients, but the profile is consulted
at request-build time, not client-build time).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# config/model_profiles/ lives at the project root (two levels up from
# model_harness/core/).
_DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[2] / "config" / "model_profiles"

# {model_id: (mtime_ns, profile_dict)}
_cache: dict[str, tuple[int, dict]] = {}


def profiles_dir() -> Path:
    """Directory holding profile JSON files (env override wins)."""
    override = os.environ.get("MODEL_PROFILES_DIR")
    return Path(override) if override else _DEFAULT_PROFILES_DIR


def load_profile(model_id: Optional[str]) -> dict:
    """Load the profile for ``model_id`` (cached, re-read on mtime change).

    Returns ``{}`` when the file is missing or unparseable — profiles are
    strictly optional overlays and must never break the request path.
    """
    if not model_id:
        return {}
    path = profiles_dir() / f"{model_id}.json"
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        _cache.pop(model_id, None)
        return {}
    cached = _cache.get(model_id)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Ignoring unreadable model profile %s: %s", path, e)
        return {}
    profile = raw if isinstance(raw, dict) else {}
    _cache[model_id] = (mtime, profile)
    return profile


def clear_cache() -> None:
    """Drop all cached profiles (test helper)."""
    _cache.clear()


# ──────────────────────────────────────────────────────────────
# Accessors — one per profile field, all tolerant of missing data
# ──────────────────────────────────────────────────────────────

def get_version(model_id: Optional[str]) -> Optional[int]:
    """Profile version int, or None when no profile declares one."""
    version = load_profile(model_id).get("version")
    return version if isinstance(version, int) else None


def get_system_prompt_suffix(model_id: Optional[str]) -> str:
    """``system_prompt_suffix`` string, or "" when unset."""
    suffix = load_profile(model_id).get("system_prompt_suffix")
    return suffix if isinstance(suffix, str) else ""


def get_temperature(model_id: Optional[str]) -> Optional[float]:
    """``temperature`` float, or None when unset."""
    temp = load_profile(model_id).get("temperature")
    return float(temp) if isinstance(temp, (int, float)) else None


def get_agent_max_steps(model_id: Optional[str]) -> Optional[int]:
    """``agent.max_steps`` int, or None when unset."""
    agent = load_profile(model_id).get("agent")
    if isinstance(agent, dict):
        steps = agent.get("max_steps")
        if isinstance(steps, int) and steps > 0:
            return steps
    return None


def get_mode_addendum(model_id: Optional[str], mode: Optional[str]) -> str:
    """``mode_addenda[mode]`` string, or "" when unset."""
    if not mode:
        return ""
    addenda = load_profile(model_id).get("mode_addenda")
    if isinstance(addenda, dict):
        text = addenda.get(str(mode))
        if isinstance(text, str):
            return text
    return ""


def get_task_affinity(model_id: Optional[str]) -> list[str]:
    """``task_affinity`` list (e.g. ``["code", "plan"]``), or [] when unset.

    Optional add-only field used by the pre-flight intent classifier
    (docs/plan/ux-mode-model-injection-plan-2026-09-03.md, Phase 1) to bias
    model suggestions toward models whose profile declares affinity for the
    detected task tier. Lenient by design: non-list values yield [].
    """
    affinity = load_profile(model_id).get("task_affinity")
    if isinstance(affinity, list):
        return [str(a) for a in affinity if isinstance(a, str)]
    return []


def compose_system_prompt(
    model_id: Optional[str],
    config_system_prompt: str = "",
    caller_system_prompt: str = "",
) -> str:
    """Join config prompt, caller prompt, and the profile suffix (in that
    order), skipping empty parts. Used by the adapter's direct-request path.
    """
    parts = [
        p for p in (
            config_system_prompt,
            caller_system_prompt,
            get_system_prompt_suffix(model_id),
        )
        if p
    ]
    return "\n\n".join(parts)
