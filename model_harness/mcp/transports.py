"""
MCP stdio transport — newline-delimited JSON-RPC 2.0 over subprocess pipes.

Follows the proven in-repo patterns of :mod:`model_harness.lsp.client`
(the pylsp JSON-RPC client), adapted to MCP's stdio framing: one JSON
message per line instead of Content-Length headers. The transport owns:

  * stdin/stdout/stderr pipes of the spawned server process
  * a reader thread that parses newline-delimited messages and dispatches
    responses to per-id ``Future`` objects (server notifications are
    dropped — the harness client has no use for them yet)
  * a stderr drain thread (silently consumes server stderr to avoid
    blocking the pipe — last 200 lines retained for diagnostics)
  * a write lock so concurrent callers serialize their writes

Lifecycle:
  start()  -> spawn the subprocess + reader/stderr threads
  send_request / send_notification
  close()  -> close stdin, terminate, SIGKILL after timeout

There is deliberately NO auto-restart: the harness convention for
external services is fail-open (see model_harness/skilldag), so a dead
server surfaces as MCPCrashError and the bridge layer degrades
gracefully instead of masking the failure.

SSE/HTTP transports are intentionally not implemented yet — stdio is the
priority transport for local skill/domain satellites (MCP-Arc.md). The
client/bridge accept any object with this transport's interface, so a
future SSE transport drops in without touching callers.

Windows-specific:
  * CREATE_NO_WINDOW (0x08000000) added to creationflags so spawning
    an MCP server from a host process does not flash a console window.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections import deque
from concurrent.futures import Future
from typing import Any, Dict, List, Optional

from model_harness.mcp.protocol import (
    MCPConnectionError,
    MCPCrashError,
    MCPNotConnectedError,
    MCPResponseError,
    MCPTimeoutError,
    make_notification,
    make_request,
)


def _windows_creationflags() -> int:
    """CREATE_NO_WINDOW on Windows; 0 elsewhere."""
    if sys.platform == "win32":
        return 0x08000000  # subprocess.CREATE_NO_WINDOW
    return 0


class StdioTransport:
    """Thread-safe JSON-RPC transport wrapping an MCP server subprocess.

    Args:
        server_name: human-readable label used in logs/errors.
        command:     executable name or path (resolved via shutil.which
                     when relative).
        args:        list of command-line arguments.
        env:         optional extra environment variables, merged over
                     the inherited ``os.environ`` (a bare dict would
                     break Python subprocesses on Windows, which need
                     SystemRoot & friends).
        cwd:         working directory for the subprocess.
        request_timeout: default seconds to wait on send_request.
    """

    def __init__(
        self,
        server_name: str,
        command: str,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        request_timeout: float = 30.0,
    ):
        self.server_name = server_name
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self.cwd = cwd
        self.request_timeout = float(request_timeout)

        self._proc: Optional[subprocess.Popen] = None
        self._next_id: int = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: Dict[int, Future] = {}
        self._pending_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._stderr_tail: deque = deque(maxlen=200)
        self._running = False
        self._stop_requested = False

    # ----- introspection --------------------------------------------------

    @property
    def is_running(self) -> bool:
        return (
            self._running
            and self._proc is not None
            and self._proc.poll() is None
        )

    @property
    def stderr_tail(self) -> List[str]:
        return list(self._stderr_tail)

    # ----- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Spawn the MCP server subprocess and reader threads.

        Idempotent — calling on a running transport is a no-op.

        Raises:
            MCPConnectionError: if the command cannot be resolved/spawned.
        """
        if self.is_running:
            return
        self._stop_requested = False

        cmd_path = self._resolve_command()
        full_cmd = [cmd_path] + self.args
        # Merge over the inherited environment so the subprocess keeps
        # SystemRoot/PATH/etc. (a bare dict breaks Python on Windows).
        merged_env = {**os.environ, **self.env}
        try:
            self._proc = subprocess.Popen(
                full_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                env=merged_env,
                creationflags=_windows_creationflags(),
                bufsize=0,
            )
        except (FileNotFoundError, OSError) as exc:
            raise MCPConnectionError(
                f"[{self.server_name}] failed to spawn {full_cmd[0]!r}: {exc}"
            ) from exc

        self._running = True
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"mcp-reader-{self.server_name}",
            daemon=True,
        )
        self._reader_thread.start()

        self._stderr_thread = threading.Thread(
            target=self._stderr_loop,
            name=f"mcp-stderr-{self.server_name}",
            daemon=True,
        )
        self._stderr_thread.start()

    def close(self) -> None:
        """Close stdin, terminate the process, SIGKILL after a grace period.

        Safe to call repeatedly.
        """
        self._stop_requested = True
        self._running = False
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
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
                for stream_name in ("stdout", "stderr"):
                    stream = getattr(proc, stream_name, None)
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
        self._fail_pending(
            MCPCrashError(f"[{self.server_name}] transport closed")
        )

    # ----- public RPC (blocking — wrap in asyncio.to_thread) --------------

    def send_request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        """Send a JSON-RPC request and block for the response result.

        Raises:
            MCPNotConnectedError, MCPTimeoutError, MCPResponseError,
            MCPCrashError.
        """
        if not self.is_running:
            raise MCPNotConnectedError(
                f"[{self.server_name}] transport not running"
            )
        rid = self._next_request_id()
        future: Future = Future()
        with self._pending_lock:
            self._pending[rid] = future

        try:
            self._write_message(make_request(rid, method, params))
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise MCPCrashError(
                f"[{self.server_name}] write failed for {method}: {exc}"
            ) from exc

        wait = timeout if timeout is not None else self.request_timeout
        try:
            return future.result(timeout=wait)
        except TimeoutError as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise MCPTimeoutError(
                f"[{self.server_name}] request {method!r} timed out "
                f"after {wait}s"
            ) from exc

    def send_notification(self, method: str, params: Any = None) -> None:
        """Send a JSON-RPC notification (no response expected)."""
        if not self.is_running:
            raise MCPNotConnectedError(
                f"[{self.server_name}] transport not running"
            )
        self._write_message(make_notification(method, params))

    # ----- internals ------------------------------------------------------

    def _resolve_command(self) -> str:
        if os.path.isabs(self.command) and os.path.exists(self.command):
            return self.command
        resolved = shutil.which(self.command)
        if resolved is None:
            raise MCPConnectionError(
                f"[{self.server_name}] command not found on PATH: "
                f"{self.command!r}"
            )
        return resolved

    def _next_request_id(self) -> int:
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
            return rid

    def _write_message(self, payload: Dict[str, Any]) -> None:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with self._write_lock:
            assert self._proc is not None and self._proc.stdin is not None
            self._proc.stdin.write(encoded + b"\n")
            self._proc.stdin.flush()

    def _reader_loop(self) -> None:
        """Parse newline-delimited JSON messages from stdout until EOF."""
        proc = self._proc
        assert proc is not None
        stdout = proc.stdout
        assert stdout is not None

        while True:
            try:
                line = stdout.readline()
            except Exception:
                break
            if not line:
                break  # EOF — server exited
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", errors="replace"))
            except Exception:
                continue  # not JSON (stray server logging) — skip
            self._dispatch(msg)

        self._handle_proc_exit()

    def _dispatch(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        if "id" in msg and "method" not in msg:
            # Response to one of our requests.
            self._handle_response(msg)
            return
        if "id" in msg and "method" in msg:
            # Server-to-client request (e.g. sampling) — not implemented.
            # Reply method-not-found so the server stays unblocked.
            try:
                self._write_message({
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32601, "message": "method not found"},
                })
            except Exception:
                pass
            return
        # Server notification (progress, tools/list_changed, ...) — the
        # harness client has no consumer for these yet; drop silently.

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
            fut.set_exception(MCPResponseError(
                code=int(err.get("code", -32000)),
                message=str(err.get("message", "")),
                data=err.get("data"),
            ))
        else:
            fut.set_result(msg.get("result"))

    def _stderr_loop(self) -> None:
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

    def _handle_proc_exit(self) -> None:
        self._running = False
        if not self._stop_requested:
            self._fail_pending(
                MCPCrashError(f"[{self.server_name}] server exited")
            )

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending = self._pending
            self._pending = {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)


__all__ = ["StdioTransport"]
