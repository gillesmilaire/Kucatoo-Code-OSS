"""
Workspace routes: list/create/activate workspaces under the
``WORKSPACE_DIR`` root, plus persistent per-workspace usage stats.

A *workspace* is any subdirectory of the workspaces root (the root itself
is also selectable). The active workspace is a server-side setting applied
via :func:`model_harness.tools.ported.common.set_workspace_root` and
persisted to ``<DATA_DIR>/active_workspace.json`` so it survives restarts
(the harness factory consults that file before falling back to defaults).

Per-workspace stats are append-only JSONL records under
``<DATA_DIR>/workspace_stats/<workspace>.jsonl``, written from the query
``done`` path in :mod:`model_harness.web.routes_query` (one record per
finished query: tokens, cost, elapsed).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from flask import Blueprint, jsonify, request

from model_harness.tools.ported import common as ported_common
from model_harness.web.routes_common import BASE_DIR, _safe_filename

logger = logging.getLogger(__name__)

bp = Blueprint("workspaces", __name__)


# Set by register_routes from STORAGE_PATHS (same pattern as the history
# store in routes_common). Module-level because the stats writer is called
# from SSE stream generators running outside a request context.
_DATA_DIR: Path | None = None


def set_data_dir(data_dir: Path | None) -> None:
    """Point workspace persistence at ``data_dir`` (called once per app)."""
    global _DATA_DIR
    _DATA_DIR = data_dir or (BASE_DIR / "data")


def _data_dir() -> Path:
    if _DATA_DIR is not None:
        return _DATA_DIR
    return Path(
        os.environ.get("DATA_DIR")
        or os.environ.get("HARNESS_DATA_DIR")
        or (BASE_DIR / "data")
    )


def get_workspaces_root() -> Path:
    """Resolve the workspaces root (the dir whose subdirs are workspaces).

    Same precedence as the harness factory: WORKSPACE_DIR env var >
    <parent of data dir>/workspace.
    """
    env = os.environ.get("WORKSPACE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return _data_dir().resolve().parent / "workspace"


def _active_workspace_file() -> Path:
    return _data_dir() / "active_workspace.json"


def _workspace_rel(path: Path) -> str | None:
    """Return ``path`` relative to the workspaces root (posix), or None."""
    try:
        rel = path.resolve().relative_to(get_workspaces_root())
    except ValueError:
        return None
    rel = rel.as_posix()
    return rel if rel != "." else "."


def _usage_rel_for(path: Path) -> str | None:
    """Stats key for ``path``: the workspace-relative name, or
    ``project:<name>`` for a registered Kucatoo-Sites project root.

    Project roots live outside the workspaces root, so without this their
    stats were silently dropped and the Usage tab reported "Unknown
    workspace." None for anything not a workspace or project.
    """
    rel = _workspace_rel(path)
    if rel is not None:
        return rel
    from model_harness.core import projects as projects_mod
    project = projects_mod.find_project(path)
    if project is not None:
        return "project:" + project["name"]
    if projects_mod.is_native_project_path(path):
        try:
            return "project:" + Path(path).resolve().name
        except OSError:
            pass
    return None


def _stats_slug(rel: str) -> str:
    """Filesystem-safe stats filename stub for a workspace rel path."""
    if rel in ("", "."):
        return "root"
    return _safe_filename(rel.replace("/", "__"), default="workspace")


def _stats_file(rel: str) -> Path:
    return _data_dir() / "workspace_stats" / f"{_stats_slug(rel)}.jsonl"


def record_workspace_stats(entry: dict) -> None:
    """Append one query-usage record to the active workspace's JSONL log.

    Fail-open by design: stats are a convenience, never worth breaking
    a query for.
    """
    try:
        rel = _usage_rel_for(ported_common.get_workspace_root())
        if rel is None:
            return
        path = _stats_file(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        logger.warning("Failed to record workspace stats", exc_info=True)


def _read_stats(rel: str) -> list[dict]:
    path = _stats_file(rel)
    if not path.exists():
        return []
    records = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except Exception:
        logger.warning("Failed to read workspace stats", exc_info=True)
    return records


def _aggregate_stats(records: list[dict]) -> dict:
    """Totals + per-provider/model breakdown over raw JSONL records."""
    totals = {
        "queries": 0,
        "tokens": {"prompt": 0, "completion": 0, "cached": 0, "total": 0},
        "cost_usd": 0.0,
        "elapsed_s": 0.0,
        # SkillDAG read-path observability: how often a skill block was
        # injected and its total size (chars; ~4 chars/token).
        "skilldag": {"injections": 0, "chars": 0},
        # Audio (TTS/STT/STS) spend, separated from LLM token cost so the
        # Usage tab and Audio dashboard can show it distinctly. Populated
        # only from records with mode == "audio".
        "audio": {"cost_usd": 0.0, "calls": 0, "chars": 0, "seconds": 0.0},
        "by_model": {},
        "first_activity": None,
        "last_activity": None,
    }
    for rec in records:
        model = str(rec.get("model") or "unknown")
        bucket = totals["by_model"].setdefault(model, {
            "queries": 0,
            "tokens": {"prompt": 0, "completion": 0, "cached": 0, "total": 0},
            "cost_usd": 0.0,
            "elapsed_s": 0.0,
        })
        tokens = rec.get("tokens") or {}
        sd_chars = int(rec.get("skilldag_chars") or 0)
        if sd_chars:
            totals["skilldag"]["injections"] += 1
            totals["skilldag"]["chars"] += sd_chars
        for target in (totals, bucket):
            target["queries"] += 1
            target["cost_usd"] += float(rec.get("cost_usd") or 0.0)
            target["elapsed_s"] += float(rec.get("elapsed_s") or 0.0)
            for key in ("prompt", "completion", "cached", "total"):
                target["tokens"][key] += int(tokens.get(key) or 0)
        # Audio-category bookkeeping (independent of the LLM totals above).
        if str(rec.get("mode")) == "audio":
            totals["audio"]["calls"] += 1
            totals["audio"]["cost_usd"] += float(rec.get("cost_usd") or 0.0)
            totals["audio"]["chars"] += int(rec.get("audio_chars") or 0)
            totals["audio"]["seconds"] += float(rec.get("audio_seconds") or 0.0)
        ts = rec.get("ts")
        if ts:
            if totals["first_activity"] is None or ts < totals["first_activity"]:
                totals["first_activity"] = ts
            if totals["last_activity"] is None or ts > totals["last_activity"]:
                totals["last_activity"] = ts
    return totals


# Cache of model_id -> provider name resolved from the harness registry.
# Records written before the `provider` field existed fall back to this;
# failed lookups are cached as None so we never retry (the harness may not
# be initialized in offline/test contexts).
_PROVIDER_CACHE: dict[str, str | None] = {}


def _provider_for_model(model: str) -> str | None:
    """Registry provider for ``model`` (cached, fail-open)."""
    if model in _PROVIDER_CACHE:
        return _PROVIDER_CACHE[model]
    provider = None
    try:
        from model_harness.web.routes_common import get_harness
        cfg = get_harness().registry.get(model)
        provider = getattr(cfg, "provider", None)
    except Exception:
        provider = None
    _PROVIDER_CACHE[model] = provider
    return provider


def _by_provider(records: list[dict]) -> dict:
    """Per-provider breakdown; old records fall back to a registry lookup.

    Each provider bucket carries its own ``by_model`` sub-breakdown so the
    UI can nest models under the provider they actually ran on.
    """
    breakdown: dict[str, dict] = {}
    for rec in records:
        provider = rec.get("provider")
        if not provider:
            provider = _provider_for_model(str(rec.get("model") or ""))
        provider = str(provider or "unknown")
        model = str(rec.get("model") or "unknown")
        bucket = breakdown.setdefault(provider, {
            "queries": 0,
            "tokens": {"prompt": 0, "completion": 0, "cached": 0, "total": 0},
            "cost_usd": 0.0,
            "elapsed_s": 0.0,
            "by_model": {},
        })
        mbucket = bucket["by_model"].setdefault(model, {
            "queries": 0,
            "tokens": {"prompt": 0, "completion": 0, "cached": 0, "total": 0},
            "cost_usd": 0.0,
        })
        tokens = rec.get("tokens") or {}
        cost = float(rec.get("cost_usd") or 0.0)
        bucket["queries"] += 1
        bucket["cost_usd"] += cost
        bucket["elapsed_s"] += float(rec.get("elapsed_s") or 0.0)
        mbucket["queries"] += 1
        mbucket["cost_usd"] += cost
        for key in ("prompt", "completion", "cached", "total"):
            v = int(tokens.get(key) or 0)
            bucket["tokens"][key] += v
            mbucket["tokens"][key] += v
    return breakdown


def _resolve_under_root(raw: str) -> Path | None:
    """Resolve ``raw`` (relative or absolute) inside the workspaces root."""
    root = get_workspaces_root()
    p = Path(raw)
    resolved = p.resolve() if p.is_absolute() else (root / raw).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return None
    return resolved


def _resolve_usage_rel(raw: str) -> str | None:
    """Resolve a stats/usage ``workspace`` query param to a stats key.

    Workspaces resolve under the workspaces root; absolute paths that match
    a registered projects.json entry map to ``project:<name>`` (registry
    discipline — never an arbitrary path). None when neither matches.
    """
    raw = (raw or "").strip()
    path = _resolve_under_root(raw if raw else ".")
    if path is not None:
        return _workspace_rel(path) or "."
    if raw:
        from model_harness.core import projects as projects_mod
        project = projects_mod.find_project(Path(raw))
        if project is not None:
            return "project:" + project["name"]
        if projects_mod.is_native_project_path(Path(raw)):
            try:
                return "project:" + Path(raw).resolve().name
            except OSError:
                pass
    return None


# Directories the workspace tree picker never descends into.
_TREE_SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", "venv", ".venv", "dist", "build",
}


@bp.route("/api/workspaces")
def api_workspaces_list():
    root = get_workspaces_root()
    root.mkdir(parents=True, exist_ok=True)
    active = ported_common.get_workspace_root().resolve()

    workspaces = []
    candidates = [root] + sorted(
        (p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
        key=lambda p: p.name.lower(),
    )
    for path in candidates:
        rel = _workspace_rel(path) or "."
        stats = _aggregate_stats(_read_stats(rel))
        workspaces.append({
            "name": rel,
            "path": str(path),
            "active": path.resolve() == active,
            "stats": {
                "queries": stats["queries"],
                "tokens": stats["tokens"],
                "cost_usd": round(stats["cost_usd"], 6),
                "elapsed_s": round(stats["elapsed_s"], 3),
            },
        })
    return jsonify({
        "ok": True,
        "root": str(root),
        # The active workspace may be a SUBDIRECTORY (not in candidates
        # above) — ship its rel path so the client can display it anyway.
        "active_name": _workspace_rel(active),
        "active_path": str(active),
        "workspaces": workspaces,
    })


@bp.route("/api/workspaces/tree")
def api_workspaces_tree():
    """Directory tree of the workspaces root for the workspace picker.

    Query params: depth (1-5, default 3). Skips hidden dirs and common
    noise dirs; caps the total node count so huge trees stay snappy.
    """
    try:
        depth = max(1, min(5, int(request.args.get("depth", 3))))
    except (TypeError, ValueError):
        depth = 3
    root = get_workspaces_root()
    root.mkdir(parents=True, exist_ok=True)
    active = ported_common.get_workspace_root().resolve()
    budget = [500]  # remaining nodes (list for mutation inside recursion)

    def build(path: Path, rel: str, d: int) -> dict:
        node = {
            "name": rel,
            "label": "." if rel == "." else path.name,
            "active": path.resolve() == active,
            "children": [],
        }
        if d <= 0:
            return node
        try:
            subdirs = sorted(
                (p for p in path.iterdir()
                 if p.is_dir()
                 and not p.name.startswith(".")
                 and p.name not in _TREE_SKIP_DIRS),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return node
        for p in subdirs:
            if budget[0] <= 0:
                break
            budget[0] -= 1
            child_rel = p.name if rel == "." else rel + "/" + p.name
            node["children"].append(build(p, child_rel, d - 1))
        return node

    return jsonify({
        "ok": True,
        "root": str(root),
        "truncated": budget[0] <= 0,
        "tree": build(root, ".", depth),
    })


@bp.route("/api/workspaces/create", methods=["POST"])
def api_workspaces_create():
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "name is required."}), 400
    if name.startswith(".") or ".." in Path(name).parts:
        return jsonify({"ok": False, "error": "Invalid workspace name."}), 400
    path = _resolve_under_root(name)
    if path is None:
        return jsonify({"ok": False, "error": "Invalid workspace name."}), 400
    if path.exists():
        return jsonify({"ok": False, "error": "Workspace already exists."}), 400
    path.mkdir(parents=True)
    return jsonify({
        "ok": True,
        "name": _workspace_rel(path),
        "path": str(path),
    })


@bp.route("/api/workspaces/activate", methods=["POST"])
def api_workspaces_activate():
    body = request.get_json(silent=True) or {}
    raw = (body.get("path") or "").strip()
    if not raw:
        return jsonify({"ok": False, "error": "path is required."}), 400
    path = _resolve_under_root(raw)
    if path is None or not path.is_dir():
        return jsonify({
            "ok": False,
            "error": "Workspace not found under the workspaces root.",
        }), 400

    ported_common.set_workspace_root(path)
    try:
        active_file = _active_workspace_file()
        active_file.parent.mkdir(parents=True, exist_ok=True)
        active_file.write_text(
            json.dumps({"path": str(path)}), encoding="utf-8"
        )
    except Exception:
        logger.warning("Failed to persist active workspace", exc_info=True)
    return jsonify({
        "ok": True,
        "name": _workspace_rel(path),
        "path": str(path),
    })


@bp.route("/api/workspaces/stats")
def api_workspaces_stats():
    rel = _resolve_usage_rel(request.args.get("workspace", ""))
    if rel is None:
        return jsonify({"ok": False, "error": "Unknown workspace."}), 400
    stats = _aggregate_stats(_read_stats(rel))
    stats["ok"] = True
    stats["workspace"] = rel
    return jsonify(stats)


@bp.route("/api/workspaces/usage")
def api_workspaces_usage():
    """Aggregate stats + a newest-first page of raw per-query records."""
    rel = _resolve_usage_rel(request.args.get("workspace", ""))
    if rel is None:
        return jsonify({"ok": False, "error": "Unknown workspace."}), 400
    try:
        limit = max(1, min(500, int(request.args.get("limit", 50))))
    except (TypeError, ValueError):
        limit = 50
    try:
        offset = max(0, int(request.args.get("offset", 0)))
    except (TypeError, ValueError):
        offset = 0
    records = _read_stats(rel)
    aggregate = _aggregate_stats(records)
    aggregate["by_provider"] = _by_provider(records)
    # Newest first for the per-query table.
    ordered = list(reversed(records))
    return jsonify({
        "ok": True,
        "workspace": rel,
        "aggregate": aggregate,
        "records": ordered[offset:offset + limit],
        "total": len(ordered),
    })


# TSV export columns: flat cost/usage fields first, then the (already
# truncated) prompt/response text. Text fields are sanitized of tabs and
# newlines so every record stays on one line.
_EXPORT_COLUMNS = [
    "ts", "workspace", "mode", "kind", "provider", "model",
    "temperature", "thinking", "reasoning_effort",
    "prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens",
    "cost_usd", "elapsed_s", "skilldag_chars", "audio_chars", "audio_seconds",
    "prompt", "response",
]


def _tsv_cell(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("\t", " ").replace("\r", " ").replace("\n", " ")


@bp.route("/api/workspaces/usage/export")
def api_workspaces_usage_export():
    """Write the workspace's full usage log to a tab-delimited file under
    ``<project>/docs/costs/`` and return the saved path."""
    rel = _resolve_usage_rel(request.args.get("workspace", ""))
    if rel is None:
        return jsonify({"ok": False, "error": "Unknown workspace."}), 400
    records = _read_stats(rel)

    rows = []
    for rec in records:
        tokens = rec.get("tokens") or {}
        flat = dict(rec)
        flat.update({
            "workspace": rel,
            "prompt_tokens": tokens.get("prompt", 0),
            "completion_tokens": tokens.get("completion", 0),
            "cached_tokens": tokens.get("cached", 0),
            "total_tokens": tokens.get("total", 0),
        })
        rows.append("\t".join(_tsv_cell(flat.get(col)) for col in _EXPORT_COLUMNS))

    out_dir = BASE_DIR / "docs" / "costs"
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = "usage-%s-%s.tsv" % (
        _safe_filename(_stats_slug(rel)), datetime.now().strftime("%Y%m%d-%H%M%S"))
    path = out_dir / filename
    lines = ["\t".join(_EXPORT_COLUMNS)] + rows
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info("Usage export: wrote %d rows to %s", len(rows), path)
    return jsonify({
        "ok": True,
        "workspace": rel,
        "rows": len(rows),
        "filename": filename,
        "path": str(path),
    })


@bp.route("/api/projects")
def api_projects_list():
    """List projects: native folders under the projects root (PROJECTS_ROOT)
    plus the optional Kucatoo-Sites registry entries (``registered`` flag)."""
    from model_harness.core import projects as projects_mod
    from model_harness.web.routes_common import BASE_DIR

    active = ported_common.get_workspace_root().resolve()
    self_root = os.path.normcase(str(BASE_DIR))
    entries = []
    for project in projects_mod.native_projects():
        path = Path(project["path"]).expanduser()
        entries.append({
            "name": project["name"],
            "path": str(path),
            "category": "",
            "description": "",
            "exists": path.is_dir(),
            "active": path.resolve() == active,
            # The app's own source tree: the UI locks agent mode to
            # explore (read-only) while this project is active.
            "self": os.path.normcase(str(path.resolve())) == self_root,
            "registered": False,
        })
    for project in projects_mod.load_projects():
        path = Path(project["path"]).expanduser()
        entries.append({
            "name": project["name"],
            "path": str(path),
            "category": project["category"],
            "description": project["description"],
            "exists": path.is_dir(),
            "active": path.resolve() == active,
            "self": os.path.normcase(str(path.resolve())) == self_root,
            "registered": True,
        })
    root = projects_mod.projects_root()
    return jsonify({
        "ok": True,
        "projects_file": str(projects_mod.projects_file()),
        "projects_root": str(root) if root is not None else None,
        "projects": entries,
    })


@bp.route("/api/projects/create", methods=["POST"])
def api_projects_create():
    """Create a new project: a folder directly under the projects root."""
    from model_harness.core import projects as projects_mod

    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "name is required."}), 400
    if name.startswith(".") or ".." in Path(name).parts:
        return jsonify({"ok": False, "error": "Invalid project name."}), 400
    root = projects_mod.projects_root()
    if root is None:
        return jsonify({
            "ok": False,
            "error": "Projects root not configured (set PROJECTS_ROOT).",
        }), 400
    try:
        path = (root / name).resolve()
        path.relative_to(root.resolve())
    except (OSError, ValueError):
        return jsonify({"ok": False, "error": "Invalid project name."}), 400
    if path.exists():
        return jsonify({"ok": False, "error": "Project already exists."}), 400
    path.mkdir(parents=True)
    return jsonify({
        "ok": True,
        "name": name,
        "path": str(path),
    })


@bp.route("/api/projects/activate", methods=["POST"])
def api_projects_activate():
    """Scope the app to a project root.

    The path must be a registered projects.json entry OR a folder directly
    under the projects root (PROJECTS_ROOT) — deliberately NOT a general
    "set any directory" endpoint.
    """
    from model_harness.core import projects as projects_mod

    body = request.get_json(silent=True) or {}
    raw = (body.get("path") or "").strip()
    if not raw:
        return jsonify({"ok": False, "error": "path is required."}), 400
    project = projects_mod.find_project(Path(raw))
    path = None
    name = None
    if project is not None:
        path = Path(project["path"]).expanduser().resolve()
        name = project["name"]
    elif projects_mod.is_native_project_path(Path(raw)):
        path = Path(raw).expanduser().resolve()
        name = path.name
    if path is None:
        return jsonify({
            "ok": False,
            "error": "Not a project (must be a registered projects.json "
                     "entry or a folder under PROJECTS_ROOT).",
        }), 400
    if not path.is_dir():
        return jsonify({
            "ok": False,
            "error": f"Project directory does not exist: {path}",
        }), 400

    ported_common.set_workspace_root(path)
    try:
        active_file = _active_workspace_file()
        active_file.parent.mkdir(parents=True, exist_ok=True)
        active_file.write_text(
            json.dumps({"path": str(path)}), encoding="utf-8"
        )
    except Exception:
        logger.warning("Failed to persist active workspace", exc_info=True)
    return jsonify({
        "ok": True,
        "name": name,
        "path": str(path),
    })


__all__ = ["bp", "set_data_dir", "record_workspace_stats", "get_workspaces_root"]
