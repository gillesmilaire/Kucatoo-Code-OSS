"""The async validation loop: build -> boot -> probe -> fix, repeat.

Only this module is async; the phases and sandbox are synchronous and are
driven via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time

from model_harness.validation.docker_backend import (
    CliDockerBackend,
    DockerBackend,
)
from model_harness.validation.dtos import (
    FailureBundle,
    PhaseResult,
    ValidationConfig,
    ValidationResult,
)
from model_harness.validation.fix_engine import (
    AgentFixRunner,
    FixEngine,
    ProviderChain,
)
from model_harness.validation.incidents import IncidentLogger
from model_harness.validation.lifecycle import BootPhase, BuildPhase
from model_harness.validation.probes import Prober, RouteDiscovery
from model_harness.validation.sandbox import (
    DockerSandbox,
    RuntimeSandbox,
    SandboxInfraError,
)

logger = logging.getLogger(__name__)

_WSM_EXTS = (".py", ".txt", ".html", ".css", ".js", ".json", ".yml",
             ".toml", ".cfg")


def _workspace_mutation_token(workspace_root: str) -> str:
    """Short digest of source-file mtimes; rotates when the fix engine
    patches files, so the per-signature attempt budget resets."""
    h = hashlib.sha1()
    try:
        for root, dirs, names in os.walk(workspace_root):
            dirs[:] = [
                d for d in dirs
                if d not in ("venv", ".venv", "__pycache__", "node_modules",
                             ".git", "logs")
            ]
            for name in sorted(names):
                if not name.endswith(_WSM_EXTS):
                    continue
                full = os.path.join(root, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                h.update(
                    f"{os.path.relpath(full, workspace_root)}:{st.st_mtime_ns}".encode()
                )
    except OSError:
        pass
    return h.hexdigest()[:12]


def _emit(progress, event: dict) -> None:
    """Invoke the progress callback; it must never break the loop."""
    if progress is None:
        return
    try:
        progress(event)
    except Exception:
        logger.debug("progress callback raised", exc_info=True)


async def run_validation_loop(
    config: ValidationConfig,
    *,
    harness=None,
    sandbox: RuntimeSandbox | None = None,
    docker_backend: DockerBackend | None = None,
    fix_runner=None,
    progress=None,
    cancel_check=None,
) -> ValidationResult:
    """Run the closed-loop runtime validator.

    Semantics:

    * Without a fix engine (``auto_fix=False``, or ``auto_fix=True`` but no
      ``harness`` and no explicit ``fix_runner``), the loop runs WITHOUT
      fixes: the first phase failure is terminal — the run ends "failed"
      with that phase's diagnostics.
    * Sandbox infrastructure errors (docker daemon down, image missing)
      are always terminal with no fix attempts.
    * If the last regular iteration ended with ``fix_applied``, ONE extra
      verify-only iteration runs with no fix attempt.
    """
    started = time.monotonic()
    deadline = started + config.validation_timeout_seconds
    incidents = IncidentLogger(config.workspace_root)

    def _finish(result: ValidationResult) -> ValidationResult:
        result.elapsed_seconds = round(time.monotonic() - started, 2)
        result.incidents = incidents.entries
        result.incident_log_path = incidents.log_path
        return result

    if sandbox is None:
        sandbox = DockerSandbox(
            docker_backend or CliDockerBackend(), config
        )

    # ── fix engine wiring ─────────────────────────────────────────
    engine: FixEngine | None = None
    if config.auto_fix:
        runner = fix_runner
        if runner is None and harness is not None:
            runner = AgentFixRunner(harness, config)
        chain_ids = list(config.provider_chain)
        if not chain_ids and harness is not None:
            chain_ids = [harness.config.default_model]
        if runner is not None and chain_ids:
            engine = FixEngine(
                config, ProviderChain(chain_ids, config.tries_per_model), runner
            )

    last_failure: FailureBundle | None = None
    last_outcome: str | None = None
    verify_only = False
    iteration = 0

    try:
        # ── sandbox setup (once) ──────────────────────────────────
        try:
            await asyncio.to_thread(sandbox.setup)
        except SandboxInfraError as exc:
            summary = f"sandbox_infra_error: {exc}"
            incidents.log_preflight({"stage": "sandbox", "ok": False,
                                     "detail": str(exc)})
            incidents.log_terminal("failed", summary)
            return _finish(ValidationResult(
                status="failed", passed=False, iterations=0,
                summary=summary, error_message=str(exc),
            ))
        except Exception as exc:
            summary = f"sandbox setup failed: {exc}"
            incidents.log_terminal("failed", summary)
            return _finish(ValidationResult(
                status="failed", passed=False, iterations=0,
                summary=summary, error_message=str(exc),
            ))

        async def _maybe_fix(bundle: FailureBundle) -> str | None:
            """Attempt a fix; returns the outcome or None when no fix
            engine is wired (caller treats that as terminal)."""
            if engine is None:
                return None
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "fix",
                "status": "started", "detail": bundle.error_type,
            })
            outcome = await engine.attempt_fix(bundle)
            model_id = engine.last_model_id
            incidents.log_fix_attempt(
                iteration, model_id, outcome, engine.last_escalated
            )
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "fix",
                "status": "passed" if outcome == "fix_applied" else "failed",
                "detail": f"{outcome} (model={model_id})",
            })
            return outcome

        while iteration < config.total_iteration_cap or (
            last_outcome == "fix_applied" and not verify_only
        ):
            iteration += 1
            if iteration > config.total_iteration_cap:
                # Bonus verify-only pass: the final regular iteration ended
                # with fix_applied — give the patch one chance to validate.
                verify_only = True
                logger.info("verify-only pass %d (post fix_applied)", iteration)

            if cancel_check is not None and cancel_check():
                summary = "cancelled by user"
                incidents.log_terminal("cancelled", summary)
                return _finish(ValidationResult(
                    status="cancelled", passed=False,
                    iterations=iteration - 1, summary=summary,
                ))
            if time.monotonic() > deadline:
                summary = (
                    f"validation_timeout: exceeded "
                    f"{config.validation_timeout_seconds}s budget"
                )
                incidents.log_terminal("failed", summary)
                return _finish(ValidationResult(
                    status="failed", passed=False,
                    iterations=iteration - 1, summary=summary,
                    error_message=summary,
                ))

            token = await asyncio.to_thread(
                _workspace_mutation_token, config.workspace_root
            )

            # ── BUILD ─────────────────────────────────────────────
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "build",
                "status": "started", "detail": "",
            })
            build: PhaseResult = await asyncio.to_thread(
                BuildPhase(sandbox, config).run
            )
            if not build.success:
                _emit(progress, {
                    "type": "phase", "iteration": iteration, "phase": "build",
                    "status": "failed", "detail": build.message,
                })
                bundle = FailureBundle(
                    phase="build",
                    error_type=build.error_type or "pip_failed",
                    message=build.message or "pip install failed",
                    stderr_tail=build.detail.get("stderr_tail", ""),
                    stdout_tail=build.detail.get("stdout_tail", ""),
                    workspace_token=token,
                )
                last_failure = bundle
                incidents.log_phase_failure(iteration, bundle)
                if bundle.error_type == "sandbox_infra_error":
                    summary = (
                        f"aborted: {bundle.error_type}: {bundle.message} "
                        f"(no workspace-code fix possible)"
                    )
                    incidents.log_terminal("failed", summary)
                    return _finish(ValidationResult(
                        status="failed", passed=False, iterations=iteration,
                        summary=summary, error_message=bundle.message,
                    ))
                if verify_only:
                    last_outcome = None
                    break
                outcome = await _maybe_fix(bundle)
                if outcome is None:
                    # No fix engine: first failure is terminal.
                    break
                last_outcome = outcome
                continue
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "build",
                "status": "passed", "detail": build.message,
            })

            # ── BOOT ──────────────────────────────────────────────
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "boot",
                "status": "started", "detail": "",
            })
            boot: PhaseResult = await asyncio.to_thread(
                BootPhase(sandbox, config).run
            )
            if not boot.success:
                _emit(progress, {
                    "type": "phase", "iteration": iteration, "phase": "boot",
                    "status": "failed", "detail": boot.message,
                })
                bundle = FailureBundle(
                    phase="boot",
                    error_type=boot.error_type or "crash_on_boot",
                    message=boot.message or "boot failure",
                    stderr_tail=boot.detail.get("stderr_tail", ""),
                    traceback=boot.detail.get("traceback", ""),
                    workspace_token=token,
                )
                last_failure = bundle
                incidents.log_phase_failure(iteration, bundle)
                if verify_only:
                    last_outcome = None
                    break
                outcome = await _maybe_fix(bundle)
                if outcome is None:
                    break
                last_outcome = outcome
                continue
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "boot",
                "status": "passed", "detail": boot.message,
            })

            # ── PROBE ─────────────────────────────────────────────
            pid = boot.detail.get("pid", 0)
            port = boot.detail.get("port", config.port)
            entry_point = boot.detail.get("entry_point", "")
            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "probe",
                "status": "started", "detail": "",
            })
            routes = await asyncio.to_thread(
                RouteDiscovery(config.workspace_root, entry_point).discover
            )
            prober = Prober(
                sandbox, port,
                skip_paths=config.skip_paths,
            )
            report = await asyncio.to_thread(
                prober.run, routes, config.extra_probes
            )
            await asyncio.to_thread(sandbox.stop_app, pid)

            if report.success:
                _emit(progress, {
                    "type": "phase", "iteration": iteration, "phase": "probe",
                    "status": "passed",
                    "detail": f"{report.probes_passed}/{report.probes_total} probes ok",
                })
                summary = (
                    f"validation passed on iteration {iteration}: "
                    f"{report.probes_passed}/{report.probes_total} probes ok, "
                    f"entry={entry_point}"
                )
                incidents.log_terminal("complete", summary)
                return _finish(ValidationResult(
                    status="complete", passed=True, iterations=iteration,
                    summary=summary, port=port,
                    app_url=f"http://127.0.0.1:{port}",
                    entry_point=entry_point,
                    probes_total=report.probes_total,
                    probes_passed=report.probes_passed,
                ))

            _emit(progress, {
                "type": "phase", "iteration": iteration, "phase": "probe",
                "status": "failed",
                "detail": f"{report.probes_passed}/{report.probes_total} probes ok",
            })
            failures = report.failures[:8]
            primary = failures[0]
            bundle = FailureBundle(
                phase="probe",
                error_type=(
                    f"http_{primary['status'] // 100}xx"
                    if primary.get("status") else "connection_error"
                ),
                message=(
                    f"{primary.get('method')} {primary.get('path')} -> "
                    f"status {primary.get('status')}"
                ),
                stderr_tail=await asyncio.to_thread(sandbox.read_app_log),
                traceback=primary.get("error", "")
                if "Traceback" in (primary.get("error") or "") else "",
                failed_probes=failures,
                workspace_token=token,
            )
            last_failure = bundle
            incidents.log_phase_failure(iteration, bundle)
            if verify_only:
                last_outcome = None
                break
            outcome = await _maybe_fix(bundle)
            if outcome is None:
                break
            last_outcome = outcome

        # ── cap exhausted / terminal failure ──────────────────────
        if last_failure is not None:
            summary = (
                f"validation failed after {iteration} iteration(s): "
                f"{last_failure.phase}:{last_failure.error_type} — "
                f"{last_failure.message}"
            )
            error_message = last_failure.message
        else:
            summary = f"validation failed after {iteration} iteration(s)"
            error_message = summary
        incidents.log_terminal("failed", summary)
        return _finish(ValidationResult(
            status="failed", passed=False, iterations=iteration,
            summary=summary, error_message=error_message,
        ))
    finally:
        try:
            await asyncio.to_thread(sandbox.teardown)
        except Exception:
            logger.debug("sandbox teardown raised", exc_info=True)
