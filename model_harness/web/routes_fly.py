"""
Fly.io client-VM routes — one micro-VM per paying client, managed from the
Sites tab.

Two provision paths, chosen by env:

- **REST client** (``FLY_API_TOKEN`` set): the ported ``fly_client.py``
  (hosting plan §8) — apps/volumes/machines/IP/certs via the Machines API
  and GraphQL, no flyctl, cross-platform. Provision is synchronous
  (machine created and waited into ``started`` inside the request); the
  tier's memory is applied at machine creation, not post-deploy.
- **flyctl fallback** (no token): the legacy subprocess wrapper using the
  operator's local CLI login. Windows-bound; kept for local development.

Endpoints:
  GET  /api/fly/apps                     — list apps (name/status/latest deploy)
  POST /api/fly/provision                — create app + volume + machine, tier-selected
  GET  /api/fly/provision-status/<name>  — poll a background (flyctl) deploy
  POST /api/fly/destroy                  — destroy a client app (machines → volumes → app)

Safety model:
- All endpoints are operator-only (owner or API-token role): the Sites
  tab is the control plane for client VMs.
- Client app names MUST start with ``FLY_APP_PREFIX`` (default ``kucatoo-``)
  for create/destroy; listing shows everything.
- The operator's own app (``kucatoo-code``) can never be destroyed here.
- Destroy requires the body to repeat the exact app name in ``confirm``.
- Tier-aware: provision validates ``tier`` + ``volume_gb`` against the
  hosting_tiers catalog/config (§2), gates on an active subscription for
  the tier's price when billing is configured (fail-open otherwise),
  persists the shape on the clients row and audits to
  ``deployment_events``.

CLI findings (flyctl v0.4.79, fallback path): ``apps list --json`` works
and exposes ``Name``, ``Status`` and ``CurrentRelease.CreatedAt`` (used as
the latest deploy timestamp); the app creation date is not exposed by the
CLI, so ``created_at`` is always null. Text-table parsing of ``apps list``
is kept as a fallback.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from flask import Blueprint, g, jsonify, request

from model_harness.web import aliyun_dns
from model_harness.web import clients as clients_store
from model_harness.web import fly_client
from model_harness.web import hosting_tiers
from model_harness.web import pay_hub
from model_harness.web import routes_drive
from model_harness.web.auth import is_operator
from model_harness.web.routes_billing import (
    stripe_configured,
    update_subscription_price,
)
from model_harness.web.routes_common import BASE_DIR, public_base_url

logger = logging.getLogger(__name__)

bp = Blueprint("fly", __name__)

#: The operator's own app — never destroyable through this API.
OWN_APP = os.environ.get("FLY_OWN_APP", "kucatoo-code")
_DEFAULT_REGION = "fra"
_LIST_TIMEOUT = 30
_DESTROY_TIMEOUT = 120
_MACHINE_WAIT_TIMEOUT = 120

#: name → {"process": Popen, "log_file": Path, "status": str} (flyctl path)
_DEPLOYS: dict[str, dict] = {}


def _flyctl_path() -> str:
    return os.environ.get("FLYCTL_PATH") or os.path.expanduser(
        "~/.fly/bin/flyctl.exe")


def _cli_available() -> bool:
    return os.path.isfile(_flyctl_path())


def _prefix() -> str:
    return os.environ.get("FLY_APP_PREFIX", "kucatoo-")


def _region() -> str:
    return os.environ.get("FLY_APP_REGION", _DEFAULT_REGION)


def _resolve_region(raw) -> tuple[str | None, str | None]:
    """``(region, error)`` — validate a requested fly region.

    Blank falls back to the configured default (``FLY_APP_REGION``/``fra``);
    anything not in ``fly_client.FLY_REGIONS`` is an error.
    """
    raw = (raw or "").strip().lower()
    if not raw:
        return _region(), None
    if raw in fly_client.FLY_REGIONS:
        return raw, None
    return None, f"unknown region '{raw}'"


@bp.route("/api/fly/regions")
def api_fly_regions():
    """The selectable fly.io regions (public list — both customer and operator
    UIs fetch this; no operator guard, the normal /api/* auth applies)."""
    return jsonify({"ok": True, "default": _region(), "regions": [
        {"code": code, "label": label}
        for code, label in fly_client.FLY_REGIONS.items()
    ]})


def _client_env(tier: str) -> dict:
    """Env injected into each client VM at provision time.

    Copies the shared Clerk keys (single Clerk instance for all customers),
    the subscriber caps + bandwidth allowances (the VM enforces its own tier),
    the shared-model provider key (DeepSeek) ONLY when the tier includes shared
    models, and mints a per-VM API token. Values come from the CONTROL PLANE's
    env (set as fly secrets on kucatoo-code), so nothing is baked into the image.

    BYOK-only tiers (Micro) get NO operator provider key — the customer's own
    keys (``subscriber_keys``) are applied per-request, not in the VM env.
    """
    env: dict = {}
    for key in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY",
                "CLERK_SECRET_KEY", "CLERK_REQUIRE_SIGNIN"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    for key, val in os.environ.items():
        if key.startswith("SUBSCRIBER_CAP_") or key.startswith("SUBSCRIBER_BANDWIDTH_"):
            env[key] = val
    # Shared-model key only: DeepSeek for Basic/Plus/Pro (which include
    # deepseek-v4-flash / -pro). Nothing else — the operator's other provider
    # keys (Kimi, GLM, DashScope, MiniMax, Moonshot, Tavily) must never reach
    # a customer VM; those are BYOK, not shared models.
    spec = hosting_tiers.default_by_tier((tier or "").strip().lower()) or {}
    if (spec.get("shared_models") or ()) and os.environ.get("DEEPSEEK_API_KEY"):
        env["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
    env["KUCATOO_API_TOKEN"] = secrets.token_hex(24)
    return env


def _fly_client() -> fly_client.FlyClient | None:
    """The REST client when FLY_API_TOKEN is set, else None (flyctl path)."""
    token = (os.environ.get("FLY_API_TOKEN") or "").strip()
    if not token:
        return None
    return fly_client.FlyClient(
        token, org=os.environ.get("FLY_APP_ORG", "personal"),
        timeout=_LIST_TIMEOUT)


def _run_flyctl(args: list[str], timeout: int = _LIST_TIMEOUT) -> tuple[int, str]:
    """Run flyctl, returning (returncode, combined output). Fail-open."""
    try:
        out = subprocess.run(
            [_flyctl_path(), *args],
            capture_output=True, text=True, timeout=timeout,
        )
        return out.returncode, (out.stdout + out.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 128, str(exc)


def _fly_logs_dir() -> Path:
    d = Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (BASE_DIR / "data")
    ) / "fly_logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


_NAME_RE = re.compile(r"[^a-z0-9-]+")


def _normalize_name(raw: str) -> str:
    """Lowercase alnum-dash slug; '' when nothing usable remains."""
    slug = _NAME_RE.sub("-", (raw or "").strip().lower())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug


def _operator_only():
    """403 response unless the caller is the operator.

    The operator authenticates as owner (Google session), via the KUCATOO_API_TOKEN,
    or as an allowlisted Clerk user (OPERATOR_ALLOWED_EMAILS). A plain Clerk
    customer (role "token", auth_via == "clerk", not allowlisted) must NOT
    reach operator-only resources (their own Sites tab / fly VM list, the
    operator's local project registry, etc.).
    """
    if is_operator():
        return None
    return jsonify({"ok": False, "error": "operator role required."}), 403


def _as_list(payload, key: str) -> list:
    """Normalize a REST list response: bare list or ``{"<key>": [...]}``."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        items = payload.get(key)
        return items if isinstance(items, list) else []
    return []


# ── Shared tier validation + subscription gate (§2) ───────────────────

def _resolve_tier_and_gate(body: dict):
    """Validate tier/volume and enforce the subscription gate.

    Returns ``(error, params, customer, gate_notes)`` — ``error`` is a
    ``(response, status)`` tuple, or None when the deploy may proceed.
    """
    tier_name = (body.get("tier") or "basic").strip().lower()
    config_rows = clients_store.list_tier_config()
    params, tier_error = hosting_tiers.resolve_tier(
        tier_name, body.get("volume_gb"), config_rows)
    if tier_error:
        return (jsonify({"ok": False, "error": tier_error}), 400), \
            None, None, None

    gate_notes = []
    customer = (body.get("customer") or "").strip() or None
    # The pay hub is authoritative when configured (plan §7): entitled →
    # proceed; not entitled → refuse; hub unreachable → fall through to
    # the local clients.db check (fail-open, with a note).
    if pay_hub.configured():
        if not customer:
            return (jsonify({"ok": False, "error":
                             "billing is enabled — provide the client"
                             " (email/customer id) with an active subscription."}),
                    402), None, None, None
        hub_ok, hub_payload = pay_hub.entitled(customer)
        if hub_payload is not None:
            if not hub_ok:
                return (jsonify({"ok": False, "error":
                                 f"pay hub: no active subscription for '{customer}'"
                                 f" (status: {hub_payload.get('status') or 'unknown'})."}),
                        402), None, None, None
            gate_notes.append(
                f"pay hub: entitled ({hub_payload.get('status')})")
            return None, params, customer, gate_notes
        gate_notes.append(
            "pay hub unreachable — fell back to local subscription check")
    if stripe_configured():
        if not customer:
            return (jsonify({"ok": False, "error":
                             "billing is enabled — provide the client"
                             " (email/customer id) with an active subscription."}),
                    402), None, None, None
        row = clients_store.find_client(customer)
        if row is None:
            return (jsonify({"ok": False, "error":
                             f"no client record for '{customer}'."}), 402), \
                None, None, None
        if (row.get("status") or "") not in ("active", "trialing"):
            return (jsonify({"ok": False, "error":
                             f"client '{customer}' has no active subscription"
                             f" (status: {row.get('status') or 'unknown'})."}),
                    402), None, None, None
        if (params["price_id"] and row.get("price_id")
                and row["price_id"] != params["price_id"]):
            return (jsonify({"ok": False, "error":
                             f"client '{customer}' is subscribed to a different"
                             " price than the selected tier."}), 402), \
                None, None, None
        gate_notes.append(f"subscription gate passed for {customer}")
    else:
        gate_notes.append("billing not configured — subscription gate skipped")
    return None, params, customer, gate_notes


def _persist_provision(name: str, params: dict, customer: str | None,
                       gate_notes: list[str],
                       operator: str | None = None,
                       dns_record_ids: list[str] | None = None,
                       custom_domain: str | None = None,
                       subdomain: str | None = None) -> None:
    """Persist the chosen shape on the client row + audit the deploy."""
    clients_store.record_deployment_event(
        "provision",
        fly_app=name,
        operator=operator or getattr(g, "clerk_user_id", None) or "operator",
        reason=f"tier {params['tier']} deploy",
        detail=json.dumps({**params, "gate_notes": gate_notes}))
    if customer:
        # Hook-created rows may lack a Stripe customer id, so match by
        # customer id, clerk id or email.
        clients_store.update_client_deployment(
            customer,
            tier=params["tier"], vm_size=params["vm_size"],
            memory_mb=params["memory_mb"],
            volume_gb=params["volume_gb"], fly_app=name,
            dns_record_id=json.dumps(dns_record_ids) if dns_record_ids else None,
            region=params.get("region"),
            custom_domain=custom_domain,
            custom_domain_status="provisioning" if custom_domain else None,
            subdomain=subdomain)


def _parse_apps_json(text: str) -> list[dict] | None:
    """Parse ``apps list --json`` output; None when it isn't valid JSON."""
    try:
        rows = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(rows, list):
        return None
    apps = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        release = row.get("CurrentRelease") or {}
        apps.append({
            "name": row.get("Name") or "",
            "status": row.get("Status") or "",
            "latest_deploy": release.get("CreatedAt") or None,
            "created_at": None,  # not exposed by flyctl
        })
    return apps


def _parse_apps_text(text: str) -> list[dict]:
    """Fallback parser for the ``apps list`` table (NAME/OWNER/STATUS/…)."""
    apps = []
    for line in text.splitlines():
        if "│" not in line:
            continue
        cols = [c.strip() for c in line.split("│")]
        if len(cols) < 4 or cols[0].upper() == "NAME" or not cols[0]:
            continue
        apps.append({
            "name": cols[0],
            "status": cols[2],
            "latest_deploy": cols[3] or None,
            "created_at": None,
        })
    return apps


def _annotate_apps(apps: list[dict]) -> list[dict]:
    """Add each client app's clients.db deployment row (tier, memory, …)."""
    by_app = {}
    for row in clients_store.list_clients():
        if row.get("fly_app"):
            by_app[row["fly_app"]] = row
    for app in apps:
        row = by_app.get(app.get("name") or "")
        if row:
            app["tier"] = row.get("tier")
            app["memory_mb"] = row.get("memory_mb")
            app["volume_gb"] = row.get("volume_gb")
            app["subdomain"] = row.get("subdomain")
            app["customer"] = row.get("email") or row.get("stripe_customer_id")
            app["client_status"] = row.get("status")
            app["deletion_scheduled_at"] = row.get("deletion_scheduled_at")
            app["display_name"] = row.get("display_name")
    return apps


# ── List ──────────────────────────────────────────────────────────────
@bp.route("/api/fly/apps")
def api_fly_apps():
    denied = _operator_only()
    if denied:
        return denied
    # Lazy termination sweep: destroy apps whose soft-delete window has
    # elapsed (fail-open — a sweep error never blocks the listing).
    try:
        _sweep_terminations()
    except Exception as exc:  # noqa: BLE001 — the sweep is best-effort
        logger.warning("termination sweep failed: %s", exc)
    client = _fly_client()
    if client is not None:
        try:
            apps = client.list_apps()
        except fly_client.FlyAPIError as exc:
            return jsonify({"ok": False, "error": str(exc), "apps": [],
                            "cli": "rest"}), 500
        return jsonify({"ok": True, "apps": _annotate_apps(apps),
                        "cli": "rest"})
    if not _cli_available():
        return jsonify({"ok": True, "apps": [], "cli": "missing"})
    rc, out = _run_flyctl(["apps", "list", "--json"], timeout=_LIST_TIMEOUT)
    apps = _parse_apps_json(out) if rc == 0 else None
    if apps is None:
        # Older flyctl without --json: fall back to the text table.
        rc, out = _run_flyctl(["apps", "list"], timeout=_LIST_TIMEOUT)
        if rc != 0:
            return jsonify({"ok": False, "error": out, "apps": [],
                            "cli": "available"}), 500
        apps = _parse_apps_text(out)
    return jsonify({"ok": True, "apps": _annotate_apps(apps),
                    "cli": "available"})


# ── Provision ─────────────────────────────────────────────────────────
def _popen_deploy(name: str, image_tag: str, log_file: Path) -> subprocess.Popen:
    """Kick off ``flyctl deploy --app <name> --image <tag>`` (no build)."""
    log = log_file.open("a", encoding="utf-8")
    kwargs: dict = {"stdout": log, "stderr": subprocess.STDOUT,
                    "cwd": str(BASE_DIR)}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        [_flyctl_path(), "deploy", "--app", name, "--image", image_tag],
        **kwargs)


def _provision_rest(client: fly_client.FlyClient, name: str,
                    params: dict, body: dict) -> tuple[dict | None, list[str], list[str]]:
    """Create app + volume + machine via the Machines API (synchronous).

    Returns ``(error_response, notes, dns_record_ids)`` — error_response is
    None on success; dns_record_ids are the Alibaba record ids created (CNAME +
    ACME + ownership TXT) for the later sweep-time delete.
    """
    notes: list[str] = []
    region = params.get("region") or _region()

    try:
        client.create_app(name, region=region)
        notes.append("create app: ok")
    except fly_client.FlyAPIError as exc:
        if exc.status in (400, 409) and "already" in (exc.body or "").lower():
            notes.append("create app: already exists (skipped)")
        else:
            return jsonify({"ok": False, "name": name,
                            "error": f"create app failed: {exc}"}), notes, []

    volume_id = None
    try:
        vol = client.create_volume(name, region, params["volume_gb"])
        volume_id = (vol or {}).get("id")
        notes.append("create volume: ok")
    except fly_client.FlyAPIError as exc:
        if exc.status in (400, 409) and "already" in (exc.body or "").lower():
            vols = _as_list(client.list_volumes(name), "volumes")
            match = next((v for v in vols
                          if v.get("name") == "data" and v.get("id")), None)
            volume_id = match.get("id") if match else None
            notes.append("create volume: already exists (skipped)")
        else:
            return jsonify({"ok": False, "name": name,
                            "error": f"create volume failed: {exc}"}), notes, []
    if not volume_id:
        return jsonify({"ok": False, "name": name,
                        "error": "create volume returned no volume id"}), notes, []

    config = fly_client.FlyClient.build_machine_config(
        image=params["image_tag"], volume_id=volume_id,
        memory_mb=params["memory_mb"], env=_client_env(params["tier"]))
    try:
        machine = client.create_machine(name, config, region=region)
        machine_id = (machine or {}).get("id")
        if not machine_id:
            return jsonify({"ok": False, "name": name,
                            "error": "create machine returned no id"}), notes, []
        notes.append(f"create machine: ok ({params['memory_mb']} MB)")
    except fly_client.FlyAPIError as exc:
        return jsonify({"ok": False, "name": name,
                        "error": f"create machine failed: {exc}"}), notes, []

    # Best-effort boot wait: a slow first boot must NOT abort the deploy —
    # the shared-IP allocation, release and persistence below still run, so a
    # customer VM that boots slowly still gets its .fly.dev DNS + client row.
    try:
        client.wait_for_state(name, machine_id, state="started",
                              timeout=_MACHINE_WAIT_TIMEOUT)
        notes.append("machine started")
    except fly_client.FlyAPIError as exc:
        notes.append(f"machine start wait: skipped ({exc})")

    # Shared IPv4 + cert are best-effort extras (never fail a deploy).
    try:
        client.allocate_shared_ipv4(name)
        notes.append("shared IPv4: allocated")
    except fly_client.FlyAPIError:
        notes.append("shared IPv4: skipped (best effort)")

    # Create a release so the fly proxy registers the machine's services and
    # the <app>.fly.dev DNS record resolves. The raw create_machine above
    # provisions the machine but does NOT create a release — without one the
    # app is unreachable. This is the step `flyctl deploy` does for us.
    try:
        release = client.create_release(name, params["image_tag"],
                                        params["memory_mb"], region)
        notes.append(f"release: created (v{release.get('version', '?')})")
    except fly_client.FlyAPIError as exc:
        notes.append(f"release: skipped ({exc})")

    subdomain = (body.get("subdomain") or "").strip() or None
    domain = (os.environ.get("FLY_APP_DOMAIN") or "").strip()

    # Public <slug>.<domain> subdomain: request the fly cert, then create the
    # DNS records its dns_requirements asks for (CNAME + ACME challenge +
    # ownership TXT). Fail-open throughout — DNS/cert is an add-on.
    dns_record_ids: list[str] = []
    if subdomain and domain:
        hostname = f"{subdomain}.{domain}"
        cert: dict = {}
        try:
            cert = client.add_certificate(name, hostname) or {}
            notes.append(f"cert: requested for {hostname}")
        except fly_client.FlyAPIError:
            notes.append("cert: skipped (best effort)")
        if aliyun_dns.configured():
            reqs = cert.get("dns_requirements") or {}
            cname = reqs.get("cname")
            if cname:
                rid = aliyun_dns.add_record(domain, subdomain, "CNAME", cname)
                if rid:
                    dns_record_ids.append(rid)
                    notes.append(f"dns: CNAME {hostname} → {cname}")
            acme = reqs.get("acme_challenge") or {}
            if acme.get("name") and acme.get("target"):
                rr = acme["name"].rsplit(f".{domain}", 1)[0]
                rid = aliyun_dns.add_record(domain, rr, "CNAME",
                                            acme["target"].rstrip("."))
                if rid:
                    dns_record_ids.append(rid)
                    notes.append("dns: ACME challenge created")
            owner = reqs.get("ownership") or {}
            if owner.get("name") and owner.get("app_value"):
                rr = owner["name"].rsplit(f".{domain}", 1)[0]
                rid = aliyun_dns.add_record(domain, rr, "TXT",
                                            owner["app_value"])
                if rid:
                    dns_record_ids.append(rid)
                    notes.append("dns: ownership TXT created")
    return None, notes, dns_record_ids


def run_provision(name: str, params: dict, body: dict,
                  customer: str | None, gate_notes: list[str],
                  operator: str | None = None) -> tuple:
    """Execute a validated provision and return the Flask response tuple.

    REST path when ``FLY_API_TOKEN`` is set (synchronous), flyctl fallback
    otherwise. Shared by the provision route and the pay-hub hook
    (``routes_hosting.py``).
    """
    region, region_err = _resolve_region(body.get("region"))
    if region_err:
        return jsonify({"ok": False, "error": region_err}), 400
    params["region"] = region

    # Public URL for the customer: the branded subdomain when configured,
    # else the fly.dev fallback (kept in case subdomain/DNS is still settling).
    subdomain = (body.get("subdomain") or "").strip() or None
    domain = (os.environ.get("FLY_APP_DOMAIN") or "").strip()
    hostname = f"{subdomain}.{domain}" if subdomain and domain else None
    url = f"https://{hostname}" if hostname else f"https://{name}.fly.dev"

    client = _fly_client()
    if client is not None:
        error, notes, dns_record_ids = _provision_rest(client, name, params, body)
        if error:
            return error
        _persist_provision(name, params, customer, gate_notes,
                           operator=operator, dns_record_ids=dns_record_ids,
                           custom_domain=hostname, subdomain=subdomain)
        # REST provisions complete synchronously: record a done entry so
        # the status endpoint (and any polling client) sees a settled state.
        _DEPLOYS[name] = {"status": "done", "tier": params["tier"],
                          "memory_applied": True, "started_at": time.time()}
        return jsonify({"ok": True, "name": name, "deploy": "done",
                        "tier": params["tier"], "params": params,
                        "url": url, "subdomain": subdomain,
                        "hostname": hostname, "notes": notes})

    # ── flyctl fallback (no FLY_API_TOKEN) ────────────────────────────
    if not _cli_available():
        return jsonify({"ok": False, "error": "flyctl not found on this machine."}), 500

    steps = [
        ("create app", ["apps", "create", name]),
        ("create volume", ["volumes", "create", "data",
                           "--size", str(params["volume_gb"]),
                           "-a", name, "-r", params.get("region") or _region(), "--yes"]),
    ]
    notes = []
    for label, args in steps:
        rc, out = _run_flyctl(args, timeout=_DESTROY_TIMEOUT)
        if rc != 0:
            if "already" in out.lower():
                notes.append(f"{label}: already exists (skipped)")
                continue
            return jsonify({"ok": False, "name": name,
                            "error": f"Step '{label}' failed: {out}"}), 500
        notes.append(f"{label}: ok")

    log_file = _fly_logs_dir() / f"{name}.deploy.log"
    try:
        proc = _popen_deploy(name, params["image_tag"], log_file)
    except OSError as exc:
        return jsonify({"ok": False, "name": name,
                        "error": f"Step 'deploy' failed to start: {exc}",
                        "notes": notes}), 500
    _DEPLOYS[name] = {"process": proc, "log_file": log_file,
                      "status": "running", "started_at": time.time(),
                      "tier": params["tier"], "memory_mb": params["memory_mb"],
                      "memory_applied": False}
    _persist_provision(name, params, customer, gate_notes,
                       operator=operator,
                       custom_domain=hostname, subdomain=subdomain)
    return jsonify({"ok": True, "name": name, "deploy": "started",
                    "tier": params["tier"], "params": params,
                    "url": url, "subdomain": subdomain,
                    "hostname": hostname, "notes": notes})


@bp.route("/api/fly/provision", methods=["POST"])
def api_fly_provision():
    denied = _operator_only()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    name = _normalize_name(body.get("name") or "")
    if not name:
        return jsonify({"ok": False, "error":
                        "name is required (lowercase letters, digits, dashes)."}), 400
    prefix = _prefix()
    if not name.startswith(prefix):
        return jsonify({"ok": False, "error":
                        f"Client app names must start with '{prefix}'."}), 400

    error, params, customer, gate_notes = _resolve_tier_and_gate(body)
    if error:
        return error
    return run_provision(name, params, body, customer, gate_notes,
                         operator=getattr(g, "clerk_user_id", None) or "operator")


@bp.route("/api/fly/provision-status/<name>")
def api_fly_provision_status(name: str):
    denied = _operator_only()
    if denied:
        return denied
    name = _normalize_name(name)
    entry = _DEPLOYS.get(name)
    if entry is None:
        return jsonify({"ok": False, "name": name,
                        "error": "No deploy tracked for this app."}), 404
    proc = entry.get("process")
    if entry["status"] == "running" and proc is not None:
        rc = proc.poll()  # reaps the child when finished
        if rc is not None:
            entry["status"] = "done" if rc == 0 else "failed"
    memory_note = entry.get("memory_note")
    if (entry["status"] == "done" and not entry.get("memory_applied")
            and entry.get("memory_mb")):
        # Best-effort RAM resize (flyctl fallback path only; the REST path
        # sets memory at machine creation).
        entry["memory_applied"] = True
        rc, out = _run_flyctl(
            ["machines", "update", "--app", name,
             "--vm-memory", str(entry["memory_mb"]), "--yes"],
            timeout=_DESTROY_TIMEOUT)
        entry["memory_note"] = (
            f"memory set to {entry['memory_mb']} MB"
            if rc == 0 else f"memory update skipped: {out[:160]}")
        memory_note = entry["memory_note"]
    log_tail: list[str] = []
    log_file = entry.get("log_file")
    if log_file is not None:
        try:
            log_tail = log_file.read_text(
                encoding="utf-8", errors="replace").splitlines()[-20:]
        except OSError:
            pass
    payload = {"ok": True, "name": name, "deploy": entry["status"],
               "log_tail": log_tail}
    if memory_note:
        payload["memory_note"] = memory_note
    return jsonify(payload)


# ── Change tier (upgrade / downgrade, plan §3) ─────────────────────────

def _health_check(app_name: str) -> tuple[bool, str]:
    """Best-effort health poll of the client app.

    The app has no unauthenticated health route, so a 2xx/4xx (incl. 401 from
    the auth guard) proves the server is up. A 5xx (the fly proxy returns 502/
    503 when the app process inside the VM is down) or a transport failure
    counts as DOWN — otherwise an idle/suspended VM whose app process isn't
    running would read as "healthy".
    """
    try:
        resp = requests.get(f"https://{app_name}.fly.dev/api/status",
                            timeout=8)
        ok = resp.status_code < 500
        return ok, f"http {resp.status_code}"
    except requests.RequestException as exc:
        return False, str(exc)




_READY_SINCE: dict[str, float] = {}
_READY_SETTLE_SECONDS = 15


def _machine_started(app_name: str) -> bool:
    """True when the client app has at least one 'started' machine."""
    client = _fly_client()
    if client is None or not app_name:
        return False
    try:
        machines = client.list_machines(app_name)
        items = (machines if isinstance(machines, list)
                 else (machines or {}).get("machines", []))
        return any(m.get("state") == "started" for m in items if isinstance(m, dict))
    except Exception:
        return False


def _cert_ready(app_name: str, hostname: str) -> bool:
    """True when the managed TLS cert for hostname is issued (configured)."""
    client = _fly_client()
    if client is None or not app_name or not hostname:
        return False
    try:
        node = client.get_certificate(app_name, hostname)
        return bool(node.get("configured"))
    except Exception:
        return False


def _dns_propagated(hostname: str) -> bool:
    """True when the subdomain resolves (its CNAME has propagated)."""
    if not hostname:
        return False
    try:
        socket.getaddrinfo(hostname, 443)
        return True
    except (socket.gaierror, OSError):
        return False


def _instance_readiness(row: dict) -> dict:
    """Readiness snapshot for one client instance (machine/cert/dns/health).

    Once all conditions first become true we wait _READY_SETTLE_SECONDS
    before reporting ready so a flaky first success does not flip the button
    prematurely.
    """
    fly_app = row.get("fly_app") or ""
    slug = row.get("slug") or ""
    domain = (os.environ.get("FLY_APP_DOMAIN") or "").strip()
    hostname = (row.get("custom_domain") or "").strip()
    if not hostname and slug and domain:
        hostname = f"{slug}.{domain}"
    if not fly_app:
        return {"ready": False, "stage": "provisioning", "machine": False,
                "cert": False, "dns": False, "health": False,
                "url": "", "hostname": hostname}
    machine = _machine_started(fly_app)
    cert = _cert_ready(fly_app, hostname) if hostname else False
    dns = _dns_propagated(hostname) if hostname else False
    health_ok, health_detail = _health_check(fly_app)
    conditions = bool(machine and cert and dns and health_ok)
    now = time.time()
    if conditions:
        first = _READY_SINCE.get(fly_app)
        if first is None:
            first = now
            _READY_SINCE[fly_app] = first
        ready = (now - first) >= _READY_SETTLE_SECONDS
    else:
        _READY_SINCE.pop(fly_app, None)
        ready = False
    url = f"https://{hostname}" if hostname else (f"https://{fly_app}.fly.dev" if fly_app else "")
    return {"ready": ready,
            "stage": "ready" if ready else "provisioning",
            "machine": machine, "cert": cert, "dns": dns,
            "health": health_ok, "health_detail": health_detail,
            "url": url, "hostname": hostname}


@bp.route("/api/instances")
def api_instances():
    """The signed-in customer's instances (multi-instance console).

    Scoped to the Clerk email (``g.clerk_email``) — a customer sees only
    their own rows. Returns each instance's name, tier, URL, custom domain,
    status and a best-effort health probe.
    """
    email = getattr(g, "clerk_email", None)
    if not email:
        return jsonify({"ok": False, "error": "sign in required."}), 401
    instances = []
    for row in clients_store.list_clients_for(email):
        fly_app = row.get("fly_app") or ""
        readiness = _instance_readiness(row)
        instances.append({
            "id": row.get("id"),
            "name": fly_app,
            "display_name": row.get("display_name") or fly_app
                or row.get("slug") or "",
            "subscription_id": row.get("stripe_subscription_id") or "",
            "slug": row.get("slug") or "",
            "tier": row.get("tier") or "",
            "region": row.get("region") or "",
            "status": row.get("status") or "",
            "url": readiness.get("url") or (f"https://{fly_app}.fly.dev" if fly_app else ""),
            "hostname": readiness.get("hostname") or "",
            "custom_domain": row.get("custom_domain") or "",
            "custom_domain_status": row.get("custom_domain_status") or "",
            "memory_mb": row.get("memory_mb"),
            "volume_gb": row.get("volume_gb"),
            "health": {"ok": readiness["health"], "detail": readiness.get("health_detail", "")},
            "readiness": readiness,
            "created_at": row.get("created_at"),
        })
    return jsonify({"ok": True, "instances": instances})


@bp.route("/api/instances/create", methods=["POST"])
def api_instances_create():
    """Create a new instance: broker a Stripe Checkout URL via the hub.

    Clerk-authenticated (the customer's email is the billing identity). The
    chosen tier maps to its monthly plan key; the hub creates a NEW
    subscription (a new instance), so this never touches existing ones.
    """
    email = getattr(g, "clerk_email", None)
    if not email:
        return jsonify({"ok": False, "error": "sign in required."}), 401
    body = request.get_json(silent=True) or {}
    tier = (body.get("tier") or "").strip().lower()
    if tier not in hosting_tiers.TIER_NAMES:
        return jsonify({"ok": False, "error": "unknown tier."}), 400
    if not pay_hub.configured():
        return jsonify({"ok": False, "error":
                        "billing not configured (PAY_HUB_URL/PAY_HUB_API_KEY)."}), 503

    # Optional display name — sanitize + enforce per-customer uniqueness now
    # so two checkouts can't reserve the same label.
    display_name = None
    raw_name = body.get("display_name")
    if raw_name is not None and str(raw_name).strip():
        display_name, name_err = clients_store.sanitize_display_name(raw_name)
        if display_name is None:
            return jsonify({"ok": False, "error": name_err}), 400
        if clients_store.display_name_taken(email, display_name):
            return jsonify({"ok": False, "error":
                            "you already have an instance with that name."}), 409

    return_url = f"{public_base_url()}/billing/return"
    token = (body.get("idempotency_token") or "").strip() or None
    region, region_err = _resolve_region(body.get("region"))
    if region_err:
        return jsonify({"ok": False, "error": region_err}), 400
    url = pay_hub.checkout_url(email, f"{tier}_monthly", return_url,
                               idempotency_token=token,
                               display_name=display_name,
                               region=region)
    if not url:
        return jsonify({"ok": False, "error":
                        "could not create checkout (hub unreachable)."}), 502
    return jsonify({"ok": True, "checkout_url": url})


@bp.route("/api/instances/rename", methods=["POST"])
def api_instances_rename():
    """Rename one of the signed-in customer's instances.

    The instance is matched by its Stripe subscription id (the unique
    instance key). The new name is sanitized and must not collide with the
    customer's other instances (case-insensitive).
    """
    email = getattr(g, "clerk_email", None)
    if not email:
        return jsonify({"ok": False, "error": "sign in required."}), 401
    body = request.get_json(silent=True) or {}
    subscription_id = (body.get("subscription_id") or "").strip()
    raw_name = body.get("display_name")
    if not subscription_id:
        return jsonify({"ok": False, "error": "subscription_id is required."}), 400
    name, name_err = clients_store.sanitize_display_name(raw_name)
    if name is None:
        return jsonify({"ok": False, "error": name_err}), 400

    row = clients_store.find_client(subscription_id)
    if row is None or (row.get("email") or "").strip() != email:
        return jsonify({"ok": False, "error": "instance not found."}), 404
    if clients_store.display_name_taken(email, name, exclude_sub_id=subscription_id):
        return jsonify({"ok": False,
                        "error": "you already have an instance with that name."}), 409
    if not clients_store.set_display_name(subscription_id, name):
        return jsonify({"ok": False, "error": "could not rename the instance."}), 500
    return jsonify({"ok": True, "display_name": name})


@bp.route("/api/fly/change-tier", methods=["POST"])
def api_fly_change_tier():
    """Change a deployed client's tier: billing first, then fly, then
    persist + audit + health check (§3 flow)."""
    denied = _operator_only()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    app_name = (body.get("name") or "").strip()
    if not app_name:
        return jsonify({"ok": False,
                        "error": "name is required (the fly app name)."}), 400

    row = None
    for client_row in clients_store.list_clients():
        if client_row.get("fly_app") == app_name:
            row = client_row
            break
    if row is None:
        return jsonify({"ok": False, "error":
                        f"no client row for app '{app_name}' — tier changes need"
                        " the clients.db record (audit + billing)."}), 400

    tier_name = (body.get("tier") or "").strip().lower()
    params, tier_error = hosting_tiers.resolve_tier(
        tier_name, body.get("volume_gb"), clients_store.list_tier_config())
    if tier_error:
        return jsonify({"ok": False, "error": tier_error}), 400

    old = {
        "tier": row.get("tier") or "unknown",
        "memory_mb": row.get("memory_mb"),
        "volume_gb": row.get("volume_gb"),
    }
    # Fly volumes are extend-only: a disk reduction is refused up front
    # (a real shrink would need a new volume + data copy — out of scope v1).
    if old["volume_gb"] and params["volume_gb"] < old["volume_gb"]:
        return jsonify({"ok": False, "error":
                        f"volume shrink is not supported (extend-only):"
                        f" current {old['volume_gb']} GB → requested"
                        f" {params['volume_gb']} GB."}), 400
    if (old["tier"] == params["tier"]
            and old["memory_mb"] == params["memory_mb"]
            and old["volume_gb"] == params["volume_gb"]):
        return jsonify({"ok": False, "error":
                        f"app '{app_name}' is already on tier '{params['tier']}'"
                        " with this volume."}), 400

    old_image = None
    if hosting_tiers.default_by_tier(old["tier"]):
        old_image = hosting_tiers.default_by_tier(old["tier"])["image_tag"]

    # ── Billing first (step 2): switch the subscription with proration;
    # only on success touch fly.io. The pay hub owns billing when
    # configured (no S2S plan-change endpoint yet — recorded here,
    # proration handled hub-side / Customer Portal).
    billing_note = ""
    billing_revert = None
    if not pay_hub.configured() and stripe_configured():
        subscription_id = row.get("stripe_subscription_id")
        if subscription_id and params["price_id"]:
            ok, err = update_subscription_price(
                subscription_id, params["price_id"])
            if not ok:
                return jsonify({"ok": False, "error":
                                f"Stripe subscription update failed: {err}"}), 502
            billing_note = "subscription updated (proration on)"
            if row.get("price_id"):
                billing_revert = (subscription_id, row["price_id"])
        else:
            billing_note = "no subscription id / price on record — billing skipped"
    elif pay_hub.configured():
        billing_note = ("billing owned by the pay hub — proration is handled"
                        " hub-side (recorded)")
    else:
        billing_note = "billing not configured — skipped"

    # ── fly.io changes (REST path; the flyctl fallback cannot do machine
    # updates, so it is refused rather than half-applied).
    client = _fly_client()
    notes: list[str] = []
    if client is None:
        clients_store.record_deployment_event(
            "tier_change_failed", fly_app=app_name,
            operator=getattr(g, "clerk_user_id", None) or "operator",
            reason=f"tier {old['tier']} → {params['tier']}",
            detail=json.dumps({"old": old, "new": params,
                               "error": "FLY_API_TOKEN not set (REST path)"}))
        return jsonify({"ok": False, "error":
                        "tier changes require FLY_API_TOKEN (REST path)."}), 500

    try:
        machines = _as_list(client.list_machines(app_name), "machines")
        if not machines:
            raise fly_client.FlyAPIError(f"no machines found for '{app_name}'")
        for machine in machines:
            mid = machine.get("id")
            if not mid:
                continue
            config_update = {
                "guest": {"cpu_kind": "shared", "cpus": 1,
                          "memory_mb": params["memory_mb"]},
            }
            # Build change (slim ↔ full): swap the image tag on the machine.
            if params["image_tag"] != old_image:
                config_update["image"] = params["image_tag"]
                notes.append(f"image → {params['image_tag']}")
            client.update_machine(app_name, mid, config_update)
        notes.append(f"memory → {params['memory_mb']} MB")
        if old["volume_gb"] and params["volume_gb"] > old["volume_gb"]:
            vols = _as_list(client.list_volumes(app_name), "volumes")
            vol = next((v for v in vols if v.get("id")), None)
            if vol:
                client.extend_volume(app_name, vol["id"], params["volume_gb"])
                notes.append(f"volume extended → {params['volume_gb']} GB")
            else:
                notes.append("no volume found — extend skipped")
    except fly_client.FlyAPIError as exc:
        # Never leave billing and infra disagreeing silently: revert the
        # Stripe change when the fly call failed.
        revert_note = ""
        if billing_revert:
            sub_id, old_price = billing_revert
            rev_ok, rev_err = update_subscription_price(sub_id, old_price)
            revert_note = ("reverted to the previous price" if rev_ok
                           else f"revert failed: {rev_err}")
        clients_store.record_deployment_event(
            "tier_change_failed", fly_app=app_name,
            operator=getattr(g, "clerk_user_id", None) or "operator",
            reason=f"tier {old['tier']} → {params['tier']}",
            detail=json.dumps({"old": old, "new": params,
                               "error": str(exc), "revert": revert_note}))
        return jsonify({"ok": False, "error": f"fly change failed: {exc}",
                        "revert": revert_note}), 500

    # ── Persist + audit (step 3).
    clients_store.update_client_deployment(
        row.get("stripe_customer_id") or row.get("email") or "",
        tier=params["tier"], vm_size=params["vm_size"],
        memory_mb=params["memory_mb"], volume_gb=params["volume_gb"])
    clients_store.record_deployment_event(
        "tier_change", fly_app=app_name,
        operator=getattr(g, "clerk_user_id", None) or "operator",
        reason=f"tier {old['tier']} → {params['tier']}",
        detail=json.dumps({"old": old, "new": params,
                           "billing_note": billing_note, "notes": notes}))

    # ── Health check (step 4).
    healthy, health_detail = _health_check(app_name)
    return jsonify({"ok": True, "name": app_name, "old": old, "new": params,
                    "billing_note": billing_note, "notes": notes,
                    "health": {"ok": healthy, "detail": health_detail}})


def _apply_fly_tier_change(client, app_name: str, params: dict,
                           old_image, old_volume_gb) -> tuple[list[str], str | None]:
    """Update a client's fly machine(s) to the new tier shape.

    Returns ``(notes, error)`` — notes list what changed; ``error`` is set on
    ``FlyAPIError`` (the caller audits and decides revert). Memory/CPU change
    on every machine, image swap only when the build (slim↔full) changed, and
    a volume extend only when the disk grew (extend-only, never shrink).
    """
    notes: list[str] = []
    try:
        machines = _as_list(client.list_machines(app_name), "machines")
        if not machines:
            raise fly_client.FlyAPIError(f"no machines found for '{app_name}'")
        for machine in machines:
            mid = machine.get("id")
            if not mid:
                continue
            config_update = {
                "guest": {"cpu_kind": "shared", "cpus": 1,
                          "memory_mb": params["memory_mb"]},
            }
            if params["image_tag"] != old_image:
                config_update["image"] = params["image_tag"]
                notes.append(f"image → {params['image_tag']}")
            client.update_machine(app_name, mid, config_update)
        notes.append(f"memory → {params['memory_mb']} MB")
        if old_volume_gb and params["volume_gb"] > old_volume_gb:
            vols = _as_list(client.list_volumes(app_name), "volumes")
            vol = next((v for v in vols if v.get("id")), None)
            if vol:
                client.extend_volume(app_name, vol["id"], params["volume_gb"])
                notes.append(f"volume extended → {params['volume_gb']} GB")
            else:
                notes.append("no volume found — extend skipped")
        return notes, None
    except fly_client.FlyAPIError as exc:
        return notes, str(exc)


def change_client_tier(row: dict, params: dict, operator: str) -> tuple:
    """Apply a tier change to a client VM — the pay-hub hook path.

    Billing is owned by the hub (proration already handled), so this does the
    fly change + persist + audit only. Idempotent: an unchanged shape returns
    ``ok: True, unchanged: True`` instead of erroring. Returns a
    ``(jsonify(...), status)`` response.
    """
    app_name = row.get("fly_app")
    identifier = row.get("stripe_subscription_id") or row.get("stripe_customer_id") or row.get("email") or ""
    old = {
        "tier": row.get("tier") or "unknown",
        "memory_mb": row.get("memory_mb"),
        "volume_gb": row.get("volume_gb"),
    }
    if old["volume_gb"] and params["volume_gb"] < old["volume_gb"]:
        return jsonify({"ok": False, "error":
                        f"volume shrink is not supported (extend-only):"
                        f" current {old['volume_gb']} GB → requested"
                        f" {params['volume_gb']} GB."}), 400
    if (old["tier"] == params["tier"]
            and old["memory_mb"] == params["memory_mb"]
            and old["volume_gb"] == params["volume_gb"]):
        return jsonify({"ok": True, "name": app_name, "unchanged": True,
                        "tier": params["tier"]}), 200

    old_image = None
    if hosting_tiers.default_by_tier(old["tier"]):
        old_image = hosting_tiers.default_by_tier(old["tier"])["image_tag"]

    client = _fly_client()
    if client is None:
        clients_store.record_deployment_event(
            "tier_change_failed", fly_app=app_name, operator=operator,
            reason=f"tier {old['tier']} → {params['tier']}",
            detail=json.dumps({"old": old, "new": params,
                               "error": "FLY_API_TOKEN not set (REST path)"}))
        return jsonify({"ok": False, "error":
                        "tier changes require FLY_API_TOKEN (REST path)."}), 500

    notes, error = _apply_fly_tier_change(client, app_name, params,
                                          old_image, old["volume_gb"])
    if error is not None:
        clients_store.record_deployment_event(
            "tier_change_failed", fly_app=app_name, operator=operator,
            reason=f"tier {old['tier']} → {params['tier']}",
            detail=json.dumps({"old": old, "new": params, "error": error}))
        return jsonify({"ok": False, "error": f"fly change failed: {error}"}), 500

    clients_store.update_client_deployment(
        identifier, tier=params["tier"], vm_size=params["vm_size"],
        memory_mb=params["memory_mb"], volume_gb=params["volume_gb"])
    clients_store.record_deployment_event(
        "tier_change", fly_app=app_name, operator=operator,
        reason=f"tier {old['tier']} → {params['tier']}",
        detail=json.dumps({"old": old, "new": params, "notes": notes}))
    return jsonify({"ok": True, "name": app_name, "old": old, "new": params,
                    "notes": notes}), 200


# ── Termination safeguards (plan §4) ──────────────────────────────────

def _termination_grace_days() -> int:
    try:
        return max(1, int(os.environ.get("TERMINATION_GRACE_DAYS", "7")))
    except ValueError:
        return 7


def _client_row_for_app(app_name: str) -> dict | None:
    for row in clients_store.list_clients():
        if row.get("fly_app") == app_name:
            return row
    return None


def _ssh_tar_pull(app_name: str, dest: Path) -> tuple[bool, str]:
    """Stream ``tar czf - -C /data .`` from the client VM into ``dest``
    via flyctl ssh (plan §4 backup mechanism — operator-side pull; the VM
    must be running)."""
    try:
        with dest.open("wb") as out:
            proc = subprocess.run(
                [_flyctl_path(), "ssh", "console", "-a", app_name,
                 "-C", "tar czf - -C /data ."],
                stdout=out, stderr=subprocess.PIPE,
                timeout=_DESTROY_TIMEOUT)
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode(errors="replace")[:200]
            return False, err or f"flyctl ssh exit {proc.returncode}"
        return True, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _backup_client_volume(app_name: str) -> tuple[bool, str]:
    """Backup-first (plan §4 step 2): pull the client volume's /data via
    fly-ssh and upload to the operator's Drive folder.

    Returns ``(verified, detail)``. Verified means the archive landed in
    Drive with a file id; anything less refuses the destroy unless the
    operator overrides with a written reason.
    """
    if not _cli_available():
        return False, "flyctl not available (the backup pull needs the CLI)"
    dest = _fly_logs_dir() / f"{app_name}.termination-backup.tar.gz"
    ok, err = _ssh_tar_pull(app_name, dest)
    if not ok:
        return False, f"volume pull failed: {err}"
    try:
        size = dest.stat().st_size
        payload = dest.read_bytes()
    except OSError as exc:
        return False, f"backup read failed: {exc}"
    if size == 0:
        return False, "volume pull produced an empty archive"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    file_id = routes_drive.upload_bytes_to_drive(
        f"{app_name}-termination-{stamp}.tar.gz", payload,
        content_type="application/gzip")
    if not file_id:
        return False, ("Drive upload not verified (token missing or upload"
                       " failed) — no verified backup, no destroy")
    return True, f"backup verified (Drive file {file_id})"


@bp.route("/api/fly/terminate", methods=["POST"])
def api_fly_terminate():
    """Terminate a client site with safeguards, in plan §4 order:
    pre-checks → backup (verified, overrideable with a reason) →
    soft-delete (suspend now, destroy after the grace window) → audit."""
    denied = _operator_only()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    app = (body.get("name") or "").strip()
    confirm = (body.get("confirm") or "").strip()
    reason = (body.get("reason") or "").strip()
    override = bool(body.get("override"))
    if not app or not app.startswith(_prefix()):
        return jsonify({"ok": False, "error":
                        f"Only client apps starting with '{_prefix()}' may be"
                        " terminated."}), 400
    if app == OWN_APP:
        return jsonify({"ok": False, "error":
                        f"'{OWN_APP}' is the operator's own app — refusing."}), 400
    if confirm != app:
        return jsonify({"ok": False, "error":
                        "confirm must repeat the exact app name."}), 400
    row = _client_row_for_app(app)
    if row is None:
        return jsonify({"ok": False, "error":
                        f"no client row for '{app}' — immediate destroy of"
                        " row-less resources is /api/fly/destroy, not"
                        " terminate."}), 400

    # Pre-checks (step 1): an active subscription needs an explicit
    # override with a written reason.
    status = row.get("status") or ""
    if status in ("active", "trialing") and not override:
        return jsonify({"ok": False, "requires_override": True, "error":
                        "client has an active subscription — termination"
                        " requires an override with a written reason."}), 409
    if override and not reason:
        return jsonify({"ok": False, "error":
                        "override requires a written reason."}), 400

    # Backup first, always (step 2). No verified backup → no destroy
    # unless the operator overrides with the written reason.
    backup_ok, backup_detail = _backup_client_volume(app)
    if not backup_ok and not override:
        return jsonify({"ok": False, "error":
                        f"no verified backup → refusing to terminate:"
                        f" {backup_detail} (override requires a reason)."}), 500

    operator = getattr(g, "clerk_user_id", None) or "operator"
    # Audit the near-termination + backup outcome (step 5).
    clients_store.record_deployment_event(
        "terminate_requested", fly_app=app, operator=operator,
        reason=reason or f"subscription status: {status}",
        detail=json.dumps({"backup_ok": backup_ok,
                           "backup_detail": backup_detail,
                           "override": override}))

    # Soft-delete (step 4): suspend now, destroy after the grace window.
    client = _fly_client()
    suspended = False
    if client is not None:
        try:
            client.suspend_app(app)
            suspended = True
        except fly_client.FlyAPIError as exc:
            clients_store.record_deployment_event(
                "terminate_suspend_failed", fly_app=app, operator=operator,
                detail=str(exc))
    else:
        clients_store.record_deployment_event(
            "terminate_suspend_failed", fly_app=app, operator=operator,
            detail=("suspend needs FLY_API_TOKEN (flyctl fallback) — the"
                    " machine keeps running until the sweep"))

    due = (datetime.now(timezone.utc) +
           timedelta(days=_termination_grace_days())).strftime(
               "%Y-%m-%dT%H:%M:%SZ")
    identifier = row.get("stripe_subscription_id") or row.get("stripe_customer_id") or row.get("email") or ""
    clients_store.schedule_deletion(identifier, due)
    clients_store.record_deployment_event(
        "pending_deletion", fly_app=app, operator=operator,
        reason=reason or f"subscription status: {status}",
        detail=json.dumps({"deletion_scheduled_at": due,
                           "suspended": suspended,
                           "backup_detail": backup_detail}))
    return jsonify({
        "ok": True, "name": app, "status": "pending_deletion",
        "deletion_scheduled_at": due, "suspended": suspended,
        "backup": {"ok": backup_ok, "detail": backup_detail},
        "note": ("destroy runs after the grace window; undo with"
                 " POST /api/fly/terminate-undo"),
    })


@bp.route("/api/fly/terminate-undo", methods=["POST"])
def api_fly_terminate_undo():
    """Undo a pending termination (within the grace window)."""
    denied = _operator_only()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    app = (body.get("name") or "").strip()
    row = _client_row_for_app(app)
    if row is None:
        return jsonify({"ok": False, "error":
                        f"no client row for '{app}'."}), 400
    identifier = row.get("stripe_subscription_id") or row.get("stripe_customer_id") or row.get("email") or ""
    if not clients_store.cancel_deletion(identifier):
        return jsonify({"ok": False, "error":
                        f"failed to undo the pending deletion for '{app}'."}), 500
    client = _fly_client()
    resumed = False
    if client is not None:
        try:
            client.resume_app(app)
            resumed = True
        except fly_client.FlyAPIError as exc:
            resumed = False
            clients_store.record_deployment_event(
                "terminate_undo_resume_failed", fly_app=app,
                operator=getattr(g, "clerk_user_id", None) or "operator",
                detail=str(exc))
    clients_store.record_deployment_event(
        "terminate_undone", fly_app=app,
        operator=getattr(g, "clerk_user_id", None) or "operator",
        detail=json.dumps({"resumed": resumed}))
    return jsonify({"ok": True, "name": app, "status": "active",
                    "resumed": resumed})


def _sweep_terminations() -> list[str]:
    """Destroy clients whose soft-delete window has elapsed.

    Runs lazily from ``/api/fly/apps`` and on demand via
    ``POST /api/fly/sweep``. Post-destroy (step 6): the subdomain's
    Alibaba DNS record is recorded for manual removal (no Alibaba API
    client in v1), the client is marked ``terminated``, and the row is
    kept as the billing/audit record. Returns the finalized app names.
    """
    finalized = []
    for row in clients_store.list_deletions_due():
        app = row.get("fly_app")
        identifier = row.get("stripe_subscription_id") or row.get("stripe_customer_id") or row.get("email") or ""
        if not app:
            clients_store.set_client_status(identifier,
                                            clients_store.TERMINATED)
            finalized.append(identifier or "?")
            continue
        client = _fly_client()
        if client is not None:
            error, note = _destroy_rest(client, app)
            detail = note if error is None else error.get_json().get("error")
        else:
            rc, out = _run_flyctl(["apps", "destroy", app, "--yes"],
                                  timeout=_DESTROY_TIMEOUT)
            error = (jsonify({"ok": False, "error": out}), 500) if rc != 0 else None
            detail = out
        if error is not None:
            clients_store.record_deployment_event(
                "terminate_destroy_failed", fly_app=app, operator="sweep",
                detail=str(detail))
            continue
        # Delete the public <slug>.<domain> DNS records (CNAME + ACME +
        # ownership TXT) — best-effort; the app is already gone so a failure
        # here only leaves a dangling record.
        try:
            dns_ids = json.loads(row.get("dns_record_id") or "[]")
            if not isinstance(dns_ids, list):
                dns_ids = [dns_ids] if dns_ids else []
        except (ValueError, TypeError):
            dns_ids = []
        deleted = [rid for rid in dns_ids if aliyun_dns.delete_record(rid)]
        clients_store.record_deployment_event(
            "dns_cleanup", fly_app=app, operator="sweep",
            detail=json.dumps({
                "subdomain": row.get("subdomain"),
                "record_ids": dns_ids,
                "deleted": deleted}))
        clients_store.set_client_status(identifier, clients_store.TERMINATED)
        clients_store.record_deployment_event(
            "terminated", fly_app=app, operator="sweep",
            reason="soft-delete window elapsed", detail=str(detail))
        finalized.append(app)
    return finalized


@bp.route("/api/fly/sweep", methods=["POST"])
def api_fly_sweep():
    """Run the termination sweep on demand (also runs lazily on /apps)."""
    denied = _operator_only()
    if denied:
        return denied
    return jsonify({"ok": True, "finalized": _sweep_terminations()})


# ── Destroy ───────────────────────────────────────────────────────────
def _destroy_rest(client: fly_client.FlyClient, app: str) -> tuple[dict | None, str]:
    """Machines → volumes → app via the Machines API. Returns (error, note)."""
    try:
        for machine in _as_list(client.list_machines(app), "machines"):
            mid = machine.get("id")
            if mid:
                client.delete_machine(app, mid, force=True)
        for vol in _as_list(client.list_volumes(app), "volumes"):
            vid = vol.get("id")
            if vid:
                client.delete_volume(app, vid)
        client.delete_app(app)
    except fly_client.FlyAPIError as exc:
        return (jsonify({"ok": False, "error": f"destroy failed: {exc}"}), 500), ""
    return None, "destroyed machines, volumes and app"


@bp.route("/api/fly/destroy", methods=["POST"])
def api_fly_destroy():
    denied = _operator_only()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    app = (body.get("app") or "").strip()
    prefix = _prefix()
    if not app or not app.startswith(prefix):
        return jsonify({"ok": False, "error":
                        f"Only client apps starting with '{prefix}' may be destroyed."}), 400
    if app == OWN_APP:
        return jsonify({"ok": False, "error":
                        f"'{OWN_APP}' is the operator's own app — refusing to destroy it."}), 400
    # Immediate destroy is ONLY for accidental/test resources with no
    # client row (plan §4): client sites go through /api/fly/terminate
    # (backup + soft-delete + audit) instead.
    row = _client_row_for_app(app)
    if row is not None:
        return jsonify({"ok": False, "error":
                        f"'{app}' belongs to client"
                        f" {row.get('email') or row.get('stripe_customer_id')}"
                        " — use terminate (backup + soft-delete), not"
                        " immediate destroy."}), 400
    if (body.get("confirm") or "") != app:
        return jsonify({"ok": False, "error":
                        "confirm must repeat the exact app name."}), 400

    client = _fly_client()
    if client is not None:
        error, note = _destroy_rest(client, app)
        if error:
            return error
        clients_store.record_deployment_event(
            "destroy", fly_app=app,
            operator=getattr(g, "clerk_user_id", None) or "operator",
            reason="operator destroy", detail=note)
        return jsonify({"ok": True, "output": note})

    if not _cli_available():
        return jsonify({"ok": False, "error": "flyctl not found on this machine."}), 500
    rc, out = _run_flyctl(["apps", "destroy", app, "--yes"],
                          timeout=_DESTROY_TIMEOUT)
    _DEPLOYS.pop(app, None)
    if rc != 0:
        return jsonify({"ok": False, "error": out, "output": out}), 500
    clients_store.record_deployment_event(
        "destroy", fly_app=app,
        operator=getattr(g, "clerk_user_id", None) or "operator",
        reason="operator destroy")
    return jsonify({"ok": True, "output": out})
