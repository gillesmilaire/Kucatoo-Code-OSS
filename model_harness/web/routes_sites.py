"""
Sites routes — the STAGE layer of the Kucatoo workflow: a registry view of
all Kucatoo sites with run control (start/stop/status), git-worktree staging
(dev → beta → prod promotion), and the backup-job runner.

Endpoints:
  GET  /api/sites           — merged registry view (status, stages, prod ref)
  POST /api/sites/start     — spawn a site's start command (detached)
  POST /api/sites/stop      — kill the process listening on the site's port
  GET  /api/sites/log       — tail of a site's launch log
  GET  /api/sites/tags      — git tags of a site's dev repo
  POST /api/sites/worktree  — create the beta/prod worktree
  POST /api/sites/promote   — tag dev HEAD and point the prod worktree at it
  POST /api/sites/backup    — mirror the selected sites (robocopy)

Registry discipline (same as /api/projects/activate): every endpoint takes a
site ``name`` and resolves it through the Kucatoo-Sites registry
(``load_projects()``) — the client can never supply an arbitrary path.
The Kucatoo-Code entry itself is protected: the running app manages its own
server via the existing server-manager controls.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Blueprint, g, jsonify, request

import server_manager
from model_harness.core import projects as projects_mod
from model_harness.web.routes_common import BASE_DIR

logger = logging.getLogger(__name__)

bp = Blueprint("sites", __name__)


@bp.before_request
def _operator_guard():
    """The Sites registry (local Kucatoo projects, run control, staging,
    backup) is the OPERATOR's view — never a signed-in customer's.

    A Clerk customer has role "token" but ``auth_via == "clerk"``; only owner
    (Google session) or the API_TOKEN path (``auth_via == "token"``) may touch
    this registry.
    """
    role = getattr(g, "user_role", None)
    via = getattr(g, "auth_via", None)
    if role == "owner" or (role == "token" and via != "clerk"):
        return None
    return jsonify({"ok": False, "error": "operator role required."}), 403

SELF_SITE = "Kucatoo-Code"
_STAGES = ("beta", "prod")
_GIT_TIMEOUT = 30
# Per-port liveness probe for the registry listing: short, and all ports are
# probed in parallel (see api_sites) so dead ports can't serialize into a
# multi-second page load.
_LIST_PROBE_TIMEOUT = 0.8
_LIST_WORKERS = 8


def _data_dir() -> Path:
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (BASE_DIR / "data")
    )


def _site_logs_dir() -> Path:
    d = _data_dir() / "site_logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name) or "site"


def _registry_entry(name: str) -> dict | None:
    """The registry entry for ``name`` (exact match), or None."""
    for project in projects_mod.load_projects():
        if project["name"] == name:
            return project
    return None


def _resolve_site(name: str):
    """(entry, dev_path, error_response) — one validator for all routes."""
    if not name:
        return None, None, (jsonify({"ok": False, "error": "name is required."}), 400)
    entry = _registry_entry(name)
    if entry is None:
        return None, None, (jsonify({"ok": False, "error": f"Unknown site: {name}"}), 404)
    dev = Path(entry["path"]).expanduser()
    if not dev.is_dir():
        return None, None, (jsonify({
            "ok": False, "error": f"Site directory missing: {dev}"}), 404)
    return entry, dev, None


def _git(repo: Path, *args: str) -> tuple[int, str]:
    """Run a git command, returning (returncode, combined output)."""
    try:
        out = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(repo), *args],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT,
        )
        return out.returncode, (out.stdout + out.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 128, str(exc)


def _group_of(path: Path) -> str:
    """The ``Sites/<Group>/`` component of a site path, if present."""
    parts = path.parts
    for i, part in enumerate(parts[:-1]):
        if part == "Sites" and i + 1 < len(parts):
            return parts[i + 1]
    if "Archive" in parts:
        return "Archive"
    return ""


def _prod_ref(dev: Path) -> str:
    """Short ref the prod worktree is on (empty when no prod worktree)."""
    prod = dev.parent / "prod"
    if not prod.is_dir():
        return ""
    rc, out = _git(prod, "describe", "--tags", "--always")
    return out if rc == 0 else ""


def _spawn_site(dev: Path, command: str, log_file: Path) -> subprocess.Popen:
    """Spawn the site's start command detached (server_manager pattern)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log = log_file.open("a", encoding="utf-8")
    kwargs: dict = {"stdout": log, "stderr": subprocess.STDOUT, "cwd": str(dev)}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
        cmd = ["cmd", "/c", command]
    else:
        kwargs["start_new_session"] = True
        cmd = ["bash", command] if command.endswith(".sh") else ["cmd", "/c", command]
    return subprocess.Popen(cmd, **kwargs)


# ── Registry view ─────────────────────────────────────────────────────
@bp.route("/api/sites")
def api_sites():
    def build(project):
        dev = Path(project["path"]).expanduser()
        port = project.get("port")
        running = (
            server_manager._http_reachable(int(port), timeout=_LIST_PROBE_TIMEOUT)
            if port and dev.is_dir() else False
        )
        return {
            "name": project["name"],
            "path": str(dev),
            "group": _group_of(dev),
            "port": port,
            "command": project.get("command") or "start.bat",
            "category": project.get("category", ""),
            "description": project.get("description", ""),
            "exists": dev.is_dir(),
            "running": running,
            "self": project["name"] == SELF_SITE,
            "stages": [s for s in ("dev",) + _STAGES
                       if (dev.parent / s).is_dir()] if dev.is_dir() else [],
            "prod_ref": _prod_ref(dev) if dev.is_dir() else "",
        }

    # Probe all sites concurrently — a dead port costs one timeout, and doing
    # ~17 of those sequentially made the Sites tab take many seconds to load.
    with ThreadPoolExecutor(max_workers=_LIST_WORKERS) as pool:
        entries = list(pool.map(build, projects_mod.load_projects()))
    return jsonify({"ok": True, "sites": entries})


# ── Run control ───────────────────────────────────────────────────────
@bp.route("/api/sites/start", methods=["POST"])
def api_sites_start():
    body = request.get_json(silent=True) or {}
    entry, dev, err = _resolve_site((body.get("name") or "").strip())
    if err:
        return err
    if entry["name"] == SELF_SITE:
        return jsonify({"ok": False, "error":
                        "Kucatoo-Code manages itself (use the server controls)."}), 400
    port = entry.get("port")
    if port and server_manager._http_reachable(int(port)):
        return jsonify({"ok": False, "error": f"Port {port} already answers — already running?"}), 409
    command = entry.get("command") or "start.bat"
    log_file = _site_logs_dir() / f"{_slug(entry['name'])}.log"
    try:
        proc = _spawn_site(dev, command, log_file)
    except OSError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
    return jsonify({"ok": True, "pid": proc.pid, "log": str(log_file)})


@bp.route("/api/sites/stop", methods=["POST"])
def api_sites_stop():
    body = request.get_json(silent=True) or {}
    entry, dev, err = _resolve_site((body.get("name") or "").strip())
    if err:
        return err
    if entry["name"] == SELF_SITE:
        return jsonify({"ok": False, "error":
                        "Kucatoo-Code manages itself (use the server controls)."}), 400
    port = entry.get("port")
    if not port:
        return jsonify({"ok": False, "error": "Site has no port in the registry."}), 400
    pid = server_manager._port_owner_pid(int(port))
    if pid is None:
        return jsonify({"ok": False, "error": f"Nothing is listening on port {port}."}), 404
    gone = server_manager._kill_pid(pid)
    return jsonify({"ok": gone, "pid": pid,
                    "detail": "stopped" if gone else "kill failed"})


@bp.route("/api/sites/log")
def api_sites_log():
    name = (request.args.get("name") or "").strip()
    if _registry_entry(name) is None:
        return jsonify({"ok": False, "error": f"Unknown site: {name}"}), 404
    try:
        tail = max(1, min(int(request.args.get("tail", 80)), 500))
    except ValueError:
        tail = 80
    log_file = _site_logs_dir() / f"{_slug(name)}.log"
    if not log_file.is_file():
        return jsonify({"ok": True, "lines": [], "log": str(log_file)})
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return jsonify({"ok": True, "lines": lines[-tail:], "log": str(log_file)})


# ── Staging (git worktrees) ───────────────────────────────────────────
@bp.route("/api/sites/tags")
def api_sites_tags():
    name = (request.args.get("name") or "").strip()
    entry, dev, err = _resolve_site(name)
    if err:
        return err
    rc, out = _git(dev, "tag", "--list", "--sort=-creatordate")
    if rc != 0:
        return jsonify({"ok": False, "error": out}), 500
    return jsonify({"ok": True, "tags": [t for t in out.splitlines() if t]})


@bp.route("/api/sites/worktree", methods=["POST"])
def api_sites_worktree():
    body = request.get_json(silent=True) or {}
    stage = (body.get("stage") or "").strip()
    if stage not in _STAGES:
        return jsonify({"ok": False, "error": "stage must be beta or prod."}), 400
    entry, dev, err = _resolve_site((body.get("name") or "").strip())
    if err:
        return err
    target = dev.parent / stage
    if target.exists():
        return jsonify({"ok": False, "error": f"Worktree already exists: {target}"}), 409
    ref = (body.get("ref") or "").strip()
    if ref:
        args = ("worktree", "add", str(target), ref)
    else:
        args = ("worktree", "add", "-b", f"stage-{stage}", str(target), "HEAD")
    rc, out = _git(dev, *args)
    if rc != 0:
        return jsonify({"ok": False, "error": out}), 500
    return jsonify({"ok": True, "stage": stage, "path": str(target)})


@bp.route("/api/sites/promote", methods=["POST"])
def api_sites_promote():
    """Tag dev HEAD and point the prod worktree at the tag."""
    body = request.get_json(silent=True) or {}
    tag = (body.get("tag") or "").strip()
    if not tag:
        return jsonify({"ok": False, "error": "tag is required."}), 400
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", tag):
        return jsonify({"ok": False, "error": f"Invalid tag name: {tag}"}), 400
    entry, dev, err = _resolve_site((body.get("name") or "").strip())
    if err:
        return err

    rc, out = _git(dev, "rev-parse", "--verify", f"refs/tags/{tag}")
    if rc == 0:
        return jsonify({"ok": False, "error": f"Tag already exists: {tag}"}), 409
    rc, out = _git(dev, "tag", "-a", tag, "-m", f"Promote to prod ({tag})")
    if rc != 0:
        return jsonify({"ok": False, "error": out}), 500

    prod = dev.parent / "prod"
    if prod.is_dir():
        rc, out = _git(prod, "checkout", tag)
    else:
        rc, out = _git(dev, "worktree", "add", str(prod), tag)
    if rc != 0:
        return jsonify({"ok": False,
                        "error": f"Tagged {tag} but prod checkout failed: {out}"}), 500
    return jsonify({"ok": True, "tag": tag, "prod": str(prod),
                    "prod_ref": _prod_ref(dev)})


# ── Backup runner ─────────────────────────────────────────────────────
# A selected site's stage root (the folder holding dev/, and beta//prod/
# when present) is mirrored under the matching backup tree. Sites outside
# both known roots fall back to misc/<folder name>.
_BACKUP_ROOTS = (
    (Path(r"F:\Kucatoo\Sites"), Path(r"D:\Backups\Kucatoo\Sites")),
    (Path(r"F:\customers"), Path(r"D:\Backups\Kucatoo\Sites\customers")),
)


def _backup_dest(stage_root: Path) -> Path:
    """Mirror destination for a site's stage root."""
    for src_root, dst_root in _BACKUP_ROOTS:
        try:
            return dst_root / stage_root.relative_to(src_root)
        except ValueError:
            continue
    return _BACKUP_ROOTS[0][1] / "misc" / stage_root.name


def _run_backup(jobs, runner=subprocess.run) -> list:
    """Mirror each ``(label, stage_root)`` job. ``runner`` injectable for tests."""
    excludes = ["/XD", "venv", ".venv", "node_modules", "__pycache__",
                "dist", "build", "models", "weights", "/XF", "*.pyc"]
    results = []
    log_file = _site_logs_dir() / "backup.log"
    with log_file.open("a", encoding="utf-8") as log:
        for label, src in jobs:
            cmd = ["robocopy", str(src), str(_backup_dest(src)), "/MIR",
                   *excludes, "/R:2", "/W:5", "/NFL", "/NDL", "/NP"]
            try:
                out = runner(cmd, capture_output=True, text=True, timeout=1800)
                rc = out.returncode
                tail = "\n".join((out.stdout or "").splitlines()[-12:])
            except (OSError, subprocess.SubprocessError) as exc:
                rc, tail = 16, str(exc)
            # robocopy 0-7 = success variants
            results.append({"job": label, "rc": rc, "ok": rc < 8, "tail": tail})
            log.write(f"=== {label} rc={rc}\n{tail}\n")
    return results


@bp.route("/api/sites/backup", methods=["POST"])
def api_sites_backup():
    body = request.get_json(silent=True) or {}
    names = body.get("names")
    if not isinstance(names, list) or not names:
        return jsonify({"ok": False,
                        "error": "names is required — select at least one site."}), 400
    jobs = []
    for name in names:
        entry, dev, err = _resolve_site((str(name) or "").strip())
        if err:
            return err
        jobs.append((entry["name"], dev.parent))
    results = _run_backup(jobs)
    ok = all(r["ok"] for r in results)
    return jsonify({"ok": ok, "jobs": results}), (200 if ok else 500)
