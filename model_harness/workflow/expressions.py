"""
Expression evaluation and template resolution for workflow steps.

Two concerns, both pure functions with no workflow state:

- :func:`resolve_template` — Jinja2-style ``{{ var }}`` rendering with a
  simple string-replacement fallback when Jinja2 is not installed.
- :func:`safe_eval` — a sandboxed expression evaluator that parses to an
  AST and honours only an allow-listed set of node types (no ``eval`` /
  ``exec``), used by CONDITION and TRANSFORM steps.

Extracted from ``executor.py``; behaviour is unchanged.
"""

import ast
import operator
from typing import Any


class _SafeEvalError(Exception):
    """Raised internally when an expression leaves the allow-listed AST set.

    Caught by :func:`safe_eval` so that disallowed expressions fall back to
    the literal string instead of being executed.
    """


# ---------------------------------------------------------------------- #
# Template Resolution
# ---------------------------------------------------------------------- #

def resolve_template(template: str, variables: dict) -> str:
    """Resolve a Jinja2-style template with context variables.

    Uses Jinja2 if available, otherwise falls back to simple replacement.
    """
    if not template:
        return ""

    try:
        from jinja2 import Template
        return Template(template).render(**variables)
    except ImportError:
        result = template
        for key, value in variables.items():
            result = result.replace("{{ " + key + " }}", str(value))
            result = result.replace("{{" + key + "}}", str(value))
        return result
    except Exception:
        return template


# ---------------------------------------------------------------------- #
# Safe expression evaluation (no eval/exec — AST-walked allow-list)
# ---------------------------------------------------------------------- #

# Binary/unary/comparison operators the evaluator permits.
_BINOPS = {
    ast.Add: operator.add, ast.Sub: operator.sub,
    ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_CMPOPS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
}
# Allow-listed builtin callables. Names not here are rejected.
_SAFE_FUNCS = {
    "len": len, "str": str, "int": int, "float": float,
    "bool": bool, "sum": sum, "abs": abs, "min": min, "max": max,
    "round": round,
}
# Allow-listed type constructors used as bare names (list(), dict(), ...).
_SAFE_NAMES = {
    "True": True, "False": False, "None": None,
    "list": list, "dict": dict, "tuple": tuple, "set": set, "str": str,
    "int": int, "float": float, "bool": bool,
}
# Allow-listed *read-only* methods, keyed by method name, then by the
# exact builtin type they may be called on. Exact-type matching (no
# subclasses) is what prevents ``''.__class__.__subclasses__()``-style
# escapes: dunders and unlisted methods are rejected, and a standalone
# ``ast.Attribute`` is never honoured as a value.
_SAFE_METHODS: dict[str, dict[type, Any]] = {
    "get": {dict: dict.get},
    "keys": {dict: dict.keys},
    "values": {dict: dict.values},
    "items": {dict: dict.items},
    "lower": {str: str.lower},
    "upper": {str: str.upper},
    "strip": {str: str.strip},
    "replace": {str: str.replace},
}


def safe_eval(expr: str, context: dict) -> Any:
    """Evaluate a Python expression without ``eval``/``exec``.

    The expression is parsed to an AST and only an allow-listed set of
    node types is honoured: literals, names, binary/unary/boolean ops,
    comparisons, indexing, ``if/else`` expressions, and a small set of
    builtin callables (``len``, ``str``, ``int``, ...). Attribute access
    and arbitrary calls are **forbidden**, which closes the classic
    sandbox-escape vectors (e.g. ``''.__class__.__mro__...``). Names are
    resolved against ``context`` first, then the safe-names table.
    """
    expr = (expr or "").strip()
    if not expr:
        return expr
    # Fast paths for bare booleans/numbers keep prior behaviour.
    low = expr.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return float(expr)
    except (ValueError, TypeError):
        pass

    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return expr
    try:
        return _eval_node(tree.body, context)
    except _SafeEvalError:
        # Unauthorised or unsupported expression — fall back to the
        # literal string rather than executing anything dangerous.
        return expr


def _eval_node(node: ast.AST, context: dict) -> Any:
    """Recursively evaluate an allow-listed AST node."""
    # Literals
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [_eval_node(e, context) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(e, context) for e in node.elts)
    if isinstance(node, ast.Set):
        return {_eval_node(e, context) for e in node.elts}
    if isinstance(node, ast.Dict):
        return {
            _eval_node(k, context): _eval_node(v, context)
            for k, v in zip(node.keys, node.values)
        }
    # Names — context wins, then the safe allow-list.
    if isinstance(node, ast.Name):
        if node.id in context:
            return context[node.id]
        if node.id in _SAFE_NAMES:
            return _SAFE_NAMES[node.id]
        raise _SafeEvalError(f"name '{node.id}' is not permitted")
    # Boolean / unary operators.
    if isinstance(node, ast.BoolOp):
        values = [_eval_node(v, context) for v in node.values]
        if isinstance(node.op, ast.And):
            result = True
            for v in values:
                if not v:
                    return v
                result = v
            return result
        if isinstance(node.op, ast.Or):
            for v in values:
                if v:
                    return v
            return values[-1]
    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, context)
        if isinstance(node.op, ast.Not):
            return not operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return +operand
        raise _SafeEvalError("unary op not permitted")
    # Binary arithmetic.
    if isinstance(node, ast.BinOp):
        op = _BINOPS.get(type(node.op))
        if op is None:
            raise _SafeEvalError("binary op not permitted")
        return op(
            _eval_node(node.left, context),
            _eval_node(node.right, context),
        )
    # Comparisons (supports chained: a < b < c).
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, context)
        for op, comparator in zip(node.ops, node.comparators):
            cmp = _CMPOPS.get(type(op))
            if cmp is None:
                raise _SafeEvalError("comparison op not permitted")
            right = _eval_node(comparator, context)
            if not cmp(left, right):
                return False
            left = right
        return True
    # Ternary if/else expression.
    if isinstance(node, ast.IfExp):
        if _eval_node(node.test, context):
            return _eval_node(node.body, context)
        return _eval_node(node.orelse, context)
    # Indexing / slicing.
    if isinstance(node, ast.Subscript):
        value = _eval_node(node.value, context)
        slice_node = node.slice
        if isinstance(slice_node, ast.Index):  # py<3.9 compatibility
            key = _eval_node(slice_node.value, context)
        else:
            key = _eval_node(slice_node, context)
        return value[key]
    # Allow-listed function calls only (e.g. len(x), str(x)).
    if isinstance(node, ast.Call):
        if node.keywords:
            raise _SafeEvalError("keyword arguments not supported")
        args = [_eval_node(a, context) for a in node.args]
        # Direct call of an allow-listed builtin name: len(x), str(x), ...
        if isinstance(node.func, ast.Name):
            fn = _SAFE_FUNCS.get(node.func.id)
            if fn is None:
                raise _SafeEvalError(
                    f"call to '{node.func.id}' is not permitted"
                )
            return fn(*args)
        # Method call on a value: e.g. ``ctx.get('k', '')`` or
        # ``s.lower()``. We resolve the receiver through the restricted
        # evaluator, then only dispatch to methods explicitly allow-listed
        # for the *exact* builtin type of the receiver. This keeps the
        # sandbox escape ``''.__class__.__subclasses__()`` blocked: dunder
        # names are never in the allow-list, and arbitrary attribute nodes
        # are never honoured as standalone expressions.
        if isinstance(node.func, ast.Attribute):
            receiver = _eval_node(node.func.value, context)
            method_name = node.func.attr
            bound = _SAFE_METHODS.get(method_name)
            if (
                bound is not None
                and type(receiver) in bound  # exact type match only
            ):
                return bound[type(receiver)](receiver, *args)
            raise _SafeEvalError(
                f"method '{method_name}' on "
                f"{type(receiver).__name__} is not permitted"
            )
        raise _SafeEvalError("call form not permitted")
    # Anything else (Attribute as a value, Lambda, comprehension, import,
    # ...) is forbidden. Standalone attribute access in particular is the
    # primary sandbox-escape vector and must remain blocked.
    raise _SafeEvalError(f"node type {type(node).__name__} not permitted")
