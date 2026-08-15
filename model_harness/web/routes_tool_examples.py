"""
Tool-example routes: runnable per-tool examples for the Tools panel.

Examples are plain JSON files (``{"args": {...}, "note": "..."}``) stored in
``<workspace root>/Tools-Examples/`` so users can read, edit, and extend them.
The directory is seeded lazily on first ``GET /api/tools/examples`` — missing
files are created, existing ones are never overwritten (user edits survive).
``POST /api/tools/examples/reset`` deletes the directory and re-seeds the
bundled defaults.

Fixtures (``sample.txt`` / ``sample.py`` / ``scratchpad.txt``) give the
read/search/write examples a safe, known target; write-tool examples only
ever touch files inside ``Tools-Examples/``.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

# App root (same anchor as web/app.py).
BASE_DIR = Path(__file__).resolve().parents[2]

from flask import Blueprint, jsonify

from model_harness.tools.ported import common as ported_common
from model_harness.web.example_store import examples_payload, seed_examples
from model_harness.web.routes_common import _error_response

logger = logging.getLogger(__name__)

bp = Blueprint("tool_examples", __name__)

EXAMPLES_DIR_NAME = "examples/tools"

# ── Fixtures the examples reference ──────────────────────────────────
FIXTURES = {
    "sample.txt": (
        "Tools-Examples sample file\n"
        "--------------------------\n"
        "This file exists so the tool examples have something safe to read.\n"
        "The word MARKER on this line gives grep_search and replace_in_file a target.\n"
        "Feel free to edit or delete anything in Tools-Examples — the Reset examples\n"
        "button restores the originals.\n"
        "Last line of the sample.\n"
    ),
    "sample.py": (
        '"""Fixture for the tool examples (validation / search / run examples)."""\n'
        "\n"
        "\n"
        "def greet(name: str) -> str:\n"
        '    """Return a friendly greeting."""\n'
        '    return f"Hello, {name}!"\n'
        "\n"
        "\n"
        'if __name__ == "__main__":\n'
        '    print(greet("Tools-Examples"))\n'
    ),
    "scratchpad.txt": (
        "Scratchpad for the write-tool examples (append_to_file, insert_lines, ...).\n"
        "Safe to modify — Reset examples restores it.\n"
    ),
}

# ── Bundled default examples ─────────────────────────────────────────
# Keys are registered tool names; "args" must match the tool's signature
# (enforced by tests/test_tool_examples_api.py). Write tools target only
# files inside Tools-Examples/.
DEFAULT_EXAMPLES = {
    # ── builtin ──────────────────────────────────────────────────────
    "read_file": {
        "args": {"filepath": "Tools-Examples/sample.txt"},
        "note": "Read the sample fixture end to end.",
    },
    "write_file": {
        "args": {
            "filepath": "Tools-Examples/scratchpad.txt",
            "content": "Written by the write_file example.\n",
        },
        "note": "Overwrites scratchpad.txt (a disposable fixture).",
    },
    "list_files": {
        "args": {"directory": "Tools-Examples", "pattern": "*", "recursive": False},
        "note": "List the examples directory itself.",
    },
    "web_search": {
        "args": {"query": "Kimi K2 coding model", "top_k": 3},
        "note": "Requires TAVILY_API_KEY in the environment.",
    },
    "execute_python": {
        "args": {"code": "print(sum(i * i for i in range(10)))"},
        "note": "Restricted sandbox: no imports, no file I/O.",
    },
    # ── fileops ──────────────────────────────────────────────────────
    "read_file_lines": {
        "args": {"filepath": "Tools-Examples/sample.txt", "start_line": 1, "end_line": 4},
        "note": "Read a 1-based inclusive line range.",
    },
    "find_files": {
        "args": {"pattern": "*.txt", "directory": "Tools-Examples", "max_depth": 2},
        "note": "Glob for text fixtures under Tools-Examples.",
    },
    "file_tree": {
        "args": {"directory": "Tools-Examples", "max_depth": 2},
        "note": "Tree of the examples directory.",
    },
    "file_exists": {
        "args": {"filepath": "Tools-Examples/sample.txt"},
        "note": "Check a fixture exists.",
    },
    "copy_file": {
        "args": {
            "source": "Tools-Examples/scratchpad.txt",
            "destination": "Tools-Examples/scratchpad-copy.txt",
        },
        "note": "Creates scratchpad-copy.txt — the move_file example moves it.",
    },
    "move_file": {
        "args": {
            "source": "Tools-Examples/scratchpad-copy.txt",
            "destination": "Tools-Examples/scratchpad-moved.txt",
        },
        "note": "Run the copy_file example first to create scratchpad-copy.txt.",
    },
    "delete_file": {
        "args": {"filepath": "Tools-Examples/scratchpad-moved.txt"},
        "note": "Run the move_file example first to create scratchpad-moved.txt.",
    },
    "append_to_file": {
        "args": {
            "filepath": "Tools-Examples/scratchpad.txt",
            "content": "Appended by the append_to_file example.\n",
        },
        "note": "Appends one line to the scratchpad fixture.",
    },
    "insert_lines": {
        "args": {
            "filepath": "Tools-Examples/scratchpad.txt",
            "line_number": 1,
            "content": "Inserted at the top by the insert_lines example.",
        },
        "note": "Insert before line 1 of the scratchpad.",
    },
    "replace_in_file": {
        "args": {
            "filepath": "Tools-Examples/sample.txt",
            "old_string": "MARKER",
            "new_string": "MARKER (edited)",
        },
        "note": "Replaces the MARKER word in sample.txt.",
    },
    # ── editing ──────────────────────────────────────────────────────
    "edit_file_line": {
        "args": {
            "filepath": "Tools-Examples/scratchpad.txt",
            "line_number": 1,
            "new_content": "First line replaced by the edit_file_line example.",
        },
        "note": "Rewrite one line of the scratchpad.",
    },
    "remove_line_range": {
        "args": {"filepath": "Tools-Examples/scratchpad.txt", "start_line": 2, "end_line": 2},
        "note": "Delete line 2 of the scratchpad.",
    },
    "compare_file_content": {
        "args": {
            "filepath": "Tools-Examples/sample.txt",
            "new_content": FIXTURES["sample.txt"].replace(
                "Last line of the sample.", "Last line, edited for the compare example."
            ),
        },
        "note": "Diff sample.txt against a slightly edited copy.",
    },
    "snapshot_file": {
        "args": {"filepath": "Tools-Examples/sample.txt", "note": "demo snapshot"},
        "note": "Snapshot sample.txt before experimenting with the edit examples.",
    },
    # ── search ───────────────────────────────────────────────────────
    "grep_search": {
        "args": {"pattern": "MARKER", "path": "Tools-Examples", "file_pattern": "*.txt"},
        "note": "Find the MARKER word in the text fixtures.",
    },
    "find_definition": {
        "args": {"symbol": "greet", "path": "Tools-Examples"},
        "note": "Locate greet() in sample.py.",
    },
    "find_references": {
        "args": {"symbol": "greet", "path": "Tools-Examples"},
        "note": "Every reference to greet across the fixtures.",
    },
    "detect_orphaned_code": {
        "args": {"filepath": "Tools-Examples/sample.py"},
        "note": "sample.py is clean — expect 'no orphans'.",
    },
    # ── validation ───────────────────────────────────────────────────
    "validate_python_syntax": {
        "args": {"filepath": "Tools-Examples/sample.py"},
        "note": "Syntax-check the sample.py fixture.",
    },
    "check_structure": {
        "args": {"filepath": "Tools-Examples/sample.py"},
        "note": "Outline sample.py and flag anomalies.",
    },
    "validate_code_quality": {
        "args": {"code": "def add(a, b):\n    return a + b\n", "filepath": "example.py"},
        "note": "Heuristic quality checks on an inline snippet.",
    },
    # ── execution ────────────────────────────────────────────────────
    "run_command": {
        "args": {"cmd": "echo hello from run_command"},
        "note": "Trivial shell command (requires confirmation).",
    },
    "run_script": {
        "args": {"script_path": "Tools-Examples/sample.py"},
        "note": "Run the sample.py fixture with the detected interpreter.",
    },
    "run_python_script": {
        "args": {"filepath": "Tools-Examples/sample.py"},
        "note": "Run sample.py with the current Python.",
    },
    "detect_shell": {
        "args": {},
        "note": "Report platform and available shells.",
    },
    "check_permissions": {
        "args": {"path": "Tools-Examples", "operation": "write"},
        "note": "Confirm the examples directory is writable.",
    },
    # ── environment detection ────────────────────────────────────────
    "detect_package_manager": {
        "args": {},
        "note": "Manifests in the workspace + package managers on PATH.",
    },
    "detect_tech_stack": {
        "args": {},
        "note": "Likely technology stack of the active workspace.",
    },
    # ── git (need a git repo as workspace) ───────────────────────────
    "git_status": {
        "args": {},
        "note": "Only works when the active workspace is a git repository.",
    },
    "git_log": {
        "args": {"limit": 5},
        "note": "Only works when the active workspace is a git repository.",
    },
    "git_branch": {
        "args": {},
        "note": "Only works when the active workspace is a git repository.",
    },
    "git_diff": {
        "args": {},
        "note": "Only works when the active workspace is a git repository.",
    },
}


def _examples_dir() -> Path:
    """``<app root>/examples/tools`` — see the skills module's note."""
    base = os.environ.get("EXAMPLES_DIR")
    root = Path(base) if base else BASE_DIR / "examples"
    return root / "tools"


@bp.route("/api/tools/examples")
def api_tool_examples():
    """Return the examples — WITHOUT auto-seeding the workspace.

    Same policy as the skills examples (2026-08-15): serve from the
    workspace directory when it exists, from the bundled defaults
    otherwise; only the explicit Reset endpoint writes the directory.
    """
    try:
        directory = _examples_dir()
        if directory.is_dir():
            return jsonify(examples_payload(directory, EXAMPLES_DIR_NAME))
        return jsonify({
            "dir": EXAMPLES_DIR_NAME,
            "examples": dict(DEFAULT_EXAMPLES),
            "warnings": [],
            "seeded": False,
        })
    except Exception as exc:
        return _error_response(exc, status=500)


@bp.route("/api/tools/examples/reset", methods=["POST"])
def api_tool_examples_reset():
    """Delete ``Tools-Examples/`` and re-seed the bundled defaults."""
    try:
        directory = _examples_dir()
        if directory.exists():
            shutil.rmtree(directory)
        seed_examples(directory, FIXTURES, DEFAULT_EXAMPLES)
        payload = examples_payload(directory, EXAMPLES_DIR_NAME)
        payload["reset"] = True
        return jsonify(payload)
    except Exception as exc:
        return _error_response(exc, status=500)
