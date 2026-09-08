"""
Environment detection tools ported from Kucatoo.

Plain synchronous functions registered via ``register_envdetect_tools``.
Both tools are strictly read-only: they inspect workspace manifest
files and probe PATH with ``shutil.which`` — nothing is written.
"""

from __future__ import annotations

import os
import shutil
from collections import Counter
from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

# Manifest filename -> ecosystem/package manager it implies.
_MANIFESTS = {
    "requirements.txt": "pip",
    "pyproject.toml": "pip/poetry",
    "Pipfile": "pipenv",
    "package.json": "npm/yarn/pnpm",
    "Cargo.toml": "cargo",
    "go.mod": "go",
}

# Executables probed on PATH.
_PM_BINARIES = ("pip", "npm", "yarn", "pnpm", "poetry", "cargo", "go")

# Directories skipped during the extension census.
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}

# Extensions counted in the census -> language label.
_LANG_BY_EXT = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript (JSX)",
    ".ts": "TypeScript",
    ".tsx": "TypeScript (TSX)",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".rb": "Ruby",
    ".cs": "C#",
    ".php": "PHP",
    ".html": "HTML",
    ".css": "CSS",
}


def register_envdetect_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported environment-detection tools."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── detect_package_manager ───────────────────────────────────────
    @registry.register(
        name="detect_package_manager",
        description=(
            "Detect which package managers apply to the workspace: which "
            "manifest files are present (requirements.txt, pyproject.toml, "
            "Pipfile, package.json, Cargo.toml, go.mod) and whether "
            "pip/npm/yarn/pnpm/poetry/cargo/go are available on PATH."
        ),
        tags=["environment", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def detect_package_manager() -> str:
        """Report workspace manifests and package managers on PATH."""
        root = common.get_workspace_root()

        found_manifests = []
        for filename, manager in _MANIFESTS.items():
            if (root / filename).is_file():
                found_manifests.append((filename, manager))

        on_path = {
            binary: shutil.which(binary) is not None
            for binary in _PM_BINARIES
        }

        out = [f"Package manager detection for workspace '{root}':"]
        if found_manifests:
            out.append("Manifests present:")
            for filename, manager in found_manifests:
                out.append(f"- {filename} (implies {manager})")
        else:
            out.append("No known package manifests found at workspace root.")

        available = [b for b, ok in on_path.items() if ok]
        missing = [b for b, ok in on_path.items() if not ok]
        out.append(
            "On PATH: " + (", ".join(available) if available else "(none)")
        )
        if missing:
            out.append("Not on PATH: " + ", ".join(missing))

        # Recommended manager: first manifest whose tool is on PATH.
        recommendation = None
        manifest_to_binary = {
            "requirements.txt": "pip",
            "pyproject.toml": "poetry" if on_path.get("poetry") else "pip",
            "Pipfile": "pip",
            "package.json": (
                "pnpm"
                if on_path.get("pnpm") and (root / "pnpm-lock.yaml").is_file()
                else "yarn"
                if on_path.get("yarn") and (root / "yarn.lock").is_file()
                else "npm"
            ),
            "Cargo.toml": "cargo",
            "go.mod": "go",
        }
        for filename, _ in found_manifests:
            binary = manifest_to_binary.get(filename)
            if binary and on_path.get(binary):
                recommendation = f"{binary} (from {filename})"
                break
        out.append(
            "Recommended: " + (recommendation or "none detected")
        )
        return "\n".join(out)

    # ── detect_tech_stack ────────────────────────────────────────────
    @registry.register(
        name="detect_tech_stack",
        description=(
            "Detect the likely languages, frameworks, ORM, and database "
            "of the workspace project. Combines manifest inspection "
            "(requirements.txt/pyproject.toml/Pipfile, package.json "
            "dependencies) with a shallow file-extension census."
        ),
        tags=["environment", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def detect_tech_stack() -> str:
        """Report the workspace's likely technology stack."""
        root = common.get_workspace_root()

        # ── Python dependency text ───────────────────────────────────
        py_dep_text = ""
        py_files_read = []
        for dep_file in ("requirements.txt", "pyproject.toml", "Pipfile", "setup.py"):
            dep_path = root / dep_file
            if dep_path.is_file():
                try:
                    py_dep_text += (
                        dep_path.read_text(encoding="utf-8", errors="ignore").lower()
                        + "\n"
                    )
                    py_files_read.append(dep_file)
                except OSError:
                    continue

        web_framework = None
        for framework in ("flask", "django", "fastapi", "pyramid", "tornado"):
            if framework in py_dep_text:
                web_framework = framework
                break

        orm = None
        if "sqlalchemy" in py_dep_text:
            orm = "sqlalchemy"
        elif "django" in py_dep_text:
            orm = "django (built-in)"
        elif "peewee" in py_dep_text:
            orm = "peewee"
        elif "tortoise" in py_dep_text:
            orm = "tortoise"

        database = None
        if "psycopg2" in py_dep_text or "postgresql" in py_dep_text:
            database = "postgresql"
        elif "pymysql" in py_dep_text or "mysql" in py_dep_text:
            database = "mysql"
        elif "pymongo" in py_dep_text or "mongodb" in py_dep_text:
            database = "mongodb"
        elif "sqlite" in py_dep_text:
            database = "sqlite"

        # ── Node dependency text ─────────────────────────────────────
        node_frameworks = []
        package_json = root / "package.json"
        if package_json.is_file():
            try:
                pkg_text = package_json.read_text(
                    encoding="utf-8", errors="ignore"
                ).lower()
            except OSError:
                pkg_text = ""
            for dep in ("react", "vue", "angular", "express", "next"):
                if f'"{dep}"' in pkg_text or f'"{dep}/' in pkg_text:
                    node_frameworks.append(dep)

        # ── Extension census (shallow, capped) ───────────────────────
        census: Counter[str] = Counter()
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for filename in filenames:
                ext = os.path.splitext(filename)[1].lower()
                if ext in _LANG_BY_EXT:
                    census[_LANG_BY_EXT[ext]] += 1
                scanned += 1
                if scanned >= 5000:
                    break
            if scanned >= 5000:
                break

        out = [f"Tech stack detection for workspace '{root}':"]

        if census:
            langs = ", ".join(
                f"{lang} ({count} files)"
                for lang, count in census.most_common(6)
            )
            out.append(f"Languages (file census): {langs}")
        else:
            out.append("Languages (file census): no source files found")

        if py_files_read:
            out.append(f"Python manifests analyzed: {', '.join(py_files_read)}")
        out.append(f"Web framework: {web_framework or 'none detected'}")
        out.append(f"ORM: {orm or 'none detected'}")
        out.append(f"Database: {database or 'none detected'}")
        if package_json.is_file():
            out.append(
                "Node/frontend: "
                + (", ".join(node_frameworks) if node_frameworks else "package.json present, no known frameworks detected")
            )
        return "\n".join(out)
