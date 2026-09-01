"""
Page routes and misc UI endpoints: ``/`` (index, with auth-token
injection), ``/help``, ``/vision``, ``/video``, theme persistence,
favicon.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta
from html import unescape as _html_unescape

import requests
from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
)

from model_harness.core.config import DEFAULT_PROVIDERS
from model_harness.web import clients, hosting_tiers, pay_hub, subscriber_limits
from model_harness.web.auth import (
    ROLE_TOKEN,
    is_operator,
    request_authenticated,
)
from model_harness.web.auth_clerk import (
    publishable_key as clerk_publishable_key,
    require_signin,
)
from model_harness.web.routes_common import (
    BASE_DIR,
    _default_model_id,
    get_harness,
)

logger = logging.getLogger(__name__)

bp = Blueprint("pages", __name__)

#: model_id → human label, for rendering each tier's shared-model list.
_MODEL_LABELS = {c.model_id: c.label for c in DEFAULT_PROVIDERS}


def _static_version(filename: str) -> str:
    """Cache-bust version for a static asset: the file's mtime, so any
    edit forces browsers to re-fetch (Flask dev server sends no
    cache-control headers, so the browser otherwise reuses stale assets)."""
    try:
        return str(int((BASE_DIR / "static" / filename).stat().st_mtime))
    except Exception:
        return "1"


def _css_version() -> str:
    """Cache-bust for the stylesheet pair: newest mtime of style.css and
    mobile.css, so editing either one forces a re-fetch of both links."""
    try:
        return str(max(
            int((BASE_DIR / "static" / "css" / "style.css").stat().st_mtime),
            int((BASE_DIR / "static" / "css" / "mobile.css").stat().st_mtime),
        ))
    except Exception:
        return "1"


def _landing_catalog() -> dict:
    """The public landing page's catalog: live Stripe prices (from the hub)
    merged with the control plane's tier specs (RAM/disk)."""
    catalog: dict = {"tiers": [], "bandwidth": [], "storage_monthly": None,
                     "disk_sizes": []}
    hub = (pay_hub.hub_url() or "").rstrip("/")
    data: dict = {}
    try:
        if hub:
            resp = requests.get(f"{hub}/v1/catalog", timeout=10)
            resp.raise_for_status()
            data = resp.json() or {}
    except requests.RequestException:
        data = {}
    plans = {(pl.get("key") or ""): pl for pl in data.get("plans", [])}
    catalog["models"] = (
        [{"label": c.label,
          "vision": bool(getattr(c, "supports_vision", False)),
          "video": False}
         for c in DEFAULT_PROVIDERS]
        + [{"label": "MiniMax H3", "vision": False, "video": True}]
    )

    for spec in hosting_tiers.TIER_DEFAULTS:
        if not spec.get("enabled"):
            continue
        tier = spec["tier"]
        amounts = {}
        for interval in ("monthly", "quarterly", "annual"):
            amounts[interval] = plans.get(f"{tier}_{interval}", {}).get("amount")
        catalog["tiers"].append({
            "tier": tier,
            "label": spec.get("label", tier),
            "memory_mb": spec.get("memory_mb"),
            "volume_gb": spec.get("volume_gb"),
            "amounts": amounts,
            "shared_models": [_MODEL_LABELS.get(m, m)
                              for m in spec.get("shared_models", ())],
            "credits": int(round(subscriber_limits.cap_usd(tier) * 100)),
        })

    monthly_bw = (data.get("bandwidth") or {}).get("monthly", {})
    for b in data.get("bandwidth_labels", []):
        key = b.get("key") or ""
        catalog["bandwidth"].append({
            "key": key,
            "label": b.get("label") or key,
            "amount": monthly_bw.get(key, {}).get("amount") if key else None,
        })

    catalog["storage_monthly"] = (
        (data.get("storage") or {}).get("monthly") or {}).get("amount")
    catalog["disk_sizes"] = data.get("disk_sizes", [])
    return catalog


def _is_operator() -> bool:
    """True for the operator: owner (Google session), KUCATOO_API_TOKEN, or an
    allowlisted Clerk user (their Clerk email is in OPERATOR_ALLOWED_EMAILS)."""
    return is_operator()


def _landing_response(subscribe: bool = False) -> str:
    """Render the public landing page (unauth fallback / new-customer plans)."""
    theme = session.get("theme", "dark")
    return render_template(
        "landing.html",
        theme=theme,
        css_version=_css_version(),
        clerk_publishable_key=clerk_publishable_key(),
        catalog=_landing_catalog(),
        subscribe=subscribe,
        pay_hub_url=pay_hub.hub_url(),
    )


def _signed_in_required():
    """The landing page when the visitor isn't signed in AND this is a
    customer-facing (Clerk-enabled) deployment, else None."""
    if getattr(g, "user_role", None) is None and require_signin():
        return _landing_response()
    return None


@bp.route("/")
def index() -> str:
    session.setdefault("theme", "dark")
    theme = session.get("theme", "dark")

    # Unauthenticated visitors see the public marketing/landing page (live
    # catalog); signed-in users get the app.
    landing = _signed_in_required()
    if landing is not None:
        return landing

    # Onboarding: a signed-in Clerk customer with no active subscription is
    # sent to the plans (subscribe mode) instead of the empty app shell.
    if (request.args.get("app") != "1"
            and not _is_operator()
            and getattr(g, "user_role", None) == ROLE_TOKEN
            and getattr(g, "auth_via", None) == "clerk"
            and getattr(g, "clerk_user_id", None)
            and not clients.has_active_subscription(g.clerk_user_id)):
        return _landing_response(subscribe=True)

    harness = get_harness()
    # Cache-bust versions for static assets: each file's mtime, so any
    # edit forces browsers to re-fetch (Flask dev server sends no
    # cache-control headers, so the browser otherwise reuses stale assets).
    try:
        css_version = _css_version()
        js_version = str(int((BASE_DIR / "static" / "js" / "app.js").stat().st_mtime))
        vc_version = str(int((BASE_DIR / "static" / "js" / "voice-commands.js").stat().st_mtime))
    except Exception:
        css_version, js_version, vc_version = "1", "1", "1"
    # Token auth state for the UI. The token itself is ONLY injected
    # into the page when this request already presented a valid one
    # (e.g. the user opened http://host:5000/?token=...); otherwise the
    # page renders a token input and the JS keeps it in localStorage.
    api_token = current_app.config.get("KUCATOO_API_TOKEN")
    token_for_page = None
    if api_token and request_authenticated(api_token):
        token_for_page = api_token
    return render_template(
        "index.html",
        theme=theme,
        default_model=_default_model_id(harness),
        port=current_app.config.get("PORT", 5000),
        css_version=css_version,
        js_version=js_version,
        vc_version=vc_version,
        auth_required=bool(api_token),
        api_token=token_for_page,
        # Optional Clerk auth (static/js/clerk-auth.js): None when unset —
        # the template injects window.CLERK_PUBLISHABLE_KEY = null then.
        clerk_publishable_key=clerk_publishable_key(),
        # Remote deployments (e.g. Fly): the :5001 supervisor doesn't exist
        # and 127.0.0.1 would mean the visitor's machine — hide the controls.
        remote_mode=os.environ.get("KUCATOO_REMOTE") == "1",
        # Customer-facing hub for the upgrade / manage-plan link.
        pay_hub_url=pay_hub.hub_url(),
    )


@bp.route("/help")
def help_page() -> str:
    """Static help page explaining Direct/Agent, Tools, Memory, etc."""
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("help.html", theme=theme, css_version=css_version)


@bp.route("/vision")
def vision_page() -> str:
    """Vision page: Qwen text-to-image generation and image editing."""
    landing = _signed_in_required()
    if landing is not None:
        return landing
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("vision.html", theme=theme, css_version=css_version)


@bp.route("/video")
def video_page() -> str:
    """Video page: MiniMax-H3 text/image-to-video generation."""
    landing = _signed_in_required()
    if landing is not None:
        return landing
    theme = session.get("theme", "dark")
    css_version = _css_version()
    return render_template("video.html", theme=theme, css_version=css_version)


# ── Technical wiki (docs/wiki) ──────────────────────────────────────
# Markdown pages rendered server-side; ```mermaid fences are rendered
# client-side by the vendored mermaid.min.js. Dual audience: humans via
# these pages, LLMs via the raw .md files.

_WIKI_DIR = BASE_DIR / "docs" / "wiki"

# Changed-page detection: scan the newest wiki-update diffs and map each
# touched page to its most recent change timestamp.
_WIKI_HISTORY_MAX_FILES = 20
_WIKI_CHANGED_WINDOW_DAYS = 7
_WIKI_CHANGED_RECENT_DAYS = 2

_DIFF_NAME_RE = re.compile(
    r"^(\d{8}-\d{6})-wiki-update(?:-exec_\w+)?\.diff$")
# `[^/\s]+` excludes the history/ subtree (diffs of diffs) automatically.
_DIFF_GIT_RE = re.compile(r"^diff --git a/docs/wiki/([^/\s]+)\.md b/")
_UNTRACKED_RE = re.compile(r"^\?\? docs/wiki/([^/\s]+)\.md\s*$")


def _wiki_changed_pages(now: datetime | None = None) -> dict:
    """Map wiki slug -> most recent change info, newest-change first.

    Scans ``docs/wiki/history/*.diff`` (newest first, capped, within the
    7-day window) for ``diff --git a/docs/wiki/<page>.md`` and
    ``?? docs/wiki/<page>.md`` lines. Fail-open: any missing dir, bad
    filename or unreadable file just narrows the result. Values:
    ``{"title", "date", "recent"}`` — ``recent`` means < 2 days old.
    """
    now = now or datetime.now()
    history = _WIKI_DIR / "history"
    try:
        candidates = []
        for path in history.glob("*.diff"):
            m = _DIFF_NAME_RE.match(path.name)
            if not m:
                continue
            try:
                ts = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
            except ValueError:
                continue
            if now - ts >= timedelta(days=_WIKI_CHANGED_WINDOW_DAYS):
                continue
            candidates.append((ts, path))
    except OSError:
        return {}
    candidates.sort(key=lambda item: item[0], reverse=True)
    changed: dict[str, dict] = {}
    for ts, path in candidates[:_WIKI_HISTORY_MAX_FILES]:
        try:
            lines = path.read_text(encoding="utf-8",
                                   errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            m = _DIFF_GIT_RE.match(line) or _UNTRACKED_RE.match(line)
            if not m:
                continue
            slug = m.group(1)
            if slug == "wiki-update-prompt" or slug in changed:
                continue  # files are newest-first: first hit wins
            changed[slug] = {
                "date": ts.strftime("%Y-%m-%d %H:%M"),
                "recent": now - ts < timedelta(days=_WIKI_CHANGED_RECENT_DAYS),
            }
    titles = {p["slug"]: p["title"] for p in _wiki_pages()}
    for slug, info in changed.items():
        info["title"] = titles.get(slug, slug)
    return changed


_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")


def _slugify_heading(text: str) -> str:
    """Slug for a heading, from rendered inner HTML or raw markdown text:
    strip tags/entities/backticks, lowercase, collapse non-alnum to '-'."""
    text = _html_unescape(re.sub(r"<[^>]+>", "", text))
    text = text.replace("`", "").lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _add_heading_anchors(html: str) -> str:
    """Give every rendered heading an id (slugified text, deduplicated
    with -1/-2 suffixes) so /wiki/<slug>#<heading> deep links work."""
    seen: dict[str, int] = {}

    def repl(m: re.Match) -> str:
        level, inner = m.group(1), m.group(2)
        slug = _slugify_heading(inner)
        if not slug:
            return m.group(0)
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        if count:
            slug = f"{slug}-{count}"
        return f'<h{level} id="{slug}">{inner}</h{level}>'

    return re.sub(r"<h([1-6])>(.*?)</h\1>", repl, html)


def _wiki_pages() -> list[dict]:
    """List wiki pages (filename + title from the first heading)."""
    pages = []
    if not _WIKI_DIR.is_dir():
        return pages
    for path in sorted(_WIKI_DIR.glob("*.md")):
        if path.stem == "wiki-update-prompt":
            continue  # maintenance scaffolding, not content
        title = path.stem
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("# "):
                    title = line[2:].strip()
                    break
        except OSError:
            pass
        pages.append({"slug": path.stem, "title": title,
                      "is_index": path.stem == "INDEX"})
    pages.sort(key=lambda p: (not p["is_index"], p["title"].lower()))
    return pages


def _iter_content_lines(lines: list[str]):
    """Yield ``(lineno, line, fenced)`` for markdown content lines
    (1-based lineno), skipping the front-matter block. ``fenced`` marks
    lines inside a code fence — searchable, but a ``# comment`` there is
    not a heading."""
    in_front_matter = bool(lines) and lines[0].strip() == "---"
    in_fence = False
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if in_front_matter:
            if lineno > 1 and stripped == "---":
                in_front_matter = False
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        yield lineno, line, in_fence


def _wiki_outline() -> list[dict]:
    """Per-page section outline (h2/h3 headings with anchor slugs matching
    the ids ``_add_heading_anchors`` renders) for the quick-access panel's
    section navigator. Fail-open."""
    outline = []
    for page in _wiki_pages():
        try:
            lines = (_WIKI_DIR / (page["slug"] + ".md")).read_text(
                encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        sections = []
        heading_counts: dict[str, int] = {}
        for _lineno, line, fenced in _iter_content_lines(lines):
            if fenced:
                continue
            hm = _MD_HEADING_RE.match(line)
            if not hm:
                continue
            level = len(line) - len(line.lstrip("#"))
            text = hm.group(1).strip()
            base = _slugify_heading(text)
            count = heading_counts.get(base, 0)
            heading_counts[base] = count + 1
            anchor = base if not count else f"{base}-{count}"
            if level in (2, 3) and base:
                sections.append({"text": text, "anchor": anchor,
                                 "level": level})
        outline.append(dict(page, sections=sections))
    return outline


def _render_wiki(slug: str):
    """Render one wiki page to HTML, or None if it doesn't exist."""
    if not slug or not slug.replace("-", "").replace("_", "").isalnum():
        return None
    path = _WIKI_DIR / (slug + ".md")
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    # Strip the front-matter block (title/sources/verified_at) — rendered
    # separately as a small meta line, not as raw markdown.
    meta = {}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                meta[key.strip()] = value.strip()
        text = text[m.end():]
    # Point wiki-internal page links (page.md) at the /wiki reader.
    text = re.sub(r"\]\(([a-zA-Z0-9_-]+)\.md\)", r"](/wiki/\1)", text)
    from markdown_it import MarkdownIt
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    html = md.render(text)
    html = _add_heading_anchors(html)
    if meta.get("verified_at"):
        html += ('<p class="wiki-meta">verified against code: '
                 + meta["verified_at"] + "</p>")
    return html


@bp.route("/wiki")
def wiki_index() -> str:
    theme = session.get("theme", "dark")
    content = _render_wiki("INDEX")
    return render_template("wiki.html", theme=theme,
                           css_version=_css_version(),
                           pages=_wiki_pages(), content=content,
                           changed_pages=_wiki_changed_pages(),
                           outline=_wiki_outline(),
                           clerk_publishable_key=clerk_publishable_key(),
                           current="INDEX")


@bp.route("/wiki/<slug>")
def wiki_page(slug: str) -> str:
    theme = session.get("theme", "dark")
    content = _render_wiki(slug)
    if content is None:
        abort(404)
    return render_template("wiki.html", theme=theme,
                           css_version=_css_version(),
                           pages=_wiki_pages(), content=content,
                           changed_pages=_wiki_changed_pages(),
                           outline=_wiki_outline(),
                           clerk_publishable_key=clerk_publishable_key(),
                           current=slug)


def _wiki_search(query: str, limit: int = 50) -> list[dict]:
    """Case-insensitive substring search across all wiki pages.

    Each hit: slug, page title, 1-based line number, the trimmed matching
    line (capped), and the nearest preceding heading (+ its anchor slug,
    matching the ids ``_add_heading_anchors`` renders). Fail-open.
    """
    query = (query or "").strip()
    if len(query) < 2:
        return []
    needle = query.lower()
    results = []
    for page in _wiki_pages():
        try:
            lines = (_WIKI_DIR / (page["slug"] + ".md")).read_text(
                encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        heading = None
        anchor = ""
        heading_counts: dict[str, int] = {}
        for lineno, line, fenced in _iter_content_lines(lines):
            hm = None if fenced else _MD_HEADING_RE.match(line)
            if hm:
                heading = hm.group(1).strip()
                base = _slugify_heading(heading)
                count = heading_counts.get(base, 0)
                heading_counts[base] = count + 1
                anchor = base if not count else f"{base}-{count}"
            if needle not in line.lower():
                continue
            snippet = line.strip()
            if len(snippet) > 160:
                snippet = snippet[:157] + "..."
            results.append({
                "slug": page["slug"],
                "title": page["title"],
                "line": lineno,
                "snippet": snippet,
                "heading": heading,
                "anchor": anchor if heading else "",
            })
            if len(results) >= limit:
                return results
    return results


@bp.route("/api/wiki/search")
def api_wiki_search():
    """Full-wiki search backing the floating quick-access panel."""
    query = request.args.get("q", "")
    return jsonify({"q": query, "results": _wiki_search(query)})


@bp.route("/jobs")
def jobs_page() -> str:
    """Scheduled jobs page: schedule management + wiki-update diffs."""
    theme = session.get("theme", "dark")
    return render_template("jobs.html", theme=theme,
                           css_version=_css_version(),
                           clerk_publishable_key=clerk_publishable_key())


@bp.route("/settings")
def settings_page() -> str:
    """Settings page: per-user BYOK provider API keys (signed-in users)."""
    theme = session.get("theme", "dark")
    return render_template("settings.html", theme=theme,
                           css_version=_css_version(),
                           clerk_publishable_key=clerk_publishable_key(),
                           is_operator=is_operator(),
                           pay_hub_url=pay_hub.hub_url())


@bp.route("/billing/return")
def billing_return() -> str:
    """Post-checkout landing page (the hub's success/cancel return_url).

    Polls the signed-in customer's newest instance for provisioning readiness
    and flips a disabled "Provisioning…" button into an enabled "Your workspace
    is ready" link once the machine is up, the subdomain resolves, the TLS cert
    is issued and the health probe passes (with a settle grace).
    """
    theme = session.get("theme", "dark")
    return render_template("billing_return.html", theme=theme,
                           css_version=_css_version(),
                           clerk_publishable_key=clerk_publishable_key(),
                           pay_hub_url=pay_hub.hub_url())


# ── Theme persistence (unchanged from Kucatoo) ──────────────────────
@bp.route("/api/theme", methods=["POST"])
def api_theme():
    body = request.get_json(silent=True) or {}
    theme = body.get("theme", "dark")
    if theme not in ("dark", "light"):
        theme = "dark"
    session["theme"] = theme
    return jsonify({"ok": True, "theme": theme})


# ── Favicon ─────────────────────────────────────────────────────────
@bp.route("/favicon.ico")
def favicon():
    icon = BASE_DIR / "static" / "favicon.ico"
    if icon.exists():
        return send_from_directory(str(BASE_DIR / "static"), "favicon.ico")
    return ("", 204)


__all__ = ["bp"]
