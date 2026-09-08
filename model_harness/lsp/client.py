"""
JSON-RPC LSP client over stdio (ported from the Kucatoo reference app).

Implements `LspClient` — a thread-safe wrapper around a language server
subprocess speaking the LSP framing protocol (Content-Length headers +
JSON body). The client owns:

  * stdin/stdout/stderr pipes
  * a reader thread that parses framed messages and either dispatches
    them to a per-id `Future` (responses) or to a notification queue
    (server -> client notifications such as `textDocument/publishDiagnostics`)
  * a stderr drain thread (silently consumes server stderr to avoid
    blocking the pipe — last 200 lines retained for diagnostics)
  * a write lock so concurrent callers serialize their writes

Lifecycle:
  start()      -> spawn the subprocess + reader thread
  initialize() -> send `initialize` request, then `initialized` notification
  send_request / send_notification
  shutdown()   -> send `shutdown` request, then `exit` notification
  close()      -> graceful shutdown if needed; SIGKILL after timeout

Restart-on-crash (auto_restart=True): if the reader thread observes an
EOF/exit while `_running` is True, the client transitions to RESTARTING,
sleeps `min(30, 2**attempts)` seconds, then re-spawns. The caller's
pending requests fail fast with `LspClientCrashError`; subsequent calls
block briefly waiting for re-initialization.

Windows-specific:
  * CREATE_NO_WINDOW (0x08000000) added to creationflags so spawning
    a language server from a host process does not flash a console
    window.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from queue import Queue, Empty
from typing import Any, Callable, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class LspClientError(Exception):
    """Base class for LSP client errors."""


class LspClientNotStartedError(LspClientError):
    """Raised when a request is issued before `start()` succeeds."""


class LspClientCrashError(LspClientError):
    """Raised on pending requests when the server process exits."""


class LspClientResponseError(LspClientError):
    """Raised when the LSP server returns a JSON-RPC error response."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"LSP error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class LspClientTimeoutError(LspClientError):
    """Raised when send_request exceeds its timeout."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_CRLF = b"\r\n"


def _encode_message(payload: Dict[str, Any]) -> bytes:
    """Encode a JSON-RPC message with Content-Length framing."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _read_headers(stream) -> Optional[Dict[str, str]]:
    """Read CRLF-terminated headers from a binary stream until blank line.

    Returns None on EOF before any header is read.
    """
    headers: Dict[str, str] = {}
    saw_anything = False
    while True:
        line = stream.readline()
        if not line:
            return headers if saw_anything else None
        saw_anything = True
        if line in (b"\r\n", b"\n"):
            return headers
        try:
            text = line.decode("ascii", errors="replace").strip()
        except Exception:
            continue
        if ":" in text:
            k, v = text.split(":", 1)
            headers[k.strip().lower()] = v.strip()


def _windows_creationflags() -> int:
    """CREATE_NO_WINDOW on Windows; 0 elsewhere."""
    if sys.platform == "win32":
        return 0x08000000  # subprocess.CREATE_NO_WINDOW
    return 0


# ---------------------------------------------------------------------------
# LspClient
# ---------------------------------------------------------------------------


class LspClient:
    """Thread-safe JSON-RPC client wrapping a language-server subprocess.

    Args:
        server_name: human-readable label used in logs.
        command:     executable name or path (resolved via shutil.which
                     when relative).
        args:        list of command-line arguments.
        cwd:         working directory for the subprocess.
        env:         optional env dict (defaults to inherited os.environ).
        request_timeout: default seconds to wait on send_request.
        auto_restart:    if True, the reader thread re-spawns the process
                         on crash with exponential backoff capped at 30s.
        notification_handler: optional callback ``fn(method, params)``
                              invoked from the reader thread for each
                              server-issued notification.
    """

    # State machine
    STATE_INIT = "init"
    STATE_STARTING = "starting"
    STATE_READY = "ready"            # `initialize` responded; can take requests
    STATE_RESTARTING = "restarting"
    STATE_SHUTTING_DOWN = "shutting_down"
    STATE_STOPPED = "stopped"

    def __init__(
        self,
        server_name: str,
        command: str,
        args: Optional[List[str]] = None,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        request_timeout: float = 30.0,
        auto_restart: bool = True,
        notification_handler: Optional[Callable[[str, Any]], None] = None,
    ):
        self.server_name = server_name
        self.command = command
        self.args = list(args or [])
        self.cwd = cwd
        self.env = env
        self.request_timeout = float(request_timeout)
        self.auto_restart = bool(auto_restart)
        self._notification_handler = notification_handler

        self._proc: Optional[subprocess.Popen] = None
        self._next_id: int = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: Dict[int, Future] = {}
        self._pending_lock = threading.Lock()
        self._notif_queue: "Queue[Tuple[str, Any]]" = Queue()
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._stderr_tail: deque = deque(maxlen=200)
        self._state: str = self.STATE_INIT
        self._state_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._restart_attempts = 0
        # Counter incremented on each successful `start()` — used by the
        # reader thread to know if the process it owns is still current.
        self._spawn_id: int = 0
        # Initialize options remembered so auto_restart can replay them.
        self._init_root_uri: Optional[str] = None
        self._init_capabilities: Optional[Dict[str, Any]] = None
        self._init_extra: Dict[str, Any] = {}
        self._stop_requested = False

    # ----- introspection --------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    @property
    def is_ready(self) -> bool:
        return self._state == self.STATE_READY

    @property
    def stderr_tail(self) -> List[str]:
        return list(self._stderr_tail)

    # ----- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Spawn the language-server subprocess and reader threads.

        Idempotent — calling on a running client is a no-op.
        """
        with self._state_lock:
            if self._state in (self.STATE_STARTING, self.STATE_READY):
                return
            self._state = self.STATE_STARTING
            self._stop_requested = False

        cmd_path = self._resolve_command()
        full_cmd = [cmd_path] + self.args
        try:
            self._proc = subprocess.Popen(
                full_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                env=self.env,
                creationflags=_windows_creationflags(),
                bufsize=0,
            )
        except FileNotFoundError as exc:
            with self._state_lock:
                self._state = self.STATE_STOPPED
            raise LspClientError(
                f"[{self.server_name}] failed to spawn '{full_cmd[0]}': {exc}"
            ) from exc

        self._spawn_id += 1
        own_spawn = self._spawn_id

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            args=(own_spawn,),
            name=f"lsp-reader-{self.server_name}-{own_spawn}",
            daemon=True,
        )
        self._reader_thread.start()

        self._stderr_thread = threading.Thread(
            target=self._stderr_loop,
            args=(own_spawn,),
            name=f"lsp-stderr-{self.server_name}-{own_spawn}",
            daemon=True,
        )
        self._stderr_thread.start()

    def initialize(
        self,
        root_uri: Optional[str] = None,
        capabilities: Optional[Dict[str, Any]] = None,
        *,
        process_id: Optional[int] = None,
        workspace_folders: Optional[List[Dict[str, str]]] = None,
        initialization_options: Any = None,
        trace: str = "off",
    ) -> Dict[str, Any]:
        """Send `initialize` then `initialized` notification.

        Caches the parameters so auto_restart can re-initialize after a
        crash transparently.
        """
        if self._state == self.STATE_INIT:
            self.start()

        params: Dict[str, Any] = {
            "processId": process_id if process_id is not None else os.getpid(),
            "rootUri": root_uri,
            "capabilities": capabilities or {},
            "trace": trace,
        }
        if workspace_folders is not None:
            params["workspaceFolders"] = workspace_folders
        if initialization_options is not None:
            params["initializationOptions"] = initialization_options

        # Remember for replay on restart.
        self._init_root_uri = root_uri
        self._init_capabilities = capabilities or {}
        self._init_extra = {
            "process_id": process_id,
            "workspace_folders": workspace_folders,
            "initialization_options": initialization_options,
            "trace": trace,
        }

        result = self._send_request_raw("initialize", params)
        self._send_notification_raw("initialized", {})

        with self._state_lock:
            self._state = self.STATE_READY
            self._restart_attempts = 0
        self._ready_event.set()
        return result if isinstance(result, dict) else {}

    def shutdown(self) -> None:
        """Send `shutdown` request then `exit` notification + close pipes.

        Safe to call repeatedly.
        """
        with self._state_lock:
            if self._state in (self.STATE_STOPPED, self.STATE_SHUTTING_DOWN):
                return
            self._state = self.STATE_SHUTTING_DOWN
            self._stop_requested = True
            self._ready_event.clear()

        try:
            # Best-effort. Skip the request if the process is already gone.
            if self._proc and self._proc.poll() is None:
                try:
                    self._send_request_raw("shutdown", None, timeout=5.0)
                except Exception:
                    pass
                try:
                    self._send_notification_raw("exit", None)
                except Exception:
                    pass
        finally:
            self._terminate_proc()
            with self._state_lock:
                self._state = self.STATE_STOPPED

    def close(self) -> None:
        """Alias for shutdown()."""
        self.shutdown()

    # ----- public RPC -----------------------------------------------------

    def send_request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        """Send a JSON-RPC request and block for the response.

        Raises:
            LspClientNotStartedError, LspClientTimeoutError,
            LspClientResponseError, LspClientCrashError.
        """
        # If still starting up, briefly wait for ready. Initial calls
        # come from initialize() which uses _send_request_raw directly.
        if self._state in (self.STATE_INIT, self.STATE_STARTING,
                           self.STATE_RESTARTING):
            self._ready_event.wait(timeout=timeout or self.request_timeout)
        if self._state not in (
            self.STATE_READY, self.STATE_STARTING, self.STATE_RESTARTING,
            self.STATE_SHUTTING_DOWN,
        ):
            raise LspClientNotStartedError(
                f"[{self.server_name}] client state={self._state}"
            )
        return self._send_request_raw(method, params, timeout=timeout)

    def send_notification(self, method: str, params: Any = None) -> None:
        if self._state not in (
            self.STATE_READY, self.STATE_STARTING,
            self.STATE_SHUTTING_DOWN,
        ):
            raise LspClientNotStartedError(
                f"[{self.server_name}] client state={self._state}"
            )
        self._send_notification_raw(method, params)

    def drain_notifications(
        self, *, timeout: float = 0.0,
    ) -> List[Tuple[str, Any]]:
        """Pop all queued server-issued notifications.

        With ``timeout > 0``, waits up to ``timeout`` seconds for at
        least one notification to arrive; otherwise drains immediately.
        """
        out: List[Tuple[str, Any]] = []
        deadline = time.monotonic() + max(0.0, timeout)
        first = True
        while True:
            try:
                wait = max(0.0, deadline - time.monotonic()) if first else 0.0
                item = self._notif_queue.get(timeout=wait) if wait > 0 \
                    else self._notif_queue.get_nowait()
            except Empty:
                if first and not out:
                    return out
                return out
            out.append(item)
            first = False

    # ----- internals ------------------------------------------------------

    def _resolve_command(self) -> str:
        if os.path.isabs(self.command) and os.path.exists(self.command):
            return self.command
        resolved = shutil.which(self.command)
        if resolved is None:
            raise LspClientError(
                f"[{self.server_name}] command not found on PATH: "
                f"{self.command!r}"
            )
        return resolved

    def _next_request_id(self) -> int:
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
            return rid

    def _send_request_raw(
        self,
        method: str,
        params: Any,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        if self._proc is None or self._proc.stdin is None:
            raise LspClientNotStartedError(
                f"[{self.server_name}] subprocess not started"
            )
        rid = self._next_request_id()
        future: Future = Future()
        with self._pending_lock:
            self._pending[rid] = future

        msg: Dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": rid,
            "method": method,
        }
        if params is not None:
            msg["params"] = params

        try:
            self._write_message(msg)
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise LspClientError(
                f"[{self.server_name}] write failed for {method}: {exc}"
            ) from exc

        wait = timeout if timeout is not None else self.request_timeout
        try:
            return future.result(timeout=wait)
        except TimeoutError as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise LspClientTimeoutError(
                f"[{self.server_name}] request {method!r} timed out "
                f"after {wait}s"
            ) from exc

    def _send_notification_raw(self, method: str, params: Any) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise LspClientNotStartedError(
                f"[{self.server_name}] subprocess not started"
            )
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._write_message(msg)

    def _write_message(self, payload: Dict[str, Any]) -> None:
        encoded = _encode_message(payload)
        with self._write_lock:
            assert self._proc is not None and self._proc.stdin is not None
            self._proc.stdin.write(encoded)
            self._proc.stdin.flush()

    def _reader_loop(self, owning_spawn: int) -> None:
        """Parse framed messages from stdout until EOF or restart.

        Each iteration:
          1. Read headers; on EOF -> trip _handle_proc_exit and return.
          2. Read body of length Content-Length.
          3. Decode JSON.
          4. Dispatch:
               - response (has "id", no "method") -> resolve Future
               - request from server (has "id" + "method") -> ack with
                 a method-not-found error so the server isn't blocked
               - notification (no "id") -> push to queue + handler.
        """
        proc = self._proc
        assert proc is not None
        stdout = proc.stdout
        assert stdout is not None

        while True:
            try:
                headers = _read_headers(stdout)
            except Exception:
                headers = None
            if headers is None:
                break

            length_raw = headers.get("content-length")
            try:
                length = int(length_raw) if length_raw else 0
            except Exception:
                length = 0
            if length <= 0:
                # Malformed frame — skip.
                continue

            body = b""
            remaining = length
            while remaining > 0:
                chunk = stdout.read(remaining)
                if not chunk:
                    body = b""
                    break
                body += chunk
                remaining -= len(chunk)
            if not body:
                break

            try:
                msg = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                continue

            self._dispatch(msg)

        self._handle_proc_exit(owning_spawn)

    def _dispatch(self, msg: Dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        if "id" in msg and "method" not in msg:
            # Response.
            self._handle_response(msg)
            return
        if "id" in msg and "method" in msg:
            # Server-to-client request — we don't implement any. Reply
            # method-not-found so the server stays unblocked.
            try:
                self._write_message({
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {
                        "code": -32601,
                        "message": "method not found",
                    },
                })
            except Exception:
                pass
            return
        # Notification.
        method = msg.get("method")
        params = msg.get("params")
        if isinstance(method, str):
            try:
                self._notif_queue.put_nowait((method, params))
            except Exception:
                pass
            handler = self._notification_handler
            if handler is not None:
                try:
                    handler(method, params)
                except Exception:
                    pass

    def _handle_response(self, msg: Dict[str, Any]) -> None:
        rid = msg.get("id")
        if not isinstance(rid, int):
            return
        with self._pending_lock:
            fut = self._pending.pop(rid, None)
        if fut is None or fut.done():
            return
        if "error" in msg and msg["error"]:
            err = msg["error"] or {}
            fut.set_exception(LspClientResponseError(
                code=int(err.get("code", -32000)),
                message=str(err.get("message", "")),
                data=err.get("data"),
            ))
        else:
            fut.set_result(msg.get("result"))

    def _stderr_loop(self, owning_spawn: int) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            try:
                self._stderr_tail.append(
                    line.decode("utf-8", errors="replace").rstrip()
                )
            except Exception:
                pass

    def _handle_proc_exit(self, owning_spawn: int) -> None:
        # Fail any pending requests with a crash error.
        with self._pending_lock:
            pending = self._pending
            self._pending = {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(LspClientCrashError(
                    f"[{self.server_name}] server exited"
                ))

        if self._stop_requested or not self.auto_restart:
            with self._state_lock:
                if self._state != self.STATE_STOPPED:
                    self._state = self.STATE_STOPPED
            self._ready_event.clear()
            return

        # Only the most recent reader thread is allowed to drive a restart.
        if owning_spawn != self._spawn_id:
            return

        with self._state_lock:
            self._state = self.STATE_RESTARTING
            self._ready_event.clear()
            self._restart_attempts += 1
            backoff = min(30.0, 2.0 ** max(0, self._restart_attempts - 1))

        time.sleep(backoff)

        if self._stop_requested:
            with self._state_lock:
                self._state = self.STATE_STOPPED
            return

        try:
            # Spawn a fresh process.
            with self._state_lock:
                self._state = self.STATE_INIT
            self.start()
            # Replay initialize if we ever had one.
            if self._init_root_uri is not None or self._init_capabilities is not None:
                try:
                    self.initialize(
                        root_uri=self._init_root_uri,
                        capabilities=self._init_capabilities,
                        process_id=self._init_extra.get("process_id"),
                        workspace_folders=self._init_extra.get("workspace_folders"),
                        initialization_options=self._init_extra.get(
                            "initialization_options"
                        ),
                        trace=self._init_extra.get("trace", "off"),
                    )
                except Exception:
                    # Fall back to ready=False; further calls will block
                    # on _ready_event and may eventually time out.
                    pass
        except Exception:
            with self._state_lock:
                self._state = self.STATE_STOPPED
            self._ready_event.clear()

    def _terminate_proc(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        finally:
            for stream_name in ("stdin", "stdout", "stderr"):
                stream = getattr(proc, stream_name, None)
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass


__all__ = [
    "LspClient",
    "LspClientError",
    "LspClientNotStartedError",
    "LspClientCrashError",
    "LspClientResponseError",
    "LspClientTimeoutError",
]
