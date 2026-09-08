"""Sandbox abstraction for the runtime validator.

Only the Docker backend is ported. The source app's ``SubprocessSandbox``
(direct host subprocess execution) is intentionally NOT ported — the
harness validator is docker-only.

All methods are SYNC; the async runner wraps them in ``asyncio.to_thread``.
``DockerSandbox`` takes a :class:`DockerBackend` via constructor injection,
which is what makes it mockable in tests.
"""

from __future__ import annotations

import abc
import base64
import os
import shlex

from model_harness.validation.docker_backend import DockerBackend
from model_harness.validation.dtos import ExecResult, ValidationConfig


class SandboxInfraError(Exception):
    """Docker daemon/image-level failure. Not fixable by editing workspace
    code — the runner treats this as terminal with no fix attempts."""


# Environment keys that may be forwarded into the container. Only keys
# explicitly present in ``config.env_vars`` (plus the forced PATH/PYTHON*
# below) ever reach the exec environment — ``os.environ`` is NOT
# blanket-forwarded.
SAFE_ENV_KEYS = (
    "PATH", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONIOENCODING",
    "PORT", "FLASK_APP", "FLASK_ENV", "FLASK_RUN_PORT",
    "LANG", "LC_ALL", "TZ", "HOME",
)

# Windows-only env vars that are meaningless (and actively harmful) inside
# a Linux container. Forwarding the host's PATH produced the cryptic
# 'OCI runtime exec failed: exec: "sh": executable file not found in $PATH'
# error in production, which cascaded into spurious fix loops.
_WINDOWS_ONLY_ENV_KEYS = frozenset({
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "HOMEDRIVE", "HOMEPATH", "USERNAME",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "TEMP", "TMP",
})

# Forced PATH inside the Linux container.
_CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"


def filter_env_for_linux_container(env: dict) -> dict:
    """Filter an env dict for use in ``docker exec`` into a Linux container.

    Strips Windows-only keys and forces a Linux PATH (a Windows PATH like
    ``C:\\Windows\\...`` leaves the container unable to locate ``sh``).
    """
    out = {}
    for key, val in (env or {}).items():
        if key.upper() in _WINDOWS_ONLY_ENV_KEYS:
            continue
        out[key] = val
    out["PATH"] = _CONTAINER_PATH
    return out


class RuntimeSandbox(abc.ABC):
    """Abstract sandbox. All methods are SYNC."""

    name = "abstract"

    @abc.abstractmethod
    def setup(self) -> None:
        """Prepare the sandbox. Raises SandboxInfraError on infra failures."""

    @abc.abstractmethod
    def teardown(self) -> None:
        """Tear down the sandbox. Always safe to call; never raises."""

    @abc.abstractmethod
    def exec(self, cmd: str, timeout: int = 60, env: dict | None = None) -> ExecResult:
        """Run ``cmd`` via ``sh -c`` in the workspace directory."""

    @abc.abstractmethod
    def start_app(
        self,
        command: str,
        env: dict,
        log_path: str = ".runtime_validator_app.log",
    ) -> int:
        """Spawn the app detached; return its pid."""

    @abc.abstractmethod
    def is_app_alive(self, pid: int) -> bool:
        """True iff the app process is still running."""

    @abc.abstractmethod
    def stop_app(self, pid: int) -> None:
        """Kill the app process and drain its log."""

    @abc.abstractmethod
    def read_app_log(self, tail_chars: int = 4000) -> str:
        """Return the tail of the app log."""

    @abc.abstractmethod
    def http_request(
        self,
        method: str,
        port: int,
        path: str,
        body=None,
        timeout: int = 5,
    ) -> dict:
        """HTTP request to the app from INSIDE the sandbox.

        Returns ``{"status": int, "body": str, "error": str}`` — status 0
        with a non-empty error when the request could not complete.
        """


class DockerSandbox(RuntimeSandbox):
    """Docker-backed sandbox built on an injected :class:`DockerBackend`."""

    name = "docker"

    def __init__(self, backend: DockerBackend, config: ValidationConfig):
        self.backend = backend
        self.config = config
        self.workspace_root = os.path.abspath(config.workspace_root)
        if not os.path.isdir(self.workspace_root):
            raise ValueError(
                f"workspace_root does not exist: {self.workspace_root}"
            )
        self._container_id: str = ""
        self._log_path = ".runtime_validator_app.log"

    # ── lifecycle ────────────────────────────────────────────────

    def setup(self) -> None:
        if not self.backend.available():
            raise SandboxInfraError(
                "docker daemon is not available. Start Docker Desktop (or "
                "the docker service) and retry — runtime validation "
                "requires a working docker daemon."
            )
        image = self.config.image
        if not self.backend.image_exists(image):
            raise SandboxInfraError(
                f"docker image '{image}' is not present locally. Run "
                f"`docker pull {image}` first, then retry validation."
            )
        # Docker on Windows accepts forward-slash host paths for -v.
        host_root = self.workspace_root.replace("\\", "/")
        self._container_id = self.backend.run_container(
            image,
            volumes={host_root: "/workspace"},
            workdir="/workspace",
            env={"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"},
            mem_limit=self.config.mem_limit,
            cpu_quota=self.config.cpu_quota,
            cpu_period=self.config.cpu_period,
            pids_limit=self.config.pids_limit,
            network_mode=self.config.network_mode,
        )

    def teardown(self) -> None:
        try:
            if self._container_id:
                self.backend.kill(self._container_id)  # --rm handles removal
        except Exception:
            pass
        finally:
            self._container_id = ""

    # ── command execution ────────────────────────────────────────

    def _exec_env(self, env: dict | None) -> dict:
        merged = dict(self.config.env_vars)
        if env:
            merged.update(env)
        out = filter_env_for_linux_container(merged)
        out.setdefault("PYTHONUNBUFFERED", "1")
        out.setdefault("PYTHONIOENCODING", "utf-8")
        return out

    def exec(self, cmd: str, timeout: int = 60, env: dict | None = None) -> ExecResult:
        return self.backend.exec(
            self._container_id,
            cmd,
            workdir="/workspace",
            env=self._exec_env(env),
            timeout=timeout,
        )

    # ── app process management ───────────────────────────────────

    def start_app(
        self,
        command: str,
        env: dict,
        log_path: str = ".runtime_validator_app.log",
    ) -> int:
        self._log_path = log_path
        merged = self._exec_env(env)
        # shlex.quote every value — the source had an injection/quoting bug
        # here (raw f'{k}="{v}"' interpolation breaks on quotes/$/spaces).
        env_prefix = " ".join(
            f"{k}={shlex.quote(str(v))}" for k, v in merged.items()
        )
        full_cmd = (
            f"{env_prefix} nohup {command} > {shlex.quote(log_path)} 2>&1 & echo $!"
        )
        result = self.exec(full_cmd, timeout=30, env=None)
        # NOTE: exec() re-filters env; the prefix already carries it inline.
        pid = 0
        try:
            pid = int((result.stdout or "").strip().splitlines()[-1].strip())
        except (IndexError, ValueError):
            pass
        return pid

    def is_app_alive(self, pid: int) -> bool:
        if not pid:
            return False
        result = self.exec(
            f"kill -0 {int(pid)} 2>/dev/null && echo ALIVE || echo DEAD",
            timeout=15,
        )
        return "ALIVE" in (result.stdout or "")

    def stop_app(self, pid: int) -> None:
        if pid:
            self.exec(f"kill -9 {int(pid)} 2>/dev/null || true", timeout=15)

    def read_app_log(self, tail_chars: int = 4000) -> str:
        result = self.exec(
            f"tail -c {int(tail_chars)} {shlex.quote(self._log_path)} 2>/dev/null || true",
            timeout=15,
        )
        return result.stdout or ""

    # ── HTTP probing ─────────────────────────────────────────────

    def http_request(
        self,
        method: str,
        port: int,
        path: str,
        body=None,
        timeout: int = 5,
    ) -> dict:
        """HTTP request via an in-container python urllib one-liner.

        NOT curl — slim images lack curl, but the image always has python.
        The script is base64-ferried into the container to sidestep every
        shell-quoting hazard.
        """
        url = f"http://127.0.0.1:{int(port)}{path}"
        if body is None:
            data = b"" if method.upper() != "GET" else None
        elif isinstance(body, (dict, list)):
            import json as _json
            data = _json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = bytes(body)

        script = (
            "import sys, urllib.request, urllib.error\n"
            f"req = urllib.request.Request({url!r}, data={data!r}, method={method.upper()!r})\n"
            "req.add_header('Accept', 'text/html,application/json,*/*')\n"
            "try:\n"
            f"    with urllib.request.urlopen(req, timeout={int(timeout)}) as r:\n"
            "        print('STATUS:%d' % r.getcode())\n"
            "        sys.stdout.write(r.read(4000).decode('utf-8', 'replace'))\n"
            "except urllib.error.HTTPError as e:\n"
            "    print('STATUS:%d' % e.code)\n"
            "    try:\n"
            "        sys.stdout.write(e.read(4000).decode('utf-8', 'replace'))\n"
            "    except Exception:\n"
            "        pass\n"
            "except Exception as e:\n"
            "    print('STATUS:0')\n"
            "    print('ERROR:%s: %s' % (type(e).__name__, e))\n"
        )
        b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
        result = self.exec(
            f"echo {b64} | base64 -d | python -",
            timeout=int(timeout) + 15,
        )
        out = result.stdout or ""
        lines = out.split("\n", 1)
        status = 0
        if lines and lines[0].startswith("STATUS:"):
            try:
                status = int(lines[0][len("STATUS:"):].strip())
            except ValueError:
                status = 0
        rest = lines[1] if len(lines) > 1 else ""
        if status == 0:
            error = rest.strip() or (result.stderr or "").strip() or (
                f"probe exec failed (exit {result.exit_code})"
            )
            return {"status": 0, "body": "", "error": error[:500]}
        return {"status": status, "body": rest, "error": ""}
