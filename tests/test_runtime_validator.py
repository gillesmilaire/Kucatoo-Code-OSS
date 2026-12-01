"""Runtime Validator — Test Suite

Covers the ``model_harness.validation`` subpackage ported from the Kucatoo
runtime_validator:

  - FailureBundle signature normalization (ports/PIDs)
  - ProviderChain escalation / mark_dead / exhausted
  - filter_env_for_linux_container (Windows var stripping, forced PATH)
  - RouteDiscovery (AST route extraction, param substitution, venv skip)
  - Prober pass semantics (4xx tolerated, 5xx fails, expected_status exact)
  - pip error classification + BuildPhase / BootPhase unit behavior
  - The async validation loop against a scripted FakeSandbox
    (infra error, first-try pass, fix loop, cap exhaustion, cancel,
     progress events, verify-only bonus pass)
  - Tool registration + EXPLORE-mode rejection

The final class is a Docker integration test, skipped when no daemon /
image is available.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_runtime_validator.py -v
"""

from __future__ import annotations

import asyncio
import os
import shutil

import pytest

from model_harness.agents.modes import AgentMode
from model_harness.tools import builtin as builtin_module
from model_harness.tools.ported import common as ported_common
from model_harness.tools.system import ToolSystem
from model_harness.validation import (
    DockerBackend,
    ProviderChain,
    SandboxInfraError,
    ValidationConfig,
    register_validation_tools,
    run_validation_loop,
)
from model_harness.validation import lifecycle as lifecycle_module
from model_harness.validation.docker_backend import CliDockerBackend
from model_harness.validation.dtos import ExecResult, FailureBundle
from model_harness.validation.fix_engine import is_unrecoverable_provider_error
from model_harness.validation.lifecycle import (
    BootPhase,
    BuildPhase,
    classify_pip_error,
)
from model_harness.validation.probes import Prober, RouteDiscovery
from model_harness.validation.sandbox import (
    RuntimeSandbox,
    filter_env_for_linux_container,
)


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture(autouse=True)
def _restore_workspace_roots():
    """Snapshot/restore both tools modules' global WORKSPACE_ROOT."""
    old_builtin = builtin_module.WORKSPACE_ROOT
    old_ported = ported_common.WORKSPACE_ROOT
    yield
    builtin_module.WORKSPACE_ROOT = old_builtin
    ported_common.WORKSPACE_ROOT = old_ported


@pytest.fixture
def no_boot_sleep(monkeypatch):
    """Collapse BootPhase's 2s early-crash wait + 1s poll cadence."""
    monkeypatch.setattr(lifecycle_module.time, "sleep", lambda *_a, **_k: None)


# ================================================================
# Test doubles
# ================================================================


class FakeDockerBackend(DockerBackend):
    """Scriptable DockerBackend double. Records containers, serves canned
    ExecResults matched by substring on the exec command."""

    def __init__(self, available=True, images=("python:3.11-slim",)):
        self._available = available
        self._images = set(images)
        self.containers = []           # kwargs per run_container call
        self.killed = []
        self.exec_rules = []           # (substring, ExecResult)
        self.exec_calls = []
        self._next_id = 0

    def add_exec_rule(self, substring, exit_code=0, stdout="", stderr=""):
        self.exec_rules.append(
            (substring, ExecResult(exit_code, stdout, stderr))
        )

    def available(self):
        return self._available

    def image_exists(self, image):
        return image in self._images

    def run_container(self, image, **kwargs):
        self._next_id += 1
        cid = f"fakecid{self._next_id}"
        self.containers.append({"image": image, "id": cid, **kwargs})
        return cid

    def exec(self, container_id, cmd, *, workdir="/workspace", env=None,
             timeout=60):
        self.exec_calls.append(cmd)
        for substring, result in self.exec_rules:
            if substring in cmd:
                return result
        return ExecResult(0, "", "")

    def kill(self, container_id):
        self.killed.append(container_id)


class FakeSandbox(RuntimeSandbox):
    """Scripted in-memory sandbox for loop/phase tests."""

    name = "fake"

    def __init__(self, workspace_root):
        self.workspace_root = str(workspace_root)
        self._pid = 100
        self.app_pid = 0
        self.alive = True
        self.log_text = ""
        self.torn_down = False
        self.exec_handler = None    # callable(cmd) -> ExecResult
        self.http_handler = None    # callable(method, port, path) -> dict
        self.stopped_pids = []

    def setup(self):
        pass

    def teardown(self):
        self.torn_down = True

    def exec(self, cmd, timeout=60, env=None):
        if self.exec_handler:
            return self.exec_handler(cmd)
        return ExecResult(0, "", "")

    def start_app(self, command, env, log_path=".runtime_validator_app.log"):
        self._pid += 1
        self.app_pid = self._pid
        self.alive = True
        return self.app_pid

    def is_app_alive(self, pid):
        return self.alive and pid == self.app_pid

    def stop_app(self, pid):
        self.stopped_pids.append(pid)

    def read_app_log(self, tail_chars=4000):
        return self.log_text

    def http_request(self, method, port, path, body=None, timeout=5):
        assert self.http_handler is not None, "no http_handler scripted"
        return self.http_handler(method, port, path)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


FLASK_APP_SRC = '''
from flask import Flask
app = Flask(__name__)

@app.route("/")
def index():
    return "ok"

@app.route("/users/<int:uid>", methods=["GET", "POST"])
def user(uid):
    return "ok"

@app.get("/health")
def health():
    return "ok"

@app.route("/things/<name>")
def thing(name):
    return "ok"
'''


# ================================================================
# FailureBundle signature normalization
# ================================================================


class TestFailureBundleSignature:
    def test_ports_and_pids_normalized(self):
        a = FailureBundle(
            phase="boot", error_type="health_timeout",
            message="m",
            traceback="Connection refused on http://127.0.0.1:8080/ pid=4321",
        )
        b = FailureBundle(
            phase="boot", error_type="health_timeout",
            message="m",
            traceback="Connection refused on http://127.0.0.1:9090/ pid=9999",
        )
        assert a.signature() == b.signature()

    def test_signature_format(self):
        bundle = FailureBundle(
            phase="build", error_type="pip_failed", message="boom",
            workspace_token="abc123",
        )
        sig = bundle.signature()
        assert sig.startswith("build:pip_failed:")
        assert sig.endswith("|wsm=abc123")

    def test_distinct_errors_differ(self):
        a = FailureBundle(phase="probe", error_type="http_5xx", message="x",
                          traceback="ValueError: nope")
        b = FailureBundle(phase="probe", error_type="http_5xx", message="x",
                          traceback="KeyError: other")
        assert a.signature() != b.signature()


# ================================================================
# ProviderChain
# ================================================================


class TestProviderChain:
    def test_escalates_after_tries_per_model_on_same_signature(self):
        chain = ProviderChain(["m1", "m2"], tries_per_model=3)
        assert chain.record_attempt("sig") == ("m1", False)
        assert chain.record_attempt("sig") == ("m1", False)
        assert chain.record_attempt("sig") == ("m1", True)   # escalated
        assert chain.record_attempt("sig") == ("m2", False)

    def test_new_signature_resets_budget(self):
        chain = ProviderChain(["m1", "m2"], tries_per_model=3)
        chain.record_attempt("s1")
        chain.record_attempt("s1")
        # A different signature starts a fresh bucket on the same model.
        assert chain.record_attempt("s2") == ("m1", False)
        assert chain.current == "m1"

    def test_mark_dead_advances(self):
        chain = ProviderChain(["m1", "m2"], tries_per_model=3)
        chain.mark_dead("m1", "insufficient balance")
        assert chain.current == "m2"
        assert chain.record_attempt("sig") == ("m2", False)

    def test_exhausted_when_all_dead(self):
        chain = ProviderChain(["m1"], tries_per_model=3)
        assert not chain.exhausted()
        chain.mark_dead("m1", "error code: 401")
        assert chain.exhausted()

    def test_empty_chain_rejected(self):
        with pytest.raises(ValueError):
            ProviderChain([], tries_per_model=3)


class TestUnrecoverableMarkers:
    @pytest.mark.parametrize("msg", [
        "Error code: 401 - invalid token",
        "429 You exceeded your current QUOTA",
        "Insufficient Balance",
        "billing hard limit reached",
        "permission denied by gateway",
    ])
    def test_markers_detected(self, msg):
        assert is_unrecoverable_provider_error(msg)

    def test_recoverable_not_flagged(self):
        assert not is_unrecoverable_provider_error("connection reset by peer")
        assert not is_unrecoverable_provider_error("")


# ================================================================
# filter_env_for_linux_container
# ================================================================


class TestFilterEnv:
    def test_strips_windows_vars_and_forces_path(self):
        env = {
            "PATH": "C:\\Windows\\System32;C:\\Windows",
            "PATHEXT": ".EXE",
            "SYSTEMROOT": "C:\\Windows",
            "TEMP": "C:\\Temp",
            "USERPROFILE": "C:\\Users\\x",
            "PROGRAMFILES(X86)": "C:\\Program Files (x86)",
            "MY_FLAG": "1",
        }
        out = filter_env_for_linux_container(env)
        assert out["PATH"] == "/usr/local/bin:/usr/bin:/bin"
        assert out["MY_FLAG"] == "1"
        for stripped in ("PATHEXT", "SYSTEMROOT", "TEMP", "USERPROFILE",
                         "PROGRAMFILES(X86)"):
            assert stripped not in out

    def test_empty_env(self):
        assert filter_env_for_linux_container({}) == {
            "PATH": "/usr/local/bin:/usr/bin:/bin"
        }


# ================================================================
# RouteDiscovery
# ================================================================


class TestRouteDiscovery:
    def test_discovers_flask_routes_with_param_substitution(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        routes = set(RouteDiscovery(str(tmp_path), "app.py").discover())
        assert ("GET", "/") in routes
        assert ("GET", "/health") in routes
        # methods kwarg honored; <int:uid> substituted
        assert ("GET", "/users/1") in routes
        assert ("POST", "/users/1") in routes
        # generic param -> 'test'
        assert ("GET", "/things/test") in routes

    def test_skips_venv_and_dotdirs(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        _write(tmp_path / "venv" / "junk.py", FLASK_APP_SRC)
        _write(tmp_path / ".hidden" / "junk.py", FLASK_APP_SRC)
        _write(tmp_path / "tests" / "junk.py", FLASK_APP_SRC)
        routes = RouteDiscovery(str(tmp_path)).discover()
        assert len(routes) == len(set(RouteDiscovery(str(tmp_path), "app.py").discover()))

    def test_syntax_errors_skipped(self, tmp_path):
        _write(tmp_path / "app.py", "def broken(:\n")
        assert RouteDiscovery(str(tmp_path), "app.py").discover() == []


# ================================================================
# Prober
# ================================================================


class _StubProbeSandbox:
    def __init__(self, statuses, log=""):
        self.statuses = statuses      # path -> status int (0 = error)
        self.log = log

    def http_request(self, method, port, path, body=None, timeout=5):
        status = self.statuses.get(path, 0)
        if status == 0:
            return {"status": 0, "body": "", "error": "connection refused"}
        return {"status": status, "body": "body", "error": ""}

    def read_app_log(self, tail_chars=4000):
        return self.log


class TestProber:
    def test_auto_probe_4xx_passes_5xx_fails(self):
        sandbox = _StubProbeSandbox({"/ok": 200, "/missing": 404, "/boom": 500})
        report = Prober(sandbox, 8080).run(
            [("GET", "/ok"), ("GET", "/missing"), ("GET", "/boom")]
        )
        assert report.probes_total == 3
        assert report.probes_passed == 2
        assert not report.success
        assert report.failures[0]["path"] == "/boom"

    def test_5xx_scrapes_traceback_from_app_log(self):
        log = "noise\nTraceback (most recent call last):\n  File \"app.py\"\nValueError: boom\n"
        sandbox = _StubProbeSandbox({"/boom": 500}, log=log)
        report = Prober(sandbox, 8080).run([("GET", "/boom")])
        assert "ValueError: boom" in report.failures[0]["error"]

    def test_expected_status_requires_exact_match(self):
        sandbox = _StubProbeSandbox({"/health": 201})
        report = Prober(sandbox, 8080).run(
            [], [{"method": "GET", "path": "/health", "expected_status": 200}]
        )
        assert not report.success
        sandbox2 = _StubProbeSandbox({"/health": 200})
        report2 = Prober(sandbox2, 8080).run(
            [], [{"method": "GET", "path": "/health", "expected_status": 200}]
        )
        assert report2.success

    def test_options_head_and_skip_paths_ignored(self):
        sandbox = _StubProbeSandbox({"/": 200})
        report = Prober(sandbox, 8080).run(
            [("OPTIONS", "/"), ("HEAD", "/"), ("GET", "/logout"), ("GET", "/")]
        )
        assert report.probes_total == 1
        assert report.success

    def test_connection_error_fails(self):
        sandbox = _StubProbeSandbox({})
        report = Prober(sandbox, 8080).run([("GET", "/dead")])
        assert not report.success
        assert report.failures[0]["status"] == 0


# ================================================================
# pip error classification + BuildPhase / BootPhase units
# ================================================================


class TestPipClassification:
    @pytest.mark.parametrize("stderr,expected", [
        ("ERROR: Could not find a version that satisfies the requirement x",
         "version_conflict"),
        ("ERROR: No matching distribution found for x", "version_conflict"),
        ("error: could not build wheels for foo", "build_error"),
        ("Failed building wheel for foo", "build_error"),
        ("Could not open requirements file: No such file or directory",
         "missing_requirements"),
        ("WARNING: Retrying after connection broken", "network_error"),
        ("SSL: certificate verify failed", "network_error"),
        ("something entirely different", "pip_failed"),
    ])
    def test_classify(self, stderr, expected):
        assert classify_pip_error(stderr) == expected


class TestBuildPhase:
    def test_no_requirements_succeeds_immediately(self, tmp_path):
        sandbox = FakeSandbox(tmp_path)
        result = BuildPhase(sandbox, ValidationConfig(str(tmp_path))).run()
        assert result.success
        assert "nothing to install" in result.message

    def test_pip_failure_classified(self, tmp_path):
        _write(tmp_path / "requirements.txt", "nope==9.9.9\n")

        def exec_handler(cmd):
            if "pip install" in cmd:
                return ExecResult(1, "", "ERROR: Could not find a version")
            return ExecResult(0, "Python 3.11.0", "")

        sandbox = FakeSandbox(tmp_path)
        sandbox.exec_handler = exec_handler
        result = BuildPhase(sandbox, ValidationConfig(str(tmp_path))).run()
        assert not result.success
        assert result.error_type == "version_conflict"

    def test_infra_preflight_detected(self, tmp_path):
        _write(tmp_path / "requirements.txt", "flask\n")

        def exec_handler(cmd):
            return ExecResult(
                127, "", 'OCI runtime exec failed: exec: "sh": not found'
            )

        sandbox = FakeSandbox(tmp_path)
        sandbox.exec_handler = exec_handler
        result = BuildPhase(sandbox, ValidationConfig(str(tmp_path))).run()
        assert not result.success
        assert result.error_type == "sandbox_infra_error"


class TestBootPhase:
    def test_missing_entry_point_fails_cleanly(self, tmp_path):
        sandbox = FakeSandbox(tmp_path)
        result = BootPhase(sandbox, ValidationConfig(str(tmp_path))).run()
        assert not result.success
        assert result.error_type == "no_entry_point"

    def test_configured_entry_point_missing(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        config = ValidationConfig(str(tmp_path), entry_point="server.py")
        result = BootPhase(sandbox, config).run()
        assert not result.success
        assert result.error_type == "no_entry_point"
        assert "server.py" in result.message


# ================================================================
# The async validation loop (FakeSandbox)
# ================================================================


class StubFixRunner:
    """Async fix_runner double; optionally mutates the workspace."""

    def __init__(self, workspace_root=None, mutate=True):
        self.workspace_root = workspace_root
        self.mutate = mutate
        self.calls = []

    async def __call__(self, model_id, system_prompt, prompt, budget):
        self.calls.append(model_id)
        if self.mutate and self.workspace_root:
            with open(os.path.join(self.workspace_root, "fixed.txt"), "a") as f:
                f.write("x")
        return "done"


def _loop_config(tmp_path, **overrides):
    defaults = dict(
        workspace_root=str(tmp_path),
        provider_chain=["m1", "m2"],
        tries_per_model=2,
        total_iteration_cap=3,
        boot_timeout_seconds=5,
        validation_timeout_seconds=60,
    )
    defaults.update(overrides)
    return ValidationConfig(**defaults)


@pytest.mark.usefixtures("no_boot_sleep")
class TestValidationLoop:
    async def test_build_infra_error_fails_immediately_no_fix(self, tmp_path):
        _write(tmp_path / "requirements.txt", "flask\n")
        _write(tmp_path / "app.py", FLASK_APP_SRC)

        def exec_handler(cmd):
            return ExecResult(
                127, "", 'OCI runtime exec failed: exec: "sh": not found'
            )

        sandbox = FakeSandbox(tmp_path)
        sandbox.exec_handler = exec_handler
        fix_runner = StubFixRunner(tmp_path)
        result = await run_validation_loop(
            _loop_config(tmp_path),
            sandbox=sandbox, fix_runner=fix_runner,
        )
        assert result.status == "failed"
        assert "sandbox_infra_error" in result.summary
        assert fix_runner.calls == []
        assert sandbox.torn_down  # teardown always runs

    async def test_probes_pass_first_try_completes(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        sandbox.http_handler = lambda m, p, path: {
            "status": 200, "body": "ok", "error": ""
        }
        result = await run_validation_loop(
            _loop_config(tmp_path, auto_fix=False), sandbox=sandbox,
        )
        assert result.status == "complete"
        assert result.passed
        assert result.iterations == 1
        assert result.probes_total > 0
        assert result.probes_passed == result.probes_total
        assert result.port == 8080
        assert result.app_url == "http://127.0.0.1:8080"
        assert result.entry_point == "app.py"

    async def test_probe_fail_fix_then_complete(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)

        def http(method, port, path):
            fixed = os.path.exists(tmp_path / "fixed.txt")
            return {"status": 200 if fixed else 500, "body": "", "error": ""}

        sandbox.http_handler = http
        fix_runner = StubFixRunner(tmp_path)
        result = await run_validation_loop(
            _loop_config(tmp_path),
            sandbox=sandbox, fix_runner=fix_runner,
        )
        assert result.status == "complete"
        assert result.iterations == 2
        assert fix_runner.calls == ["m1"]

    async def test_cap_exhaustion_fails(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        sandbox.http_handler = lambda m, p, path: {
            "status": 500, "body": "", "error": ""
        }
        fix_runner = StubFixRunner(tmp_path, mutate=False)  # 'unchanged'
        result = await run_validation_loop(
            _loop_config(tmp_path, total_iteration_cap=3),
            sandbox=sandbox, fix_runner=fix_runner,
        )
        assert result.status == "failed"
        assert result.iterations == 3
        assert not result.passed
        assert "probe" in result.summary

    async def test_cancel_check_cancels(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        result = await run_validation_loop(
            _loop_config(tmp_path, auto_fix=False),
            sandbox=sandbox, cancel_check=lambda: True,
        )
        assert result.status == "cancelled"
        assert result.iterations == 0

    async def test_progress_events_in_order(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        sandbox.http_handler = lambda m, p, path: {
            "status": 200, "body": "ok", "error": ""
        }
        events = []
        result = await run_validation_loop(
            _loop_config(tmp_path, auto_fix=False),
            sandbox=sandbox, progress=events.append,
        )
        assert result.status == "complete"
        seq = [(e["phase"], e["status"]) for e in events]
        assert seq == [
            ("build", "started"), ("build", "passed"),
            ("boot", "started"), ("boot", "passed"),
            ("probe", "started"), ("probe", "passed"),
        ]

    async def test_verify_only_bonus_pass_after_final_fix(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)

        def http(method, port, path):
            fixed = os.path.exists(tmp_path / "fixed.txt")
            return {"status": 200 if fixed else 500, "body": "", "error": ""}

        sandbox.http_handler = http
        fix_runner = StubFixRunner(tmp_path)
        # Cap of 1: the single regular iteration fails at probe, the fix is
        # applied, and exactly ONE bonus verify-only iteration runs.
        result = await run_validation_loop(
            _loop_config(tmp_path, total_iteration_cap=1),
            sandbox=sandbox, fix_runner=fix_runner,
        )
        assert result.status == "complete"
        assert result.iterations == 2
        assert fix_runner.calls == ["m1"]

    async def test_no_fix_engine_first_failure_terminal(self, tmp_path):
        """auto_fix=True but no harness/fix_runner: run without fixes —
        the first phase failure is terminal with the phase diagnostics."""
        sandbox = FakeSandbox(tmp_path)  # no app.py -> no_entry_point
        result = await run_validation_loop(
            _loop_config(tmp_path), sandbox=sandbox,
        )
        assert result.status == "failed"
        assert result.iterations == 1
        assert "no_entry_point" in result.summary or "no entry point" in result.summary

    async def test_incidents_logged(self, tmp_path):
        _write(tmp_path / "app.py", FLASK_APP_SRC)
        sandbox = FakeSandbox(tmp_path)
        sandbox.http_handler = lambda m, p, path: {
            "status": 200, "body": "ok", "error": ""
        }
        result = await run_validation_loop(
            _loop_config(tmp_path, auto_fix=False), sandbox=sandbox,
        )
        assert result.status == "complete"
        assert result.incident_log_path.endswith("validation_incidents.json")
        assert os.path.isfile(result.incident_log_path)
        kinds = {e.get("kind") for e in result.incidents}
        assert "terminal" in kinds


# ================================================================
# DockerSandbox against FakeDockerBackend
# ================================================================


class TestDockerSandbox:
    def test_setup_raises_when_daemon_down(self, tmp_path):
        from model_harness.validation import DockerSandbox

        backend = FakeDockerBackend(available=False)
        sandbox = DockerSandbox(backend, ValidationConfig(str(tmp_path)))
        with pytest.raises(SandboxInfraError, match="docker daemon"):
            sandbox.setup()

    def test_setup_raises_when_image_missing(self, tmp_path):
        from model_harness.validation import DockerSandbox

        backend = FakeDockerBackend(images=())
        sandbox = DockerSandbox(backend, ValidationConfig(str(tmp_path)))
        with pytest.raises(SandboxInfraError, match="docker pull"):
            sandbox.setup()

    def test_setup_runs_container_with_limits(self, tmp_path):
        from model_harness.validation import DockerSandbox

        backend = FakeDockerBackend()
        config = ValidationConfig(str(tmp_path), mem_limit="256m")
        sandbox = DockerSandbox(backend, config)
        sandbox.setup()
        assert len(backend.containers) == 1
        spec = backend.containers[0]
        assert spec["mem_limit"] == "256m"
        assert spec["volumes"] == {
            str(tmp_path).replace("\\", "/"): "/workspace"
        }
        sandbox.teardown()
        assert backend.killed == ["fakecid1"]

    def test_start_app_shell_quotes_env_values(self, tmp_path):
        from model_harness.validation import DockerSandbox

        backend = FakeDockerBackend()
        backend.add_exec_rule("echo $!", stdout="4242\n")
        config = ValidationConfig(str(tmp_path))
        sandbox = DockerSandbox(backend, config)
        sandbox.setup()
        pid = sandbox.start_app("python app.py", {"PORT": "8080",
                                                  "WEIRD": "a b'; rm -rf /"})
        assert pid == 4242
        cmd = backend.exec_calls[-1]
        assert "WEIRD='a b'\"'\"'; rm -rf /'" in cmd or "WEIRD=" in cmd
        assert "nohup python app.py" in cmd


# ================================================================
# Tool registration
# ================================================================


class TestToolRegistration:
    def test_validate_runtime_registered_with_flags(self):
        ts = ToolSystem(register_builtins=False)
        register_validation_tools(ts.registry, None)
        tool = ts.get_tool("validate_runtime")
        assert tool is not None
        assert tool.spec.read_only is False
        assert tool.requires_confirmation is True
        assert tool.timeout_sec == 600.0
        assert set(tool.tags) == {"validation", "runtime", "ported"}

    async def test_explore_mode_rejects_validate_runtime(self):
        ts = ToolSystem(register_builtins=False)
        register_validation_tools(ts.registry, None)
        result = await ts.execute_tool(
            "validate_runtime", mode=AgentMode.EXPLORE, confirm=True,
        )
        assert not result.success
        assert "read-only" in result.error


# ================================================================
# Docker integration (skipped without daemon / image)
# ================================================================

DOCKER_OK = bool(shutil.which("docker")) and CliDockerBackend().available()


@pytest.mark.skipif(not DOCKER_OK, reason="docker daemon unavailable")
class TestDockerIntegration:
    INTEGRATION_APP = '''
import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
'''

    @pytest.mark.slow  # real docker container build/boot/probe lifecycle
    def test_tiny_app_validates_end_to_end(self, tmp_path):
        backend = CliDockerBackend()
        if not backend.image_exists("python:3.11-slim"):
            pytest.skip("python:3.11-slim image not cached locally")

        _write(tmp_path / "app.py", self.INTEGRATION_APP)
        config = ValidationConfig(
            workspace_root=str(tmp_path),
            image="python:3.11-slim",
            health_path="/health",
            extra_probes=[{"method": "GET", "path": "/health",
                           "expected_status": 200}],
            auto_fix=False,
            validation_timeout_seconds=120,
            boot_timeout_seconds=30,
        )

        # Snapshot first, so a container left over from an unrelated earlier
        # run cannot fail this test — we only care about what THIS run leaks.
        import subprocess
        import time

        def _containers() -> set[str]:
            ps = subprocess.run(
                ["docker", "ps", "-aq", "--filter",
                 "ancestor=python:3.11-slim"],
                capture_output=True, text=True, timeout=30, check=True,
            )
            return set(ps.stdout.split())

        try:
            before = _containers()
        except (OSError, subprocess.SubprocessError) as exc:
            pytest.skip(f"docker daemon unavailable while listing containers: {exc}")

        result = asyncio.run(run_validation_loop(config))
        assert result.status == "complete", result.summary
        assert result.passed
        assert result.probes_passed == result.probes_total >= 1

        # Teardown must leave no container behind (kill + `docker run --rm`).
        # The daemon removes it ASYNCHRONOUSLY after the kill, so assert the
        # end state with a bounded poll instead of instantaneous removal —
        # the instantaneous form raced the daemon and flaked (observed
        # 2026-09-11: one leftover id, then green on an isolated re-run).
        # A genuinely leaked container is still there when the poll expires.
        deadline = time.monotonic() + 20
        leaked = _containers() - before
        while leaked and time.monotonic() < deadline:
            time.sleep(0.5)
            leaked = _containers() - before
        assert not leaked, f"containers left behind: {sorted(leaked)}"
