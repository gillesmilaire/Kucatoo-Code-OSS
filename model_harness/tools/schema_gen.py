"""
Schema Generator — auto-generates JSON Schema from Python function signatures.

Supports:
  - Basic types: str, int, float, bool
  - Optional[X] → nullable
  - list[X] → array with items
  - dict[str, X] → object with additionalProperties
  - Default values from parameter defaults
  - Union types
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, Union, get_args, get_origin, get_type_hints

from model_harness.tools.dtos import ToolSpec


def generate_tool_spec(
    func: Callable,
    name: str,
    description: str,
) -> ToolSpec:
    """Generate a ToolSpec from a function's signature and type hints.

    Args:
        func: The Python function to analyze.
        name: Tool name (typically func.__name__).
        description: Tool description (typically func docstring).

    Returns:
        A populated ToolSpec with JSON Schema parameters.
    """
    sig = inspect.signature(func)

    # Use get_type_hints to resolve string annotations (from __future__ import annotations)
    try:
        hints = get_type_hints(func)
    except Exception:
        hints = {}

    parameters: dict[str, dict] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        # Resolve annotation via get_type_hints (handles string annotations)
        annotation = hints.get(param_name, inspect.Parameter.empty)
        param_schema = _type_to_schema(annotation, param_name)
        parameters[param_name] = param_schema

        if param.default is inspect.Parameter.empty:
            required.append(param_name)
        else:
            # Store default value
            default_val = param.default
            if isinstance(default_val, type):
                parameters[param_name]["default"] = None
            else:
                parameters[param_name]["default"] = default_val

    return ToolSpec(
        name=name,
        description=description,
        parameters=parameters,
        required=required,
    )


def _type_to_schema(annotation: Any, name: str = "") -> dict:
    """Map a Python type annotation to a JSON Schema dict.

    Args:
        annotation: The type annotation (may be None if no annotation).
        name: Parameter name (for error messages, unused in output).

    Returns:
        A JSON Schema fragment dict.
    """
    # No annotation → default to string
    if annotation is inspect.Parameter.empty or annotation is None:
        return {"type": "string"}

    type_map: dict[type, dict] = {
        str: {"type": "string"},
        int: {"type": "integer"},
        float: {"type": "number"},
        bool: {"type": "boolean"},
        type(None): {"type": "null"},
    }

    # Direct type match
    if annotation in type_map:
        return dict(type_map[annotation])

    origin = get_origin(annotation)

    # Handle Optional[X] → Union[X, None]
    if origin is Union:
        args = get_args(annotation)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            base = _type_to_schema(non_none[0], name)
            base["nullable"] = True
            return base
        # Union of multiple non-None types
        return {
            "oneOf": [
                _type_to_schema(a, name) for a in non_none
            ]
        }

    # Handle list[X]
    if origin is list:
        args = get_args(annotation)
        item_type = args[0] if args else str
        return {
            "type": "array",
            "items": _type_to_schema(item_type, name),
        }

    # Handle dict[str, X]
    if origin is dict:
        args = get_args(annotation)
        value_type = args[1] if len(args) >= 2 else str
        return {
            "type": "object",
            "additionalProperties": _type_to_schema(value_type, name),
        }

    # Handle tuple
    if origin is tuple:
        args = get_args(annotation)
        if args:
            return {
                "type": "array",
                "items": _type_to_schema(args[0], name),
            }
        return {"type": "array", "items": {"type": "string"}}

    # Fallback: treat as string
    return {"type": "string"}
