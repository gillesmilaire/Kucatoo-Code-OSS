"""
Shared seed/load helpers for the ``*-Examples`` route modules
(:mod:`model_harness.web.routes_tool_examples` and
:mod:`model_harness.web.routes_skill_examples`).

An examples directory (``Tools-Examples/`` / ``example-payloads/`` under the
active workspace root) holds plain JSON files — one per tool/skill — plus
any fixture files the bundled examples reference. Seeding only ever creates
MISSING files; user edits survive until the reset endpoint regenerates the
directory from scratch.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def seed_examples(examples_dir: Path, fixtures: dict, defaults: dict) -> None:
    """Create ``examples_dir`` plus any missing fixtures/example files.

    Never overwrites existing files — user edits survive seeding; only the
    reset endpoint regenerates from scratch.
    """
    examples_dir.mkdir(parents=True, exist_ok=True)
    for filename, content in fixtures.items():
        path = examples_dir / filename
        if not path.exists():
            path.write_text(content, encoding="utf-8")
    for name, example in defaults.items():
        path = examples_dir / f"{name}.json"
        if not path.exists():
            path.write_text(json.dumps(example, indent=2) + "\n", encoding="utf-8")


def load_examples(examples_dir: Path) -> tuple[dict, list[str]]:
    """Read every top-level ``*.json`` example; skip (and report) bad ones."""
    examples: dict = {}
    warnings: list[str] = []
    for path in sorted(examples_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"{path.name}: {exc}")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("args"), dict):
            warnings.append(f"{path.name}: expected an object with an 'args' object")
            continue
        examples[path.stem] = {"args": data["args"], "note": str(data.get("note", ""))}
    return examples, warnings


def examples_payload(examples_dir: Path, dir_name: str) -> dict:
    examples, warnings = load_examples(examples_dir)
    return {"dir": dir_name, "examples": examples, "warnings": warnings}
