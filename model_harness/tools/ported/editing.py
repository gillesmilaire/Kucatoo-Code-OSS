"""
Line-oriented editing tools ported from Kucatoo (llms/tools.py).

Lean ports of codegen_apply_diff (_apply_unified_diff), edit_file_line,
remove_duplicate_code (as remove_line_range), compare_file_content and
data_versioning_snapshot — minus Kucatoo's logging/telemetry/storage-
adapter/auto-repair machinery. The diff applier here is STRICTER than
Kucatoo's: context and removed lines must match the file exactly, and a
mismatch aborts with "Error: hunk failed at line N" without writing.

All tools are plain sync functions — the ToolExecutor runs them in its
thread pool. Failures are reported as strings starting with "Error:";
only common.resolve_path's PathTraversalError propagates.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from model_harness.tools.registry import ToolRegistry
from model_harness.tools.ported import common

_HUNK_RE = re.compile(r"@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


def _apply_unified_diff(
    orig_lines: list[str],
    unified_diff: str,
) -> Tuple[Optional[list[str]], Optional[str]]:
    """Apply a standard unified diff to ``orig_lines`` (no line endings).

    Returns (new_lines, None) on success or (None, "Error: ...") when a
    hunk does not apply cleanly. Verifies that context (' ') and removed
    ('-') lines match the original at the expected position — unlike
    Kucatoo's version, which skipped verification.
    """
    diff_lines = unified_diff.splitlines()

    # Collect hunks: list of (orig_start_0based, body_lines)
    hunks = []
    i = 0
    while i < len(diff_lines):
        line = diff_lines[i]
        if line.startswith("---") or line.startswith("+++"):
            i += 1
            continue
        m = _HUNK_RE.match(line)
        if m:
            orig_start = int(m.group(1)) - 1
            body = []
            i += 1
            while i < len(diff_lines) and not diff_lines[i].startswith("@@"):
                body.append(diff_lines[i])
                i += 1
            hunks.append((orig_start, body))
        else:
            i += 1

    if not hunks:
        return None, "Error: no hunks found in diff (expected '@@ -a,b +c,d @@' headers)"

    new_lines: list[str] = []
    orig_pos = 0  # 0-based cursor into orig_lines

    for hunk_idx, (orig_start, body) in enumerate(hunks, 1):
        # Copy unchanged lines before this hunk
        while orig_pos < orig_start and orig_pos < len(orig_lines):
            new_lines.append(orig_lines[orig_pos])
            orig_pos += 1

        for bline in body:
            line_no = orig_pos + 1  # 1-based, for error reporting
            if bline.startswith("\\"):
                continue  # "\ No newline at end of file" marker
            if bline.startswith("-"):
                if orig_pos >= len(orig_lines) or orig_lines[orig_pos] != bline[1:]:
                    return None, (
                        f"Error: hunk failed at line {line_no} "
                        f"(hunk {hunk_idx}: removed line does not match file)"
                    )
                orig_pos += 1  # removed: not copied to output
            elif bline.startswith("+"):
                new_lines.append(bline[1:])
            else:
                # Context line (' '-prefixed, or a bare line — LLMs often
                # drop the leading space on blank context lines)
                expected = bline[1:] if bline.startswith(" ") else bline
                if orig_pos >= len(orig_lines) or orig_lines[orig_pos] != expected:
                    return None, (
                        f"Error: hunk failed at line {line_no} "
                        f"(hunk {hunk_idx}: context line does not match file)"
                    )
                new_lines.append(orig_lines[orig_pos])
                orig_pos += 1

    # Copy remaining lines after the last hunk
    while orig_pos < len(orig_lines):
        new_lines.append(orig_lines[orig_pos])
        orig_pos += 1

    return new_lines, None


def register_editing_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported line-editing tools into ``registry``."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── apply_diff ───────────────────────────────────────────────────
    @registry.register(
        name="apply_diff",
        description=(
            "Apply a unified diff (standard '@@ -a,b +c,d @@' hunks with "
            "context/'-'/'+' lines; '---'/'+++' headers optional) to a "
            "workspace file. Hunks must apply cleanly — context lines are "
            "verified against the file; on mismatch nothing is written."
        ),
        tags=["editing", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def apply_diff(filepath: str, unified_diff: str) -> str:
        path = common.resolve_path(filepath, "apply_diff")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        original = path.read_text(encoding="utf-8", errors="replace")
        trailing_nl = original.endswith("\n")
        orig_lines = original.splitlines()

        new_lines, error = _apply_unified_diff(orig_lines, unified_diff)
        if error is not None:
            return error

        hunks_applied = len(_HUNK_RE.findall(unified_diff))
        new_text = "\n".join(new_lines) + ("\n" if trailing_nl else "")
        path.write_text(new_text, encoding="utf-8")
        return (
            f"Applied {hunks_applied} hunk(s) to "
            f"'{common.display_path(path)}' "
            f"({len(orig_lines)} -> {len(new_lines)} lines)"
        )

    # ── edit_file_line ───────────────────────────────────────────────
    @registry.register(
        name="edit_file_line",
        description=(
            "Replace exactly one 1-based line of a file with new content. "
            "Safer than full rewrites for small fixes. Shows the old line "
            "in the result."
        ),
        tags=["editing", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def edit_file_line(filepath: str, line_number: int, new_content: str) -> str:
        path = common.resolve_path(filepath, "edit_file_line")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"
        if line_number < 1:
            return "Error: line_number must be >= 1 (lines are 1-indexed)"

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        if line_number > len(lines):
            return (
                f"Error: line_number {line_number} out of range "
                f"(file has {len(lines)} lines)"
            )

        old_line = lines[line_number - 1].rstrip("\r\n")
        ending = "\n" if lines[line_number - 1].endswith("\n") else ""
        lines[line_number - 1] = new_content + ending
        path.write_text("".join(lines), encoding="utf-8")
        return (
            f"Line {line_number} of '{common.display_path(path)}' updated.\n"
            f"  old: {old_line!r}\n"
            f"  new: {new_content!r}"
        )

    # ── remove_line_range ────────────────────────────────────────────
    @registry.register(
        name="remove_line_range",
        description=(
            "Delete an inclusive 1-based line range from a file. "
            "Reports how many lines were removed and previews the first "
            "removed line."
        ),
        tags=["editing", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def remove_line_range(filepath: str, start_line: int, end_line: int) -> str:
        path = common.resolve_path(filepath, "remove_line_range")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        total = len(lines)
        if start_line < 1 or end_line > total or start_line > end_line:
            return (
                f"Error: invalid range {start_line}-{end_line} "
                f"(valid: 1 <= start <= end <= {total})"
            )

        removed = lines[start_line - 1:end_line]
        del lines[start_line - 1:end_line]
        path.write_text("".join(lines), encoding="utf-8")
        first = removed[0].rstrip("\r\n") if removed else ""
        return (
            f"Removed {len(removed)} line(s) ({start_line}-{end_line}) from "
            f"'{common.display_path(path)}' (now {len(lines)} lines). "
            f"First removed line: {first!r}"
        )

    # ── compare_file_content ─────────────────────────────────────────
    @registry.register(
        name="compare_file_content",
        description=(
            "Compare proposed content with the file on disk. Reports "
            "'identical' (no write needed) or 'differs' plus a small "
            "unified diff of the changes."
        ),
        tags=["editing", "ported"],
        read_only=True,
    )
    def compare_file_content(filepath: str, new_content: str) -> str:
        import difflib

        path = common.resolve_path(filepath, "compare_file_content")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        existing = path.read_text(encoding="utf-8", errors="replace")
        if existing == new_content:
            return (
                f"'{common.display_path(path)}' is IDENTICAL to the proposed "
                f"content ({len(existing.splitlines())} lines) — no write needed."
            )

        diff = list(difflib.unified_diff(
            existing.splitlines(),
            new_content.splitlines(),
            fromfile=f"a/{common.display_path(path)}",
            tofile=f"b/{common.display_path(path)}",
            lineterm="",
        ))
        shown = diff[:60]
        body = "\n".join(shown)
        if len(diff) > 60:
            body += f"\n... ({len(diff) - 60} more diff lines)"
        return (
            f"'{common.display_path(path)}' DIFFERS from the proposed content "
            f"(existing {len(existing.splitlines())} lines vs "
            f"{len(new_content.splitlines())} lines):\n{body}"
        )

    # ── snapshot_file ────────────────────────────────────────────────
    @registry.register(
        name="snapshot_file",
        description=(
            "Snapshot a file into the workspace's .versions/ directory "
            "with a timestamp suffix before making risky changes. "
            "Returns the snapshot path."
        ),
        tags=["editing", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def snapshot_file(filepath: str, note: str = "") -> str:
        path = common.resolve_path(filepath, "snapshot_file")
        if not path.exists():
            return f"Error: File '{filepath}' not found"
        if not path.is_file():
            return f"Error: '{filepath}' is not a file"

        ws = common.get_workspace_root()
        rel = path.relative_to(ws)
        flat = "__".join(rel.parts)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = ws / ".versions" / f"{flat}.{ts}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(path), str(dst))

        msg = f"Snapshot saved to '{common.display_path(dst)}'"
        if note:
            msg += f" (note: {note})"
        return msg
