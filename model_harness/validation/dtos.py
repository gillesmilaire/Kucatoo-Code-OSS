"""Data transfer objects for the runtime validation subpackage.

These types describe the closed-loop validator's configuration, its
terminal result, per-phase outcomes, and the failure evidence bundles
handed to the fix engine. No I/O happens here — plain dataclasses only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ValidationConfig:
    """Everything a validation run needs to know about the target app."""

    workspace_root: str
    image: str = "python:3.11-slim"
    entry_point: str = ""
    port: int = 8080
    health_path: str = "/"
    env_vars: dict = field(default_factory=dict)
    # Explicit probes: {"method": ..., "path": ..., "body"?: ..., "expected_status": ...}
    extra_probes: list[dict] = field(default_factory=list)
    skip_paths: list[str] = field(default_factory=list)
    boot_timeout_seconds: int = 60
    validation_timeout_seconds: int = 900
    total_iteration_cap: int = 5
    tries_per_model: int = 3
    llm_call_timeout_seconds: int = 120
    # model_ids in escalation order; empty → caller default (harness default model)
    provider_chain: list[str] = field(default_factory=list)
    validation_hints: str = ""
    mem_limit: str = "512m"
    cpu_quota: int = 100000
    cpu_period: int = 100000
    pids_limit: int = 100
    network_mode: str = "bridge"
    auto_fix: bool = True
    pip_install_timeout: int = 600


@dataclass
class ValidationResult:
    """Terminal outcome of a validation run."""

    status: str            # "complete" | "failed" | "cancelled"
    passed: bool
    iterations: int
    summary: str           # human-readable
    error_message: str = ""
    port: int = 0
    app_url: str = ""
    entry_point: str = ""
    probes_total: int = 0
    probes_passed: int = 0
    incidents: list[dict] = field(default_factory=list)
    incident_log_path: str = ""
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "passed": self.passed,
            "iterations": self.iterations,
            "summary": self.summary,
            "error_message": self.error_message,
            "port": self.port,
            "app_url": self.app_url,
            "entry_point": self.entry_point,
            "probes_total": self.probes_total,
            "probes_passed": self.probes_passed,
            "incidents": list(self.incidents),
            "incident_log_path": self.incident_log_path,
            "elapsed_seconds": self.elapsed_seconds,
        }


@dataclass
class PhaseResult:
    """Outcome of a single phase (build / boot)."""

    success: bool
    error_type: str = ""
    message: str = ""
    # Loose bag for phase-specific data: traceback, stderr_tail,
    # stdout_tail, failed_probes, port, pid, entry_point, framework, ...
    detail: dict = field(default_factory=dict)


@dataclass
class FailureBundle:
    """All the evidence handed to the fix engine for one failure."""

    phase: str                          # "build" | "boot" | "probe"
    error_type: str
    message: str
    traceback: str = ""
    stderr_tail: str = ""
    stdout_tail: str = ""
    failed_probes: list[dict] = field(default_factory=list)
    workspace_token: str = ""

    def signature(self) -> str:
        """Stable short string for attempt-count bucketing.

        Ports and PIDs are normalized out of the seed line — a hard-won
        production fix: without it each iteration's freshly-picked port
        produced a fresh signature bucket, so the per-signature attempt
        counter never reached ``tries_per_model`` and escalation to the
        next model never fired.
        """
        seed = (self.traceback or self.stderr_tail or self.message or "").strip()
        first = seed.splitlines()[0] if seed else self.error_type
        first = re.sub(r":\d{2,5}\b", ":<PORT>", first)
        first = re.sub(r"\bpid[=: ]?\d+\b", "pid=<N>", first, flags=re.IGNORECASE)
        return f"{self.phase}:{self.error_type}:{first[:120]}|wsm={self.workspace_token}"


@dataclass
class ExecResult:
    """Result of one command execution inside the sandbox."""

    exit_code: int
    stdout: str
    stderr: str
