"""Docker backend seam for the runtime validator.

ALL docker interaction goes through :class:`DockerBackend`. The backend
methods are synchronous — async callers wrap them in ``asyncio.to_thread``.

:class:`CliDockerBackend` shells out to the ``docker`` CLI via subprocess
(no docker SDK — it is deliberately not a dependency). All docker
invocations use list args (never ``shell=True``); the only shell in play
is the in-container ``sh -c <cmd>`` used by :meth:`exec`, which is
intentional.
"""

from __future__ import annotations

import abc
import subprocess

from model_harness.validation.dtos import ExecResult


class DockerBackend(abc.ABC):
    """Abstract docker backend. All methods are SYNC."""

    @abc.abstractmethod
    def available(self) -> bool:
        """True iff a docker daemon is reachable."""

    @abc.abstractmethod
    def image_exists(self, image: str) -> bool:
        """True iff ``image`` is present in the local image store."""

    @abc.abstractmethod
    def run_container(
        self,
        image: str,
        *,
        volumes: dict[str, str],
        workdir: str,
        env: dict[str, str],
        mem_limit: str,
        cpu_quota: int,
        cpu_period: int,
        pids_limit: int,
        network_mode: str,
    ) -> str:
        """Start a detached long-lived container; return its container id."""

    @abc.abstractmethod
    def exec(
        self,
        container_id: str,
        cmd: str,
        *,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: int = 60,
    ) -> ExecResult:
        """Run ``cmd`` via ``sh -c`` inside the container.

        The backend MUST enforce ``timeout`` itself (``docker exec`` has
        no native timeout): kill the subprocess on expiry and return
        ``ExecResult(exit_code=124, ...)``.
        """

    @abc.abstractmethod
    def kill(self, container_id: str) -> None:
        """Kill the container. Tolerant of already-dead containers."""


class CliDockerBackend(DockerBackend):
    """DockerBackend implemented with the ``docker`` CLI + subprocess."""

    _DOCKER = "docker"

    def available(self) -> bool:
        try:
            proc = subprocess.run(
                [self._DOCKER, "info"],
                capture_output=True, text=True, timeout=15,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def image_exists(self, image: str) -> bool:
        try:
            proc = subprocess.run(
                [self._DOCKER, "image", "inspect", image],
                capture_output=True, text=True, timeout=30,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def run_container(
        self,
        image: str,
        *,
        volumes: dict[str, str],
        workdir: str,
        env: dict[str, str],
        mem_limit: str,
        cpu_quota: int,
        cpu_period: int,
        pids_limit: int,
        network_mode: str,
    ) -> str:
        args = [
            self._DOCKER, "run", "-d", "--rm",
            "--network", network_mode,
            "-w", workdir,
            "--memory", mem_limit,
            "--cpu-quota", str(cpu_quota),
            "--cpu-period", str(cpu_period),
            "--pids-limit", str(pids_limit),
        ]
        for host, cont in volumes.items():
            args += ["-v", f"{host}:{cont}"]
        for key, val in env.items():
            args += ["-e", f"{key}={val}"]
        args += [image, "sleep", "infinity"]
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True, timeout=60,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"docker run timed out for image {image}") from exc
        if proc.returncode != 0:
            raise RuntimeError(
                f"docker run failed (exit {proc.returncode}): "
                f"{(proc.stderr or '').strip()[-500:]}"
            )
        # ``docker run -d`` prints the container id on stdout.
        return proc.stdout.strip()

    def exec(
        self,
        container_id: str,
        cmd: str,
        *,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: int = 60,
    ) -> ExecResult:
        args = [self._DOCKER, "exec", "-w", workdir]
        for key, val in (env or {}).items():
            args += ["-e", f"{key}={val}"]
        # The inner `sh -c <cmd>` is the only shell, and is intentional.
        args += [container_id, "sh", "-c", cmd]
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True, timeout=timeout,
            )
        except FileNotFoundError:
            return ExecResult(exit_code=127, stdout="", stderr="docker CLI not found")
        except subprocess.TimeoutExpired:
            return ExecResult(exit_code=124, stdout="", stderr=f"timed out after {timeout}s")
        return ExecResult(
            exit_code=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )

    def kill(self, container_id: str) -> None:
        try:
            subprocess.run(
                [self._DOCKER, "kill", container_id],
                capture_output=True, text=True, timeout=15,
            )
        except Exception:
            pass  # already dead / daemon gone — teardown must not raise


def docker_available(backend: DockerBackend | None = None) -> bool:
    """Convenience: True iff docker is reachable via the given (or CLI) backend."""
    return (backend or CliDockerBackend()).available()
