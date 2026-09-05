"""
Structural tests for the web route layer.

The monolithic ``model_harness/web/routes.py`` was split into per-domain
blueprint modules (``routes_query.py``, ``routes_pages.py``, …) behind a
thin facade. These tests pin the two contracts that must survive any
such refactor:

1. The URL map (paths + methods) is exactly the historical rule set.
2. The facade's public import surface keeps working — including the
   monkeypatch contract for ``get_harness``.
"""

from __future__ import annotations

from flask import Flask

from model_harness.web import routes as web_routes
from model_harness.web.routes import register_routes


# The complete historical rule set (excluding Flask's built-in /static).
# (path, frozenset(methods)) — endpoint names are blueprint-prefixed
# since the split and are intentionally NOT part of this contract.
EXPECTED_RULES = {
    ("/", frozenset({"GET"})),
    ("/auth/callback", frozenset({"GET"})),
    ("/auth/google", frozenset({"GET"})),
    ("/auth/login", frozenset({"GET"})),
    ("/auth/logout", frozenset({"GET"})),
    ("/api/agent/auto-approve", frozenset({"POST"})),
    ("/api/agent/continue", frozenset({"POST"})),
    ("/api/agent/instruct", frozenset({"POST"})),
    ("/api/agents", frozenset({"GET"})),
    ("/api/audio/pricing", frozenset({"GET"})),
    ("/api/audio/settings", frozenset({"GET"})),
    ("/api/audio/settings", frozenset({"POST"})),
    ("/api/audio/tts", frozenset({"POST"})),
    ("/api/audio/voices", frozenset({"GET"})),
    ("/api/audio/voices/<path:voice_id>", frozenset({"DELETE"})),
    ("/api/audio/voice-key", frozenset({"GET"})),
    ("/api/audio/omni-voices", frozenset({"GET"})),
    ("/api/audio/voice-session-end", frozenset({"POST"})),
    ("/api/audio/clone-voice", frozenset({"POST"})),
    ("/api/auth/me", frozenset({"GET"})),
    ("/api/auth/settings", frozenset({"GET", "POST"})),
    ("/api/domains", frozenset({"GET"})),
    ("/api/domains/detect", frozenset({"POST"})),
    ("/api/feedback", frozenset({"POST"})),
    ("/api/files/backup", frozenset({"POST"})),
    ("/api/files/backups", frozenset({"GET"})),
    ("/api/files/backups/<backup_id>/download", frozenset({"GET"})),
    ("/api/files/delete", frozenset({"POST"})),
    ("/api/files/gitignore", frozenset({"POST"})),
    ("/api/files/image", frozenset({"GET"})),
    ("/api/files/list", frozenset({"GET"})),
    ("/api/files/mkdir", frozenset({"POST"})),
    ("/api/files/read", frozenset({"GET"})),
    ("/api/files/restore", frozenset({"POST"})),
    ("/api/files/upload", frozenset({"POST"})),
    ("/api/files/write", frozenset({"POST"})),
    ("/api/files/zip", frozenset({"POST"})),
    ("/api/fly/apps", frozenset({"GET"})),
    ("/api/fly/regions", frozenset({"GET"})),
    ("/api/fly/change-tier", frozenset({"POST"})),
    ("/api/fly/destroy", frozenset({"POST"})),
    ("/api/fly/sweep", frozenset({"POST"})),
    ("/api/fly/terminate", frozenset({"POST"})),
    ("/api/fly/terminate-undo", frozenset({"POST"})),
    ("/api/fly/provision", frozenset({"POST"})),
    ("/api/fly/provision-status/<name>", frozenset({"GET"})),
    ("/api/guests", frozenset({"GET", "POST"})),
    ("/api/guests/<token>/revoke", frozenset({"POST"})),
    ("/api/guards", frozenset({"GET"})),
    ("/api/history", frozenset({"GET"})),
    ("/api/hosting/hook", frozenset({"POST"})),
    ("/api/instances", frozenset({"GET"})),
    ("/api/instances/create", frozenset({"POST"})),
    ("/api/instances/rename", frozenset({"POST"})),
    ("/api/memory", frozenset({"GET"})),
    ("/api/memory/remember", frozenset({"POST"})),
    ("/api/memory/stats", frozenset({"GET"})),
    ("/api/stt/assist", frozenset({"POST"})),
    ("/api/models", frozenset({"GET"})),
    ("/api/permissions/respond", frozenset({"POST"})),
    ("/api/projects", frozenset({"GET"})),
    ("/api/projects/activate", frozenset({"POST"})),
    ("/api/query", frozenset({"POST"})),
    ("/api/query/preflight", frozenset({"POST"})),
    ("/api/save/prompt", frozenset({"POST"})),
    ("/api/save/response", frozenset({"POST"})),
    ("/api/server/stop", frozenset({"POST"})),
    ("/api/sites", frozenset({"GET"})),
    ("/api/sites/backup", frozenset({"POST"})),
    ("/api/sites/log", frozenset({"GET"})),
    ("/api/sites/promote", frozenset({"POST"})),
    ("/api/sites/start", frozenset({"POST"})),
    ("/api/sites/stop", frozenset({"POST"})),
    ("/api/sites/tags", frozenset({"GET"})),
    ("/api/sites/worktree", frozenset({"POST"})),
    ("/api/analysis/ask", frozenset({"POST"})),
    ("/api/analysis/log", frozenset({"GET"})),
    ("/api/analysis/response", frozenset({"POST"})),
    ("/api/analysis/save", frozenset({"POST"})),
    ("/api/analysis/series", frozenset({"POST"})),
    ("/api/skills", frozenset({"GET"})),
    ("/api/skills/examples", frozenset({"GET"})),
    ("/api/skills/examples/reset", frozenset({"POST"})),
    ("/api/skills/execute", frozenset({"POST"})),
    ("/api/status", frozenset({"GET"})),
    ("/api/storage/open/<kind>", frozenset({"POST"})),
    ("/api/storage/paths", frozenset({"GET"})),
    ("/api/theme", frozenset({"POST"})),
    ("/api/tools", frozenset({"GET"})),
    ("/api/tools/examples", frozenset({"GET"})),
    ("/api/tools/examples/reset", frozenset({"POST"})),
    ("/api/tools/execute", frozenset({"POST"})),
    ("/api/trace/analyze", frozenset({"POST"})),
    ("/api/trace/ask", frozenset({"POST"})),
    ("/api/trace/save", frozenset({"POST"})),
    ("/api/trace/settings", frozenset({"GET"})),
    ("/api/trace/settings", frozenset({"POST"})),
    ("/api/trace/state", frozenset({"GET"})),
    ("/api/traces", frozenset({"GET"})),
    ("/api/video/enhance-prompt", frozenset({"POST"})),
    ("/api/video/query", frozenset({"POST"})),
    ("/api/video/regenerate", frozenset({"POST"})),
    ("/api/vision/gallery", frozenset({"GET"})),
    ("/api/vision/gallery/delete", frozenset({"POST"})),
    ("/api/vision/gallery/download", frozenset({"POST"})),
    ("/api/vision/query", frozenset({"POST"})),
    ("/api/workflows/approve", frozenset({"POST"})),
    ("/api/workflows/executions", frozenset({"GET"})),
    ("/api/workspaces", frozenset({"GET"})),
    ("/api/workspaces/activate", frozenset({"POST"})),
    ("/api/workspaces/create", frozenset({"POST"})),
    ("/api/workspaces/stats", frozenset({"GET"})),
    ("/api/workspaces/tree", frozenset({"GET"})),
    ("/api/workspaces/usage", frozenset({"GET"})),
    ("/api/workspaces/usage/export", frozenset({"GET"})),
    ("/wiki", frozenset({"GET"})),
    ("/wiki/<slug>", frozenset({"GET"})),
    ("/api/prompt/tighten", frozenset({"POST"})),
    ("/jobs", frozenset({"GET"})),
    ("/settings", frozenset({"GET"})),
    ("/api/settings/keys", frozenset({"GET"})),
    ("/api/settings/keys", frozenset({"POST"})),
    ("/api/settings/keys/<provider>", frozenset({"DELETE"})),
    ("/api/settings/tiers", frozenset({"GET"})),
    ("/api/settings/tiers", frozenset({"PATCH"})),
    ("/api/settings/flags", frozenset({"GET"})),
    ("/api/settings/flags", frozenset({"PATCH"})),
    ("/api/settings/domain", frozenset({"GET"})),
    ("/api/settings/domain", frozenset({"POST"})),
    ("/api/settings/domain", frozenset({"DELETE"})),
    ("/api/settings/domain/verify", frozenset({"POST"})),
    ("/api/schedules", frozenset({"GET"})),
    ("/api/schedules", frozenset({"POST"})),
    ("/api/schedules/<sid>", frozenset({"PATCH"})),
    ("/api/schedules/<sid>", frozenset({"DELETE"})),
    ("/api/schedules/<sid>/run", frozenset({"POST"})),
    ("/api/job-runs", frozenset({"GET"})),
    ("/api/job-runs/<execution_id>", frozenset({"DELETE"})),
    ("/api/profile-loop/status", frozenset({"GET"})),
    ("/api/loop/policy", frozenset({"GET"})),
    ("/api/loop/policy", frozenset({"PATCH"})),
    ("/api/loop/run", frozenset({"POST"})),
    ("/api/loop/runs", frozenset({"GET"})),
    ("/api/loop/history", frozenset({"GET"})),
    ("/api/loop/balance", frozenset({"GET"})),
    ("/api/eval/suites", frozenset({"GET"})),
    ("/api/eval/run", frozenset({"POST"})),
    ("/api/eval/runs", frozenset({"GET"})),
    ("/api/workflows/definitions", frozenset({"GET"})),
    ("/api/wiki/history", frozenset({"GET"})),
    ("/api/wiki/history/<name>", frozenset({"GET"})),
    ("/api/profile-proposals", frozenset({"GET"})),
    ("/api/profile-proposals/<name>", frozenset({"GET"})),
    ("/api/profile-proposals/<name>/dismiss", frozenset({"POST"})),
    ("/api/profile-proposals/<name>/estimate", frozenset({"GET"})),
    ("/api/profile-proposals/<name>/evaluate", frozenset({"POST"})),
    ("/api/profile-proposals/<name>/adopt", frozenset({"POST"})),
    ("/api/wiki/search", frozenset({"GET"})),
    ("/api/memory/candidates", frozenset({"GET"})),
    ("/api/memory/commit", frozenset({"POST"})),
    ("/api/skills/commit", frozenset({"POST"})),
    ("/api/billing/checkout", frozenset({"POST"})),
    ("/api/billing/change", frozenset({"POST"})),
    ("/api/billing/clients", frozenset({"GET"})),
    ("/api/billing/manage", frozenset({"GET"})),
    ("/api/billing/webhook", frozenset({"POST"})),
    ("/billing/return", frozenset({"GET"})),
    ("/api/drive/status", frozenset({"GET"})),
    ("/api/drive/connect", frozenset({"GET"})),
    ("/api/drive/callback", frozenset({"GET"})),
    ("/api/drive/backup", frozenset({"POST"})),
    ("/audio/<path:filename>", frozenset({"GET"})),
    ("/favicon.ico", frozenset({"GET"})),
    ("/help", frozenset({"GET"})),
    ("/images/<path:filename>", frozenset({"GET"})),
    ("/prompts/<path:filename>", frozenset({"GET"})),
    ("/responses/<path:filename>", frozenset({"GET"})),
    ("/video", frozenset({"GET"})),
    ("/videos/<path:filename>", frozenset({"GET"})),
    ("/vision", frozenset({"GET"})),
}


def _build_app(tmp_path) -> Flask:
    app = Flask("test_routes_structure")
    app.secret_key = "test"
    app.config["STORAGE_PATHS"] = {
        "data_dir": tmp_path / "data",
        "prompts_dir": tmp_path / "prompts",
        "responses_dir": tmp_path / "responses",
        "log_dir": tmp_path / "logs",
    }
    register_routes(app)
    return app


def test_url_map_matches_historical_rule_set(tmp_path):
    app = _build_app(tmp_path)
    actual = {
        (r.rule, frozenset(r.methods - {"HEAD", "OPTIONS"}))
        for r in app.url_map.iter_rules()
        if r.endpoint != "static"
    }
    assert actual == EXPECTED_RULES


def test_no_duplicate_rules(tmp_path):
    app = _build_app(tmp_path)
    rules = [
        (r.rule, frozenset(r.methods)) for r in app.url_map.iter_rules()
    ]
    assert len(rules) == len(set(rules))


def test_register_routes_is_repeatable_across_apps(tmp_path):
    """Each app gets its own history blueprint (per-app storage dirs)."""
    app_a = _build_app(tmp_path / "a")
    app_b = _build_app(tmp_path / "b")
    assert {
        r.rule for r in app_a.url_map.iter_rules()
    } == {
        r.rule for r in app_b.url_map.iter_rules()
    }


def test_facade_import_surface():
    """Names other code imports from the facade must keep existing."""
    for name in (
        "register_routes",
        "get_harness",
        "_direct_stream_async",
        "_agent_run_async",
        "_query_stream",
        "_validate_query_inputs",
        "_error_response",
        "_default_model_id",
        "_record_history",
        "_read_history",
        "_save_text",
        "_safe_filename",
        "_HISTORY_DIR",
        "BASE_DIR",
    ):
        assert getattr(web_routes, name, None) is not None, name


def test_get_harness_monkeypatch_contract(monkeypatch, tmp_path):
    """Route modules resolve get_harness through the facade at call time,
    so monkeypatching the facade attribute still reaches the views."""
    sentinel = object()
    monkeypatch.setattr(web_routes, "get_harness", lambda: sentinel)
    from model_harness.web import routes_common
    assert routes_common.get_harness() is sentinel
