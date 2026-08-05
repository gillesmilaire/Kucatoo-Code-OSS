"""
External project roots (Kucatoo-Sites ``projects.json``).

The web app's workspace switcher normally stays inside the workspaces
root (``WORKSPACE_DIR``). Kucatoo-Sites keeps a registry of project
directories that can go live (``data/projects.json``); this module loads
that registry so the web app can also scope itself to one of those
project roots.

The registry path is configurable via the ``KUCATOO_PROJECTS_JSON``
environment variable; it defaults to the standard Kucatoo-Sites
location. Used by the web routes (``routes_workspaces``) and by the
harness factory (to let a project root persist across restarts).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

_DEFAULT_PROJECTS_JSON = Path(
    r"F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Sites\dev\data\projects.json"
)


def projects_file() -> Path:
    """Path to the projects registry (env override > default)."""
    env = os.environ.get("KUCATOO_PROJECTS_JSON")
    return Path(env).expanduser() if env else _DEFAULT_PROJECTS_JSON


def load_projects() -> list[dict]:
    """Read the projects registry. Return [] on any problem (missing
    file, invalid JSON, unexpected shape) — project mode just degrades
    to an empty list."""
    try:
        data = json.loads(projects_file().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    projects = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        path = str(entry.get("path") or "").strip()
        if not name or not path:
            continue
        projects.append({
            "name": name,
            "path": path,
            "category": str(entry.get("category") or ""),
            "description": str(entry.get("description") or ""),
            "port": entry.get("port"),
            "command": str(entry.get("command") or ""),
        })
    return projects


def is_project_path(path: Path) -> bool:
    """True when ``path`` is one of the registered project directories."""
    try:
        target = Path(path).expanduser().resolve()
    except OSError:
        return False
    for project in load_projects():
        try:
            if Path(project["path"]).expanduser().resolve() == target:
                return True
        except OSError:
            continue
    return False


def find_project(path: Path) -> Optional[dict]:
    """The registry entry for ``path``, or None."""
    try:
        target = Path(path).expanduser().resolve()
    except OSError:
        return None
    for project in load_projects():
        try:
            if Path(project["path"]).expanduser().resolve() == target:
                return project
        except OSError:
            continue
    return None
