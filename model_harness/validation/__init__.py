"""Runtime validation subpackage.

Closed-loop validator (build -> boot -> probe -> fix, in Docker, with
multi-model fix escalation), ported from the Kucatoo runtime_validator.

Public API::

    from model_harness.validation import (
        ValidationConfig, ValidationResult, run_validation_loop,
        DockerBackend, CliDockerBackend,
        RuntimeSandbox, DockerSandbox, SandboxInfraError,
        ProviderChain, register_validation_tools,
    )
"""

from __future__ import annotations

from model_harness.validation.docker_backend import (
    CliDockerBackend,
    DockerBackend,
)
from model_harness.validation.dtos import (
    ExecResult,
    FailureBundle,
    PhaseResult,
    ValidationConfig,
    ValidationResult,
)
from model_harness.validation.fix_engine import ProviderChain
from model_harness.validation.runner import run_validation_loop
from model_harness.validation.sandbox import (
    DockerSandbox,
    RuntimeSandbox,
    SandboxInfraError,
)


def register_validation_tools(registry, harness, workspace_root=None) -> None:
    """Register the ``validate_runtime`` tool (lazy import to avoid a hard
    dependency cycle with model_harness.tools)."""
    from model_harness.validation import tools as _tools

    return _tools.register_validation_tools(registry, harness, workspace_root)


__all__ = [
    "ValidationConfig",
    "ValidationResult",
    "PhaseResult",
    "FailureBundle",
    "ExecResult",
    "run_validation_loop",
    "DockerBackend",
    "CliDockerBackend",
    "RuntimeSandbox",
    "DockerSandbox",
    "SandboxInfraError",
    "ProviderChain",
    "register_validation_tools",
]
