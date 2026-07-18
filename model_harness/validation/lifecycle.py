"""Build + Boot phases of the runtime validator (sync classes).

* :func:`detect_framework` — requirements/pyproject token scan.
* :class:`BuildPhase` — pip install requirements inside the sandbox.
* :class:`BootPhase` — spawn the app, early-crash check, health poll.

Both phases return :class:`PhaseResult`; the async runner drives them via
``asyncio.to_thread``. Health polling lives inside :meth:`BootPhase.run`
(plain ``time.sleep``) — only the runner is async.
"""

from __future__ import annotations

import os
import re
import time

from model_harness.validation.dtos import PhaseResult, ValidationConfig
from model_harness.validation.sandbox import RuntimeSandbox


def _tail(text: str, n: int = 50) -> str:
    if not text:
        return ""
    return "\n".join(text.splitlines()[-n:])


# ---------------------------------------------------------------------------
# Framework detection
# ---------------------------------------------------------------------------

_FRAMEWORK_TOKENS = ("fastapi", "django", "flask", "tornado", "pyramid")


def detect_framework(workspace_root: str) -> str:
    """Detect the web framework from requirements.txt / pyproject.toml tokens.

    Returns the framework name or "" when no signal is found.
    """
    blob = ""
    req = os.path.join(workspace_root, "requirements.txt")
    if os.path.isfile(req):
        try:
            with open(req, "r", encoding="utf-8", errors="replace") as f:
                blob += f.read().lower() + "\n"
        except OSError:
            pass
    pyproject = os.path.join(workspace_root, "pyproject.toml")
    if os.path.isfile(pyproject):
        try:
            with open(pyproject, "r", encoding="utf-8", errors="replace") as f:
                blob += f.read().lower()
        except OSError:
            pass
    for token in _FRAMEWORK_TOKENS:
        if re.search(rf"(?<![a-z0-9_]){token}(?![a-z0-9_])", blob):
            return token
    return ""


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

_INFRA_MARKERS = (
    "oci runtime exec failed",
    "unable to start container process",
    'exec: "sh":',
    'exec: "python":',
    "no such container",
    "error response from daemon",
    "cannot connect to the docker daemon",
)


def classify_pip_error(stderr: str) -> str:
    """Classify a pip-install failure from its stderr."""
    low = (stderr or "").lower()
    if "could not find a version" in low or "no matching distribution" in low:
        return "version_conflict"
    if "could not build wheels" in low or "failed building wheel" in low:
        return "build_error"
    if "no such file" in low and "requirements" in low:
        return "missing_requirements"
    if "connection" in low or "ssl" in low or "timeout" in low:
        return "network_error"
    return "pip_failed"


class BuildPhase:
    """Install workspace requirements inside the sandbox."""

    def __init__(self, sandbox: RuntimeSandbox, config: ValidationConfig):
        self.sandbox = sandbox
        self.config = config

    def run(self) -> PhaseResult:
        req_path = os.path.join(self.sandbox.workspace_root, "requirements.txt")
        if not os.path.isfile(req_path):
            return PhaseResult(
                success=True,
                message="no requirements.txt found — nothing to install",
            )

        # Pre-flight: verify the interpreter actually runs. A broken sandbox
        # otherwise surfaces as 'pip install exited 127' with empty stderr,
        # which gives the fix engine nothing actionable.
        probe = self.sandbox.exec("python --version", timeout=30)
        if probe.exit_code != 0:
            combined = f"{probe.stdout or ''}\n{probe.stderr or ''}".lower()
            if any(m in combined for m in _INFRA_MARKERS):
                return PhaseResult(
                    success=False,
                    error_type="sandbox_infra_error",
                    message=(
                        f"sandbox infrastructure failure (exit {probe.exit_code}): "
                        'container could not execute "python --version". This '
                        "is NOT a workspace-code problem — no fix attempt will "
                        "be made."
                    ),
                    detail={
                        "stderr_tail": _tail(probe.stderr, 20)
                        or f"[preflight] python --version exited {probe.exit_code}",
                        "stdout_tail": _tail(probe.stdout, 20),
                    },
                )
            return PhaseResult(
                success=False,
                error_type="venv_broken",
                message=(
                    f"python not runnable in sandbox (exit {probe.exit_code})"
                ),
                detail={
                    "stderr_tail": _tail(probe.stderr, 20)
                    or f"[preflight] python --version exited {probe.exit_code}",
                    "stdout_tail": _tail(probe.stdout, 20),
                },
            )

        result = self.sandbox.exec(
            "python -m pip install -r requirements.txt "
            "--no-warn-script-location --disable-pip-version-check",
            timeout=self.config.pip_install_timeout,
        )
        if result.exit_code == 0:
            return PhaseResult(
                success=True,
                message="requirements installed",
                detail={
                    "stdout_tail": _tail(result.stdout, 30),
                    "stderr_tail": _tail(result.stderr, 30),
                },
            )

        err_type = classify_pip_error(result.stderr)
        err_msg = f"pip install exited {result.exit_code}"
        if result.exit_code == 127 and not (result.stderr or "").strip():
            err_msg += (
                " (no stderr output — usually means the interpreter could "
                "not be invoked)"
            )
            err_type = "venv_broken"
        return PhaseResult(
            success=False,
            error_type=err_type,
            message=err_msg,
            detail={
                "stdout_tail": _tail(result.stdout, 50),
                "stderr_tail": _tail(result.stderr, 50),
            },
        )


# ---------------------------------------------------------------------------
# Boot
# ---------------------------------------------------------------------------

# Filenames probed for an entry point, in priority order.
_ENTRY_CANDIDATES = ("app.py", "main.py", "server.py", "run.py", "wsgi.py")


def detect_entry_point(workspace_root: str, override: str = "") -> str:
    """Pick the entry-point filename for BootPhase ("" when none found)."""
    if override:
        return override if os.path.isfile(
            os.path.join(workspace_root, override)
        ) else ""
    for name in _ENTRY_CANDIDATES:
        if os.path.isfile(os.path.join(workspace_root, name)):
            return name
    return ""


class BootPhase:
    """Launch the app inside the sandbox and poll its health endpoint."""

    def __init__(self, sandbox: RuntimeSandbox, config: ValidationConfig):
        self.sandbox = sandbox
        self.config = config

    def run(self) -> PhaseResult:
        workspace = self.sandbox.workspace_root
        framework = detect_framework(workspace)
        entry = detect_entry_point(workspace, self.config.entry_point)
        if not entry:
            if self.config.entry_point:
                msg = (
                    f"no entry point found: configured entry_point "
                    f"'{self.config.entry_point}' is missing from the "
                    f"workspace root."
                )
            else:
                msg = (
                    f"no entry point found (looked for "
                    f"{', '.join(_ENTRY_CANDIDATES)} in workspace root)"
                )
            return PhaseResult(
                success=False,
                error_type="no_entry_point",
                message=msg,
                detail={"framework": framework},
            )

        port = self.config.port
        env = {"PORT": str(port)}
        if framework == "flask":
            env["FLASK_RUN_PORT"] = str(port)
        pid = self.sandbox.start_app(f"python {entry}", env)

        # --- Early crash detection: give the process 2s to crash or bind.
        time.sleep(2)
        if not pid or not self.sandbox.is_app_alive(pid):
            log = self.sandbox.read_app_log()
            self.sandbox.stop_app(pid)
            return PhaseResult(
                success=False,
                error_type="crash_on_boot",
                message="process exited during boot (within 2s)",
                detail={
                    "entry_point": entry,
                    "port": port,
                    "framework": framework,
                    "stderr_tail": _tail(log, 50),
                    "traceback": _extract_traceback(log),
                },
            )

        # --- Health poll: 1s cadence until boot_timeout.
        deadline = time.time() + self.config.boot_timeout_seconds
        while time.time() < deadline:
            if not self.sandbox.is_app_alive(pid):
                log = self.sandbox.read_app_log()
                self.sandbox.stop_app(pid)
                return PhaseResult(
                    success=False,
                    error_type="crash_on_boot",
                    message="process crashed during boot",
                    detail={
                        "entry_point": entry,
                        "port": port,
                        "framework": framework,
                        "stderr_tail": _tail(log, 50),
                        "traceback": _extract_traceback(log),
                    },
                )
            resp = self.sandbox.http_request(
                "GET", port, self.config.health_path, timeout=2
            )
            if resp.get("status", 0) > 0:
                return PhaseResult(
                    success=True,
                    message=f"app responding on port {port}",
                    detail={
                        "pid": pid,
                        "entry_point": entry,
                        "port": port,
                        "framework": framework,
                    },
                )
            time.sleep(1.0)

        # --- Timed out. Process is alive but not responding on our port —
        # usually means it ignored PORT and bound its own default, or tried
        # a hard-coded port already in use.
        log = self.sandbox.read_app_log()
        self.sandbox.stop_app(pid)
        combined = log or ""
        port_token = f":{port}"
        wrong_bind = (
            (
                "Running on http://" in combined
                or "Uvicorn running on" in combined
                or "Listening at:" in combined
            )
            and port_token not in combined
        )
        port_in_use = (
            "Address already in use" in combined
            or "is in use by another program" in combined
        )
        hint = ""
        if port_in_use:
            hint = (
                f" — the app tried to bind a hard-coded port that is ALREADY "
                f"IN USE by another process. The validator sets PORT={port} "
                f"as an environment variable; bind with "
                f'`port=int(os.environ.get("PORT", 8080))` instead. Do NOT '
                f"use Flask debug mode (the reloader spawns a child that "
                f"leaks across runs)."
            )
        elif wrong_bind:
            hint = (
                f" — process is ALIVE but appears bound to a different port; "
                f"the validator sets PORT={port} as an environment variable "
                f"and the app MUST honor it. Replace `app.run(debug=True)` "
                f"with `app.run(host=\"0.0.0.0\", "
                f"port=int(os.environ.get(\"PORT\", 8080)), debug=False)` "
                f"(Flask) or the uvicorn equivalent. Do NOT hard-code a port."
            )
        return PhaseResult(
            success=False,
            error_type="health_timeout",
            message=(
                f"app did not respond on "
                f"http://127.0.0.1:{port}{self.config.health_path} within "
                f"{self.config.boot_timeout_seconds}s{hint}"
            ),
            detail={
                "entry_point": entry,
                "port": port,
                "framework": framework,
                "stderr_tail": _tail(log, 50),
                "traceback": _extract_traceback(log),
            },
        )


_TB_RE = re.compile(r"Traceback \(most recent call last\):.*", re.DOTALL)


def _extract_traceback(text: str) -> str:
    """Pull the last python traceback out of a log buffer."""
    if not text:
        return ""
    matches = _TB_RE.findall(text)
    return matches[-1].strip() if matches else ""
