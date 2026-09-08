"""
Console reading for providers WITHOUT a balance API — an automated
browser (Playwright, persistent profile) visits the provider consoles and
reads the quota/balance numbers the logged-in page shows.

Why: qwen (Alibaba Model Studio) and minimax expose no public balance API
reachable with a model key, and z.ai's coding-plan usage lives only on
its console (the API endpoint in ``balance.py`` is undocumented and
pay-as-you-go shaped). The user authenticates to these consoles with
Google SSO — ONCE, in the headed login window — and the persistent
profile under ``<DATA_DIR>/browser_profile`` keeps those sessions so
later reads run headless.

Reads are: launch persistent context -> open page -> wait for the SPA ->
detect a login wall -> extract the number -> close. Extraction is
config-driven and deliberately defensive (consoles change): first try
CSS selectors whose class/test-id mentions balance/quota, then a
keyword-adjacent amount scan over the visible text. The raw text snippet
rides along in ``raw`` so a mis-parse can be tuned by inspection.

Entries look like ``balance.py``'s (``source: "browser"``) so the same
UI pipeline renders them. Never raises; Playwright missing -> explicit
install hint. URLs mirror Settings' ``_PROVIDER_LINKS`` (single source
of truth for humans; duplicated here so core/ never imports web/).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from model_harness.core import balance as _balance

logger = logging.getLogger(__name__)

# Persistent Chromium profile — keeps Google-authenticated console
# sessions between reads. Same DATA_DIR resolution as balance.py.
_PROFILE_DIRNAME = "browser_profile"

# Per-provider read config. ``markers``: visible strings that mean "not
# logged in". ``selectors``: tried in order; first whose text parses as
# an amount wins. ``keywords``: fallback scan for an amount near one of
# these words in the visible text. ``currency``: None = unknown (advise
# on the raw number only).
_READERS: dict[str, dict] = {
    "glm": {
        "url": "https://z.ai/manage-apikey/coding-plan/personal/usage",
        "markers": ["Sign in", "Log in", "登录"],
        "selectors": ['[class*="quota"]', '[class*="usage"]',
                      '[class*="balance"]'],
        "keywords": ["quota", "remaining", "usage", "credits", "balance"],
        "currency": None,
    },
    "qwen": {
        "url": ("https://modelstudio.console.alibabacloud.com"
                "/ap-southeast-1?tab=plan#/efm/subscription/overview"),
        "markers": ["Sign in", "Log in", "登录", "Sign In"],
        "selectors": ['[class*="balance"]', '[class*="quota"]',
                      '[class*="remaining"]'],
        "keywords": ["balance", "remaining", "quota", "余额", "配额"],
        "currency": None,
    },
    "minimax": {
        "url": "https://platform.minimax.io/console/personal-info",
        "markers": ["Sign in", "Log in", "登录"],
        "selectors": ['[class*="balance"]', '[class*="credit"]'],
        "keywords": ["balance", "credits", "remaining"],
        "currency": None,
    },
}

# Money/credit amount: optional currency marker + digits with separators.
_AMOUNT_RE = re.compile(
    r"(?:(USD|CNY|¥|\$)\s*)?(\d{1,3}(?:[,\d]{0,12})(?:\.\d{1,4})?)"
    r"\s*(USD|CNY)?")

_LOGIN_TIMEOUT_S = 600       # headed window: up to 10 min to auth
_PAGE_TIMEOUT_S = 45
_SPA_SETTLE_S = 6            # console SPAs keep rendering after "load"
_READ_TTL = _balance.DEFAULT_TTL_SECONDS

_READ_CACHE: dict[str, dict] = {}
_LOCK = threading.Lock()
_READ_IN_FLIGHT = threading.Event()
_LOGIN_IN_FLIGHT: set = set()


def profile_dir() -> Path:
    """The persistent browser profile directory."""
    import os

    base = Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or "data"
    )
    return base / _PROFILE_DIRNAME


def reader_providers() -> list[str]:
    """Providers this module can read (browser-configured)."""
    return sorted(_READERS)


def _extract_amount_near(text: str, keywords: list[str],
                         window: int = 80) -> tuple:
    """(amount, currency_hint) for the first number appearing near a
    keyword in ``text`` — keyword first ("Remaining quota: 1,234") or the
    number first ("$12.30 remaining"). Currency hints: USD/$ -> USD,
    CNY/¥ -> CNY, else None."""
    lowered = text.lower()
    for keyword in keywords:
        start = 0
        while True:
            idx = lowered.find(keyword.lower(), start)
            if idx < 0:
                break
            lo, hi = max(0, idx - window), min(len(text), idx + window
                                              + len(keyword))
            for m in _AMOUNT_RE.finditer(text[lo:hi]):
                amount = _balance._num(m.group(2).replace(",", ""))
                if amount is None or amount <= 0:
                    continue
                hint = m.group(1) or m.group(3)
                cur = {"USD": "USD", "$": "USD",
                       "CNY": "CNY", "¥": "CNY"}.get(hint or "")
                return amount, cur
            start = idx + len(keyword)
    return None, None


def _entry(provider: str, ok: bool, **fields) -> dict:
    entry = {
        "ok": ok,
        "source": "browser",
        "endpoint": _READERS[provider]["url"],
        "currency": None,
        "balance": None,
        "usd_estimate": None,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "cached": False,
    }
    entry.update(fields)
    return entry


def _read_page(provider: str, page) -> dict:
    """Read one provider from an already-open Playwright page."""
    cfg = _READERS[provider]
    try:
        page.goto(cfg["url"], timeout=_PAGE_TIMEOUT_S * 1000,
                  wait_until="domcontentloaded")
    except Exception as exc:
        return _entry(provider, False, error=f"navigation failed: "
                                             f"{str(exc)[:150]}")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass  # SPAs with polling never reach networkidle — settle instead
    time.sleep(_SPA_SETTLE_S)

    body_text = ""
    try:
        body_text = page.inner_text("body")[:8000]
    except Exception:
        pass

    # Login wall? (anywhere in the first screenfuls of text)
    if any(marker.lower() in body_text.lower()
           for marker in cfg["markers"]):
        return _entry(provider, False, needs_login=True,
                      error="console shows a login page — run the "
                            "sign-in flow once (Balance strip → sign in)")

    # Selector pass, then keyword-adjacent scan.
    amount = cur = None
    for sel in cfg["selectors"]:
        try:
            el = page.query_selector(sel)
        except Exception:
            el = None
        if el is None:
            continue
        try:
            txt = el.inner_text()[:400]
        except Exception:
            continue
        amount, cur = _extract_amount_near(txt, cfg["keywords"]) \
            or _extract_amount_near(txt, [""])  # bare amount in element
        if amount is not None:
            break
    if amount is None:
        amount, cur = _extract_amount_near(body_text, cfg["keywords"])
    if amount is None:
        return _entry(provider, False,
                      error="no balance figure found on the page "
                            "(console layout changed?)",
                      raw=body_text[:400])
    currency = cur or cfg["currency"]
    return _entry(provider, True, balance=amount, currency=currency,
                  usd_estimate=_balance._usd_estimate(amount, currency),
                  raw=body_text[:200])


def _launch_context(headless: bool):
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    ctx = pw.chromium.launch_persistent_context(
        str(profile_dir()), headless=headless,
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled"])
    return pw, ctx


def _read_all(providers: list[str], headless: bool = True) -> dict:
    """Sequentially read ``providers`` with ONE persistent context."""
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return {
            p: _entry(p, False,
                      error="browser reader not installed — "
                            "pip install playwright && "
                            "playwright install chromium")
            for p in providers
        }
    out: dict[str, dict] = {}
    try:
        pw, ctx = _launch_context(headless)
    except Exception as exc:
        return {p: _entry(p, False, error=f"browser launch failed: "
                                          f"{str(exc)[:150]}")
                for p in providers}
    try:
        page = ctx.new_page()
        for i, provider in enumerate(providers):
            if i:
                time.sleep(0.3)
            out[provider] = _read_page(provider, page)
        page.close()
    except Exception as exc:
        logger.warning("console read failed", exc_info=True)
        for provider in providers:
            out.setdefault(
                provider,
                _entry(provider, False, error=str(exc)[:150]))
    finally:
        try:
            ctx.close()
            pw.stop()
        except Exception:
            pass
    return out


def read_providers(providers: list[str]) -> dict[str, dict]:
    """Headless read of the given providers, caching fresh entries."""
    providers = [p for p in providers if p in _READERS]
    if not providers:
        return {}
    fresh = _read_all(providers, headless=True)
    with _LOCK:
        for provider, entry in fresh.items():
            _READ_CACHE[provider] = entry
    return fresh


def cached_entries(providers: list[str],
                   ttl: Optional[float] = None) -> dict[str, Optional[dict]]:
    """Fresh cached entry per provider, or None when absent/expired."""
    ttl = _READ_TTL if ttl is None else ttl
    cutoff = time.time() - ttl
    out = {}
    with _LOCK:
        for provider in providers:
            entry = _READ_CACHE.get(provider)
            if (entry is not None
                    and entry.get("_ts", 0) >= cutoff):
                kept = dict(entry)
                kept.pop("_ts", None)
                kept["cached"] = True
                out[provider] = kept
            else:
                out[provider] = None
    return out


def _store(provider: str, entry: dict) -> None:
    with _LOCK:
        stored = dict(entry)
        stored["_ts"] = time.time()
        _READ_CACHE[provider] = stored


def refresh_stale(providers: list[str], force: bool = False) -> bool:
    """Kick ONE background headless read (deduped). Without ``force``,
    only providers lacking a fresh cached entry are read; with it, all.
    Returns True when a read was started."""
    if force:
        stale = [p for p in providers if p in _READERS]
    else:
        stale = [p for p, cached in cached_entries(providers).items()
                 if cached is None]
    if not stale or _READ_IN_FLIGHT.is_set():
        return False

    def _bg():
        _READ_IN_FLIGHT.set()
        try:
            read_providers(stale)
        finally:
            _READ_IN_FLIGHT.clear()

    threading.Thread(target=_bg, daemon=True).start()
    return True


def open_login(provider: str) -> dict:
    """Headed window at the provider's console; the user completes Google
    SSO once (sessions persist in the profile), then the page is read
    before closing. Background thread; deduped per provider."""
    if provider not in _READERS:
        return {"ok": False,
                "error": f"no browser reader for {provider!r}"}
    with _LOCK:
        if provider in _LOGIN_IN_FLIGHT:
            return {"ok": True, "status": "login_window_already_open"}
        _LOGIN_IN_FLIGHT.add(provider)

    cfg = _READERS[provider]

    def _bg():
        try:
            try:
                pw, ctx = _launch_context(headless=False)
            except Exception as exc:
                _store(provider, _entry(
                    provider, False,
                    error=f"browser launch failed: {str(exc)[:150]}"))
                return
            try:
                page = ctx.new_page()
                page.goto(cfg["url"], timeout=_PAGE_TIMEOUT_S * 1000)
                deadline = time.time() + _LOGIN_TIMEOUT_S
                while time.time() < deadline:
                    try:
                        text = page.inner_text("body")[:4000]
                    except Exception:
                        text = ""
                    if not any(m.lower() in text.lower()
                               for m in cfg["markers"]):
                        break  # logged in
                    page.wait_for_timeout(2000)
                time.sleep(_SPA_SETTLE_S)
                _store(provider, _read_page(provider, page))
                page.close()
            finally:
                ctx.close()
                pw.stop()
        except Exception as exc:
            logger.warning("login flow failed for %s", provider,
                           exc_info=True)
            _store(provider, _entry(provider, False,
                                    error=str(exc)[:150]))
        finally:
            with _LOCK:
                _LOGIN_IN_FLIGHT.discard(provider)

    threading.Thread(target=_bg, daemon=True).start()
    return {"ok": True, "status": "login_window_opened",
            "url": cfg["url"]}


def clear_cache() -> None:
    with _LOCK:
        _READ_CACHE.clear()
