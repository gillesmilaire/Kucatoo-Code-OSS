"""
LSP bridge — JSON-RPC language-server client, per-workspace client
manager, and the ported ``lsp_*`` tools.

Stdlib-only. Importing this package spawns nothing; language-server
subprocesses start lazily on the first ``LspManager.get_client_for``
call. Server binaries are external (pylsp / typescript-language-server /
gopls) and configurable via ``HARNESS_LSP_*`` env vars — see
``model_harness.lsp.manager``.
"""

from __future__ import annotations

from .client import (
    LspClient,
    LspClientCrashError,
    LspClientError,
    LspClientNotStartedError,
    LspClientResponseError,
    LspClientTimeoutError,
)
from .manager import (
    LspManager,
    find_workspace_root,
    get_default_manager,
    language_for_path,
    reset_default_manager,
)
from .tools import register_lsp_tools

__all__ = [
    "LspClient",
    "LspClientError",
    "LspClientNotStartedError",
    "LspClientCrashError",
    "LspClientResponseError",
    "LspClientTimeoutError",
    "LspManager",
    "get_default_manager",
    "reset_default_manager",
    "language_for_path",
    "find_workspace_root",
    "register_lsp_tools",
]
