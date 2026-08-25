"""
File explorer routes: browse/read/write/delete files inside the ACTIVE
workspace (``get_workspace_root()``), zip download, backups/restore under
``<workspace>/.kucatoo_backups/``, multipart upload, and .gitignore edits.

Every path is validated against the active workspace root via
:func:`model_harness.tools.ported.common.resolve_path`, so nothing outside
the workspace can be reached. Auto-generated/dependency directories
(``.git``, ``venv``, ``__pycache__``, ``node_modules``, backups, ...) are
hidden from listings and skipped in zips/backups by default.
"""

from __future__ import annotations

import io
import logging
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.ported import common as ported_common
from model_harness.web.routes_common import _safe_filename

logger = logging.getLogger(__name__)

bp = Blueprint("files", __name__)


# Directories/files excluded from listings, zips and backups.
EXCLUDED_NAMES = {".git", "venv", ".venv", "__pycache__", "node_modules",
                  ".kucatoo_backups"}
EXCLUDED_PATTERNS = tuple(EXCLUDED_NAMES) + ("*.pyc",)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
MAX_READ_BYTES = 512 * 1024
MAX_ZIP_PATHS = 100


def _resolve(raw: str, tool: str = "files") -> Path | None:
    """Resolve ``raw`` inside the active workspace; None on traversal."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return ported_common.resolve_path(raw, tool)
    except PathTraversalError:
        return None


def _err(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _is_excluded(path: Path) -> bool:
    return path.name in EXCLUDED_NAMES or path.suffix == ".pyc"


def _rel(path: Path) -> str:
    return path.relative_to(ported_common.get_workspace_root()).as_posix()


# ── Backups (<workspace>/.kucatoo_backups/<backup_id>/<rel path>) ─────

def _backups_root() -> Path:
    return ported_common.get_workspace_root() / ".kucatoo_backups"


def _copy_into_backup(backup_id: str, path: Path) -> bool:
    """Copy one file/dir into the backup folder, preserving its rel path."""
    ws = ported_common.get_workspace_root()
    dest = _backups_root() / backup_id / path.relative_to(ws)
    if path.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        return True
    if path.is_dir():
        shutil.copytree(
            path, dest,
            ignore=shutil.ignore_patterns(*EXCLUDED_PATTERNS),
        )
        return True
    return False


def _auto_backup(path: Path) -> str | None:
    """Snapshot ``path`` before an overwrite/delete; returns the backup id."""
    if not path.exists():
        return None
    backup_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return backup_id if _copy_into_backup(backup_id, path) else None


def _safe_backup_id(backup_id: str) -> str | None:
    if not isinstance(backup_id, str) or not backup_id:
        return None
    if backup_id != Path(backup_id).name or backup_id.startswith("."):
        return None
    if ".." in backup_id or "/" in backup_id or "\\" in backup_id:
        return None
    return backup_id


# ── Browse / read / write ────────────────────────────────────────────

@bp.route("/api/files/list")
def api_files_list():
    raw = request.args.get("path", "") or ""
    show_hidden = request.args.get("show_hidden", "") in ("1", "true", "yes")
    target = _resolve(raw or ".")
    if target is None:
        return _err("Invalid path.")
    if not target.is_dir():
        return _err("Not a directory.", 404)

    entries = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        return _err(f"Cannot list directory: {exc}")
    for child in children:
        if not show_hidden and (_is_excluded(child) or child.name.startswith(".")):
            continue
        try:
            st = child.stat()
        except OSError:
            continue
        entries.append({
            "name": child.name,
            "path": _rel(child),
            "type": "dir" if child.is_dir() else "file",
            "size": st.st_size if child.is_file() else None,
            "mtime": int(st.st_mtime),
            "modified": datetime.fromtimestamp(st.st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        })
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return jsonify({
        "ok": True,
        "path": "" if target == ported_common.get_workspace_root() else _rel(target),
        "entries": entries,
    })


@bp.route("/api/files/read")
def api_files_read():
    raw = request.args.get("path", "") or ""
    target = _resolve(raw)
    if target is None:
        return _err("Invalid path.")
    if not target.is_file():
        return _err("File not found.", 404)
    if target.suffix.lower() in IMAGE_EXTS:
        return jsonify({
            "ok": True,
            "kind": "image",
            "url": f"/api/files/image?path={raw}",
        })
    try:
        size = target.stat().st_size
    except OSError as exc:
        return _err(f"Cannot read file: {exc}")
    if size > MAX_READ_BYTES:
        return _err(
            f"File too large to read ({size} bytes > {MAX_READ_BYTES})."
        )
    try:
        content = target.read_text(encoding="utf-8")
    except (UnicodeDecodeError, ValueError):
        return _err("File is not UTF-8 text (binary file).")
    except OSError as exc:
        return _err(f"Cannot read file: {exc}")
    return jsonify({"ok": True, "kind": "text", "content": content})


@bp.route("/api/files/write", methods=["POST"])
def api_files_write():
    body = request.get_json(silent=True) or {}
    raw = body.get("path") or ""
    content = body.get("content")
    if content is None or not isinstance(content, str):
        return _err("content is required.")
    target = _resolve(raw)
    if target is None:
        return _err("Invalid path.")
    backup_id = _auto_backup(target)  # snapshot before overwrite
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return _err(f"Cannot write file: {exc}", 500)
    result = {"ok": True, "path": _rel(target)}
    if backup_id:
        result["backup_id"] = backup_id
    return jsonify(result)


@bp.route("/api/files/mkdir", methods=["POST"])
def api_files_mkdir():
    body = request.get_json(silent=True) or {}
    target = _resolve(body.get("path") or "")
    if target is None:
        return _err("Invalid path.")
    if target.exists():
        return _err("Path already exists.")
    try:
        target.mkdir(parents=True)
    except OSError as exc:
        return _err(f"Cannot create directory: {exc}", 500)
    return jsonify({"ok": True, "path": _rel(target)})


@bp.route("/api/files/delete", methods=["POST"])
def api_files_delete():
    body = request.get_json(silent=True) or {}
    paths = body.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return _err("paths must be a non-empty list.")
    ws = ported_common.get_workspace_root()
    deleted, errors = [], []
    for raw in paths:
        target = _resolve(raw if isinstance(raw, str) else "")
        if target is None or target == ws:
            errors.append(f"Invalid path: {raw}")
            continue
        if not target.exists():
            errors.append(f"Not found: {raw}")
            continue
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            deleted.append(_rel(target) if target.exists() else str(raw))
        except OSError as exc:
            errors.append(f"Error deleting {raw}: {exc}")
    response = {"ok": not errors, "deleted": deleted}
    if errors:
        response["warnings"] = errors
    return jsonify(response)


@bp.route("/api/files/image")
def api_files_image():
    raw = request.args.get("path", "") or ""
    target = _resolve(raw)
    if target is None:
        return _err("Invalid path.")
    if not target.is_file() or target.suffix.lower() not in IMAGE_EXTS:
        return _err("Image not found.", 404)
    try:
        from PIL import Image
        with Image.open(target) as img:
            img.verify()  # reject corrupt/non-image content
    except Exception:
        return _err("File is not a valid image.")
    return send_file(str(target))


# ── Zip download ─────────────────────────────────────────────────────

def _zip_path(zf: zipfile.ZipFile, path: Path) -> int:
    """Add one file/dir (recursive, excluding venv dirs) to the zip."""
    ws = ported_common.get_workspace_root()
    added = 0
    if path.is_file():
        zf.write(path, arcname=path.relative_to(ws).as_posix())
        return 1
    for child in sorted(path.rglob("*")):
        if any(part in EXCLUDED_NAMES for part in child.parts):
            continue
        if _is_excluded(child) or not child.is_file():
            continue
        zf.write(child, arcname=child.relative_to(ws).as_posix())
        added += 1
    return added


@bp.route("/api/files/zip", methods=["POST"])
def api_files_zip():
    body = request.get_json(silent=True) or {}
    paths = body.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return _err("paths must be a non-empty list.")
    if len(paths) > MAX_ZIP_PATHS:
        return _err(f"Too many paths selected (max {MAX_ZIP_PATHS}).")

    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for raw in paths:
            target = _resolve(raw if isinstance(raw, str) else "")
            if target is None or not target.exists():
                continue
            added += _zip_path(zf, target)
    if added == 0:
        return _err("No valid files specified.")

    buf.seek(0)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"workspace_files_{stamp}.zip",
    )


# ── Backup / restore ─────────────────────────────────────────────────

@bp.route("/api/files/backup", methods=["POST"])
def api_files_backup():
    body = request.get_json(silent=True) or {}
    paths = body.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return _err("paths must be a non-empty list.")

    backup_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backed_up, errors = [], []
    for raw in paths:
        target = _resolve(raw if isinstance(raw, str) else "")
        if target is None or not target.exists():
            errors.append(f"Not found: {raw}")
            continue
        try:
            _copy_into_backup(backup_id, target)
            backed_up.append(str(raw))
        except OSError as exc:
            errors.append(f"Error backing up {raw}: {exc}")
    if not backed_up:
        return _err("No valid paths specified.")
    response = {"ok": True, "backup_id": backup_id, "backed_up": backed_up}
    if errors:
        response["warnings"] = errors
    return jsonify(response)


@bp.route("/api/files/backups")
def api_files_backups_list():
    raw = request.args.get("path", "") or ""
    target = _resolve(raw)
    if target is None:
        return _err("Invalid path.")
    ws = ported_common.get_workspace_root()
    try:
        rel = target.relative_to(ws)
    except ValueError:
        return _err("Invalid path.")

    backups = []
    root = _backups_root()
    if root.is_dir():
        for backup_dir in sorted(root.iterdir(), reverse=True):
            if not backup_dir.is_dir():
                continue
            if (backup_dir / rel).exists():
                backups.append({
                    "backup_id": backup_dir.name,
                    "created": datetime.fromtimestamp(
                        backup_dir.stat().st_mtime
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                })
    return jsonify({"ok": True, "path": rel.as_posix(), "backups": backups})


@bp.route("/api/files/backups/<backup_id>/download")
def api_files_backup_download(backup_id):
    """Download a whole backup snapshot as a zip to the user's browser.

    Bullet-proof recovery path: no Drive/OAuth dependency — the snapshot is
    zipped from ``.kucatoo_backups/<backup_id>/`` and streamed directly.
    """
    backup_id = _safe_backup_id(backup_id)
    if backup_id is None:
        return _err("Invalid backup_id.")
    backup_dir = _backups_root() / backup_id
    if not backup_dir.is_dir():
        return _err("Backup not found.", 404)

    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for child in sorted(backup_dir.rglob("*")):
            if not child.is_file():
                continue
            zf.write(child, arcname=child.relative_to(backup_dir).as_posix())
            added += 1
    if added == 0:
        return _err("Backup is empty.")
    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"kucatoo-backup-{backup_id}.zip",
    )


@bp.route("/api/files/restore", methods=["POST"])
def api_files_restore():
    body = request.get_json(silent=True) or {}
    backup_id = _safe_backup_id(body.get("backup_id") or "")
    if backup_id is None:
        return _err("Invalid backup_id.")
    target = _resolve(body.get("path") or "")
    if target is None:
        return _err("Invalid path.")
    ws = ported_common.get_workspace_root()
    rel = target.relative_to(ws)
    source = _backups_root() / backup_id / rel
    if not source.exists():
        return _err("Backup not found for this path.", 404)

    _auto_backup(target)  # snapshot current state before restoring
    try:
        if source.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(source, target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    except OSError as exc:
        return _err(f"Cannot restore: {exc}", 500)
    return jsonify({"ok": True, "path": rel.as_posix(), "backup_id": backup_id})


# ── Upload / .gitignore ──────────────────────────────────────────────

@bp.route("/api/files/upload", methods=["POST"])
def api_files_upload():
    """Multipart upload (OS drag-and-drop) into the active workspace."""
    target_dir = _resolve(request.form.get("path", "") or ".")
    if target_dir is None:
        return _err("Invalid target path.")
    if not target_dir.is_dir():
        return _err("Target directory not found.", 404)
    files = request.files.getlist("files") or request.files.getlist("file")
    if not files:
        return _err("No files uploaded.")

    saved, errors = [], []
    for f in files:
        name = Path(f.filename or "").name  # strip any directory part
        if not name or name.startswith(".") and name in (".", ".."):
            errors.append(f"Invalid filename: {f.filename}")
            continue
        try:
            dest = target_dir / name
            f.save(str(dest))
            saved.append(_rel(dest))
        except OSError as exc:
            errors.append(f"Error saving {name}: {exc}")
    response = {"ok": not errors, "saved": saved}
    if errors:
        response["warnings"] = errors
    return jsonify(response)


@bp.route("/api/files/gitignore", methods=["POST"])
def api_files_gitignore():
    body = request.get_json(silent=True) or {}
    paths = body.get("paths") or []
    action = (body.get("action") or "").strip().lower()
    if action not in ("add", "remove"):
        return _err("action must be 'add' or 'remove'.")
    if not isinstance(paths, list) or not paths:
        return _err("paths must be a non-empty list.")

    ws = ported_common.get_workspace_root()
    entries = []
    for raw in paths:
        target = _resolve(raw if isinstance(raw, str) else "")
        if target is None:
            return _err(f"Invalid path: {raw}")
        entries.append(target.relative_to(ws).as_posix())

    gitignore = ws / ".gitignore"
    lines = []
    if gitignore.is_file():
        lines = gitignore.read_text(encoding="utf-8").splitlines()
    if action == "add":
        for entry in entries:
            if entry not in lines:
                lines.append(entry)
    else:
        remove = set(entries)
        lines = [ln for ln in lines if ln.strip() not in remove]
    gitignore.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return jsonify({"ok": True, "action": action, "entries": entries})


__all__ = ["bp"]
