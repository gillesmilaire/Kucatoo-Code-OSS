"""OpenRouter catalogue client — fetch, normalise, diff, cache, snapshot.

The catalogue is the reason this integration is maintainable: OpenRouter
publishes every model with machine-readable pricing, context, modalities,
tool support, reasoning efforts, rename pointers and expiry dates, so we derive
model configs instead of hand-writing them.

Rules that keep it cheap and safe:

* **One network path.** Only :func:`refresh` talks to the internet. Boot,
  registration and every request path read the cache or the committed snapshot,
  so an OpenRouter outage (or a developer with no network) cannot slow down or
  break the app.
* **Normalise once.** :func:`normalise_model` trims each entry to the fields we
  actually use and coerces every number, so nothing downstream has to trust a
  third-party payload shape.
* **Diff, never delete.** :func:`diff` reports added / removed / renamed /
  repriced models and appends them to a change log. Nothing is removed from the
  registry because it vanished upstream — see ``policy.derive_configs``.
* **Fail-open everywhere.** A bad response, a timeout or a corrupt cache
  degrades to the previous snapshot and an error note; never an exception into
  a request.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

CATALOG_URL = "https://openrouter.ai/api/v1/models"
CACHE_NAME = "openrouter_catalog.json"
CHANGES_NAME = "openrouter_changes.jsonl"
#: Committed baseline: curated + free models, so a cold or offline instance
#: still has the models we advertise by default.
SNAPSHOT_FILE = Path(__file__).resolve().parents[2] / "config" / "openrouter_snapshot.json"
DEFAULT_TIMEOUT = 20.0
#: How many change events the log keeps before it is trimmed.
CHANGE_LOG_LIMIT = 500


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _data_dir() -> Path:
    from model_harness import feature_flags

    return feature_flags.data_dir()


def cache_path() -> Path:
    return _data_dir() / CACHE_NAME


def changes_path() -> Path:
    return _data_dir() / CHANGES_NAME


# ── Normalisation ────────────────────────────────────────────────────

def _num(value: Any) -> Optional[float]:
    """Tolerant float (the catalogue sends prices as strings)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _price_per_1k(raw_pricing: dict, key: str, *, conservative: bool = False) -> float:
    """Per-1K USD price for ``prompt`` / ``completion`` / ``input_cache_read``.

    Some models publish time-of-day ``overrides`` (DeepSeek's peak/off-peak, for
    example). We keep the **base** rate as the config price — it is the sticker
    rate a customer sees on OpenRouter, and the *exact* per-request cost arrives
    in the response's ``usage.cost``, which already reflects whichever override
    applied. ``conservative=True`` returns the highest override instead, for
    callers that need a worst-case number (budget estimates).
    """
    candidates: list[float] = []
    base = _num((raw_pricing or {}).get(key))
    if base is not None:
        candidates.append(base)
    for override in (raw_pricing or {}).get("overrides") or []:
        if isinstance(override, dict):
            value = _num(override.get(key))
            if value is not None:
                candidates.append(value)
    if not candidates:
        return 0.0
    value = max(candidates) if conservative else candidates[0]
    return round(value * 1000.0, 6)


def _efforts(raw_reasoning: Any) -> list[str]:
    if not isinstance(raw_reasoning, dict):
        return []
    efforts = raw_reasoning.get("supported_efforts") or []
    return [str(e) for e in efforts if isinstance(e, (str, int, float))]


def normalise_model(raw: dict) -> Optional[dict]:
    """One catalogue entry → the fields we use (None when unusable)."""
    if not isinstance(raw, dict):
        return None
    model_id = str(raw.get("id") or "").strip()
    if not model_id or "/" not in model_id:
        return None
    params = [str(p) for p in (raw.get("supported_parameters") or [])]
    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    modalities = [str(m) for m in (architecture.get("input_modalities") or [])]
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    top = raw.get("top_provider") if isinstance(raw.get("top_provider"), dict) else {}
    expiration = raw.get("expiration_date")
    return {
        "id": model_id,
        "name": str(raw.get("name") or model_id),
        "vendor": model_id.split("/", 1)[0],
        "created": int(_num(raw.get("created")) or 0),
        "context_length": int(_num(raw.get("context_length")) or 0),
        "max_completion_tokens": int(_num(top.get("max_completion_tokens")) or 0),
        "canonical_slug": str(raw.get("canonical_slug") or ""),
        "alias_target": str(raw.get("alias_target") or ""),
        "expiration_date": str(expiration) if expiration else "",
        "description": str(raw.get("description") or "")[:400],
        "supported_parameters": params,
        "vision": "image" in modalities,
        "tools": "tools" in params,
        "structured_outputs": "structured_outputs" in params,
        "reasoning_efforts": _efforts(raw.get("reasoning")),
        "reasoning_mandatory": bool((raw.get("reasoning") or {}).get("mandatory"))
        if isinstance(raw.get("reasoning"), dict) else False,
        "cost_per_1k_input": _price_per_1k(pricing, "prompt"),
        "cost_per_1k_output": _price_per_1k(pricing, "completion"),
        "cost_per_1k_cached_input": _price_per_1k(pricing, "input_cache_read"),
        "free": (_num(pricing.get("prompt")) == 0.0
                 and _num(pricing.get("completion")) == 0.0),
        "per_request_limits": raw.get("per_request_limits") or None,
    }


def normalise(payload: Any) -> list[dict]:
    """A ``/models`` response (or a raw list) → normalised, de-duplicated models."""
    raw_models = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(raw_models, list):
        return []
    seen: dict[str, dict] = {}
    for raw in raw_models:
        model = normalise_model(raw)
        if model and model["id"] not in seen:
            seen[model["id"]] = model
    return sorted(seen.values(), key=lambda m: m["id"])


# ── Transport (the ONLY network call in this package) ────────────────

def fetch(timeout: float = DEFAULT_TIMEOUT) -> tuple[Optional[list[dict]], Optional[str]]:
    """Fetch and normalise the live catalogue. ``(models, error)``.

    The endpoint is public — no API key is needed (or sent), which is also why
    the catalogue can refresh before a customer has connected a key.
    """
    try:
        import requests

        resp = requests.get(CATALOG_URL, timeout=timeout)
        if resp.status_code >= 400:
            return None, f"HTTP {resp.status_code}"
        models = normalise(resp.json())
    except Exception as exc:  # requests missing, timeout, bad JSON…
        return None, str(exc)[:200]
    if not models:
        return None, "empty catalogue"
    return models, None


# ── Cache + committed snapshot ───────────────────────────────────────

def save_cache(models: list[dict], fetched_at: Optional[str] = None) -> bool:
    """Persist the catalogue to ``<DATA_DIR>/openrouter_catalog.json``."""
    payload = {"fetched_at": fetched_at or _now_iso(), "models": models}
    try:
        path = cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return True
    except OSError as exc:
        logger.warning("openrouter cache write failed: %s", exc)
        return False


def _read_catalog_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    models = data.get("models")
    if not isinstance(models, list):
        return {}
    clean = [m for m in models if isinstance(m, dict) and m.get("id")]
    if not clean:
        return {}
    return {"fetched_at": str(data.get("fetched_at") or ""),
            "source": str(data.get("source") or path.name),
            "models": clean}


def load_cached() -> dict:
    """The last successful live catalogue ({} when none)."""
    data = _read_catalog_file(cache_path())
    if data:
        data["source"] = "cache"
    return data


def load_snapshot() -> dict:
    """The committed baseline catalogue ({} when missing)."""
    data = _read_catalog_file(SNAPSHOT_FILE)
    if data:
        data["source"] = "snapshot"
    return data


def boot_models() -> dict:
    """What registration should use: live cache first, then the snapshot.

    Never touches the network — boot must stay fast and offline-safe.
    """
    cached = load_cached()
    if cached:
        return cached
    return load_snapshot()


# ── Diff + change log ────────────────────────────────────────────────

def diff(old_models: list[dict], new_models: list[dict]) -> dict:
    """What changed between two catalogue snapshots."""
    old = {m["id"]: m for m in old_models if isinstance(m, dict) and m.get("id")}
    new = {m["id"]: m for m in new_models if isinstance(m, dict) and m.get("id")}
    renamed: list[dict] = []
    for model_id, model in new.items():
        target = model.get("alias_target")
        if target and target in old and target not in new:
            renamed.append({"from": target, "to": model_id})
    repriced: list[dict] = []
    for model_id in set(old) & set(new):
        before, after = old[model_id], new[model_id]
        if (before.get("cost_per_1k_input") != after.get("cost_per_1k_input")
                or before.get("cost_per_1k_output") != after.get("cost_per_1k_output")):
            repriced.append({
                "id": model_id,
                "from": [before.get("cost_per_1k_input"), before.get("cost_per_1k_output")],
                "to": [after.get("cost_per_1k_input"), after.get("cost_per_1k_output")],
            })
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "renamed": renamed,
        "repriced": repriced,
    }


def _append_change(event: dict) -> None:
    try:
        path = changes_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("openrouter change log write failed: %s", exc)


def _trim_change_log() -> None:
    path = changes_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) <= CHANGE_LOG_LIMIT:
        return
    try:
        path.write_text("\n".join(lines[-CHANGE_LOG_LIMIT:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def changes(limit: int = 50) -> list[dict]:
    """Recorded catalogue changes, newest first (fail-open)."""
    try:
        raw = changes_path().read_text(encoding="utf-8")
    except OSError:
        return []
    rows: list[dict] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return list(reversed(rows))[:limit]


# ── Refresh ──────────────────────────────────────────────────────────

def refresh(timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Fetch the catalogue, record the diff, and update the cache.

    Returns ``{ok, fetched_at, count, diff, error}``. The only function here
    that reaches the network; callers are the operator button (P3) and the
    optional scheduler job.
    """
    previous = load_cached() or load_snapshot()
    models, error = fetch(timeout=timeout)
    if models is None:
        event = {"ts": _now_iso(), "kind": "refresh_failed", "error": error}
        _append_change(event)
        return {"ok": False, "error": error, "count": len(previous.get("models") or []),
                "diff": {}, "fetched_at": previous.get("fetched_at", "")}

    delta = diff(previous.get("models") or [], models)
    fetched_at = _now_iso()
    save_cache(models, fetched_at=fetched_at)
    event = {"ts": fetched_at, "kind": "refresh", "count": len(models),
             "added": delta["added"][:50], "removed": delta["removed"][:50],
             "renamed": delta["renamed"][:20], "repriced": delta["repriced"][:20],
             "added_count": len(delta["added"]),
             "removed_count": len(delta["removed"])}
    _append_change(event)
    _trim_change_log()
    logger.info("openrouter catalogue refreshed: %d models (+%d/-%d)",
                len(models), len(delta["added"]), len(delta["removed"]))
    return {"ok": True, "fetched_at": fetched_at, "count": len(models),
            "diff": delta, "error": None}


def disabled() -> bool:
    """Kill switch: ``DISABLE_OPENROUTER=1`` turns the whole integration off."""
    return (os.environ.get("DISABLE_OPENROUTER") or "").strip().lower() in (
        "1", "true", "yes", "on")
