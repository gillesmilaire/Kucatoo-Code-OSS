"""
Schema Generator — converts Python function signatures into JSON Schema.

This module introspects a function's type hints and docstring to produce
a ToolSpec with valid JSON Schema ``parameters`` and ``required`` lists.

Supported type annotations:
  - Primitive types: str, int, float, bool, None
  - Optional[X] (Union[X, None])
  - list / list[X]
  - dict / dict[str, X]
  - Union[A, B, ...]  → oneOf
  - Functions without annotations default to string
"""

from __future__ import annotations

import inspect
import re
from typing import Any, Union, get_args, get_origin

from model_harness.tools.dtos import ToolSpec


# ================================================================
# Primitive type mapping
# ================================================================

_PY_TO_JSON: dict[type, dict] = {
    str: {"type": "string"},
    int: {"type": "integer"},
    float: {"type": "number"},
    bool: {"type": "boolean"},
    type(None): {"type": "null"},
    dict: {"type": "object"},
    list: {"type": "array", "items": {"type": "string"}},
}


def _type_to_schema(annotation: Any, name: str = "") -> dict:
    """Map a single Python type annotation to a JSON Schema fragment.

    Args:
        annotation: The type annotation (e.g. ``str``, ``Optional[int]``).
        name: Parameter name (for error messages only).

    Returns:
        A JSON Schema dict, e.g. ``{"type": "string"}``.
    """
    # No annotation → default to string
    if annotation is inspect.Parameter.empty or annotation is None:
        return {"type": "string"}

    # Plain primitive types
    if annotation in _PY_TO_JSON:
        return dict(_PY_TO_JSON[annotation])

    origin = get_origin(annotation)
    args = get_args(annotation)

    # Handle Optional[X] = Union[X, None]
    if origin is Union:
        non_none = [a for a in args if a is not type(None)]
        # Optional[X] → nullable X
        if len(non_none) == 1 and len(args) == 2:
            base = _type_to_schema(non_none[0], name)
            base["nullable"] = True
            return base
        # Union[A, B, ...] → oneOf
        return {
            "oneOf": [_type_to_schema(a, name) for a in args if a is not type(None)]
        }

    # list or typing.List
    if origin in (list,):
        item_type = args[0] if args else str
        return {
            "type": "array",
            "items": _type_to_schema(item_type, name),
        }

    # dict or typing.Dict
    if origin in (dict,):
        value_type = args[1] if len(args) >= 2 else str
        return {
            "type": "object",
            "additionalProperties": _type_to_schema(value_type, name),
        }

    # Fallback: treat unknown annotations as string
    return {"type": "string"}


# ================================================================
# Docstring extraction
# ================================================================

def _extract_param_descriptions(docstring: str | None) -> dict[str, str]:
    """Parse Google/NumPy-style ``Args:`` or ``:param X:`` sections.

    Returns:
        Dict of ``parameter_name → description``.
    """
    if not docstring:
        return {}

    descriptions: dict[str, str] = {}

    # Google style:  Args:\n    name: description
    google_match = re.search(
        r"(?:Args|Arguments|Parameters):\s*\n((?:.+\n?)*?)(?:\n\s*\n|\Z)",
        docstring,
        re.IGNORECASE,
    )
    if google_match:
        body = google_match.group(1)
        for line in body.strip().splitlines():
            m = re.match(r"\s*(\w+)\s*(?:\([^)]*\))?\s*:\s*(.*)", line)
            if m:
                descriptions[m.group(1)] = m.group(2).strip()
        if descriptions:
            return descriptions

    # Sphinx style: :param name: description
    for m in re.finditer(r":param\s+(\w+)\s*:\s*(.+)", docstring):
        descriptions[m.group(1)] = m.group(2).strip()

    return descriptions


# ================================================================
# Public API
# ================================================================

def generate_tool_spec(
    func: Any,
    name: str,
    description: str,
) -> ToolSpec:
    """Introspect a Python function and produce a ToolSpec.

    Args:
        func: The callable to introspect.
        name: Override name (defaults to ``func.__name__``).
        description: Override description (defaults to docstring first line).

    Returns:
        A fully populated ToolSpec with JSON Schema parameters.
    """
    sig = inspect.signature(func)
    param_docs = _extract_param_descriptions(func.__doc__)
    properties: dict[str, dict] = {}
    required: list[str] = []

    for pname, param in sig.parameters.items():
        schema = _type_to_schema(param.annotation, pname)

        # Enrich with docstring description
        if pname in param_docs:
            schema["description"] = param_docs[pname]

        # Required vs optional
        if param.default is inspect.Parameter.empty:
            required.append(pname)
        else:
            # Add default to schema (only for JSON-serializable defaults)
            default_val = param.default
            if isinstance(default_val, (str, int, float, bool, type(None))):
                schema["default"] = default_val
            else:
                schema["default"] = None

        properties[pname] = schema

    return ToolSpec(
        name=name,
        description=description,
        parameters=properties,
        required=required,
    )
