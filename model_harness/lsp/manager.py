"""
Bootstrap manager for per-workspace LSP clients (ported from Kucatoo).

`LspManager` provides ``get_client_for(workspace_root, language)`` which
spawns and caches a language-server `LspClient` keyed by
``(abs(workspace_root), language)``. Subsequent calls with the same key
return the cached client and refresh its idle timer. Idle clients are
evicted when ``check_idle()`` runs (called opportunistically from
``get_client_for`` and explicitly from background sweeps).

Public API:

  LspManager
    .get_client_for(workspace_root, language) -> LspClient
    .release(workspace_root, language)
    .shutdown_all()
    .check_idle()

  language_for_path(path)        -> "python" | "typescript" | "go" | None
  find_workspace_root(file_path, language) -> Optional[str]
  get_default_manager()          -> process-wide LspManager singleton

Server commands per language are configurable via env vars:

  HARNESS_LSP_PYTHON_CMD   (default: "pylsp")
  HARNESS_LSP_PYTHON_ARGS  (default: "")
  HARNESS_LSP_TS_CMD       (default: "typescript-language-server")
  HARNESS_LSP_TS_ARGS      (default: "--stdio")
  HARNESS_LSP_GO_CMD       (default: "gopls")
  HARNESS_LSP_GO_ARGS      (default: "serve")
  HARNESS_LSP_IDLE_TIMEOUT (seconds, default 1800 = 30 min)

The manager is harmless to import — no subprocess spawns until
``get_client_for`` is actually called.
"""

from __future__ import annotations

import os
import shlex
import shutil
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from .client import LspClient, LspClientError


# ---------------------------------------------------------------------------
# Language detection + workspace root helpers
# ---------------------------------------------------------------------------


_EXT_TO_LANGUAGE: Dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "typescript",
    ".jsx": "typescript",
    ".mjs": "typescript",
    ".cjs": "typescript",
    ".go": "go",
}


def language_for_path(path: str) -> Optional[str]:
    """Resolve the LSP language id for ``path`` by extension."""
    if not path:
        return None
    _, ext = os.path.splitext(path)
    return _EXT_TO_LANGUAGE.get(ext.lower())


_WORKSPACE_MARKERS: Dict[str, Tuple[str, ...]] = {
    "python": (
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "requirements.txt",
        ".git",
    ),
    "typescript": (
        "tsconfig.json",
        "jsconfig.json",
        "package.json",
        ".git",
    ),
    "go": (
        "go.mod",
        ".git",
    ),
}


def find_workspace_root(file_path: str, language: str) -> Optional[str]:
    """Walk up from ``file_path`` looking for a marker for ``language``.

    Falls back to the file's directory if nothing matches before reaching
    the filesystem root. Returns an absolute path or None if file_path
    is empty.
    """
    if not file_path:
        return None
    abs_path = os.path.abspath(file_path)
    start_dir = abs_path if os.path.isdir(abs_path) else os.path.dirname(abs_path)
    markers = _WORKSPACE_MARKERS.get(language, ())
    cur = start_dir
    last = None
    while cur and cur != last:
        for m in markers:
            if os.path.exists(os.path.join(cur, m)):
                return cur
        last = cur
        cur = os.path.dirname(cur)
    return start_dir


# ---------------------------------------------------------------------------
# Server-spec resolution
# ---------------------------------------------------------------------------


# Env-var infix per language (typescript uses TS, not TYPESCRIPT).
_CMD_ENV_INFIX = {"python": "PYTHON", "typescript": "TS", "go": "GO"}


def _split_args(value: str) -> List[str]:
    if not value:
        return []
    try:
        return shlex.split(value, posix=(os.name != "nt"))
    except Exception:
        return value.split()


def _server_spec_for(language: str) -> Tuple[str, List[str]]:
    """Return ``(command, args)`` for ``language`` honoring env overrides."""
    if language == "python":
        cmd = os.environ.get("HARNESS_LSP_PYTHON_CMD", "pylsp")
        args = _split_args(os.environ.get("HARNESS_LSP_PYTHON_ARGS", ""))
        return cmd, args
    if language == "typescript":
        cmd = os.environ.get(
            "HARNESS_LSP_TS_CMD", "typescript-language-server",
        )
        args = _split_args(
            os.environ.get("HARNESS_LSP_TS_ARGS", "--stdio"),
        )
        return cmd, args
    if language == "go":
        cmd = os.environ.get("HARNESS_LSP_GO_CMD", "gopls")
        args = _split_args(os.environ.get("HARNESS_LSP_GO_ARGS", "serve"))
        return cmd, args
    raise LspClientError(f"unsupported LSP language: {language!r}")


# ---------------------------------------------------------------------------
# Capabilities baseline — minimal to satisfy mainstream servers
# ---------------------------------------------------------------------------


def _default_capabilities() -> Dict[str, Any]:
    return {
        "textDocument": {
            "synchronization": {
                "didOpen": True,
                "didClose": True,
            },
            "definition": {"linkSupport": False},
            "references": {},
            "publishDiagnostics": {"relatedInformation": False},
        },
        "workspace": {
            "workspaceFolders": True,
            "configuration": False,
        },
    }


# ---------------------------------------------------------------------------
# URI <-> path
# ---------------------------------------------------------------------------


def _path_to_uri(path: str) -> str:
    """Convert an absolute filesystem path to a `file://` URI.

    Cross-platform: handles Windows drive letters and backslashes.
    """
    abs_path = os.path.abspath(path)
    if os.name == "nt":
        # Replace backslashes; pathname2url handles drive letter mangling.
        from urllib.request import pathname2url
        return "file:///" + pathname2url(abs_path).lstrip("/")
    from urllib.request import pathname2url
    return "file://" + pathname2url(abs_path)


def _uri_to_path(uri: str) -> str:
    """Inverse of ``_path_to_uri``.

    Handles ``file:///c:/...`` (Windows) and ``file:///foo/bar`` (POSIX).
    Falls back to returning the URI unchanged if it's not a file:// URI.
    """
    if not uri:
        return ""
    if not uri.startswith("file:"):
        return uri
    parsed = urlparse(uri)
    p = unquote(parsed.path or "")
    if os.name == "nt":
        # Strip the leading slash before the drive letter ("/c:/foo" -> "c:/foo")
        if len(p) >= 3 and p[0] == "/" and p[2] == ":":
            p = p[1:]
        p = p.replace("/", os.sep)
    return os.path.normpath(p) if p else ""


# ---------------------------------------------------------------------------
# LspManager
# ---------------------------------------------------------------------------


class _Entry:
    __slots__ = ("client", "last_used", "language", "workspace_root")

    def __init__(self, client: LspClient, workspace_root: str, language: str):
        self.client = client
        self.workspace_root = workspace_root
        self.language = language
        self.last_used = time.monotonic()

    def touch(self) -> None:
        self.last_used = time.monotonic()


class LspManager:
    """Workspace-aware LSP client cache with idle eviction."""

    def __init__(
        self,
        *,
        idle_timeout: Optional[float] = None,
        request_timeout: float = 30.0,
        auto_restart: bool = True,
    ):
        if idle_timeout is None:
            try:
                idle_timeout = float(
                    os.environ.get("HARNESS_LSP_IDLE_TIMEOUT", "1800")
                )
            except Exception:
                idle_timeout = 1800.0
        self.idle_timeout = float(idle_timeout)
        self.request_timeout = float(request_timeout)
        self.auto_restart = bool(auto_restart)

        self._entries: Dict[Tuple[str, str], _Entry] = {}
        self._lock = threading.Lock()
        self._closed = False

    # ----- public API ----------------------------------------------------

    def get_client_for(
        self,
        workspace_root: str,
        language: str,
        *,
        capabilities: Optional[Dict[str, Any]] = None,
    ) -> LspClient:
        """Return a ready-to-use `LspClient` for the given workspace+language.

        Lazily spawns and initializes the server on the first call. The
        client is cached and shared across callers in this process.

        Raises:
            LspClientError when the server binary is missing or fails
            to start.
        """
        if not workspace_root:
            raise LspClientError("workspace_root is required")
        if self._closed:
            raise LspClientError("LspManager is closed")

        # Normalize the workspace key.
        ws_key = os.path.abspath(workspace_root)
        key = (ws_key, language)

        # Opportunistic idle sweep (non-blocking on others — best-effort).
        try:
            self.check_idle()
        except Exception:
            pass

        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                if entry.client.is_ready or entry.client.state in (
                    entry.client.STATE_STARTING,
                    entry.client.STATE_RESTARTING,
                ):
                    entry.touch()
                    return entry.client
                # Dead/stopped — drop and recreate below.
                try:
                    entry.client.shutdown()
                except Exception:
                    pass
                self._entries.pop(key, None)

            # Resolve binary up-front so we fail fast with a clear msg.
            cmd, args = _server_spec_for(language)
            resolved = shutil.which(cmd) if not (
                os.path.isabs(cmd) and os.path.exists(cmd)
            ) else cmd
            if resolved is None:
                raise LspClientError(
                    f"LSP server for {language!r} not on PATH: {cmd!r} — "
                    f"install it or override HARNESS_LSP_"
                    f"{_CMD_ENV_INFIX.get(language, language.upper())}_CMD"
                )

            client = LspClient(
                server_name=f"{language}-lsp",
                command=resolved,
                args=args,
                cwd=ws_key,
                request_timeout=self.request_timeout,
                auto_restart=self.auto_restart,
            )

        # Run start/initialize OUTSIDE the lock so we don't block other
        # workspaces during the handshake.
        try:
            client.start()
            client.initialize(
                root_uri=_path_to_uri(ws_key),
                capabilities=capabilities or _default_capabilities(),
                workspace_folders=[{
                    "uri": _path_to_uri(ws_key),
                    "name": os.path.basename(ws_key) or ws_key,
                }],
            )
        except Exception:
            try:
                client.shutdown()
            except Exception:
                pass
            raise

        with self._lock:
            # Another caller may have inserted in the meantime; prefer
            # the existing entry to keep cache stable.
            existing = self._entries.get(key)
            if existing is not None and existing.client.is_ready:
                try:
                    client.shutdown()
                except Exception:
                    pass
                existing.touch()
                return existing.client
            self._entries[key] = _Entry(client, ws_key, language)
            return client

    def release(self, workspace_root: str, language: str) -> None:
        """Drop and shutdown a single cached client (no-op if absent)."""
        ws_key = os.path.abspath(workspace_root)
        key = (ws_key, language)
        with self._lock:
            entry = self._entries.pop(key, None)
        if entry is not None:
            try:
                entry.client.shutdown()
            except Exception:
                pass

    def shutdown_all(self) -> None:
        """Shutdown every cached client. Marks the manager closed so
        further `get_client_for` calls raise.
        """
        with self._lock:
            self._closed = True
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            try:
                entry.client.shutdown()
            except Exception:
                pass

    def check_idle(self) -> List[Tuple[str, str]]:
        """Evict entries idle for >= ``idle_timeout``.

        Returns the list of keys evicted.
        """
        evicted: List[Tuple[str, str]] = []
        if self.idle_timeout <= 0:
            return evicted
        cutoff = time.monotonic() - self.idle_timeout
        to_drop: List[Tuple[Tuple[str, str], _Entry]] = []
        with self._lock:
            for key, entry in list(self._entries.items()):
                if entry.last_used < cutoff:
                    to_drop.append((key, entry))
                    self._entries.pop(key, None)
        for key, entry in to_drop:
            evicted.append(key)
            try:
                entry.client.shutdown()
            except Exception:
                pass
        return evicted

    # ----- introspection -------------------------------------------------

    def cached_keys(self) -> List[Tuple[str, str]]:
        with self._lock:
            return list(self._entries.keys())

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


# ---------------------------------------------------------------------------
# Process-wide singleton
# ---------------------------------------------------------------------------


_default_manager: Optional[LspManager] = None
_default_manager_lock = threading.Lock()


def get_default_manager() -> LspManager:
    """Return the process-wide LspManager, creating it on first call."""
    global _default_manager
    with _default_manager_lock:
        if _default_manager is None:
            _default_manager = LspManager()
        return _default_manager


def reset_default_manager() -> None:
    """Test helper — shut down + drop the singleton."""
    global _default_manager
    with _default_manager_lock:
        if _default_manager is not None:
            try:
                _default_manager.shutdown_all()
            except Exception:
                pass
        _default_manager = None


__all__ = [
    "LspManager",
    "get_default_manager",
    "reset_default_manager",
    "language_for_path",
    "find_workspace_root",
    "_path_to_uri",
    "_uri_to_path",
]
