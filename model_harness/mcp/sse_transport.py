"""
MCP HTTP+SSE transport (protocol 2024-11-05 remote transport).

Semantics (the transport that shipped with the pinned protocol version):
the client holds one long-lived SSE channel and POSTs every JSON-RPC
message to a session-scoped HTTP endpoint; the server delivers responses
(and only responses, for our purposes) as SSE ``message`` events.

  start()  -> GET {url}/sse, read the first ``endpoint`` event carrying
              the message endpoint path, then keep the stream open in a
              reader thread that dispatches responses to per-id Futures
  send_request / send_notification -> POST to {url}{endpoint_path}
  close()  -> close the SSE socket

Same interface, thread-safety, and error taxonomy as
:class:`StdioTransport` (the client/bridge accept either). Deliberately
no auto-reconnect — the harness convention is fail-open: a dropped
stream surfaces as MCPCrashError and the bridge degrades gracefully.

Uses only the stdlib (urllib) so the client stays dependency-free.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from concurrent.futures import Future
from typing import Any, Dict, List, Optional

from model_harness.mcp.protocol import (
    MCPConnectionError,
    MCPNotConnectedError,
    MCPResponseError,
    MCPTimeoutError,
    make_notification,
    make_request,
)

# Seconds to wait for the initial SSE connection + endpoint event.
_CONNECT_TIMEOUT = 10.0


class SSETransport:
    """Thread-safe MCP transport over HTTP+SSE.

    Args:
        server_name: human-readable label used in logs/errors.
        url:         server root, e.g. ``http://localhost:8000`` (the
                     transport appends ``/sse`` and the advertised
                     message endpoint).
        request_timeout: default seconds to wait on send_request.
        headers:     extra HTTP headers (e.g. Authorization) on both the
                     SSE GET and message POSTs.
    """

    def __init__(
        self,
        server_name: str,
        url: str,
        request_timeout: float = 30.0,
        headers: Optional[Dict[str, str]] = None,
    ):
        self.server_name = server_name
        self.url = url.rstrip("/")
        self.request_timeout = float(request_timeout)
        self.headers = dict(headers or {})

        self._endpoint_path: Optional[str] = None
        self._sse_response: Optional[Any] = None
        self._next_id: int = 1
        self._id_lock = threading.Lock()
        self._pending: Dict[int, Future] = {}
        self._pending_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._running = False

    # ----- introspection --------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running and self._reader_thread is not None

    @property
    def stderr_tail(self) -> List[str]:
        # Interface parity with StdioTransport; HTTP servers log
        # server-side, so there is no local stderr to expose.
        return []

    # ----- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Open the SSE channel and read the endpoint event.

        Raises MCPConnectionError when the server is unreachable or the
        first event is not an endpoint advertisement.
        """
        if self.is_running:
            return
        req = urllib.request.Request(
            f"{self.url}/sse", headers={"Accept": "text/event-stream", **self.headers}
        )
        try:
            self._sse_response = urllib.request.urlopen(
                req, timeout=_CONNECT_TIMEOUT
            )
        except (urllib.error.URLError, OSError) as exc:
            raise MCPConnectionError(
                f"[{self.server_name}] SSE connect to {self.url}/sse failed: {exc}"
            ) from exc

        # First event must be: event: endpoint\ndata: /messages?sessionId=...
        try:
            event, data_lines = self._read_sse_event()
        except Exception as exc:
            self._close_stream()
            raise MCPConnectionError(
                f"[{self.server_name}] no endpoint event from {self.url}/sse: {exc}"
            ) from exc
        endpoint = (data_lines[0] if data_lines else "").strip()
        if event != "endpoint" or not endpoint:
            self._close_stream()
            raise MCPConnectionError(
                f"[{self.server_name}] first SSE event was not an endpoint "
                f"advertisement (got {event!r})"
            )
        self._endpoint_path = endpoint
        self._running = True
        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"mcp-sse-{self.server_name}",
            daemon=True,
        )
        self._reader_thread.start()

    def close(self) -> None:
        """Close the SSE stream. Safe to call repeatedly."""
        self._running = False
        self._endpoint_path = None
        self._close_stream()
        with self._pending_lock:
            pending = self._pending
            self._pending = {}
        from model_harness.mcp.protocol import MCPCrashError

        for fut in pending.values():
            if not fut.done():
                fut.set_exception(
                    MCPCrashError(f"[{self.server_name}] transport closed")
                )

    def _close_stream(self) -> None:
        resp = self._sse_response
        self._sse_response = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    # ----- public RPC (blocking — wrap in asyncio.to_thread) --------------

    def send_request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        """POST a JSON-RPC request; the result arrives on the SSE stream.

        Raises MCPNotConnectedError, MCPTimeoutError, MCPResponseError,
        MCPCrashError.
        """
        rid = self._next_request_id()
        future: Future = Future()
        with self._pending_lock:
            self._pending[rid] = future
        try:
            self._post(make_request(rid, method, params))
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            from model_harness.mcp.protocol import MCPCrashError

            raise MCPCrashError(
                f"[{self.server_name}] POST failed for {method}: {exc}"
            ) from exc

        wait = timeout if timeout is not None else self.request_timeout
        try:
            return future.result(timeout=wait)
        except TimeoutError as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise MCPTimeoutError(
                f"[{self.server_name}] request {method!r} timed out after {wait}s"
            ) from exc

    def send_notification(self, method: str, params: Any = None) -> None:
        """POST a JSON-RPC notification (no response expected)."""
        self._post(make_notification(method, params))

    # ----- internals ------------------------------------------------------

    def _next_request_id(self) -> int:
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
            return rid

    def _post(self, payload: Dict[str, Any]) -> None:
        if not self._running or not self._endpoint_path:
            raise MCPNotConnectedError(
                f"[{self.server_name}] transport not running"
            )
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}{self._endpoint_path}",
            data=body,
            headers={"Content-Type": "application/json", **self.headers},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.request_timeout) as resp:
            resp.read(1)  # drain enough to surface HTTP errors

    def _read_sse_event(self) -> tuple[str, List[str]]:
        """Read one SSE event (blocking) from the open stream.

        Returns (event_name, data_lines). Comments/keep-alives are
        skipped. Raises on stream EOF.
        """
        resp = self._sse_response
        if resp is None:
            raise MCPConnectionError("SSE stream closed")
        event = "message"
        data_lines: List[str] = []
        while True:
            raw = resp.readline()
            if not raw:
                raise MCPConnectionError("SSE stream EOF")
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line == "":
                if data_lines or event != "message":
                    return event, data_lines
                continue  # blank between keep-alive comments
            if line.startswith(":"):
                continue  # comment / keep-alive
            if line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:"):].strip())

    def _reader_loop(self) -> None:
        """Dispatch SSE message events to pending requests until EOF."""
        from model_harness.mcp.protocol import MCPCrashError

        crashed = False
        while self._running:
            try:
                event, data_lines = self._read_sse_event()
            except Exception:
                crashed = True
                break
            if event != "message" or not data_lines:
                continue  # endpoint/ping/other events — not ours
            try:
                msg = json.loads("\n".join(data_lines))
            except ValueError:
                continue
            self._dispatch(msg)

        self._running = False
        if crashed:
            self._fail_pending(
                MCPCrashError(f"[{self.server_name}] SSE stream closed")
            )
        else:
            self._fail_pending(
                MCPCrashError(f"[{self.server_name}] transport closed")
            )

    def _dispatch(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        if "id" not in msg or "method" in msg:
            return  # notifications / server requests — no consumer yet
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

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending = self._pending
            self._pending = {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)


__all__ = ["SSETransport"]
