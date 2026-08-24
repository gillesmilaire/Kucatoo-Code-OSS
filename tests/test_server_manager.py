"""
Offline tests for server_manager.py (the standalone :5001 supervisor).

The managed "server" in these tests is a dummy child process — a tiny
stdlib HTTP server spawned with the current interpreter — never the real
Flask app. Everything runs on 127.0.0.1 with throwaway ports and PID
files under tmp_path, so the suite stays offline and hermetic.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time

import pytest

# Make the project root importable so ``import server_manager`` works no
# matter where pytest is invoked from (same pattern as test_phase5.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server_manager as sm

# A minimal HTTP responder used as the stand-in managed server. It just
# needs to answer GET / so the manager's liveness probe succeeds.
DUMMY_SERVER = (
    "import http.server, sys;"
    "http.server.HTTPServer("
    "('127.0.0.1', int(sys.argv[1])),"
    "http.server.SimpleHTTPRequestHandler"
    ").serve_forever()"
)


def free_port() -> int:
    """Grab an ephemeral localhost port that is currently unused."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def unused_port() -> int:
    """A free port that nothing is LISTENING on.

    On a busy dev box an ephemeral port can already have a listener (and
    Windows SO_REUSEADDR would still let a dummy bind it, making the
    owner ambiguous), so verify against netstat and retry.
    """
    for _ in range(10):
        port = free_port()
        if sm._port_owner_pid(port) is None:
            return port
    pytest.skip("could not find an unowned port on this machine")


def dummy_command(port: int) -> list[str]:
    return [sys.executable, "-c", DUMMY_SERVER, str(port)]


@pytest.fixture
def pid_file(tmp_path):
    return tmp_path / "data" / "server.pid"


@pytest.fixture
def managed(tmp_path):
    """Yield (port, pid_file, log_file, command) and always stop the dummy."""
    port = unused_port()
    info = {
        "port": port,
        "pid_file": tmp_path / "data" / "server.pid",
        "log_file": tmp_path / "logs" / "server.log",
        "command": dummy_command(port),
    }
    yield info
    sm.stop_server(info["pid_file"], port=info["port"])


# ──────────────────────────────────────────────────────────────────────
# PID file handling
# ──────────────────────────────────────────────────────────────────────

class TestPidFile:
    def test_write_then_read_roundtrip(self, pid_file):
        sm.write_pid_file(1234, 5000, pid_file)
        data = sm.read_pid_file(pid_file)
        assert data["pid"] == 1234
        assert data["port"] == 5000
        assert isinstance(data["started_at"], float)

    def test_read_missing_returns_none(self, pid_file):
        assert sm.read_pid_file(pid_file) is None

    def test_read_corrupt_returns_none(self, pid_file):
        pid_file.parent.mkdir(parents=True)
        pid_file.write_text("not json", encoding="utf-8")
        assert sm.read_pid_file(pid_file) is None

    def test_write_creates_data_dir(self, tmp_path):
        target = tmp_path / "fresh" / "data" / "server.pid"
        sm.write_pid_file(42, 5000, target)
        assert target.exists()

    def test_remove_is_idempotent(self, pid_file):
        sm.remove_pid_file(pid_file)
        sm.write_pid_file(1, 5000, pid_file)
        sm.remove_pid_file(pid_file)
        sm.remove_pid_file(pid_file)
        assert not pid_file.exists()


# ──────────────────────────────────────────────────────────────────────
# Status / stale-PID handling
# ──────────────────────────────────────────────────────────────────────

class TestStatus:
    def test_stopped_status_shape(self, pid_file):
        port = unused_port()
        status = sm.server_status(port=port, pid_file=pid_file)
        assert status == {
            "running": False, "managed": False,
            "pid": None, "started_at": None, "port": port,
        }

    def test_stale_pid_file_is_cleaned_up(self, pid_file):
        # A process that has already exited: its PID is dead.
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(timeout=30)
        port = unused_port()
        sm.write_pid_file(proc.pid, port, pid_file)

        status = sm.server_status(port=port, pid_file=pid_file)
        assert status["running"] is False
        assert status["pid"] is None
        assert not pid_file.exists()

    @pytest.mark.slow  # liveness probe waits out the HTTP timeout on a dead port
    def test_live_pid_without_http_is_not_running(self, pid_file):
        # Liveness requires BOTH a live PID and an HTTP response; a bare
        # sleeper process must be treated as "not running".
        sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        try:
            port = unused_port()
            sm.write_pid_file(sleeper.pid, port, pid_file)
            status = sm.server_status(port=port, pid_file=pid_file)
            assert status["running"] is False
            assert not pid_file.exists()
        finally:
            sleeper.kill()
            sleeper.wait(timeout=30)


# ──────────────────────────────────────────────────────────────────────
# Start / stop / restart against a dummy child
# ──────────────────────────────────────────────────────────────────────

@pytest.mark.slow  # real child-process start/stop + netstat probes (~7s)
class TestLifecycle:
    def test_start_then_status_running(self, managed):
        result = sm.start_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        assert result["ok"] is True
        assert result["action"] == "start"

        status = sm.server_status(managed["port"], managed["pid_file"])
        assert status["running"] is True
        assert status["pid"] == sm.read_pid_file(managed["pid_file"])["pid"]
        assert status["port"] == managed["port"]
        assert status["started_at"] is not None

    def test_start_when_running_is_noop(self, managed):
        first = sm.start_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        assert first["ok"] is True
        pid_before = sm.read_pid_file(managed["pid_file"])["pid"]

        second = sm.start_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        assert second["ok"] is True
        assert second["detail"] == "already running"
        assert sm.read_pid_file(managed["pid_file"])["pid"] == pid_before

    def test_stop_is_idempotent(self, managed):
        sm.start_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        first = sm.stop_server(managed["pid_file"], port=managed["port"])
        assert first["ok"] is True
        assert not managed["pid_file"].exists()
        assert sm.server_status(managed["port"], managed["pid_file"])["running"] is False

        second = sm.stop_server(managed["pid_file"], port=managed["port"])
        assert second["ok"] is True  # stopping a stopped server succeeds

    def test_restart_from_running_gets_new_pid(self, managed):
        sm.start_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        pid_before = sm.read_pid_file(managed["pid_file"])["pid"]

        result = sm.restart_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        assert result["ok"] is True
        assert result["action"] == "restart"
        pid_after = sm.read_pid_file(managed["pid_file"])["pid"]
        assert pid_after != pid_before
        assert sm.server_status(managed["port"], managed["pid_file"])["running"] is True

    def test_restart_from_stopped(self, managed):
        result = sm.restart_server(
            managed["port"], managed["pid_file"],
            command=managed["command"], log_file=managed["log_file"],
        )
        assert result["ok"] is True
        assert sm.server_status(managed["port"], managed["pid_file"])["running"] is True

    def test_start_failure_when_child_exits_early(self, managed):
        # A command that dies immediately must produce a failed result
        # rather than a PID file for a dead process.
        result = sm.start_server(
            managed["port"], managed["pid_file"],
            command=[sys.executable, "-c", "pass"],
            wait=5.0, log_file=managed["log_file"],
        )
        assert result["ok"] is False
        assert not managed["pid_file"].exists()


# ──────────────────────────────────────────────────────────────────────
# Unmanaged (foreign) listeners: detection, stop, takeover
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def foreign(tmp_path):
    """A dummy HTTP server started WITHOUT the manager (no PID file).

    Yields {"port", "proc"}; the process is killed on teardown if it
    survived the test. Retries with a fresh port if another listener
    already holds the chosen one (Windows SO_REUSEADDR would otherwise
    let both bind and make the owner ambiguous).
    """
    proc = None
    for _ in range(5):
        port = unused_port()
        proc = subprocess.Popen(
            dummy_command(port),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 10.0
        while time.time() < deadline and not sm._http_reachable(port, timeout=0.5):
            assert proc.poll() is None, "foreign dummy exited early"
            time.sleep(0.1)
        if sm._port_owner_pid(port) is not None:
            # unused_port() guaranteed no prior listener, so the owner is
            # our dummy (note: the venv python is a shim that re-execs, so
            # the owning PID is the shim's child, not proc.pid).
            break
        proc.kill()
        proc.wait(timeout=30)
    else:
        pytest.skip("could not bind a dummy on an unambiguous port")
    yield {"port": port, "proc": proc}
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=30)


@pytest.mark.slow  # spawns foreign listener processes + netstat probes (~6s)
class TestUnmanaged:
    @staticmethod
    def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
        # The venv python is a re-exec shim; when the real listener child
        # is killed the shim exits a moment later — allow a short grace.
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not sm._pid_alive(pid):
                return True
            time.sleep(0.1)
        return not sm._pid_alive(pid)

    def test_foreign_listener_status_is_unmanaged(self, foreign, pid_file):
        status = sm.server_status(foreign["port"], pid_file)
        assert status["running"] is True
        assert status["managed"] is False
        # The reported PID is whoever owns the port (on this venv python is
        # a re-exec shim, so that is the spawned process's child, not the
        # Popen pid) — assert consistency with the port-owner probe instead.
        assert status["pid"] == sm._port_owner_pid(foreign["port"])
        assert status["pid"] is not None
        assert status["port"] == foreign["port"]
        assert not pid_file.exists()  # no PID file invented for foreign procs

    def test_stop_kills_foreign_listener(self, foreign, pid_file):
        foreign_pid = foreign["proc"].pid
        result = sm.stop_server(pid_file, port=foreign["port"])
        assert result["ok"] is True
        assert "unmanaged" in result["detail"]
        assert sm._port_owner_pid(foreign["port"]) is None
        assert self._wait_dead(foreign_pid)
        # Still idempotent afterwards.
        assert sm.stop_server(pid_file, port=foreign["port"])["ok"] is True

    def test_start_takes_over_foreign_listener(self, foreign, tmp_path):
        foreign_pid = foreign["proc"].pid
        pid_file = tmp_path / "data" / "server.pid"
        log_file = tmp_path / "logs" / "server.log"
        try:
            result = sm.start_server(
                foreign["port"], pid_file,
                command=dummy_command(foreign["port"]), log_file=log_file,
            )
            assert result["ok"] is True
            assert "unmanaged" in result["detail"]

            # Foreign process is gone; a new managed instance owns the port.
            assert self._wait_dead(foreign_pid)
            assert sm._port_owner_pid(foreign["port"]) is not None
            data = sm.read_pid_file(pid_file)
            assert data["pid"] != foreign_pid
            status = sm.server_status(foreign["port"], pid_file)
            assert status["running"] is True
            assert status["managed"] is True
            assert status["pid"] == data["pid"]
        finally:
            sm.stop_server(pid_file, port=foreign["port"])
