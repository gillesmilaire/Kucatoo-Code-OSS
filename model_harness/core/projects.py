"""
External project roots (Kucatoo-Sites ``projects.json``).

The web app's workspace switcher normally stays inside the workspaces
root (``WORKSPACE_DIR``). Kucatoo-Sites keeps a registry of project
directories that can go live (``data/projects.json``); this module loads
that registry so the web app can also scope itself to one of those
project roots.

The registry is OPTIONAL and enabled only via the
``KUCATOO_PROJECTS_JSON`` environment variable — the OSS core and sold
instances never reference a Kucatoo-Sites path by default (C-4/C2,
2026-09-05). Used by the web routes (``routes_workspaces``) and by the
harness factory (to let a project root persist across restarts).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


def projects_file() -> Optional[Path]:
    """Path to the projects registry, or None when the registry is disabled."""
    env = os.environ.get("KUCATOO_PROJECTS_JSON")
    return Path(env).expanduser() if env else None


def load_projects() -> list[dict]:
    """Read the projects registry. Return [] when the registry is disabled
    (no env var) or on any problem (missing file, invalid JSON, unexpected
    shape) — project mode just degrades to an empty list."""
    file = projects_file()
    if file is None:
        return []
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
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
            "url": str(entry.get("url") or "").strip(),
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


def projects_root() -> Optional[Path]:
    """Root that native projects live under (``PROJECTS_ROOT`` env), or None.

    Native projects are plain directories the app itself creates and lists
    under this root — no Kucatoo-Sites registry involved. Unset on OSS and
    sold instances until the operator configures it, so nothing changes
    without the variable.
    """
    env = os.environ.get("PROJECTS_ROOT")
    if not env:
        return None
    return Path(env).expanduser()


def native_projects() -> list[dict]:
    """Direct child folders of the projects root as registry-style entries."""
    root = projects_root()
    if root is None:
        return []
    try:
        children = sorted(
            (p for p in root.iterdir()
             if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        return []
    return [{"name": p.name, "path": str(p)} for p in children]


def is_native_project_path(path: Path) -> bool:
    """True when ``path`` is an existing direct child of the projects root."""
    root = projects_root()
    if root is None:
        return False
    try:
        target = Path(path).expanduser().resolve()
        return target.parent.resolve() == root.resolve() and target.is_dir()
    except OSError:
        return False
