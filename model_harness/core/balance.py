"""
Provider account balance / quota reporting for cost-aware advisement.

Who exposes what (researched 2026-08-14; see docs/wiki for links):

  deepseek    ``GET https://api.deepseek.com/user/balance``    OFFICIAL, CNY
  kimi        ``GET https://api.moonshot.ai/v1/users/me/balance``
              (intl, USD; the .cn twin returns CNY; the api.kimi.com
              coding-plan base is tried last)                   OFFICIAL
  glm (z.ai)  ``GET https://api.z.ai/api/monitor/usage/quota/limit``
              + the open.bigmodel.cn twin — no official balance API
              exists (open SDK feature request), these are
              community-discovered                          UNDOCUMENTED,
              schema unknown -> raw passthrough, best-effort
  openrouter  ``GET https://openrouter.ai/api/v1/credits``     OFFICIAL, USD
  qwen        none public with a DashScope model key (Alibaba's BSS
              balance API needs RAM account credentials)      UNSUPPORTED
  minimax     none public                                     UNSUPPORTED

Providers report usage with a LAG of minutes behind actual spend, and
every check is a network round-trip with the account's API key. So
results are cached per provider (TTL, default 10 min, staggered with a
short inter-provider delay) and stamped ``fetched_at`` — consumers must
present them as approximate ("as of HH:MM"), never real-time. Costs in
this app are USD; CNY balances get an ``usd_estimate`` via
``CNY_PER_USD`` (approximate, env-overridable).

Never raises: every provider error is captured in its entry as
``{"ok": False, "error": ...}``.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Approximate conversion for advising only — NOT billing math.
CNY_PER_USD = float(os.environ.get("CNY_PER_USD") or "7.2")

# Cache TTL (seconds) + politeness delay between provider reads. The TTL
# exists because provider-side usage reporting lags actual spend; the
# delay avoids bursting the providers' auth endpoints.
DEFAULT_TTL_SECONDS = 600
_INTER_PROVIDER_DELAY = 0.25
_HTTP_TIMEOUT = 6.0

# Candidate endpoints per provider, tried in order until one answers
# with parseable JSON. ``source`` is surfaced so the UI can flag
# undocumented data.
_CANDIDATES: dict[str, list[dict]] = {
    "deepseek": [
        {"url": "https://api.deepseek.com/user/balance",
         "source": "official", "currency": "CNY"},
    ],
    "kimi": [
        {"url": "https://api.moonshot.ai/v1/users/me/balance",
         "source": "official", "currency": "USD"},
        {"url": "https://api.moonshot.cn/v1/users/me/balance",
         "source": "official", "currency": "CNY"},
        {"url": "https://api.kimi.com/v1/users/me/balance",
         "source": "official", "currency": None},
    ],
    "glm": [
        {"url": "https://api.z.ai/api/monitor/usage/quota/limit",
         "source": "undocumented", "currency": None},
        {"url": "https://open.bigmodel.cn/api/monitor/usage/quota/limit",
         "source": "undocumented", "currency": None},
    ],
    "openrouter": [
        {"url": "https://openrouter.ai/api/v1/credits",
         "source": "official", "currency": "USD"},
    ],
}

# Providers with no public balance/quota API reachable with a model key.
_UNSUPPORTED = {
    "qwen": "no public balance API with a DashScope model key "
            "(Alibaba's BSS API needs RAM account credentials)",
    "minimax": "no public balance API",
}

_CACHE: dict[str, dict] = {}
_LOCK = threading.Lock()


def cache_key(provider: str, api_key: str) -> str:
    """Cache identity for one provider + credential.

    Keyed on the credential, not just the provider. Once customers can supply
    their own keys (BYOK), a provider-only cache serves one account's balance to
    another — a correctness bug in the UI and, since failover consults this
    cache to decide whether a customer's key can pay, a routing bug too. The
    digest is truncated; it identifies a key without storing it.
    """
    import hashlib

    fingerprint = hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:12]
    return f"{provider}:{fingerprint}"


def cached_entry(provider: str, api_key: str) -> Optional[dict]:
    """The last cached balance entry for this exact credential, or None.

    Never fetches. Callers on a latency-sensitive path (failover deciding
    whether an OpenRouter key is worth trying) must not trigger a network call
    while the user is already waiting on a failure.
    """
    with _LOCK:
        entry = _CACHE.get(cache_key(provider, api_key))
    if entry is None:
        return None
    out = dict(entry)
    out.pop("_fetched_ts", None)
    return out


def _http_get_json(url: str, api_key: str) -> tuple:
    """Default transport: one GET with the Bearer key. Returns
    ``(status, json_or_None, error_or_None)``. Injectable for tests."""
    try:
        import httpx

        resp = httpx.get(
            url, headers={"Authorization": f"Bearer {api_key}"},
            timeout=_HTTP_TIMEOUT,
        )
    except Exception as exc:
        return 0, None, str(exc)[:200]
    try:
        return resp.status_code, resp.json(), None
    except Exception:
        return resp.status_code, None, "response was not JSON"


def providers_with_keys(registry: dict) -> dict[str, str]:
    """{provider: api_key} for every provider that has at least one
    registered model with a resolvable key (models of one provider share
    the key)."""
    out: dict[str, str] = {}
    for cfg in (registry or {}).values():
        provider = getattr(cfg, "provider", None)
        if not provider or provider in out:
            continue
        try:
            key = cfg.get_api_key()
        except Exception:
            key = None
        if key:
            # Coding-plan marker (see fetch_provider_balances): when the
            # provider's api_base is the coding-plan host, prefix the key
            # so the fetch short-circuits instead of 401-ing.
            base = str(getattr(cfg, 'api_base', '') or '')
            if 'api.kimi.com' in base:
                key = 'coding-plan:' + key
            out[provider] = key
    return out


def _pick_primary_currency(infos: list[dict]) -> dict:
    """Prefer USD, then CNY, independent of provider array ordering."""
    for wanted in ("USD", "CNY"):
        for info in infos:
            if info["currency"] == wanted:
                return info
    return infos[0]


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize(provider: str, payload: dict) -> dict:
    """Provider-specific JSON -> normalized balance and availability data."""
    if provider == "deepseek":
        infos: list[dict] = []
        for info in payload.get("balance_infos") or []:
            if not isinstance(info, dict):
                continue
            total = _num(info.get("total_balance"))
            if total is None:
                continue
            infos.append({
                "currency": str(info.get("currency") or "CNY").upper(),
                "total_balance": total,
                "granted_balance": _num(info.get("granted_balance")),
                "topped_up_balance": _num(info.get("topped_up_balance")),
            })
        raw_available = payload.get("is_available")
        available = raw_available if isinstance(raw_available, bool) else None
        if not infos:
            return {
                "balance": None, "currency": "CNY", "available": available,
                "granted_balance": None, "topped_up_balance": None, "infos": [],
            }
        primary = _pick_primary_currency(infos)
        return {
            "balance": primary["total_balance"],
            "currency": primary["currency"],
            "granted_balance": primary["granted_balance"],
            "topped_up_balance": primary["topped_up_balance"],
            "available": available,
            "infos": infos,
        }
    if provider == "kimi":
        bal = _num(payload.get("available_balance"))
        if bal is None:  # some builds nest under data
            bal = _num((payload.get("data") or {}).get("available_balance"))
        return {"balance": bal, "currency": None}
    if provider == "openrouter":
        data = payload.get("data") or {}
        credits = _num(data.get("total_credits"))
        usage = _num(data.get("total_usage")) or 0.0
        if credits is not None:
            return {"balance": round(credits - usage, 2),
                    "currency": "USD"}
        return {"balance": None, "currency": "USD"}
    if provider == "glm":
        # Schema unknown (undocumented) — best-effort: first numeric field
        # whose name looks like a balance/quota/limit/remain value wins;
        # the raw payload (truncated) rides along for the UI/viewer.
        wanted = ("balance", "quota", "limit", "remain", "available",
                  "total")
        found = None
        for key, value in payload.items():
            if any(w in str(key).lower() for w in wanted):
                num = _num(value)
                if num is not None:
                    found = num
                    break
        raw = str(payload)[:400]
        return {"balance": found, "currency": None, "raw": raw}
    return {"balance": None, "currency": None}


def _usd_estimate(balance: Optional[float],
                  currency: Optional[str]) -> Optional[float]:
    if balance is None:
        return None
    if (currency or "").upper() == "USD":
        return round(balance, 2)
    if (currency or "").upper() == "CNY":
        return round(balance / CNY_PER_USD, 2)
    return None  # unknown currency — advise on the raw number only


def fetch_provider_balances(
    keys_by_provider: dict[str, str],
    *,
    refresh: bool = False,
    fetch_fn: Optional[Callable[[str, str], tuple]] = None,
    ttl_seconds: Optional[float] = None,
    now: Optional[Callable[[], datetime]] = None,
) -> dict[str, dict]:
    """Balance for every provider in ``keys_by_provider`` (cached).
    Returns ``{provider: {ok, source, endpoint, currency, balance,
    usd_estimate, fetched_at, cached, error?, raw?}}``. ``fetch_fn`` and
    ``now`` are injectable for tests. Never raises."""
    fetch_fn = fetch_fn or _http_get_json
    now = now or datetime.now
    ttl = DEFAULT_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    fresh_threshold = time.time() - ttl

    out: dict[str, dict] = {}
    first_live = True
    for provider, api_key in keys_by_provider.items():
        identity = cache_key(provider, api_key)
        with _LOCK:
            cached = _CACHE.get(identity)
        if (cached is not None and not refresh
                and cached.get("_fetched_ts", 0) >= fresh_threshold):
            entry = dict(cached)
            entry.pop("_fetched_ts", None)
            entry["cached"] = True
            out[provider] = entry
            continue

        # Coding-plan short-circuit (2026-08-15): a Kimi CODING-PLAN key
        # (api.kimi.com) is a different credential universe from the
        # moonshot platform — its balance endpoints 401 and api.kimi.com
        # has none (404). Don't hammer three dead endpoints per refresh;
        # report a clean known-answer instead. Detected from the live
        # default-model api_base passed via keys_by_provider marker.
        if provider == 'kimi' and api_key.startswith('coding-plan:'):
            entry = {'ok': True, 'source': 'coding-plan', 'endpoint': None,
                     'currency': None, 'balance': None,
                     'usd_estimate': None,
                     'note': ('Kimi coding plan - no balance API; usage '
                              'is counted locally per model/token.')}
            entry['fetched_at'] = now().isoformat(timespec='seconds')
            entry['cached'] = False
            out[provider] = entry
            continue

        if provider in _UNSUPPORTED:
            entry = {"ok": False, "source": "none", "endpoint": None,
                     "currency": None, "balance": None,
                     "usd_estimate": None, "error": _UNSUPPORTED[provider]}
        else:
            if not first_live:
                # Short delay between live reads (lag compensation is the
                # TTL + fetched_at stamp; this just avoids bursting).
                time.sleep(_INTER_PROVIDER_DELAY)
            first_live = False
            entry = _fetch_one(provider, api_key, fetch_fn)
        entry["fetched_at"] = now().isoformat(timespec="seconds")
        entry["cached"] = False
        out[provider] = entry
        if entry.get("ok"):
            with _LOCK:
                stored = dict(entry)
                stored["_fetched_ts"] = time.time()
                _CACHE[identity] = stored
    return out


def _fetch_one(provider: str, api_key: str,
               fetch_fn: Callable[[str, str], tuple]) -> dict:
    errors = []
    for cand in _CANDIDATES.get(provider, []):
        status, payload, err = fetch_fn(cand["url"], api_key)
        if err:
            errors.append(f"{cand['url']}: {err}")
            continue
        if status != 200 or not isinstance(payload, dict):
            errors.append(f"{cand['url']}: HTTP {status}")
            continue
        norm = _normalize(provider, payload)
        # Empty DeepSeek balance rows and unknown GLM schemas are successful
        # responses, not endpoint failures.
        if norm.get("balance") is None and provider not in {"glm", "deepseek"}:
            errors.append(f"{cand['url']}: no balance field in response")
            continue
        currency = norm.get("currency") or cand["currency"]
        entry = {
            "ok": True, "source": cand["source"], "endpoint": cand["url"],
            "currency": currency, "balance": norm.get("balance"),
            "usd_estimate": _usd_estimate(norm.get("balance"), currency),
            # Unknown (None) is deliberately distinct from unavailable.
            "available": norm.get("available"),
        }
        if norm.get("balance") is None:
            entry["note"] = "provider reported no balance rows"
        for field in ("granted_balance", "topped_up_balance"):
            if norm.get(field) is not None:
                entry[field] = norm[field]
        if norm.get("infos"):
            entry["infos"] = norm["infos"]
        if "raw" in norm:
            entry["raw"] = norm["raw"]
        return entry
    return {"ok": False, "source": "none", "endpoint": None,
            "currency": None, "balance": None, "usd_estimate": None,
            "available": None,
            "error": "; ".join(errors)[:300] or "no endpoint configured"}


def clear_cache() -> None:
    """Test/ops helper."""
    with _LOCK:
        _CACHE.clear()
