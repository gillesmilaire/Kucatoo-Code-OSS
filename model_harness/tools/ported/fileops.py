"""
File operations ported from Kucatoo (llms/tools.py).

Lean re-implementations of Kucatoo's repo_read_file / repo_list_files /
repo_file_tree / check_file_exists, plus fresh move/copy/delete/append/
insert/replace tools (Kucatoo only had manifest aliases for those).

All tools are plain sync functions — the ToolExecutor runs them in its
thread pool. Failures are reported as strings starting with "Error:";
only common.resolve_path's PathTraversalError propagates.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
from pathlib import Path
from typing import Optional

from model_harness.tools.registry import ToolRegistry
from model_harness.tools.ported import common

# Directories skipped by find_files / file_tree (same idea as Kucatoo's
# ignored_dirs, trimmed to the essentials).
NOISY_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}


def _read_lines(path: Path) -> list[str]:
    """Read a text file as lines without line endings."""
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def register_fileops_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported file-operation tools into ``registry``."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── read_file_lines ──────────────────────────────────────────────
    @registry.register(
        name="read_file_lines",
        description=(
            "Read a file with a 1-based inclusive line range. Each line is "
            "prefixed with its line number. Omit end_line to read to EOF."
        ),
        tags=["filesystem", "ported"],
        read_only=True,
    )
    def read_file_lines(
        filepath: str,
        start_line: int = 1,
        end_line: Optional[int] = None,
    ) -> str:
        path = common.resolve_path(filepath, "read_file_lines")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        if start_line < 1:
            return "Error: start_line must be >= 1 (lines are 1-indexed)"

        lines = _read_lines(path)
        total = len(lines)
        stop = total if end_line is None else min(end_line, total)
        if start_line > total and total > 0:
            return f"Error: start_line {start_line} out of range (file has {total} lines)"

        out = [f"{i}: {lines[i - 1]}" for i in range(start_line, stop + 1)]
        body = "\n".join(out) if out else "(empty range)"
        header = f"{common.display_path(path)} — lines {start_line}-{stop} of {total}"
        return common.truncate_output(header + "\n" + body)

    # ── find_files ───────────────────────────────────────────────────
    @registry.register(
        name="find_files",
        description=(
            "Recursively find files matching a glob pattern under a "
            "directory, capped by max_depth. Skips noisy dirs "
            "(.git, node_modules, __pycache__, .venv, venv). "
            "Returns one workspace-relative path per line, sorted."
        ),
        tags=["filesystem", "ported"],
        read_only=True,
    )
    def find_files(pattern: str = "*", directory: str = ".", max_depth: int = 4) -> str:
        base = common.resolve_path(directory, "find_files")
        if not base.exists():
            return f"Error: Directory '{directory}' not found"
        if not base.is_dir():
            return f"Error: '{directory}' is not a directory"

        ws = common.get_workspace_root()
        matches = []
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in NOISY_DIRS)
            depth = len(Path(root).relative_to(base).parts)
            if depth >= max_depth:
                dirs[:] = []  # don't descend past the depth cap
            for fname in files:
                if fnmatch.fnmatch(fname, pattern):
                    full = Path(root) / fname
                    try:
                        matches.append(str(full.relative_to(ws)))
                    except ValueError:
                        matches.append(str(full))

        if not matches:
            return f"No files matching '{pattern}' under '{directory}'."
        body = "\n".join(sorted(matches))
        return common.truncate_output(f"{len(matches)} file(s):\n" + body)

    # ── file_tree ────────────────────────────────────────────────────
    @registry.register(
        name="file_tree",
        description=(
            "Show an indented ASCII tree of directories and files under a "
            "directory, capped by max_depth. Skips noisy dirs "
            "(.git, node_modules, __pycache__, .venv, venv)."
        ),
        tags=["filesystem", "ported"],
        read_only=True,
    )
    def file_tree(directory: str = ".", max_depth: int = 3) -> str:
        base = common.resolve_path(directory, "file_tree")
        if not base.exists():
            return f"Error: Directory '{directory}' not found"
        if not base.is_dir():
            return f"Error: '{directory}' is not a directory"

        # Label the root with its workspace-relative path (e.g. "." for the
        # workspace root, "sub/dir" for a nested directory) — NOT base.name.
        # base.name is the directory's own final component, which made the
        # tree header look like a subdirectory prefix (e.g. "Prompts/") that
        # read_file/write_file then rejected, sending agents into a search
        # loop. display_path keeps file_tree consistent with list_files.
        root_label = common.display_path(base)
        lines = [root_label + "/"]
        for root, dirs, files in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in NOISY_DIRS)
            depth = len(Path(root).relative_to(base).parts)
            indent = "  " * (depth + 1)
            if depth >= max_depth:
                if dirs or files:
                    lines.append(indent + "...")
                dirs[:] = []
                continue
            for d in dirs:
                lines.append(f"{indent}{d}/")
            for f in sorted(files):
                lines.append(f"{indent}{f}")

        if len(lines) == 1:
            return f"{root_label}/ (empty)"
        return common.truncate_output("\n".join(lines))

    # ── file_exists ──────────────────────────────────────────────────
    @registry.register(
        name="file_exists",
        description=(
            "Check whether a path exists in the workspace, and report "
            "whether it is a file or directory and its size in bytes."
        ),
        tags=["filesystem", "ported"],
        read_only=True,
    )
    def file_exists(filepath: str) -> str:
        path = common.resolve_path(filepath, "file_exists")
        if not path.exists():
            return f"'{common.display_path(path)}' does not exist."
        kind = "file" if path.is_file() else "directory"
        if path.is_file():
            size = path.stat().st_size
        else:
            size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        return f"'{common.display_path(path)}' exists ({kind}, {size:,} bytes)."

    # ── move_file ────────────────────────────────────────────────────
    @registry.register(
        name="move_file",
        description=(
            "Move or rename a file within the workspace. Refuses to "
            "overwrite an existing destination."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def move_file(source: str, destination: str) -> str:
        src = common.resolve_path(source, "move_file")
        dst = common.resolve_path(destination, "move_file")
        if not src.exists():
            return f"Error: Source '{source}' not found"
        if dst.exists():
            return f"Error: Destination '{destination}' already exists"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return (
            f"Moved '{common.display_path(src)}' -> '{common.display_path(dst)}'"
        )

    # ── copy_file ────────────────────────────────────────────────────
    @registry.register(
        name="copy_file",
        description=(
            "Copy a file within the workspace. Creates parent directories "
            "of the destination; refuses to overwrite an existing file."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def copy_file(source: str, destination: str) -> str:
        src = common.resolve_path(source, "copy_file")
        dst = common.resolve_path(destination, "copy_file")
        if not src.exists():
            return f"Error: Source '{source}' not found"
        if not src.is_file():
            return f"Error: Source '{source}' is not a file"
        if dst.exists():
            return f"Error: Destination '{destination}' already exists"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))
        return (
            f"Copied '{common.display_path(src)}' -> '{common.display_path(dst)}' "
            f"({dst.stat().st_size:,} bytes)"
        )

    # ── delete_file ──────────────────────────────────────────────────
    @registry.register(
        name="delete_file",
        description=(
            "Delete a single file from the workspace. Refuses to delete "
            "directories."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def delete_file(filepath: str) -> str:
        path = common.resolve_path(filepath, "delete_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is a directory — refusing to delete"
        path.unlink()
        return f"Deleted '{common.display_path(path)}'"

    # ── append_to_file ───────────────────────────────────────────────
    @registry.register(
        name="append_to_file",
        description=(
            "Append content to the end of a file. Creates the file (and "
            "parent directories) if it does not exist."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def append_to_file(filepath: str, content: str) -> str:
        path = common.resolve_path(filepath, "append_to_file")
        if path.exists() and not path.is_file():
            return f"Error: '{filepath}' is a directory"
        created = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(content)
        verb = "Created" if created else "Appended to"
        return f"{verb} '{common.display_path(path)}' (+{len(content)} chars)"

    # ── insert_lines ─────────────────────────────────────────────────
    @registry.register(
        name="insert_lines",
        description=(
            "Insert content into a file so its first line becomes the "
            "1-based line_number. line_number may be one past the last "
            "line to append at the end."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def insert_lines(filepath: str, line_number: int, content: str) -> str:
        path = common.resolve_path(filepath, "insert_lines")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        lines = _read_lines(path)
        total = len(lines)
        if line_number < 1 or line_number > total + 1:
            return (
                f"Error: line_number {line_number} out of range "
                f"(valid: 1..{total + 1})"
            )

        new_lines = content.splitlines()
        if not new_lines:
            return "Error: nothing to insert (content is empty)"
        lines[line_number - 1:line_number - 1] = new_lines
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return (
            f"Inserted {len(new_lines)} line(s) at line {line_number} of "
            f"'{common.display_path(path)}' (now {len(lines)} lines). "
            f"First inserted line: {new_lines[0]!r}"
        )

    # ── replace_in_file ──────────────────────────────────────────────
    @registry.register(
        name="replace_in_file",
        description=(
            "Replace a literal string (NOT regex) in a file. Fails without "
            "writing unless the string occurs exactly expected_replacements "
            "times — this is the safety mechanism against stale edits."
        ),
        tags=["filesystem", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def replace_in_file(
        filepath: str,
        old_string: str,
        new_string: str,
        expected_replacements: int = 1,
    ) -> str:
        path = common.resolve_path(filepath, "replace_in_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        if not old_string:
            return "Error: old_string must not be empty"
        if expected_replacements < 1:
            return "Error: expected_replacements must be >= 1"

        text = path.read_text(encoding="utf-8", errors="replace")
        actual = text.count(old_string)
        if actual != expected_replacements:
            return (
                f"Error: expected {expected_replacements} occurrence(s) of "
                f"old_string but found {actual} — no changes written"
            )
        path.write_text(text.replace(old_string, new_string), encoding="utf-8")
        return (
            f"Replaced {actual} occurrence(s) in "
            f"'{common.display_path(path)}'"
        )
