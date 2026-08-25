"""
"Backup to Drive" routes: upload Files-tab selections to the operator's
Google Drive as a zip.

Google plumbing mirrors :mod:`model_harness.web.auth_google` (Authlib
flask_client), but with a Drive-scoped client:

- scope ``drive.file`` (per-file access, narrowest sane)
- ``access_type=offline`` + ``prompt=consent`` so Google returns a
  refresh token
- the token JSON is persisted at ``<DATA_DIR>/drive_token.json``
  (never logged)

Explicit authorize/token endpoints are registered instead of the OIDC
discovery URL so the flow never needs a metadata fetch (keeps tests
offline).

Routes:
  GET  /api/drive/status   — {ok, configured, connected, email, folder}
  GET  /api/drive/connect  — start the OAuth redirect
  GET  /api/drive/callback — persist the token, redirect to /?drive=connected
  POST /api/drive/backup   — zip the selected paths and upload to Drive
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import time
import zipfile
from datetime import datetime
from pathlib import Path

import requests
from flask import Blueprint, jsonify, redirect, request, url_for

from model_harness.web.routes_files import MAX_ZIP_PATHS, _resolve, _zip_path

logger = logging.getLogger(__name__)

bp = Blueprint("drive", __name__)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
BACKUP_FOLDER_NAME = "Kucatoo-Code Backups"
FOLDER_MIME = "application/vnd.google-apps.folder"

_TOKEN_NAME = "drive_token.json"

# Set by register_routes from STORAGE_PATHS (same pattern as
# routes_workspaces.set_data_dir / routes_audio.set_audio_data_dir).
_DATA_DIR: Path | None = None


def set_data_dir(data_dir: Path | None) -> None:
    """Point the token store at ``<data_dir>/drive_token.json``."""
    global _DATA_DIR
    _DATA_DIR = data_dir


def _token_path() -> Path | None:
    data_dir = _DATA_DIR or os.environ.get("DATA_DIR") \
        or os.environ.get("HARNESS_DATA_DIR")
    return Path(data_dir) / _TOKEN_NAME if data_dir else None


def _client_id() -> str | None:
    return os.environ.get("GOOGLE_CLIENT_ID")


def _client_secret() -> str | None:
    return os.environ.get("GOOGLE_CLIENT_SECRET")


def _configured() -> bool:
    return bool(_client_id() and _client_secret())


def _load_token() -> dict | None:
    path = _token_path()
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        logger.warning("Could not read Drive token file", exc_info=True)
        return None


def _save_token(token: dict) -> None:
    path = _token_path()
    if path is None:
        return
    if "expires_in" in token and "expires_at" not in token:
        token = dict(token)
        token["expires_at"] = int(time.time()) + int(token["expires_in"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(token), encoding="utf-8")


def _token_email(token: dict) -> str | None:
    """Best-effort email from a stored userinfo blob or the id_token.

    Display-only: the id_token payload is decoded without verification
    (it was verified by Authlib when the flow completed).
    """
    info = token.get("userinfo")
    if isinstance(info, dict) and info.get("email"):
        return info["email"]
    id_token = token.get("id_token")
    if isinstance(id_token, str):
        try:
            payload = id_token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(payload))
            return data.get("email")
        except (ValueError, IndexError, TypeError):
            return None
    return None


def init_drive_auth(app) -> None:
    """Register the Drive-scoped OAuth client on ``app`` (no-op when
    Google client id/secret are not both configured)."""
    if not _configured():
        return
    from model_harness.web.auth_google import oauth
    oauth.init_app(app)
    oauth.register(
        name="google_drive",
        client_id=_client_id(),
        client_secret=_client_secret(),
        authorize_url=AUTHORIZE_URL,
        access_token_url=TOKEN_URL,
        client_kwargs={"scope": DRIVE_SCOPE},
    )


def _drive_client():
    from model_harness.web.auth_google import oauth
    return oauth.create_client("google_drive")


# ── Drive API helpers (plain requests; refresh via the token endpoint) ──

def _fresh_access_token() -> str | None:
    """Return a usable access token, refreshing via the refresh token
    when expired. Persists the refreshed token. None when not connected
    or refresh fails."""
    token = _load_token()
    if not token:
        return None
    access = token.get("access_token")
    expires_at = token.get("expires_at") or 0
    if access and expires_at > time.time() + 30:
        return access
    refresh = token.get("refresh_token")
    if not refresh or not _configured():
        return access or None
    resp = requests.post(TOKEN_URL, data={
        "client_id": _client_id(),
        "client_secret": _client_secret(),
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }, timeout=30)
    if resp.status_code != 200:
        logger.warning("Drive token refresh failed: HTTP %s", resp.status_code)
        return None
    data = resp.json()
    token.update(data)  # keep the original refresh_token (not re-issued)
    _save_token(token)
    return token.get("access_token")


def _find_or_create_folder(access_token: str) -> str:
    """Return the Drive file id of the backup folder, creating it."""
    headers = {"Authorization": f"Bearer {access_token}"}
    query = (f"name = '{BACKUP_FOLDER_NAME}' and mimeType = '{FOLDER_MIME}'"
             " and trashed = false")
    resp = requests.get(DRIVE_FILES_URL, headers=headers,
                        params={"q": query, "fields": "files(id,name)"},
                        timeout=30)
    resp.raise_for_status()
    files = resp.json().get("files") or []
    if files:
        return files[0]["id"]
    resp = requests.post(DRIVE_FILES_URL, headers=headers,
                         json={"name": BACKUP_FOLDER_NAME,
                               "mimeType": FOLDER_MIME},
                         timeout=30)
    resp.raise_for_status()
    return resp.json()["id"]


def _upload_zip(access_token: str, folder_id: str, name: str,
                data: bytes, content_type: str = "application/zip") -> str:
    """Multipart-upload ``data`` as ``name`` under ``folder_id``; returns
    the new file id."""
    boundary = "kucatoo_drive_backup_boundary"
    metadata = json.dumps({"name": name, "parents": [folder_id]})
    body = (
        f"--{boundary}\r\n"
        'Content-Type: application/json; charset="UTF-8"\r\n\r\n'
        f"{metadata}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    resp = requests.post(
        DRIVE_UPLOAD_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": f'multipart/related; boundary="{boundary}"',
        },
        params={"uploadType": "multipart", "fields": "id,name,size"},
        data=body,
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["id"]


def upload_bytes_to_drive(name: str, data: bytes,
                          content_type: str = "application/zip") -> str | None:
    """Upload raw bytes as ``name`` to the operator's backup folder.

    Returns the Drive file id, or None when Drive isn't connected /
    configured or the upload fails (fail-open — the caller decides).
    Used by the termination backup (plan §4): a None here means "not
    verified", which refuses the destroy unless the operator overrides.
    """
    access = _fresh_access_token()
    if not access:
        return None
    try:
        folder_id = _find_or_create_folder(access)
        return _upload_zip(access, folder_id, name, data,
                           content_type=content_type)
    except requests.RequestException as exc:
        logger.warning("Drive upload failed: %s", exc)
        return None


# ── Routes ─────────────────────────────────────────────────────────────

@bp.get("/api/drive/status")
def api_drive_status():
    token = _load_token()
    return jsonify({
        "ok": True,
        "configured": _configured(),
        "connected": bool(token),
        "email": _token_email(token) if token else None,
        "folder": BACKUP_FOLDER_NAME if token else None,
    })


@bp.get("/api/drive/connect")
def api_drive_connect():
    if not _configured():
        return jsonify({
            "ok": False,
            "error": "not_configured",
            "message": "Google OAuth is not configured "
                       "(GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET).",
        }), 400
    # connect/callback are guard-exempt (browser navigations can't carry a
    # Bearer token). Anti-hijack: once a token exists, only an
    # authenticated caller may re-run the connect flow.
    from flask import g
    if _load_token() and getattr(g, "user_role", None) is None:
        return jsonify({
            "ok": False,
            "error": "unauthorized",
            "message": "Drive is already connected; sign in to reconnect.",
        }), 401
    callback = url_for("drive.api_drive_callback", _external=True)
    return _drive_client().authorize_redirect(
        callback, access_type="offline", prompt="consent"
    )


@bp.get("/api/drive/callback")
def api_drive_callback():
    if not _configured():
        return jsonify({"ok": False, "error": "not_configured"}), 400
    token = _drive_client().authorize_access_token()
    _save_token(dict(token))
    return redirect("/?drive=connected")


@bp.post("/api/drive/backup")
def api_drive_backup():
    if not _configured():
        return jsonify({
            "ok": False,
            "error": "not_configured",
            "message": "Google OAuth is not configured "
                       "(GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET).",
        }), 400
    if not _load_token():
        return jsonify({
            "ok": False,
            "error": "not_connected",
            "message": "Google Drive is not connected — connect it first.",
        }), 409

    body = request.get_json(silent=True) or {}
    paths = body.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return jsonify({"ok": False,
                        "error": "paths must be a non-empty list."}), 400
    if len(paths) > MAX_ZIP_PATHS:
        return jsonify({"ok": False,
                        "error": f"Too many paths selected (max {MAX_ZIP_PATHS})."}
                       ), 400

    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for raw in paths:
            target = _resolve(raw if isinstance(raw, str) else "")
            if target is None or not target.exists():
                continue
            added += _zip_path(zf, target)
    if added == 0:
        return jsonify({"ok": False, "error": "No valid paths specified."}), 400

    access_token = _fresh_access_token()
    if not access_token:
        return jsonify({
            "ok": False,
            "error": "not_connected",
            "message": "Could not obtain a Google access token — reconnect.",
        }), 409

    name = f"kucatoo-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    payload = buf.getvalue()
    try:
        folder_id = _find_or_create_folder(access_token)
        file_id = _upload_zip(access_token, folder_id, name, payload)
    except requests.RequestException as exc:
        # Google's error body says exactly why (Drive API disabled, scope
        # insufficient, quota...) — log it, keep the response tidy.
        gbody = getattr(getattr(exc, "response", None), "text", "")
        logger.warning("Drive upload failed: %s — %s", exc, gbody[:500])
        return jsonify({"ok": False,
                        "error": f"Drive upload failed: {exc}"}), 502

    return jsonify({
        "ok": True,
        "file_id": file_id,
        "name": name,
        "folder": BACKUP_FOLDER_NAME,
        "size": len(payload),
        "web_view_link": f"https://drive.google.com/file/d/{file_id}/view",
    })


__all__ = ["bp", "init_drive_auth", "set_data_dir"]
