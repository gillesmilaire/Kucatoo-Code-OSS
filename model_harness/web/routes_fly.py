"""
Fly.io client-VM routes — one micro-VM per paying client, managed from the
Sites tab. Thin wrapper around the local flyctl CLI (no API token needed:
the CLI carries the operator's login).

Endpoints:
  GET  /api/fly/apps                     — list apps (name/status/latest deploy)
  POST /api/fly/provision                — create app + volume, deploy in background
  GET  /api/fly/provision-status/<name>  — poll a background deploy
  POST /api/fly/destroy                  — destroy an accidental client app

Safety model:
- Client app names MUST start with ``FLY_APP_PREFIX`` (default ``kucatoo-``)
  for create/destroy; listing shows everything.
- The operator's own app (``kucatoo-code``) can never be destroyed here.
- Destroy requires the body to repeat the exact app name in ``confirm``.

CLI findings (flyctl v0.4.79): ``apps list --json`` works and exposes
``Name``, ``Status`` and ``CurrentRelease.CreatedAt`` (used as the latest
deploy timestamp); the app creation date is not exposed by the CLI, so
``created_at`` is always null. Text-table parsing of ``apps list`` is kept
as a fallback.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import BASE_DIR

logger = logging.getLogger(__name__)

bp = Blueprint("fly", __name__)

#: The operator's own app — never destroyable through this API.
OWN_APP = os.environ.get("FLY_OWN_APP", "kucatoo-code")
_DEFAULT_REGION = "fra"
_LIST_TIMEOUT = 30
_DESTROY_TIMEOUT = 120

#: name → {"process": Popen, "log_file": Path, "status": str}
_DEPLOYS: dict[str, dict] = {}


def _flyctl_path() -> str:
    return os.environ.get("FLYCTL_PATH") or os.path.expanduser(
        "~/.fly/bin/flyctl.exe")


def _cli_available() -> bool:
    return os.path.isfile(_flyctl_path())


def _prefix() -> str:
    return os.environ.get("FLY_APP_PREFIX", "kucatoo-")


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


# ── List ──────────────────────────────────────────────────────────────
@bp.route("/api/fly/apps")
def api_fly_apps():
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
    return jsonify({"ok": True, "apps": apps, "cli": "available"})


# ── Provision ─────────────────────────────────────────────────────────
def _popen_deploy(name: str, log_file: Path) -> subprocess.Popen:
    """Kick off ``flyctl deploy --app <name>`` from the repo root."""
    log = log_file.open("a", encoding="utf-8")
    kwargs: dict = {"stdout": log, "stderr": subprocess.STDOUT,
                    "cwd": str(BASE_DIR)}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(
        [_flyctl_path(), "deploy", "--app", name], **kwargs)


@bp.route("/api/fly/provision", methods=["POST"])
def api_fly_provision():
    body = request.get_json(silent=True) or {}
    name = _normalize_name(body.get("name") or "")
    if not name:
        return jsonify({"ok": False, "error":
                        "name is required (lowercase letters, digits, dashes)."}), 400
    prefix = _prefix()
    if not name.startswith(prefix):
        return jsonify({"ok": False, "error":
                        f"Client app names must start with '{prefix}'."}), 400
    if not _cli_available():
        return jsonify({"ok": False, "error": "flyctl not found on this machine."}), 500

    steps = [
        ("create app", ["apps", "create", name]),
        ("create volume", ["volumes", "create", "data", "--size", "10",
                           "-a", name, "-r",
                           os.environ.get("FLY_APP_REGION", _DEFAULT_REGION),
                           "--yes"]),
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
        proc = _popen_deploy(name, log_file)
    except OSError as exc:
        return jsonify({"ok": False, "name": name,
                        "error": f"Step 'deploy' failed to start: {exc}",
                        "notes": notes}), 500
    _DEPLOYS[name] = {"process": proc, "log_file": log_file,
                      "status": "running", "started_at": time.time()}
    return jsonify({"ok": True, "name": name, "deploy": "started",
                    "notes": notes})


@bp.route("/api/fly/provision-status/<name>")
def api_fly_provision_status(name: str):
    name = _normalize_name(name)
    entry = _DEPLOYS.get(name)
    if entry is None:
        return jsonify({"ok": False, "name": name,
                        "error": "No deploy tracked for this app."}), 404
    proc = entry["process"]
    if entry["status"] == "running":
        rc = proc.poll()  # reaps the child when finished
        if rc is not None:
            entry["status"] = "done" if rc == 0 else "failed"
    log_tail: list[str] = []
    try:
        log_tail = entry["log_file"].read_text(
            encoding="utf-8", errors="replace").splitlines()[-20:]
    except OSError:
        pass
    return jsonify({"ok": True, "name": name, "deploy": entry["status"],
                    "log_tail": log_tail})


# ── Destroy ───────────────────────────────────────────────────────────
@bp.route("/api/fly/destroy", methods=["POST"])
def api_fly_destroy():
    body = request.get_json(silent=True) or {}
    app = (body.get("app") or "").strip()
    prefix = _prefix()
    if not app or not app.startswith(prefix):
        return jsonify({"ok": False, "error":
                        f"Only client apps starting with '{prefix}' may be destroyed."}), 400
    if app == OWN_APP:
        return jsonify({"ok": False, "error":
                        f"'{OWN_APP}' is the operator's own app — refusing to destroy it."}), 400
    if (body.get("confirm") or "") != app:
        return jsonify({"ok": False, "error":
                        "confirm must repeat the exact app name."}), 400
    if not _cli_available():
        return jsonify({"ok": False, "error": "flyctl not found on this machine."}), 500
    rc, out = _run_flyctl(["apps", "destroy", app, "--yes"],
                          timeout=_DESTROY_TIMEOUT)
    _DEPLOYS.pop(app, None)
    if rc != 0:
        return jsonify({"ok": False, "error": out, "output": out}), 500
    return jsonify({"ok": True, "output": out})
