"""Canonical operation bindings shared by interactive and production grants."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Optional


_PATH_TARGET_KEYS = frozenset({
    "filepath", "file_path", "path", "destination", "source", "directory",
    "dir", "folder", "output_path", "output_dir",
})
_TARGET_KEYS = (
    "target", "filepath", "file_path", "path", "url", "command", "skill_id",
    "destination", "source", "directory", "dir", "folder", "output_path",
    "output_dir",
)


def canonical_arguments(arguments: Any) -> str:
    """Return a deterministic JSON representation for an exact binding.

    Tool arguments originate as JSON objects. Rejecting non-finite numbers and
    otherwise unserializable values is intentional: a grant must never fall
    back to a lossy representation that could make different calls compare
    equal.
    """
    return json.dumps(
        {} if arguments is None else arguments,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def normalized_argument_digest(arguments: Any) -> str:
    """SHA-256 over :func:`canonical_arguments`."""
    return hashlib.sha256(canonical_arguments(arguments).encode("utf-8")).hexdigest()


def normalize_target(target: Any, *, path: bool = False) -> Optional[str]:
    """Normalize an authoritative target without deriving it from a response."""
    if target is None:
        return None
    if not isinstance(target, str):
        return canonical_arguments(target)
    value = target.strip()
    if path and value:
        return os.path.normpath(value).replace("\\", "/")
    return value


def authoritative_target(operation: str, arguments: Any) -> Optional[str]:
    """Extract the server-side target conventionally exposed by a tool call.

    The operation remains a separate binding. Unknown tools simply have no
    target; their complete canonical argument digest still protects every
    argument. Browser responses are never consulted by this helper.
    """
    del operation  # Reserved for future tool-specific target resolvers.
    if not isinstance(arguments, dict):
        return None
    for key in _TARGET_KEYS:
        value = arguments.get(key)
        if value is not None and value != "":
            return normalize_target(value, path=key in _PATH_TARGET_KEYS)
    return None
