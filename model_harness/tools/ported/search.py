"""
Search tools ported from Kucatoo.

Plain synchronous functions registered via ``register_search_tools``.
All tools are strictly read-only — including ``detect_orphaned_code``,
which only reports and never cleans.

Deliberate simplification: Kucatoo's ``lsp_resolve_symbol`` /
``lsp_find_references`` depend on a language-server subsystem and are
NOT ported. They are replaced by the lean local tools
``find_definition`` (AST-based) and ``find_references`` (regex-based).
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
from pathlib import Path
from typing import Iterator, Optional

from model_harness.tools.ported import common
from model_harness.tools.registry import ToolRegistry

# Directories never searched.
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}

# Cap on files scanned per search so a huge tree cannot stall the tool.
_MAX_FILES_SCANNED = 1000


def _iter_files(base: Path, file_pattern: str) -> Iterator[Path]:
    """Yield files under ``base`` matching ``file_pattern`` (fnmatch on
    the filename), skipping VCS/dependency/cache directories."""
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for filename in sorted(filenames):
            if not fnmatch.fnmatch(filename, file_pattern):
                continue
            yield Path(dirpath) / filename
            scanned += 1
            if scanned >= _MAX_FILES_SCANNED:
                return


def _read_text_lines(path: Path) -> Optional[list[str]]:
    """Return the file's lines, or None for binary/unreadable files."""
    try:
        with open(path, "rb") as fh:
            if b"\0" in fh.read(1024):
                return None
        return path.read_text(
            encoding="utf-8", errors="ignore"
        ).splitlines()
    except OSError:
        return None


def _grep(
    regex: "re.Pattern[str]",
    base: Path,
    file_pattern: str,
    max_results: int,
) -> tuple[list[str], bool, int, bool]:
    """Search ``regex`` over files under ``base``.

    Returns (formatted ``relpath:lineno: line`` matches, truncated flag,
    number of files searched).
    """
    matches: list[str] = []
    files_searched = 0
    files_examined = 0
    truncated = False
    scan_capped = False
    for filepath in _iter_files(base, file_pattern):
        files_examined += 1
        lines = _read_text_lines(filepath)
        if lines is None:
            continue
        files_searched += 1
        rel = common.display_path(filepath)
        for lineno, line in enumerate(lines, 1):
            if regex.search(line):
                matches.append(f"{rel}:{lineno}: {line.rstrip()}")
                if len(matches) >= max_results:
                    truncated = True
                    return matches, truncated, files_searched, scan_capped
    scan_capped = files_examined >= _MAX_FILES_SCANNED
    return matches, truncated, files_searched, scan_capped


def register_search_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported search tools into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── grep_search ──────────────────────────────────────────────────
    @registry.register(
        name="grep_search",
        description=(
            "Search file contents with a regular expression. Use "
            "output_mode='files_with_matches' for broad discovery, then "
            "narrow path/file_pattern for contextual content. Single-file "
            "paths never search siblings. Content matches are capped at "
            "max_results and scan caps are reported explicitly."
        ),
        tags=["search", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def grep_search(
        pattern: str,
        path: str = ".",
        file_pattern: str = "*",
        max_results: int = 50,
        case_sensitive: bool = True,
        output_mode: str = "content",
    ) -> str:
        """Regex search over workspace files; use files_with_matches for discovery."""
        if not pattern:
            return "Error: 'pattern' must not be empty"
        if output_mode not in ("content", "files_with_matches"):
            return "Error: output_mode must be 'content' or 'files_with_matches'"
        try:
            regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        except re.error as exc:
            return f"Error: invalid regex pattern: {exc}"

        base = common.resolve_path(path, "grep_search")
        if not base.exists():
            return f"Error: path '{path}' not found"
        if base.is_file() and file_pattern == "*":
            file_pattern = base.name

        matches, truncated, files_searched, scan_capped = _grep(
            regex, base, file_pattern, max(1, max_results)
        )
        if not matches:
            return (
                f"No matches for /{pattern}/ in '{path}' "
                f"({files_searched} file(s) searched)."
            )
        if output_mode == "files_with_matches":
            unique = list(dict.fromkeys(
                match.split(":", 1)[0] for match in matches))
            out = [f"{len(unique)} file(s) with matches:"] + unique
        else:
            out = [
                f"{len(matches)} match(es) for /{pattern}/ in '{path}' "
                f"({files_searched} file(s) searched):"
            ] + matches
        if truncated:
            out.append(f"... (truncated at max_results={max_results})")
        if scan_capped:
            out.append(f"... (scan cap reached: {_MAX_FILES_SCANNED} files)")
        return common.truncate_output("\n".join(out))

    # ── find_definition ──────────────────────────────────────────────
    @registry.register(
        name="find_definition",
        description=(
            "Find where a symbol is defined in the workspace (lean local "
            "replacement for an LSP resolve-symbol call). Parses each "
            ".py file with ast and reports top-level/class 'def', "
            "'async def', 'class', and assignment targets matching the "
            "symbol as 'relpath:lineno: kind name'. Files that fail to "
            "parse fall back to a regex scan for def/class lines."
        ),
        tags=["search", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def find_definition(symbol: str, path: str = ".") -> str:
        """Locate definitions of ``symbol`` across workspace .py files."""
        if not symbol or not symbol.isidentifier():
            return f"Error: '{symbol}' is not a valid identifier"
        base = common.resolve_path(path, "find_definition")
        if not base.exists():
            return f"Error: path '{path}' not found"
        if base.is_file():
            base = base.parent

        fallback_re = re.compile(
            r"^\s*(?:async\s+)?(def|class)\s+" + re.escape(symbol) + r"\b"
        )
        hits: list[str] = []
        for filepath in _iter_files(base, "*.py"):
            lines = _read_text_lines(filepath)
            if lines is None:
                continue
            rel = common.display_path(filepath)
            source = "\n".join(lines)
            try:
                tree = ast.parse(source)
            except SyntaxError:
                # Fallback: regex scan of unparseable files.
                for lineno, line in enumerate(lines, 1):
                    m = fallback_re.match(line)
                    if m:
                        hits.append(f"{rel}:{lineno}: {m.group(1)} {symbol}")
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name == symbol:
                    hits.append(f"{rel}:{node.lineno}: class {symbol}")
                elif (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == symbol
                ):
                    kind = (
                        "async def"
                        if isinstance(node, ast.AsyncFunctionDef)
                        else "def"
                    )
                    hits.append(f"{rel}:{node.lineno}: {kind} {symbol}")
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = (
                        node.targets
                        if isinstance(node, ast.Assign)
                        else [node.target]
                    )
                    for tgt in targets:
                        if isinstance(tgt, ast.Name) and tgt.id == symbol:
                            hits.append(
                                f"{rel}:{node.lineno}: assignment {symbol}"
                            )

        if not hits:
            return f"No definition of '{symbol}' found under '{path}'."
        out = [f"{len(hits)} definition(s) of '{symbol}':"]
        out.extend(hits)
        return common.truncate_output("\n".join(out))

    # ── find_references ──────────────────────────────────────────────
    @registry.register(
        name="find_references",
        description=(
            "Find references to a symbol in the workspace (lean local "
            "replacement for an LSP find-references call). Word-boundary "
            "regex search across files matching file_pattern; reports all "
            "matches (including the definition line itself) as "
            "'relpath:lineno: line'."
        ),
        tags=["search", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def find_references(
        symbol: str,
        path: str = ".",
        file_pattern: str = "*.py",
        max_results: int = 50,
    ) -> str:
        """Word-boundary search for ``symbol`` across workspace files."""
        if not symbol:
            return "Error: 'symbol' must not be empty"
        base = common.resolve_path(path, "find_references")
        if not base.exists():
            return f"Error: path '{path}' not found"
        if base.is_file():
            base = base.parent

        regex = re.compile(r"\b" + re.escape(symbol) + r"\b")
        matches, truncated, files_searched, _scan_capped = _grep(
            regex, base, file_pattern, max(1, max_results)
        )
        if not matches:
            return (
                f"No references to '{symbol}' found under '{path}' "
                f"({files_searched} file(s) searched)."
            )
        out = [
            f"{len(matches)} reference(s) to '{symbol}' under '{path}':"
        ]
        out.extend(matches)
        if truncated:
            out.append(f"... (truncated at max_results={max_results})")
        return common.truncate_output("\n".join(out))

    # ── analyze_stacktrace ───────────────────────────────────────────
    @registry.register(
        name="analyze_stacktrace",
        description=(
            "Parse a stacktrace and extract code locations. Recognizes "
            "Python traceback frames ('File \"...\", line N, in func') "
            "and 'path:line[:col]' patterns, resolves relative paths "
            "against the workspace, and reports a deduplicated list with "
            "whether each file exists in the workspace."
        ),
        tags=["search", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def analyze_stacktrace(stacktrace_text: str, max_locations: int = 10) -> str:
        """Extract and resolve file/line locations from a stacktrace."""
        if not stacktrace_text.strip():
            return "Error: 'stacktrace_text' must not be empty"

        locations: list[dict] = []

        # Pattern 1: File "path", line XX, in func
        for m in re.finditer(
            r'File "([^"]+)",\s*line\s+(\d+)(?:,\s*in\s+([^\n]+))?',
            stacktrace_text,
        ):
            locations.append(
                {
                    "path": m.group(1).strip(),
                    "line": int(m.group(2)),
                    "context": m.group(3).strip() if m.group(3) else None,
                    "format": "python_traceback",
                }
            )

        # Pattern 2: path:line[:col]
        for m in re.finditer(
            r"([\w\./\\:-]+\.\w+):(\d+)(?::(\d+))?", stacktrace_text
        ):
            filepath = m.group(1).strip()
            line_num = int(m.group(2))
            if any(
                loc["path"] == filepath and loc["line"] == line_num
                for loc in locations
            ):
                continue
            locations.append(
                {
                    "path": filepath,
                    "line": line_num,
                    "context": None,
                    "format": "path:line[:col]",
                }
            )

        if not locations:
            return "No code locations found in the provided stacktrace."

        locations = locations[: max(1, max_locations)]
        workspace = common.get_workspace_root()

        found_count = 0
        out = [f"Extracted {len(locations)} code location(s):"]
        for i, loc in enumerate(locations, 1):
            raw = loc["path"]
            candidates = []
            if os.path.isabs(raw):
                candidates.append(Path(raw))
            candidates.append(workspace / raw)
            candidates.append(workspace / os.path.basename(raw))

            resolved: Optional[Path] = None
            for cand in candidates:
                try:
                    if cand.exists():
                        resolved = cand
                        break
                except OSError:
                    continue

            ctx = f" in {loc['context']}" if loc["context"] else ""
            out.append(f"{i}. {raw}:{loc['line']}{ctx} [{loc['format']}]")
            if resolved is not None:
                found_count += 1
                out.append(f"   exists: {common.display_path(resolved)}")
            else:
                out.append("   NOT found in workspace")

        missing = len(locations) - found_count
        out.append(
            f"Summary: {found_count} file(s) exist in workspace, "
            f"{missing} not found."
        )
        return "\n".join(out)

    # ── detect_orphaned_code ─────────────────────────────────────────
    @registry.register(
        name="detect_orphaned_code",
        description=(
            "Detect suspicious trailing fragments in a Python file — "
            "incomplete def/class blocks at EOF, syntax errors near the "
            "end, dangling indented code, unmatched brackets near EOF. "
            "Report-only: never modifies the file."
        ),
        tags=["search", "ported"],
        requires_confirmation=False,
        read_only=True,
    )
    def detect_orphaned_code(filepath: str) -> str:
        """Report orphaned code fragments at the end of a Python file."""
        if not filepath.endswith(".py"):
            return f"Error: not a Python file: '{filepath}' (only .py supported)"
        path = common.resolve_path(filepath, "detect_orphaned_code")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        try:
            code = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"Error: cannot read '{filepath}': {exc}"

        lines = code.split("\n")
        orphaned: list[dict] = []
        severity = "clean"

        # Check 1: incomplete block at EOF (def/class/if/... ending in ':')
        last_nonempty = None
        last_nonempty_idx = -1
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                last_nonempty = stripped
                last_nonempty_idx = i
        block_starters = (
            "def ", "class ", "if ", "elif ", "else:", "for ",
            "while ", "try:", "except", "finally:", "with ",
        )
        if (
            last_nonempty
            and last_nonempty.endswith(":")
            and any(last_nonempty.startswith(bs) for bs in block_starters)
        ):
            orphaned.append(
                {
                    "line_start": last_nonempty_idx + 1,
                    "line_end": len(lines),
                    "type": "incomplete_block",
                    "content": last_nonempty[:60],
                    "message": (
                        f"Incomplete block at end of file: "
                        f"'{last_nonempty[:40]}...'"
                    ),
                }
            )
            severity = "critical"

        # Check 2: syntax error near the end of the file
        try:
            ast.parse(code)
        except SyntaxError as exc:
            if exc.lineno and exc.lineno > len(lines) - 5:
                orphaned.append(
                    {
                        "line_start": exc.lineno,
                        "line_end": len(lines),
                        "type": "syntax_error_at_end",
                        "content": (
                            lines[exc.lineno - 1][:60]
                            if exc.lineno <= len(lines)
                            else ""
                        ),
                        "message": (
                            f"Syntax error near end of file "
                            f"(line {exc.lineno}): {exc.msg}"
                        ),
                    }
                )
                severity = "critical"

        # Check 3: dangling indentation at EOF (indented last line with no
        # block starter above it)
        if len(lines) >= 2:
            last_line = lines[-1].strip()
            if (
                lines[-1]
                and lines[-1][0] in " \t"
                and last_line
                and not last_line.startswith("#")
            ):
                found_block_starter = False
                for i in range(len(lines) - 2, max(-1, len(lines) - 10), -1):
                    stripped = lines[i].strip()
                    if stripped.endswith(":") and not stripped.startswith("#"):
                        found_block_starter = True
                        break
                    if lines[i] and lines[i][0] not in " \t":
                        break
                if not found_block_starter:
                    orphaned.append(
                        {
                            "line_start": len(lines),
                            "line_end": len(lines),
                            "type": "dangling_indentation",
                            "content": lines[-1][:60],
                            "message": (
                                "Dangling indented code at end of file "
                                "with no matching block"
                            ),
                        }
                    )
                    if severity == "clean":
                        severity = "warning"

        # Check 4: unmatched brackets near EOF
        open_brackets = {"(": ")", "[": "]", "{": "}"}
        close_brackets = set(")]}")
        bracket_stack: list[tuple[str, int]] = []
        for i, line in enumerate(lines):
            for char in line:
                if char in open_brackets:
                    bracket_stack.append((char, i + 1))
                elif char in close_brackets:
                    if (
                        bracket_stack
                        and open_brackets[bracket_stack[-1][0]] == char
                    ):
                        bracket_stack.pop()
        if bracket_stack:
            last_unmatched_line = max(pos for _, pos in bracket_stack)
            if last_unmatched_line > len(lines) - 3:
                bracket_types = [b for b, _ in bracket_stack]
                orphaned.append(
                    {
                        "line_start": last_unmatched_line,
                        "line_end": len(lines),
                        "type": "unmatched_brackets",
                        "content": f"Unmatched: {''.join(bracket_types)}",
                        "message": (
                            f"Unmatched brackets at end of file: "
                            f"{bracket_types}"
                        ),
                    }
                )
                if severity == "clean":
                    severity = "warning"

        rel = common.display_path(path)
        if not orphaned:
            return f"No orphaned code detected in '{rel}'."

        out = [
            f"Orphaned code detected in '{rel}' "
            f"(severity: {severity}, {len(orphaned)} section(s)):"
        ]
        for sec in orphaned:
            out.append(
                f"- [{sec['type']}] lines {sec['line_start']}-"
                f"{sec['line_end']}: {sec['message']}"
            )
            if sec["content"]:
                out.append(f"  preview: {sec['content']}")
        out.append(
            "Note: this tool is report-only and never modifies the file."
        )
        return "\n".join(out)
