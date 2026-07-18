"""
Ported git tools (from Kucatoo ``llms/tools.py``).

Kucatoo only shipped snapshot helpers (``repo_git_snapshot``,
``repo_revert_snapshot``, ``repo_list_snapshots``); the read/branch/stage
tools here are thin, standard ``git`` subprocess wrappers written fresh
for Model Harness. The committer-identity handling (per-command ``-c``
flags so repos without git config still commit) is carried over from
Kucatoo's ``repo_git_snapshot``.

All tools are plain sync functions; the ToolExecutor runs them in a
thread pool. All git commands run with ``cwd=common.get_workspace_root()``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Sequence

from model_harness.tools.registry import ToolRegistry
from model_harness.tools.ported import common

# Per-command committer identity so commits work in repos without
# user.name/user.email configured (ported from Kucatoo's snapshot tool).
_COMMIT_IDENTITY_ARGS = [
    "-c", "user.name=Model Harness",
    "-c", "user.email=harness@localhost",
]

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _git(args: Sequence[str], tool_name: str, timeout: int = 30) -> str:
    """Run a git command in the workspace and return combined output."""
    return common.run_subprocess(
        ["git", *args],
        tool_name=tool_name,
        cwd=common.get_workspace_root(),
        timeout=timeout,
    )


def _is_git_repo() -> bool:
    out = _git(["rev-parse", "--is-inside-work-tree"], "git_status", timeout=10)
    return out.strip() == "true"


def _repo_pathspec(filepath: str, tool_name: str) -> str:
    """Resolve ``filepath`` in the workspace and return a repo-relative path."""
    resolved = common.resolve_path(filepath, tool_name)
    return common.display_path(resolved)


def register_gitops_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register the ported git tools into the given registry."""
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    # ── git_status ──────────────────────────────────────────────────
    @registry.register(
        name="git_status",
        description=(
            "Show the working tree status of the workspace git repository, "
            "with the current branch. Use short=True for a compact listing."
        ),
        tags=["git", "ported"],
        read_only=True,
    )
    def git_status(short: bool = True) -> str:
        """Show git status and the current branch."""
        if not _is_git_repo():
            return "Error: not a git repository"
        branch = _git(["branch", "--show-current"], "git_status").strip() or "(detached HEAD)"
        args = ["status", "--short"] if short else ["status"]
        body = _git(args, "git_status")
        if short and body == "(no output)":
            body = "working tree clean"
        return f"On branch {branch}\n{body}"

    # ── git_diff ────────────────────────────────────────────────────
    @registry.register(
        name="git_diff",
        description=(
            "Show uncommitted changes (git diff). Set staged=True for staged "
            "changes, and optionally limit to a single file."
        ),
        tags=["git", "ported"],
        read_only=True,
    )
    def git_diff(filepath: str = "", staged: bool = False, max_lines: int = 400) -> str:
        """Show a git diff, optionally staged and/or path-limited."""
        if not _is_git_repo():
            return "Error: not a git repository"
        args = ["diff"]
        if staged:
            args.append("--staged")
        if filepath:
            args += ["--", _repo_pathspec(filepath, "git_diff")]
        out = _git(args, "git_diff")
        lines = out.splitlines()
        if len(lines) > max_lines:
            out = "\n".join(lines[:max_lines])
            out += f"\n... (diff truncated, {len(lines) - max_lines} more lines)"
        return out

    # ── git_log ─────────────────────────────────────────────────────
    @registry.register(
        name="git_log",
        description=(
            "Show recent commit history. oneline=True gives one line per "
            "commit; otherwise includes per-commit file stats. Optionally "
            "limit history to a single file."
        ),
        tags=["git", "ported"],
        read_only=True,
    )
    def git_log(limit: int = 10, oneline: bool = True, filepath: str = "") -> str:
        """Show recent git log entries."""
        if not _is_git_repo():
            return "Error: not a git repository"
        limit = max(1, min(limit, 100))
        args = ["log", "-n", str(limit)]
        args.append("--oneline" if oneline else "--stat")
        if filepath:
            args += ["--", _repo_pathspec(filepath, "git_log")]
        return _git(args, "git_log")

    # ── git_branch ──────────────────────────────────────────────────
    @registry.register(
        name="git_branch",
        description=(
            "List local branches (current one marked with *). "
            "Set show_all=True to include remote-tracking branches. "
            "List only — use git_create_branch to create one."
        ),
        tags=["git", "ported"],
        read_only=True,
    )
    def git_branch(show_all: bool = False) -> str:
        """List git branches."""
        if not _is_git_repo():
            return "Error: not a git repository"
        args = ["branch", "-a"] if show_all else ["branch"]
        return _git(args, "git_branch")

    # ── git_add ─────────────────────────────────────────────────────
    @registry.register(
        name="git_add",
        description=(
            "Stage files for the next commit (git add). Paths must be "
            "inside the workspace."
        ),
        tags=["git", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def git_add(paths: list[str]) -> str:
        """Stage the given workspace paths."""
        if not paths:
            return "Error: no paths given"
        # Resolve first: path traversal must raise even outside a repo.
        pathspecs = [_repo_pathspec(p, "git_add") for p in paths]
        if not _is_git_repo():
            return "Error: not a git repository"
        out = _git(["add", "--", *pathspecs], "git_add")
        if "[exit code" in out:
            return out
        return f"Staged {len(pathspecs)} path(s): {', '.join(pathspecs)}"

    # ── git_commit ──────────────────────────────────────────────────
    @registry.register(
        name="git_commit",
        description=(
            "Commit staged changes with the given message. A fallback "
            "committer identity is supplied so repos without git config "
            "still commit."
        ),
        tags=["git", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def git_commit(message: str) -> str:
        """Commit staged changes."""
        if not _is_git_repo():
            return "Error: not a git repository"
        if not message.strip():
            return "Error: empty commit message"
        return _git(
            [*_COMMIT_IDENTITY_ARGS, "commit", "-m", message, "--no-gpg-sign"],
            "git_commit",
            timeout=60,
        )

    # ── git_create_branch ───────────────────────────────────────────
    @registry.register(
        name="git_create_branch",
        description=(
            "Create a new branch. With checkout=True (default) also switch "
            "to it (git checkout -b)."
        ),
        tags=["git", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def git_create_branch(branch_name: str, checkout: bool = True) -> str:
        """Create (and optionally check out) a new branch."""
        if not _is_git_repo():
            return "Error: not a git repository"
        if not branch_name or any(c.isspace() for c in branch_name) or ".." in branch_name or branch_name.startswith("-"):
            return f"Error: invalid branch name: {branch_name!r}"
        args = ["checkout", "-b", branch_name] if checkout else ["branch", branch_name]
        out = _git(args, "git_create_branch")
        if "[exit code" in out:
            return out
        verb = "Created and switched to" if checkout else "Created"
        return f"{verb} branch '{branch_name}'"

    # ── git_snapshot ────────────────────────────────────────────────
    @registry.register(
        name="git_snapshot",
        description=(
            "Take a snapshot of the whole workspace: initializes a git "
            "repo if needed, stages everything (git add -A) and commits. "
            "Returns the commit SHA for use with git_revert_snapshot."
        ),
        tags=["git", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def git_snapshot(message: str = "checkpoint") -> str:
        """Stage everything and commit; return the snapshot SHA."""
        root = common.get_workspace_root()
        if not _is_git_repo():
            init_out = common.run_subprocess(
                ["git", "init"], tool_name="git_snapshot", cwd=root, timeout=10
            )
            if "[exit code" in init_out:
                return f"Error: git init failed:\n{init_out}"
        add_out = _git(["add", "-A"], "git_snapshot", timeout=30)
        if "[exit code" in add_out:
            return f"Error: git add failed:\n{add_out}"
        commit_out = _git(
            [*_COMMIT_IDENTITY_ARGS, "commit", "-m", message, "--no-gpg-sign"],
            "git_snapshot",
            timeout=60,
        )
        head = _git(["rev-parse", "HEAD"], "git_snapshot", timeout=10).strip()
        if "nothing to commit" in commit_out.lower():
            return f"No changes to snapshot. Current HEAD: {head}"
        if "[exit code" in commit_out:
            return f"Error: commit failed:\n{commit_out}"
        return f"Snapshot created: {head}\n{commit_out}"

    # ── git_revert_snapshot ─────────────────────────────────────────
    @registry.register(
        name="git_revert_snapshot",
        description=(
            "Hard-reset the workspace to a previous snapshot commit "
            "(git reset --hard <sha>). Uncommitted changes are discarded."
        ),
        tags=["git", "ported"],
        read_only=False,
        requires_confirmation=True,
    )
    def git_revert_snapshot(sha: str) -> str:
        """Reset --hard to the given commit SHA."""
        if not _is_git_repo():
            return "Error: not a git repository"
        if not _SHA_RE.match(sha):
            return f"Error: invalid commit SHA: {sha!r} (expected 7-40 hex chars)"
        out = _git(["reset", "--hard", sha], "git_revert_snapshot", timeout=30)
        if "[exit code" in out:
            return out
        return f"Reverted to {sha}\n{out}"
