"""
Golden dataset loading and validation for the eval harness.

Suites are plain JSON files (see model_harness/evals/suites/ for the
bundled example). Format::

    {
      "name": "my-suite",
      "version": "1.0",
      "description": "...",
      "tasks": [
        {
          "id": "t1",
          "query": "What is the weather in Paris?",
          "expected_tool_sequence": ["search_web"],
          "expected_tool_set": ["search_web"],
          "required_substrings": ["Paris"],
          "rubric": "Score 5 if the answer states a concrete temperature...",
          "max_steps": 5,
          "max_tokens": 4000
        }
      ]
    }

Each task must declare at least one expectation. Malformed entries raise
DatasetError with the offending task id attached.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Union

from model_harness.evals.dtos import (
    DatasetError,
    DatasetNotFoundError,
    GoldenExample,
    GoldenSuite,
)

# Location of the bundled example suite(s), resolved relative to this file
# so it works regardless of the caller's working directory.
SUITES_DIR = Path(__file__).resolve().parent / "suites"
DEFAULT_SUITE_PATH = SUITES_DIR / "demo_suite.json"


def load_suite(path: Union[str, Path]) -> GoldenSuite:
    """Load and validate a golden suite from a JSON file.

    Raises:
        DatasetNotFoundError: file does not exist.
        DatasetError: invalid JSON or schema validation failure.
    """
    p = Path(path)
    if not p.is_file():
        raise DatasetNotFoundError(str(p))
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise DatasetError(f"Could not read suite file {p}: {e}") from e
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise DatasetError(f"Suite file {p} is not valid JSON: {e}") from e
    return GoldenSuite.from_dict(data)


def load_suite_from_dict(data: dict) -> GoldenSuite:
    """Validate an already-parsed suite dict (used by tests and embedders)."""
    return GoldenSuite.from_dict(data)


def load_suite_split(path: Union[str, Path], split: str) -> GoldenSuite:
    """Load a suite and keep only the tasks marked with ``split``.

    Used by the optimization loop (docs/plan/model-profile-optimization-loop
    -2026-08-11.md): the diagnosis/proposal job only ever receives the
    ``visible`` slice; the ``heldout`` slice is the adoption gate. Tasks
    without a split marker count as visible (they predate the split
    scheme, so hiding them would silently shrink suites). The returned
    suite keeps the original name/version/description.
    """
    if split not in GoldenExample.SPLITS:
        raise DatasetError(
            f"Unknown split '{split}' — expected one of "
            f"{', '.join(GoldenExample.SPLITS)}"
        )
    suite = load_suite(path)
    if split == "visible":
        suite.tasks = [t for t in suite.tasks if t.split in (None, "visible")]
    else:
        suite.tasks = [t for t in suite.tasks if t.split == split]
    return suite
