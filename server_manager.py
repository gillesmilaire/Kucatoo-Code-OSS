#!/usr/bin/env python3
"""
Standalone supervisor for the Kucatoo web server.

Runs a tiny HTTP control service (default ``127.0.0.1:5001``, override with
``MANAGER_PORT``) that can start / stop / restart the Flask app on :5000
even when that app is down — which is exactly why this is a separate
process and not a set of Flask routes.

Pure standard library: no Flask, no ``model_harness`` imports, so it can
run before the venv is even fully sane.

The core logic (PID file handling, liveness, start/stop/restart) lives in
plain module functions so tests can drive them directly; the HTTP layer
at the bottom is a thin adapter over those functions.

Endpoints (all JSON, CORS-enabled for the :5000 page):
    GET  /server/status   -> {running, managed, pid, started_at, port}
    POST /server/start    -> {ok, action, detail}
    POST /server/stop     -> {ok, action, detail}
    POST /server/restart  -> {ok, action, detail}

The manager owns the app port: a manually started (unmanaged) instance
is reported as ``managed: false`` and is killed on stop / taken over on
start / restart, so ``data/server.pid`` stays accurate.

Set ``MANAGER_TOKEN`` in the environment to require a bearer token
(``Authorization: Bearer <token>`` or ``?token=``) on all endpoints;
unset (default) = open, which is fine for a 127.0.0.1-only service.

Run directly:

    python server_manager.py
"""

from __future__ import annotations

import hmac
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
PID_FILE = DATA_DIR / "server.pid"
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "server.log"

# Port the managed Flask app listens on (mirrors run_webapp.py's PORT env).
SERVER_PORT = int(os.environ.get("PORT", "5000"))
# Port this supervisor listens on.
MANAGER_PORT = int(os.environ.get("MANAGER_PORT", "5001"))
# Optional bearer token for the control endpoints. Unset (default) = open,
# which is acceptable because the manager binds 127.0.0.1 only; set it (to
# the same value as the web app's KUCATOO_API_TOKEN, so the UI buttons keep
# working) when you want the endpoints authenticated. NOTE: this process
# does not read .env — export MANAGER_TOKEN in the environment.
MANAGER_TOKEN = os.environ.get("MANAGER_TOKEN") or None

LIVENESS_TIMEOUT = 2.0   # seconds for one HTTP probe of the managed server
START_WAIT = 15.0        # seconds to wait for the server to come alive
STOP_WAIT = 10.0         # seconds to wait for a process to die (POSIX SIGTERM)

# Opener with proxy support disabled (see _http_reachable).
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ──────────────────────────────────────────────────────────────────────
# Optional token auth
# ──────────────────────────────────────────────────────────────────────

def token_valid(
    auth_header: str | None,
    query: str,
    expected: str | None = None,
) -> bool:
    """True when the request may proceed.

    With no token configured (``expected``/``MANAGER_TOKEN`` unset) every
    request is allowed — the historical default. Otherwise the caller must
    present the token as ``Authorization: Bearer <token>`` or ``?token=``;
    the comparison is constant-time (``hmac.compare_digest``).
    """
    if expected is None:
        expected = MANAGER_TOKEN
    if not expected:
        return True
    provided = None
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            provided = parts[1].strip()
    if not provided:
        provided = (urllib.parse.parse_qs(query).get("token") or [None])[0]
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


# ──────────────────────────────────────────────────────────────────────
# PID file
# ──────────────────────────────────────────────────────────────────────

def read_pid_file(pid_file: Path = PID_FILE) -> dict | None:
    """Return the PID-file contents, or None if missing/unreadable."""
    try:
        data = json.loads(Path(pid_file).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            return data
    except (OSError, ValueError):
        pass
    return None


def write_pid_file(pid: int, port: int, pid_file: Path = PID_FILE) -> None:
    """Record ``pid`` / start time / ``port`` in the PID file (JSON)."""
    pid_file = Path(pid_file)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(
        json.dumps({"pid": pid, "started_at": time.time(), "port": port}),
        encoding="utf-8",
    )


def remove_pid_file(pid_file: Path = PID_FILE) -> None:
    try:
        Path(pid_file).unlink()
    except OSError:
        pass


# ──────────────────────────────────────────────────────────────────────
# Liveness
# ──────────────────────────────────────────────────────────────────────

def _pid_alive(pid: int) -> bool:
    """True if a process with ``pid`` exists.

    On Windows ``os.kill(pid, 0)`` is not a safe probe (it routes to
    TerminateProcess), so query ``tasklist`` instead. On POSIX,
    ``os.kill(pid, 0)`` performs the standard existence check.
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=10,
            )
            return str(pid) in out.stdout
        except (OSError, subprocess.SubprocessError):
            # Fall back to os.kill semantics if tasklist is unavailable.
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists but owned by someone else
    except OSError:
        return False


def _http_reachable(port: int, timeout: float = LIVENESS_TIMEOUT) -> bool:
    """True if anything answers HTTP on 127.0.0.1:<port> (any status counts)."""
    try:
        # Localhost probes must never go through a configured system proxy
        # (proxy autodetection would also add seconds of latency).
        with _NO_PROXY_OPENER.open(
            f"http://127.0.0.1:{port}/", timeout=timeout
        ):
            return True
    except urllib.error.HTTPError:
        return True  # a server answered, just not with 2xx
    except Exception:
        return False


def _port_owner_pid(port: int) -> int | None:
    """PID of the process listening on TCP ``port``, or None.

    Windows: parse ``netstat -ano`` (LISTENING rows whose local address
    has ``:<port>`` exactly after the last colon; last column is the PID).
    POSIX: ``lsof``, with a ``netstat -ltnp`` parse as fallback. PID 0 /
    unparseable rows are ignored.
    """
    port_s = str(port)
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["netstat", "-ano"], capture_output=True, text=True, timeout=15,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        for line in out.splitlines():
            parts = line.split()
            # TCP rows: proto, local, foreign, state, pid. Match the port
            # EXACTLY: local is "127.0.0.1:63742" or "[::1]:63742", so take
            # the text after the last colon. A plain endswith(":5000") would
            # also match a real listener on ":15000" and kill the wrong pid.
            if (
                len(parts) >= 5
                and parts[0].startswith("TCP")
                and parts[3] == "LISTENING"
                and parts[1].rsplit(":", 1)[-1] == port_s
            ):
                try:
                    pid = int(parts[-1])
                except ValueError:
                    continue
                if pid > 0:
                    return pid
        return None
    # POSIX: lsof first, then netstat -ltnp.
    try:
        out = subprocess.run(
            ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=15,
        )
        if out.returncode == 0:
            for token in out.stdout.split():
                try:
                    pid = int(token)
                except ValueError:
                    continue
                if pid > 0:
                    return pid
            return None
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        out = subprocess.run(
            ["netstat", "-ltnp"], capture_output=True, text=True, timeout=15,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split()
        # tcp rows: proto, recv-q, send-q, local, foreign, state, pid/prog
        if (
            len(parts) >= 7
            and parts[0].startswith("tcp")
            and parts[3].rsplit(":", 1)[-1] == port_s
            and parts[5] == "LISTEN"
        ):
            try:
                pid = int(parts[-1].split("/")[0])
            except ValueError:
                continue
            if pid > 0:
                return pid
    return None


def _is_running(port: int = SERVER_PORT, pid_file: Path = PID_FILE) -> bool:
    """True if the managed server is up: PID alive AND HTTP responding."""
    data = read_pid_file(pid_file)
    if data is None:
        return False
    return _pid_alive(data["pid"]) and _http_reachable(
        int(data.get("port", port))
    )


def server_status(port: int = SERVER_PORT, pid_file: Path = PID_FILE) -> dict:
    """Status dict for the UI: running flag + ownership details.

    ``running`` is true when EITHER the managed (PID-file) process is
    live-and-reachable OR a foreign process owns the port. ``managed``
    is true only in the first case; ``pid`` is the managed PID, else the
    foreign one. Stale PID files (process gone, or nothing listening on
    the port) are treated as "not running" and cleaned up.
    """
    data = read_pid_file(pid_file)
    if data is not None and not _is_running(port, pid_file):
        remove_pid_file(pid_file)
        data = None
    if data is not None:
        return {
            "running": True,
            "managed": True,
            "pid": data["pid"],
            "started_at": data.get("started_at"),
            "port": int(data.get("port", port)),
        }
    owner = _port_owner_pid(port)
    if owner is not None:
        return {
            "running": True,
            "managed": False,
            "pid": owner,
            "started_at": None,
            "port": port,
        }
    return {
        "running": False, "managed": False,
        "pid": None, "started_at": None, "port": port,
    }


# ──────────────────────────────────────────────────────────────────────
# Start / stop / restart
# ──────────────────────────────────────────────────────────────────────

def _server_command(port: int) -> list[str]:
    """Command used to launch the web server; prefers the venv interpreter."""
    venv_python = ROOT / "venv" / "Scripts" / "python.exe"
    python = str(venv_python) if venv_python.exists() else sys.executable
    return [python, str(ROOT / "run_webapp.py")]


def _spawn_detached(command: list[str], log_file: Path = LOG_FILE) -> subprocess.Popen:
    """Spawn ``command`` detached, appending stdout/stderr to ``log_file``."""
    log_file = Path(log_file)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log = log_file.open("a", encoding="utf-8")
    kwargs: dict = {"stdout": log, "stderr": subprocess.STDOUT, "cwd": str(ROOT)}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(command, **kwargs)


def _result(ok: bool, action: str, detail: str) -> dict:
    return {"ok": ok, "action": action, "detail": detail}


def _kill_pid(pid: int) -> bool:
    """Terminate ``pid`` (whole process tree on Windows). True if it's gone."""
    if not _pid_alive(pid):
        return True
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=30,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.time() + STOP_WAIT
        while time.time() < deadline and _pid_alive(pid):
            time.sleep(0.25)
        if _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    return not _pid_alive(pid)


def start_server(
    port: int = SERVER_PORT,
    pid_file: Path = PID_FILE,
    command: list[str] | None = None,
    wait: float = START_WAIT,
    log_file: Path = LOG_FILE,
) -> dict:
    """Start the web server; no-op success if it is already running.

    If an unmanaged (manually started) process owns the port, it is
    killed first so the manager takes ownership of the lifecycle.
    """
    if _is_running(port, pid_file):
        return _result(True, "start", "already running")
    remove_pid_file(pid_file)  # drop any stale record before we start

    # Take ownership: kill any unmanaged listener holding the port.
    takeover = ""
    owner = _port_owner_pid(port)
    if owner is not None:
        if not _kill_pid(owner):
            return _result(
                False, "start",
                f"port {port} is held by pid {owner} and could not be killed",
            )
        # Wait briefly for the port to actually free up.
        deadline = time.time() + 5.0
        while time.time() < deadline and _port_owner_pid(port) is not None:
            time.sleep(0.1)
        takeover = f"took over port from unmanaged instance (pid {owner}); "

    proc = _spawn_detached(command or _server_command(port), log_file)

    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            return _result(
                False, "start",
                takeover + f"server process exited early (code {proc.returncode}); "
                f"see {LOG_FILE.name}",
            )
        if _pid_alive(proc.pid) and _http_reachable(port, timeout=1.0):
            write_pid_file(proc.pid, port, pid_file)
            return _result(
                True, "start",
                takeover + f"running (pid {proc.pid}, port {port})",
            )
        time.sleep(0.1)
    return _result(
        False, "start",
        takeover + f"server did not respond on port {port} within {wait:.0f}s",
    )


def stop_server(pid_file: Path = PID_FILE, port: int = SERVER_PORT) -> dict:
    """Stop the web server. Idempotent: stopping a stopped server succeeds.

    With no managed process, any unmanaged listener on the port is killed
    too, so the manager owns the lifecycle either way.
    """
    data = read_pid_file(pid_file)
    if data is not None:
        pid = data["pid"]
        if not _pid_alive(pid):
            remove_pid_file(pid_file)
            return _result(True, "stop", "not running (stale PID file removed)")
        ok = _kill_pid(pid)
        remove_pid_file(pid_file)
        if not ok:
            return _result(False, "stop", f"failed to kill pid {pid}")
        return _result(True, "stop", f"stopped (pid {pid})")

    # No managed process — take down any unmanaged listener on the port.
    owner = _port_owner_pid(port)
    if owner is None:
        return _result(True, "stop", "not running")
    if not _kill_pid(owner):
        return _result(
            False, "stop", f"failed to kill unmanaged instance (pid {owner})"
        )
    return _result(True, "stop", f"stopped unmanaged instance (pid {owner})")


def restart_server(
    port: int = SERVER_PORT,
    pid_file: Path = PID_FILE,
    command: list[str] | None = None,
    wait: float = START_WAIT,
    log_file: Path = LOG_FILE,
) -> dict:
    """Stop (if running) then start. Works from any state."""
    stop = stop_server(pid_file, port=port)
    if not stop["ok"]:
        return _result(False, "restart", f"stop failed: {stop['detail']}")
    start = start_server(port, pid_file, command=command, wait=wait,
                         log_file=log_file)
    return _result(start["ok"], "restart", start["detail"])


# ──────────────────────────────────────────────────────────────────────
# HTTP control service
# ──────────────────────────────────────────────────────────────────────

class ManagerHandler(BaseHTTPRequestHandler):
    """Thin JSON adapter over the core functions above."""

    server_version = "KucatooServerManager/1.0"

    # The default request logger is noisy on stderr; keep the service quiet.
    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # The UI page is served from :5000 and calls us cross-origin.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # The requester (usually the UI's status poll) hung up before we
            # finished writing — a page refresh, navigation, or client-side
            # timeout. Harmless; note it in one line instead of a traceback.
            client = self.client_address[0] if self.client_address else "?"
            print(f"[manager] client {client} disconnected before response was sent; ignoring.")

    def _authorized(self) -> bool:
        """Check MANAGER_TOKEN (when set) against this request."""
        parsed = urllib.parse.urlparse(self.path)
        return token_valid(self.headers.get("Authorization"), parsed.query)

    def _unauthorized(self) -> None:
        self._send_json(
            {"ok": False, "detail": "unauthorized: valid token required"},
            status=401,
        )

    def do_OPTIONS(self):  # noqa: N802 (stdlib naming)
        self._send_json({})

    def do_GET(self):  # noqa: N802 (stdlib naming)
        if not self._authorized():
            self._unauthorized()
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/server/status":
            self._send_json(server_status())
        else:
            self._send_json(
                {"ok": False, "detail": f"unknown path: {path}"}, status=404
            )

    def do_POST(self):  # noqa: N802 (stdlib naming)
        if not self._authorized():
            self._unauthorized()
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/server/start":
            self._send_json(start_server())
        elif path == "/server/stop":
            self._send_json(stop_server())
        elif path == "/server/restart":
            self._send_json(restart_server())
        else:
            self._send_json(
                {"ok": False, "detail": f"unknown path: {path}"}, status=404
            )


def run_service(port: int = MANAGER_PORT) -> None:
    """Run the supervisor HTTP service on 127.0.0.1:<port> (blocks)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), ManagerHandler)
    print(f" * Server manager listening on http://127.0.0.1:{port}")
    print(f"   managing web server on port {SERVER_PORT} (pid file: {PID_FILE})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_service()
