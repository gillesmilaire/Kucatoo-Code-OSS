"""
Skills and domains routes: skill listing/execution and domain
listing/detection.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from model_harness.web.routes_common import _error_response, get_harness
from model_harness.web.runtime import run
from model_harness.web.streaming import jsonify_safe

logger = logging.getLogger(__name__)

bp = Blueprint("skills", __name__)


# ── Skills ──────────────────────────────────────────────────────────
@bp.route("/api/skills")
def api_skills():
    harness = get_harness()
    lib = harness.skill_library
    if lib is None:
        return jsonify({"skills": []})
    skills = lib.list_skills()
    return jsonify({"skills": jsonify_safe(skills)})


@bp.route("/api/skills/execute", methods=["POST"])
def api_skills_execute():
    body = request.get_json(silent=True) or {}
    skill_id = body.get("skill_id") or body.get("id")
    params = body.get("params") or {}
    if not skill_id:
        return _error_response(ValueError("'skill_id' is required."), status=400)
    harness = get_harness()
    lib = harness.skill_library
    if lib is None:
        return _error_response(RuntimeError("Skill library not wired."), status=503)

    async def _do():
        return await lib.executor.execute(skill_id, params=params)

    try:
        result = run(_do())
        # SkillResult has to_dict
        d = result.to_dict() if hasattr(result, "to_dict") else result
        return jsonify(jsonify_safe(d))
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/skills/commit", methods=["POST"])
def api_skills_commit():
    """Promote a candidate skill to committed (body: {"skill_id": ...}).

    Part of verification-gated admission: skills registered as candidates
    are excluded from get/search/list/execute until explicitly committed
    here (user authority).
    """
    body = request.get_json(silent=True) or {}
    skill_id = body.get("skill_id") or body.get("id")
    version = body.get("version")
    if not skill_id:
        return _error_response(ValueError("'skill_id' is required."), status=400)
    harness = get_harness()
    lib = harness.skill_library
    if lib is None:
        return _error_response(RuntimeError("Skill library not wired."), status=503)

    try:
        ok = lib.commit_skill(skill_id, version)
        if not ok:
            return _error_response(
                LookupError(f"Skill '{skill_id}' not found."), status=404
            )
        return jsonify({"ok": True, "skill_id": skill_id})
    except Exception as exc:
        return _error_response(exc, status=500)


# ── Domains ─────────────────────────────────────────────────────────
@bp.route("/api/domains")
def api_domains():
    harness = get_harness()
    dk = harness.domain_kit
    if dk is None:
        return jsonify({"domains": []})
    return jsonify({"domains": dk.list_domains()})


@bp.route("/api/domains/detect", methods=["POST"])
def api_domains_detect():
    body = request.get_json(silent=True) or {}
    query = (body.get("query") or "").strip()
    if not query:
        return _error_response(ValueError("'query' is required."), status=400)
    harness = get_harness()
    dk = harness.domain_kit
    if dk is None:
        return _error_response(RuntimeError("Domain kit not wired."), status=503)

    async def _do():
        return await dk.detect_domain(query)

    try:
        domain = run(_do())
        return jsonify({"domain": domain})
    except Exception as exc:
        return _error_response(exc, status=500)


__all__ = ["bp"]
