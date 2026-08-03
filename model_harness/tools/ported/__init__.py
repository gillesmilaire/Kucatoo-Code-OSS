"""
Ported tools — high-value agent tools adapted from the Kucatoo source app
into self-contained, stdlib-only Model Harness tools.

Modules:
  - ``fileops``    — file operations beyond the builtins (move/copy/delete/
    append/insert/replace, line-range reads, file tree, find, exists)
  - ``editing``    — code editing (unified-diff apply, line edit, range
    removal, content compare, file snapshots)
  - ``gitops``     — git operations (status/diff/log/branch read-only;
    add/commit/branch/snapshot/revert confirmation-gated)
  - ``execution``  — command/script/test execution + environment probes
  - ``validation`` — syntax/structure/quality checks + linter runners
  - ``search``     — regex grep, symbol definition/reference finders,
    stacktrace analysis, orphaned-code detection
  - ``envdetect``  — package-manager and tech-stack detection
  - ``imagegen``   — DashScope image generation/editing (qwen-image-*)
  - ``videogen``   — MiniMax-H3 video generation (web Video page entry
    point only; not an agent tool — renders take minutes)
  - ``lsp``        — language-server-backed definition/references/
    diagnostics (from ``model_harness.lsp``; graceful "Error:" strings
    when no server binary is installed)

All tools are plain synchronous functions; the ToolExecutor runs them in
its thread pool. Workspace safety goes through ``ported.common`` which
mirrors the ``builtin.py`` resolve/path-traversal pattern.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from model_harness.tools.ported import common
from model_harness.tools.ported.editing import register_editing_tools
from model_harness.tools.ported.envdetect import register_envdetect_tools
from model_harness.tools.ported.execution import register_execution_tools
from model_harness.tools.ported.fileops import register_fileops_tools
from model_harness.tools.ported.gitops import register_gitops_tools
from model_harness.tools.ported.imagegen import register_imagegen_tools
from model_harness.tools.ported.search import register_search_tools
from model_harness.tools.ported.validation import register_validation_tools
from model_harness.tools.registry import ToolRegistry

__all__ = ["common", "register_ported_tools"]


def register_ported_tools(
    registry: ToolRegistry,
    workspace_root: Optional[Path] = None,
) -> None:
    """Register all ported tools into the given registry.

    Args:
        registry: The ToolRegistry to register into.
        workspace_root: Optional workspace root for filesystem tools.
            When None, uses Path.cwd() dynamically at call time (same
            behavior as the builtins).
    """
    if workspace_root is not None:
        common.set_workspace_root(workspace_root)

    register_fileops_tools(registry)
    register_editing_tools(registry)
    register_gitops_tools(registry)
    register_execution_tools(registry)
    register_validation_tools(registry)
    register_search_tools(registry)
    register_envdetect_tools(registry)
    register_imagegen_tools(registry)

    # Imported lazily: model_harness.lsp.tools imports ported.common at
    # module level, so a top-level import here would be circular when
    # model_harness.lsp is the import entry point.
    from model_harness.lsp.tools import register_lsp_tools

    register_lsp_tools(registry)
