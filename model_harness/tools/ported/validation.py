"""
Validation tools ported from Kucatoo.

Plain synchronous functions registered via ``register_validation_tools``.
All tools are strictly read-only: syntax/quality checks compile in
memory, and linters run with caches disabled (mypy gets
``--no-incremental --cache-dir=<os.devnull>``).
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

_LINTERS = ("pyflakes", "flake8", "pylint", "mypy")


def register_validation_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported validation tools into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── validate_python_syntax ───────────────────────────────────────
    @registry.register(
        name="validate_python_syntax",
        description=(
            "Validate Python syntax without executing the code. Accepts "
            "either a workspace file (filepath) or an inline code string "
            "(code) — exactly one must be given. Reports 'Syntax OK' or "
            "the SyntaxError line/offset/message with the offending line."
        ),
        tags=["validation", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def validate_python_syntax(filepath: str = "", code: str = "") -> str:
        """Check Python syntax via ast.parse, in memory."""
        if bool(filepath) == bool(code):
            return "Error: provide exactly one of 'filepath' or 'code'"

        source_name = "<provided code>"
        if filepath:
            path = common.resolve_path(filepath, "validate_python_syntax")
            if not path.exists():
                return f"Error: File '{filepath}' not found"
            if not path.is_file():
                return f"Error: '{filepath}' is not a file"
            try:
                code = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return f"Error: cannot read '{filepath}': {exc}"
            source_name = common.display_path(path)

        try:
            ast.parse(code)
        except SyntaxError as exc:
            msg = exc.msg or str(exc)
            lines = code.split("\n")
            problem = (
                lines[exc.lineno - 1]
                if exc.lineno and exc.lineno <= len(lines)
                else None
            )
            suggestion = None
            lowered = msg.lower()
            if "eol while scanning string" in lowered:
                suggestion = "Check for unclosed quotes or missing closing quote"
            elif "unexpected eof" in lowered:
                suggestion = (
                    "Check for missing closing brackets, parentheses, "
                    "or incomplete statements"
                )
            elif "expected ':'" in msg:
                suggestion = "Add a colon after the function/class/if/for/while statement"
            elif "invalid syntax" in lowered:
                suggestion = "Check for missing colons after if/for/def/class, or invalid operators"
            elif "unindent" in lowered or "indent" in lowered:
                suggestion = "Fix indentation - use consistent spaces (4 spaces recommended)"

            out = [
                f"Syntax error in {source_name}:",
                f"  line {exc.lineno}, offset {exc.offset}: {msg}",
            ]
            if problem is not None:
                out.append(f"  offending line: {problem}")
            if suggestion:
                out.append(f"  suggestion: {suggestion}")
            return "\n".join(out)

        return f"Syntax OK: {source_name} ({len(code.splitlines())} lines)"

    # ── check_structure ──────────────────────────────────────────────
    @registry.register(
        name="check_structure",
        description=(
            "Show an AST outline of a Python file: top-level and nested "
            "classes/functions with line numbers and indentation. Also "
            "warns about structural anomalies (functions nested inside "
            "other functions, classes defined inside functions, duplicate "
            "def names at the same scope). Doubles as a file-outline tool."
        ),
        tags=["validation", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def check_structure(filepath: str) -> str:
        """Outline a Python file and flag structural anomalies."""
        if not filepath.endswith(".py"):
            return f"Error: not a Python file: '{filepath}' (only .py supported)"
        path = common.resolve_path(filepath, "check_structure")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"Error: cannot read '{filepath}': {exc}"

        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return (
                f"Error: cannot parse '{filepath}' (line {exc.lineno}: "
                f"{exc.msg}). Run validate_python_syntax for details."
            )

        outline: list[str] = []
        warnings: list[str] = []

        def visit(body, depth: int, func_parents: list[str]) -> None:
            seen: dict[str, int] = {}
            for node in body:
                if isinstance(node, ast.ClassDef):
                    kind = "class"
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    kind = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                else:
                    continue

                indent = "  " * depth
                outline.append(f"{indent}{kind} {node.name} (line {node.lineno})")

                # Duplicate names at the same scope level
                if node.name in seen:
                    warnings.append(
                        f"[high] line {node.lineno}: duplicate definition of "
                        f"'{node.name}' (first defined at line {seen[node.name]})"
                    )
                else:
                    seen[node.name] = node.lineno

                # Anomalies: defs/classes nested inside functions
                if func_parents:
                    parent = func_parents[-1]
                    if isinstance(node, ast.ClassDef):
                        warnings.append(
                            f"[high] line {node.lineno}: class '{node.name}' "
                            f"defined inside function '{parent}' (unusual; "
                            f"possible scoping issue)"
                        )
                    elif depth >= 1:
                        warnings.append(
                            f"[medium] line {node.lineno}: function '{node.name}' "
                            f"nested inside function '{parent}' (check whether "
                            f"this indentation is intentional)"
                        )

                is_func = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                visit(
                    node.body,
                    depth + 1,
                    func_parents + [node.name] if is_func else func_parents,
                )

        visit(tree.body, 0, [])

        rel = common.display_path(path)
        out = [f"Structure of {rel} ({len(source.splitlines())} lines):", ""]
        out.extend(outline or ["  (no top-level classes or functions)"])
        out.append("")
        if warnings:
            out.append(f"Warnings ({len(warnings)}):")
            out.extend(f"- {w}" for w in warnings)
        else:
            out.append("No structural anomalies detected.")
        return "\n".join(out)

    # ── validate_code_quality ────────────────────────────────────────
    @registry.register(
        name="validate_code_quality",
        description=(
            "Lightweight quality gate for a Python code string: compile "
            "check, mixed tabs/spaces indentation, lines over 120 chars, "
            "trailing whitespace, and TODO/FIXME count. Use before "
            "writing generated code to a file."
        ),
        tags=["validation", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def validate_code_quality(code: str, filepath: str = "") -> str:
        """Run lean heuristic quality checks on a code string."""
        if not code:
            return "Error: no code provided"
        source_name = filepath or "<provided code>"
        lines = code.split("\n")

        findings: list[str] = []

        # 1. Compile check
        try:
            compile(code, source_name, "exec")
        except SyntaxError as exc:
            problem = (
                lines[exc.lineno - 1].strip()
                if exc.lineno and exc.lineno <= len(lines)
                else ""
            )
            return (
                f"Quality check FAILED for {source_name}: syntax error at "
                f"line {exc.lineno}: {exc.msg}"
                + (f"\n  offending line: {problem}" if problem else "")
            )

        # 2. Mixed tabs/spaces in indentation
        mixed = []
        for i, line in enumerate(lines, 1):
            if not line or line.isspace():
                continue
            ws = line[: len(line) - len(line.lstrip())]
            if "\t" in ws and " " in ws:
                mixed.append(i)
        if mixed:
            preview = ", ".join(str(n) for n in mixed[:10])
            findings.append(
                f"mixed tabs and spaces in indentation on {len(mixed)} "
                f"line(s): {preview}"
            )

        # 3. Long lines (> 120 chars)
        long_lines = [i for i, line in enumerate(lines, 1) if len(line) > 120]
        if long_lines:
            preview = ", ".join(str(n) for n in long_lines[:10])
            findings.append(
                f"{len(long_lines)} line(s) exceed 120 characters: {preview}"
            )

        # 4. Trailing whitespace
        trailing = [i for i, line in enumerate(lines, 1) if line != line.rstrip()]
        if trailing:
            preview = ", ".join(str(n) for n in trailing[:10])
            findings.append(
                f"trailing whitespace on {len(trailing)} line(s): {preview}"
            )

        # 5. TODO/FIXME markers
        todos = [
            i
            for i, line in enumerate(lines, 1)
            if "TODO" in line or "FIXME" in line
        ]
        if todos:
            findings.append(f"{len(todos)} TODO/FIXME marker(s) present")

        if not findings:
            return f"Quality checks passed for {source_name} ({len(lines)} lines)."
        out = [f"Quality findings for {source_name} ({len(lines)} lines):"]
        out.extend(f"- {f}" for f in findings)
        return "\n".join(out)

    # ── run_linter ───────────────────────────────────────────────────
    @registry.register(
        name="run_linter",
        description=(
            "Run a static analysis tool (pyflakes, flake8, pylint, or "
            "mypy) on a workspace file or directory via 'python -m "
            "<tool>'. Read-only: mypy runs with --no-incremental and its "
            "cache redirected to os.devnull; the other linters write no "
            "caches. Returns the linter output or a graceful error when "
            "the tool is not installed."
        ),
        tags=["validation", "ported"],
        timeout_sec=90.0,
        requires_confirmation=False,
        read_only=True,
    )
    def run_linter(path: str = ".", tool: str = "pyflakes", max_files: int = 50) -> str:
        """Run one of pyflakes/flake8/pylint/mypy on a workspace path."""
        tool = tool.strip().lower()
        if tool not in _LINTERS:
            return (
                f"Error: unknown linter '{tool}'. "
                f"Supported: {', '.join(_LINTERS)}"
            )

        target = common.resolve_path(path, "run_linter")
        if not target.exists():
            return f"Error: path '{path}' not found"

        # Resolve the target into a concrete, capped file list so a huge
        # directory cannot blow up the run.
        truncated = False
        if target.is_dir():
            files = sorted(target.rglob("*.py"))
            if len(files) > max_files:
                files = files[:max_files]
                truncated = True
            if not files:
                return f"No Python files found under '{path}'."
            targets = [str(f) for f in files]
        else:
            targets = [str(target)]

        cmd = [sys.executable, "-m", tool]
        if tool == "flake8":
            cmd += ["--max-complexity=10", "--max-line-length=120"]
        elif tool == "mypy":
            # Read-only hygiene: never write a .mypy_cache into the workspace.
            cmd += ["--no-incremental", f"--cache-dir={os.devnull}"]
        cmd += targets

        output = common.run_subprocess(
            cmd, tool_name=f"run_linter({tool})", cwd=common.get_workspace_root(),
            timeout=80,
        )

        if "No module named" in output or "ModuleNotFoundError" in output:
            return (
                f"Error: {tool} is not installed "
                f"(install with: pip install {tool})"
            )

        header = f"$ python -m {tool} on {common.display_path(target)}"
        if target.is_dir():
            header += f" ({len(targets)} file(s)"
            header += ", capped at max_files" if truncated else ""
            header += ")"
        return header + "\n" + output
