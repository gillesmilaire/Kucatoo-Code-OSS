"""Fleet telemetry receive endpoints (control-plane side).

POST /api/fleet/telemetry — store an opt-in instance's aggregate payload.
GET  /api/fleet/telemetry — list stored payloads (operator read).

The POST is authenticated by a dedicated shared secret
(``FLEET_TELEMETRY_TOKEN``), NOT the API_TOKEN (which grants operator powers
and must never be shared with customer instances). When no token is configured
the endpoint refuses every push, so telemetry is never accepted by accident.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, g, jsonify, request

from model_harness.fleet.collector import validate_payload

logger = logging.getLogger(__name__)

bp = Blueprint("fleet", __name__)

_DATA_DIR: Path | None = None


def set_data_dir(data_dir: Path | None) -> None:
    global _DATA_DIR
    _DATA_DIR = data_dir


def _data_dir() -> Path:
    if _DATA_DIR is not None:
        return _DATA_DIR
    return Path(
        os.environ.get("HARNESS_DATA_DIR")
        or os.environ.get("DATA_DIR")
        or "data"
    )


def _fleet_file() -> Path:
    return _data_dir() / "fleet_telemetry.jsonl"


def _is_operator() -> bool:
    role = getattr(g, "user_role", None)
    via = getattr(g, "auth_via", None)
    return role == "owner" or (role == "token" and via != "clerk")


def _fleet_token_ok() -> bool:
    expected = (os.environ.get("FLEET_TELEMETRY_TOKEN") or "").strip()
    if not expected:
        return False
    auth = request.headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        return auth[len("Bearer "):] == expected
    return request.headers.get("X-Fleet-Token") == expected


@bp.route("/api/fleet/telemetry", methods=["POST"])
def api_fleet_telemetry_post():
    if not _fleet_token_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    payload = request.get_json(silent=True)
    if not validate_payload(payload):
        return jsonify({"ok": False, "error": "invalid payload"}), 400
    payload["received_at"] = (
        datetime.now(timezone.utc).isoformat(timespec="seconds"))
    try:
        path = _fleet_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, default=str) + "\n")
    except OSError as exc:
        logger.warning("fleet telemetry store failed: %s", exc)
        return jsonify({"ok": False, "error": "store failed"}), 500
    return jsonify({"ok": True})


@bp.route("/api/fleet/telemetry", methods=["GET"])
def api_fleet_telemetry_list():
    if not _is_operator():
        return jsonify({"ok": False, "error": "operator role required."}), 403
    path = _fleet_file()
    records = []
    if path.exists():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except OSError:
            pass
    return jsonify({"ok": True, "records": records})
