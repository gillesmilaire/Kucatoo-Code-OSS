"""
Offline tests for the OSS CLI (``python app.py``): ask, agent, models,
doctor, validate, and the no-command chat default.

No network: the harness factory is monkeypatched to return a fake
mesh/framework. ``python app.py`` is imported as a plain module via
importlib so the tests run identically against the repo tree and the
OSS export.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[1]


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "kucatoo_cli", ROOT / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@pytest.fixture
def cli(monkeypatch, tmp_path):
    mod = _load_cli()
    # Persistent settings and prompt history must never touch the real profile.
    monkeypatch.setattr(mod.Path, "home", lambda: tmp_path)
    return mod


class _FakeMesh:
    async def query_complete(self, prompt, model_id=None, **kwargs):
        return SimpleNamespace(
            message="hello answer", model_used=model_id or "m1",
            cost_usd=0.001)


class _FakeFramework:
    def create_agent(self, agent_type, **kwargs):
        return SimpleNamespace()

    async def run_agent_streaming(self, agent, goal, **kwargs):
        from model_harness.agents.dtos import AgentStep
        yield AgentStep(step_number=1, thought="t", action="read_file",
                        observation="file contents")
        yield AgentStep(step_number=2, output="final answer")


class _FakeHarness:
    def __init__(self):
        self.registry = {"m1": SimpleNamespace(provider="kimi"),
                         "m2": SimpleNamespace(provider="deepseek")}
        self.provider_mesh = _FakeMesh()
        self.agent_framework = _FakeFramework()


@pytest.fixture
def fake_harness(monkeypatch, cli):
    async def _fake_build(workspace=None):
        return _FakeHarness()
    monkeypatch.setattr(cli, "_build_harness", _fake_build)


def test_ask_prints_answer(cli, fake_harness):
    result = CliRunner().invoke(cli.app, ["ask", "hi"])
    assert result.exit_code == 0
    assert "hello answer" in result.output
    assert "m1" in result.output


def test_zip_and_unzip_standalone_and_interactive_commands(cli, fake_harness, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_text("alpha", encoding="utf-8")
    runner = CliRunner()

    created = runner.invoke(cli.app, [
        "zip", "docs", "bundle.zip", "--workspace", str(tmp_path)])
    assert created.exit_code == 0
    assert (tmp_path / "bundle.zip").is_file()

    extracted = runner.invoke(cli.app, [
        "unzip", "bundle.zip", "restored", "--workspace", str(tmp_path)])
    assert extracted.exit_code == 0
    assert (tmp_path / "restored" / "a.txt").read_text(
        encoding="utf-8") == "alpha"

    interactive = runner.invoke(cli.app, [], input=(
        f'/workspace {tmp_path}\n/zip docs "second.zip"\n/exit\n'))
    assert interactive.exit_code == 0
    assert (tmp_path / "second.zip").is_file()


def test_transfer_commands_confirm_before_calling_service(cli, monkeypatch, tmp_path):
    from model_harness import archives

    calls = []

    def _upload(archive, url, *, workspace):
        calls.append(("upload", archive, url, workspace))
        return {"bytes": 10}

    def _download(url, output, *, workspace):
        calls.append(("download", url, output, workspace))
        return {"bytes": 10, "output": output}

    monkeypatch.setattr(archives, "upload_archive", _upload)
    monkeypatch.setattr(archives, "download_archive", _download)
    runner = CliRunner()
    for command in (
        ["upload", "bundle.zip", "https://example.com/upload", "--workspace", str(tmp_path)],
        ["download", "https://example.com/bundle.zip", "bundle.zip", "--workspace", str(tmp_path)],
    ):
        declined = runner.invoke(cli.app, command, input="n\n")
        assert declined.exit_code == 0
        assert "cancelled" in declined.output.lower()
        assert calls == []
        accepted = runner.invoke(cli.app, command, input="y\n")
        assert accepted.exit_code == 0
        assert len(calls) == 1
        calls.clear()


def test_certificate_and_cert_interactive_aliases(cli, fake_harness, tmp_path):
    runner = CliRunner()
    short = runner.invoke(cli.app, [], input=(
        f"/workspace {tmp_path}\n/cert\n/exit\n"))
    assert short.exit_code == 0
    assert (tmp_path / "certs" / "localhost.crt").is_file()
    assert (tmp_path / "certs" / "localhost.key").is_file()
    assert "Private key:" in short.output
    assert "BEGIN" not in short.output

    long = runner.invoke(cli.app, [], input=(
        f"/workspace {tmp_path}\n/certificate 127.0.0.1\n/exit\n"))
    assert long.exit_code == 0
    assert (tmp_path / "certs" / "127.0.0.1.crt").is_file()
    assert "self-signed" in long.output.lower()


def test_ask_logs_tokens_model_and_elapsed_time(cli, monkeypatch, tmp_path):
    from model_harness.usage import UsageLog

    class _Mesh:
        async def query_complete(self, prompt, model_id=None, **kwargs):
            return SimpleNamespace(
                message="answer", model_used="m2", cost_usd=0.001,
                tokens={"prompt": 12, "completion": 7}, elapsed_sec=0.25)

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = _Mesh()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, ["ask", "hello"])
    assert result.exit_code == 0
    events = UsageLog(tmp_path / "data" / "usage.jsonl").read()
    assert len(events) == 1
    assert events[0]["model_id"] == "m2"
    assert events[0]["provider"] == "deepseek"
    assert events[0]["prompt_tokens"] == 12
    assert events[0]["completion_tokens"] == 7
    assert events[0]["duration_ms"] == 250


def test_ask_streams_chunks_and_preserves_response_metadata(cli, monkeypatch, tmp_path):
    class _StreamingMesh:
        def __init__(self):
            self._last_successful_model = "m2"
            self._last_usage = {"prompt_tokens": 5, "completion_tokens": 7}
            self._last_cost = 0.002
            self.calls = []

        async def query(self, prompt, **kwargs):
            self.calls.append(kwargs.get("messages"))
            for chunk in ["hel", "lo", " world"]:
                yield chunk

    mesh = _StreamingMesh()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, ["ask", "hello"])
    assert result.exit_code == 0
    assert "hello world" in result.output
    assert result.output.index("hel") < result.output.index(" world")
    assert result.output.index("hello world") < result.output.index("model: m2")
    assert mesh.calls[0] is None


def test_agent_usage_is_deduplicated_and_filterable_by_views(cli, monkeypatch, tmp_path):
    from model_harness.agents.dtos import AgentStep
    from model_harness.usage import UsageLog

    class _Framework(_FakeFramework):
        async def run_agent_streaming(self, agent, goal, **kwargs):
            step = AgentStep(
                step_number=1, model_id="m2",
                token_usage={"prompt_tokens": 10, "completion_tokens": 5},
                duration_ms=25)
            yield step
            step.output = "done"
            yield step  # same step number must not create a second event

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _Framework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, [], input="\n".join([
        f"/workspace {tmp_path}",
        "do work",
        "/usage",
        "/settings",
        "/save demo",
        "/load demo",
        "/settings",
        "/exit",
    ]) + "\n")
    assert result.exit_code == 0
    events = UsageLog(tmp_path / "data" / "usage.jsonl").read()
    assert len(events) == 1
    event = events[0]
    assert event["model_id"] == "m2"
    assert event["workspace"] == str(tmp_path.resolve())
    assert event["total_tokens"] == 15
    assert event["duration_ms"] == 25
    assert "deepseek/m2" in result.output
    assert "in=10 out=5" in result.output
    assert f"session: {event['session_id']}" in result.output
    assert result.output.count(f"session: {event['session_id']}") == 2

    views = CliRunner().invoke(cli.app, [], input="\n".join([
        "/usage all",
        f"/usage workspace {tmp_path}",
        f"/usage session {event['session_id']}",
        "/usage model m2",
        "/exit",
    ]) + "\n")
    assert views.exit_code == 0
    assert views.output.count("deepseek/m2") == 4


class _MessageMesh:
    """Mesh double matching the real ProviderMesh contract: QueryResponse
    carries a Message object, not a plain string."""

    def __init__(self):
        self.seen_model_ids = []

    async def query_complete(self, prompt, model_id=None, **kwargs):
        from model_harness.core.interfaces import Message
        self.seen_model_ids.append(model_id)
        return SimpleNamespace(
            message=Message(role="assistant", content="real answer text"),
            model_used=model_id or "m1", cost_usd=0.001)


def test_ask_prints_message_content_not_repr(cli, monkeypatch):
    """Regression: chat crashed with 'can only concatenate str (not
    "Message") to str' and ask printed the Message repr, because
    QueryResponse.message is a Message object."""
    mesh = _MessageMesh()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(cli.app, ["ask", "hi"])
    assert result.exit_code == 0
    assert "real answer text" in result.output
    assert "Message(" not in result.output

    result = CliRunner().invoke(cli.app, [], input="/ask hello\n/exit\n")
    assert result.exit_code == 0
    assert "real answer text" in result.output
    # Regression: the bare chat_cmd() call from the no-command callback
    # must not leak typer's raw OptionInfo default as the model id.
    assert mesh.seen_model_ids[-1] is None


def test_agent_streams_steps_and_output(cli, fake_harness):
    result = CliRunner().invoke(
        cli.app, ["agent", "fix it", "--mode", "write_test", "-w", "."])
    assert result.exit_code == 0
    assert "action: read_file" in result.output
    assert "final answer" in result.output


def test_agent_rejects_bad_mode(cli, fake_harness):
    result = CliRunner().invoke(cli.app, ["agent", "fix it", "--mode", "nope"])
    assert result.exit_code == 2
    assert "explore" in result.output


def test_agent_auto_approve_maps_to_auto_confirm_tools(cli, monkeypatch):
    """Regression: --auto-approve was passed to create_agent as
    `auto_approve=`, which TypeError'd (agents take `auto_confirm_tools`)
    and was silently dropped — every write then blocked on 'Confirmation
    required' despite the flag."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(
        cli.app, ["agent", "do x", "--mode", "write_test", "--auto-approve"])
    assert result.exit_code == 0
    assert captured.get("auto_confirm_tools") is True
    assert "auto_approve" not in captured


def test_models_lists_registry_with_key_status(cli, monkeypatch):
    monkeypatch.setattr(cli, "_minimal_harness", _FakeHarness)
    monkeypatch.setenv("KIMI_API_KEY", "sk-test")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    result = CliRunner().invoke(cli.app, ["models"])
    assert result.exit_code == 0
    assert "m1" in result.output and "m2" in result.output
    assert "kimi" in result.output
    assert "set" in result.output


def _openrouter_harness(model_id="x-ai/grok-4.6"):
    return SimpleNamespace(
        registry={model_id: SimpleNamespace(provider="openrouter")})


def test_models_lists_openrouter_and_key_status_without_value(cli, monkeypatch):
    monkeypatch.setattr(cli, "_minimal_harness", _openrouter_harness)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-openrouter-test-secret")
    result = CliRunner().invoke(cli.app, ["models"])
    assert result.exit_code == 0
    assert "x-ai/grok-4.6" in result.output
    assert "openrouter" in result.output and "set" in result.output
    assert "sk-openrouter-test-secret" not in result.output


def test_interactive_models_lists_openrouter_offline(cli, monkeypatch):
    async def _fake_build(workspace=None):
        return _openrouter_harness()

    def _unexpected_refresh():
        raise AssertionError("interactive /models must not refresh")

    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    monkeypatch.setattr("model_harness.openrouter.catalog.refresh", _unexpected_refresh)
    result = CliRunner().invoke(cli.app, [], input="/models\n/exit\n")
    assert result.exit_code == 0
    assert "x-ai/grok-4.6" in result.output


def test_models_does_not_refresh_by_default(cli, monkeypatch):
    monkeypatch.setattr(cli, "_minimal_harness", _FakeHarness)

    def _unexpected_refresh():
        raise AssertionError("ordinary models must stay offline")

    monkeypatch.setattr("model_harness.openrouter.catalog.refresh", _unexpected_refresh)
    result = CliRunner().invoke(cli.app, ["models"])
    assert result.exit_code == 0


def test_models_refresh_calls_once_then_rebuilds_listing(cli, monkeypatch):
    events = []

    def _refresh():
        events.append("refresh")
        return {"ok": True, "count": 1, "error": None}

    def _build():
        events.append("build")
        return _openrouter_harness("acme/new-model")

    monkeypatch.setattr("model_harness.openrouter.catalog.refresh", _refresh)
    monkeypatch.setattr(cli, "_minimal_harness", _build)
    result = CliRunner().invoke(cli.app, ["models", "--refresh"])
    assert result.exit_code == 0
    assert events == ["refresh", "build"]
    assert "catalogue refreshed: 1 models" in result.output
    assert "acme/new-model" in result.output


def test_models_refresh_failure_still_lists_cached_snapshot(cli, monkeypatch):
    monkeypatch.setattr(
        "model_harness.openrouter.catalog.refresh",
        lambda: {"ok": False, "error": "offline"})
    monkeypatch.setattr(cli, "_minimal_harness", _openrouter_harness)
    result = CliRunner().invoke(cli.app, ["models", "--refresh"])
    assert result.exit_code == 0
    assert "OpenRouter refresh failed: offline" in result.output
    assert "x-ai/grok-4.6" in result.output


def test_doctor_runs_without_network(cli, monkeypatch):
    monkeypatch.setattr(cli, "_docker_ok", lambda: False)
    result = CliRunner().invoke(cli.app, ["doctor"])
    assert result.exit_code == 0
    assert "KIMI_API_KEY" in result.output
    assert "Python" in result.output


def test_validate_runs_pytest(cli, tmp_path):
    (tmp_path / "test_smoke.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["validate", str(tmp_path)])
    assert result.exit_code == 0
    assert "passed" in result.output


def test_validate_no_tests_is_not_a_failure(cli, tmp_path):
    """pytest exit 5 (no tests collected) on an empty folder must not be
    reported as 'tests failed' with a fix-it agent suggestion."""
    result = CliRunner().invoke(cli.app, ["validate", str(tmp_path)])
    assert result.exit_code == 5
    assert "no tests collected" in result.output
    assert "fix the failing tests" not in result.output


def test_agent_without_auto_approve_installs_confirmation_prompt(cli, monkeypatch):
    """Without --auto-approve the CLI must install an interactive
    confirmation_handler, otherwise every write dies on 'Confirmation
    required' with no way for the user to approve."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            agent = SimpleNamespace()
            captured["agent"] = agent
            captured.update(kwargs)
            return agent

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(cli.app, ["agent", "do x", "--mode", "write_test"])
    assert result.exit_code == 0
    handler = getattr(captured["agent"], "confirmation_handler", None)
    assert handler is not None

    # The handler approves on "y" and denies on anything else / EOF.
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert asyncio.run(handler("write_file", {"filepath": "a.py"})) is True
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert asyncio.run(handler("write_file", {"filepath": "a.py"})) is False


def test_agent_auto_approve_skips_confirmation_prompt(cli, monkeypatch):
    """With --auto-approve, tools self-confirm — no interactive handler."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            agent = SimpleNamespace()
            captured["agent"] = agent
            return agent

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(
        cli.app, ["agent", "do x", "--mode", "write_test", "--auto-approve"])
    assert result.exit_code == 0
    assert getattr(captured["agent"], "confirmation_handler", None) is None


def test_default_command_opens_chat_and_exits(cli, fake_harness, monkeypatch):
    monkeypatch.setattr("builtins.input",
                        lambda prompt="": (_ for _ in ()).throw(EOFError()))
    result = CliRunner().invoke(cli.app, [])
    assert result.exit_code == 0
    assert "Kucatoo-Code agent" in result.output
    assert "Bye." in result.output


def test_chat_help_lists_commands(cli, fake_harness, monkeypatch):
    """`/help` prints every chat command with a description; the input
    prompt is branded kucatoo>."""
    prompts = []
    inputs = iter(["/help", "/exit"])

    def _input(prompt=""):
        prompts.append(prompt)
        return next(inputs)

    monkeypatch.setattr("builtins.input", _input)
    result = CliRunner().invoke(cli.app, [])
    assert result.exit_code == 0
    assert "kucatoo> " in prompts
    for cmd in ("/help", "/models", "/model <id>", "/max-steps [n]",
                "/dir [path]", "/settings", "/rename <old> <new>",
                "/zip [source] [out]", "/unzip <archive> [out]",
                "/upload <zip> <url>", "/download <url> [zip]",
                "/gitignore", "/+gitignore <pattern>", "/-gitignore <pattern>",
                "/export …", "/import …", "/certificate [host]",
                "/cert [host]", "/usage [view]", "/exit"):
        assert cmd in result.output
    assert "switch the model" in result.output
    # /help also documents the agent modes (what each may write/run).
    for mode in ("explore", "plan", "write_no_test", "write_test"):
        assert mode in result.output
    assert "read-only" in result.output


def test_chat_session_none_without_tty(cli, monkeypatch):
    """Line reading falls back to builtin input() when stdin is not a TTY
    (pipes, tests) — arrow-key history needs a real terminal."""
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert cli._make_chat_session() is None


def test_chat_session_with_tty_uses_persistent_history(cli, monkeypatch, tmp_path):
    """On a real terminal, chat uses prompt_toolkit with a history file
    under ~/.kucatoo/ so arrow-up/down recalls previous entries.
    (PromptSession is stubbed: constructing a real one requires an actual
    Windows console, which CI/redirected stdout doesn't have.)"""
    import prompt_toolkit
    created = {}

    class _FakeSession:
        def __init__(self, history=None):
            created["history"] = history

    monkeypatch.setattr(prompt_toolkit, "PromptSession", _FakeSession)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)

    session = cli._make_chat_session()

    assert isinstance(session, _FakeSession)
    assert (tmp_path / ".kucatoo").is_dir()
    assert created["history"] is not None


def test_chat_dispatch_runs_doctor(cli, fake_harness, monkeypatch):
    """Slash-prefixed input dispatches to any CLI command in-process."""
    monkeypatch.setattr(cli, "_docker_ok", lambda: False)
    result = CliRunner().invoke(cli.app, [], input="/doctor\n/exit\n")
    assert result.exit_code == 0
    assert "API keys" in result.output
    assert "Bye." in result.output


def test_chat_dispatch_agent(cli, fake_harness):
    """`/agent "goal" ...` runs the agent command from inside chat."""
    result = CliRunner().invoke(
        cli.app, [],
        input='/agent "do x" --mode write_test --auto-approve\n/exit\n')
    assert result.exit_code == 0
    assert "final answer" in result.output
    assert "done." in result.output


def test_plain_prompt_runs_full_agent_with_chat_settings(cli, monkeypatch, tmp_path):
    """Regression: ordinary prompts must not bypass the tool-capable agent
    framework and fall back to a tool-less provider completion."""
    captured = {"goals": [], "workspaces": []}

    class _NoCompletionMesh:
        calls = 0

        async def query_complete(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("ordinary prompt used the tool-less mesh")

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured["agent_type"] = agent_type
            captured.update(kwargs)
            return SimpleNamespace()

        async def run_agent_streaming(self, agent, goal, **kwargs):
            from model_harness.agents.dtos import AgentStep
            captured["goals"].append(goal)
            yield AgentStep(
                step_number=1, action="write_file",
                action_input={"filepath": "index.html"})
            yield AgentStep(step_number=2, output="created index.html")

    mesh = _NoCompletionMesh()
    framework = _CaptureFramework()

    async def _fake_build(workspace=None):
        captured["workspaces"].append(workspace)
        h = _FakeHarness()
        h.provider_mesh = mesh
        h.agent_framework = framework
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    prompt = "create a hello world index.html file in the root of the workspace"
    inputs = "\n".join([
        "/model m2",
        "/mode write_test",
        f"/workspace {tmp_path}",
        "/max-steps 25",
        "/auto-approve",
        prompt,
        "/exit",
    ])
    result = CliRunner().invoke(cli.app, [], input=inputs + "\n")

    assert result.exit_code == 0
    assert captured["goals"] == [prompt]
    assert captured["agent_type"] == "reflective"
    assert captured["model_id"] == "m2"
    assert captured["mode"] == "write_test"
    assert captured["auto_confirm_tools"] is True
    assert captured["max_steps"] == 25
    assert captured["workspaces"][-1] == str(tmp_path)
    assert "action: write_file" in result.output
    assert "created index.html" in result.output
    assert mesh.calls == 0


def test_chat_auto_approve_toggle_applies_to_agent(cli, monkeypatch):
    """/auto-approve in chat makes subsequent /agent runs skip the y/N
    prompts, without the user typing --auto-approve each time."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    inputs = "\n".join([
        '/agent "first" --mode write_test',
        "/auto-approve",
        '/agent "second" --mode write_test',
        "/exit",
    ])
    result = CliRunner().invoke(cli.app, [], input=inputs + "\n")
    assert result.exit_code == 0
    assert "auto-approve ON" in result.output
    # The second /agent run got auto_confirm_tools=True injected.
    assert captured.get("auto_confirm_tools") is True


def test_chat_auto_approve_default_off(cli, monkeypatch):
    """Without the toggle, /agent runs install the interactive y/N
    confirmation handler instead of auto-approving."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            agent = SimpleNamespace()
            captured["agent"] = agent
            captured.update(kwargs)
            return agent

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(
        cli.app, [], input='/agent "do x" --mode write_test\n/exit\n')
    assert result.exit_code == 0
    assert captured.get("auto_confirm_tools") is False
    assert getattr(captured["agent"], "confirmation_handler", None) is not None


def test_chat_banner_and_status_line(cli, fake_harness):
    """The chat banner names code.kucatoo.ai and shows the current
    model, agent mode, and auto-approve state."""
    result = CliRunner().invoke(cli.app, [], input="/exit\n")
    assert result.exit_code == 0
    assert "code.kucatoo.ai" in result.output
    assert "model: registry default" in result.output
    assert "mode: write_no_test" in result.output
    assert "auto-approve: off" in result.output
    # The status line also advertises the two most useful chat commands.
    status = [ln for ln in result.output.splitlines() if "model:" in ln]
    assert status and "/help" in status[0] and "/auto-approve" in status[0]


def test_chat_mode_command_and_agent_injection(cli, monkeypatch):
    """/mode sets the agent mode, shown in the status line and injected
    into /agent runs that don't pass --mode explicitly."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    inputs = "/mode bogus\n/mode explore\n/agent \"do x\"\n/exit\n"
    result = CliRunner().invoke(cli.app, [], input=inputs)
    assert result.exit_code == 0
    assert "unknown mode: bogus" in result.output
    assert "mode -> explore" in result.output
    assert "mode: explore" in result.output
    assert captured.get("mode") == "explore"


def test_slash_completer_offers_chat_and_cli_commands(cli):
    """The / dropdown lists chat-native commands plus CLI commands like
    /agent, each with a description."""
    completer = cli._make_slash_completer()
    if completer is None:
        pytest.skip("prompt_toolkit not installed")
    words = set(completer.words)
    for expected in ("/help", "/model", "/mode", "/max-steps", "/dir",
                     "/settings", "/rename", "/ref", "/auto-approve", "/exit", "/agent", "/ask",
                     "/doctor", "/validate", "/zip", "/unzip", "/upload", "/download",
                     "/gitignore", "/+gitignore", "/-gitignore", "/export", "/import",
                     "/certificate", "/cert", "/usage"):
        assert expected in words
    assert "/<command>" not in words  # help template, not a real command


def test_mode_argument_completer_lists_available_modes(cli):
    from prompt_toolkit.document import Document

    completer = cli._make_slash_completer()
    if completer is None:
        pytest.skip("prompt_toolkit not installed")

    def values(text):
        return [item.text for item in completer.get_completions(
            Document(text), None)]

    assert set(values("/mode ")) == {
        "chat", "direct", "agent", "agentic", "explore", "plan",
        "write_no_test", "write_test",
    }
    assert values("/mode dir") == ["direct"]
    assert set(values("/mode agent")) == {"agent", "agentic"}
    assert "/agent" in values("/a")
    assert "/exit" in values("/e")


def test_all_slash_commands_offer_argument_guidance(cli, monkeypatch, tmp_path):
    from model_harness import references
    from model_harness.tools.ported import common

    (tmp_path / ".kucatoo" / "sessions").mkdir(parents=True)
    (tmp_path / ".kucatoo" / "sessions" / "alpha.json").write_text("{}")
    (tmp_path / "guide.txt").write_text("guide")
    (tmp_path / "bundle.zip").write_bytes(b"zip")
    (tmp_path / "nested").mkdir()
    (tmp_path / ".env").write_text("do-not-offer")
    (tmp_path / ".gitignore").write_text("dist/\n*.log\n", encoding="utf-8")
    monkeypatch.setattr(references, "list_records", lambda **kwargs: [{
        "id": "ref123", "name": "Docs", "type": "local",
    }])
    common.set_workspace_root(tmp_path)
    harness = _FakeHarness()
    completer = cli._make_slash_completer(harness, str(tmp_path))

    def values(text):
        return [item.text for item in completer.get_completions(
            Document(text), None)]

    from prompt_toolkit.document import Document
    try:
        assert set(values("/model ")) == {"m1", "m2"}
        assert {"all", "workspace", "session", "model"} <= set(values("/usage "))
        assert {"15", "20", "40", "60"} <= set(values("/max-steps "))
        assert "--mode" in values("/agent ")
        assert "alpha" in values("/load ")
        assert "alpha" in values("/save ")
        assert {"list", "add", "enable", "disable", "remove"} <= set(values("/ref "))
        assert "ref123" in values("/ref enable ")
        assert "ref123" in values("/ref disable ")
        assert "ref123" in values("/ref remove ")
        assert "guide.txt" in values("/dir ")
        assert "bundle.zip" in values("/dir ")
        assert "nested/" in values("/dir ")
        assert ".env" not in values("/dir ")
        assert "guide.txt" not in values("/unzip ")
        assert "bundle.zip" in values("/unzip ")
        assert "bundle.zip" in values("/upload ")
        assert "--plain" in values("/export ")
        assert "--force" in values("/export ")
        assert "--mode" in values("/import ")
        assert "--input" in values("/import ")
        assert "--plain" in values("/import ")
        assert "localhost" in values("/certificate ")
        assert "--days" in values("/cert ")
        assert "new" in values("/workspace ")
        assert "nested/" in values("/workspace ")
        assert "dist/" in values("/-gitignore ")
        assert "*.log" in values("/-gitignore ")
    finally:
        common.set_workspace_root(None)


async def test_mode_completer_supports_prompt_toolkit_async_driver(cli):
    from prompt_toolkit.document import Document

    completer = cli._make_slash_completer()
    if completer is None:
        pytest.skip("prompt_toolkit not installed")

    values = [item.text async for item in completer.get_completions_async(
        Document("/mode "), None)]
    assert set(values) == {
        "chat", "direct", "agent", "agentic", "explore", "plan",
        "write_no_test", "write_test",
    }


def test_unknown_slash_is_literal_text(cli, fake_harness):
    """An unknown slash-line is an ordinary agent prompt, not a CLI error."""
    result = CliRunner().invoke(cli.app, [], input="/totally-not-a-cmd hi\n/exit\n")
    assert result.exit_code == 0
    assert "No such command" not in result.output
    assert "final answer" in result.output


def test_known_slash_still_dispatches(cli, fake_harness, monkeypatch):
    monkeypatch.setattr(cli, "_docker_ok", lambda: False)
    result = CliRunner().invoke(cli.app, [], input="/doctor\n/exit\n")
    assert result.exit_code == 0
    assert "API keys" in result.output


def test_chat_workspace_command(cli, monkeypatch, tmp_path):
    """/workspace shows and sets the chat-level workspace; the value is
    injected into /agent runs that don't pass --workspace themselves."""
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            return SimpleNamespace()

    async def _fake_build(workspace=None):
        captured["ws"] = workspace
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    inputs = "\n".join([
        "/workspace no-such-dir-xyz",
        f"/workspace {tmp_path}",
        "/workspace",
        '/agent "do x"',
        "/exit",
    ])
    result = CliRunner().invoke(cli.app, [], input=inputs + "\n")
    assert result.exit_code == 0
    assert "not a directory" in result.output
    assert f"workspace -> {tmp_path}" in result.output
    assert f"workspace: {tmp_path}" in result.output
    assert captured["ws"] == str(tmp_path)


def test_chat_workspace_shown_in_status_line(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input="/exit\n")
    assert "ws: " in result.output


def test_workspace_new_creates_selects_and_persists_without_overwrite(
        cli, fake_harness, tmp_path):
    target = tmp_path / "parent" / "new project"
    collision = tmp_path / "occupied"
    collision.write_text("keep me", encoding="utf-8")
    result = CliRunner().invoke(cli.app, [], input="\n".join([
        "/workspace new",
        f'/workspace new "{target}"',
        "/workspace",
        f'/workspace new "{target}"',
        f'/workspace new "{collision}"',
        "/exit",
    ]) + "\n")

    assert result.exit_code == 0
    assert "usage: /workspace new <path>" in result.output
    assert target.is_dir()
    assert f"workspace created: {target.resolve()}" in result.output
    assert f"workspace: {target.resolve()}" in result.output
    assert result.output.count("workspace already exists:") == 2
    assert collision.read_text(encoding="utf-8") == "keep me"

    settings = json.loads((tmp_path / ".kucatoo" / "settings.json").read_text(
        encoding="utf-8"))
    assert settings["workspace"] == str(target.resolve())


def test_gitignore_add_list_remove_and_workspace_injection(cli, fake_harness, tmp_path):
    runner = CliRunner()
    added = runner.invoke(cli.app, [
        "+gitignore", "dist/", "--workspace", str(tmp_path)])
    assert added.exit_code == 0
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "dist/\n"

    result = runner.invoke(cli.app, [], input="\n".join([
        f"/workspace {tmp_path}",
        "/+gitignore dist/",
        '/+gitignore "*.log"',
        "/gitignore",
        "/-gitignore dist/",
        "/gitignore",
        "/exit",
    ]) + "\n")
    assert result.exit_code == 0
    assert "Already present: dist/" in result.output
    assert "Added: *.log" in result.output
    assert "Removed: dist/" in result.output
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "*.log\n"

    # The process entry point inserts this boundary for `python app.py -gitignore`.
    removed = runner.invoke(cli.app, [
        "--", "-gitignore", "*.log", "--workspace", str(tmp_path)])
    assert removed.exit_code == 0
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == ""


def test_settings_command_reports_live_values_without_secrets(
        cli, fake_harness, monkeypatch, tmp_path):
    monkeypatch.setenv("KIMI_API_KEY", "sk-must-not-be-printed")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    result = CliRunner().invoke(cli.app, [], input="\n".join([
        "/settings",
        "/model m2",
        "/mode explore",
        f"/workspace {workspace}",
        "/auto-approve",
        "/settings",
        "/exit",
    ]) + "\n")

    assert result.exit_code == 0
    assert "model: registry default" in result.output
    assert "model: m2" in result.output
    assert "mode: explore" in result.output
    assert f"workspace: {workspace.resolve()}" in result.output
    assert "auto-approve: on" in result.output
    assert str(tmp_path / ".kucatoo" / "settings.json") in result.output
    assert "sk-must-not-be-printed" not in result.output


def test_dir_reuses_workspace_safe_listing_tool(cli, monkeypatch, tmp_path):
    from model_harness.tools import ToolSystem
    from model_harness.tools.ported import common

    nested = tmp_path / "nested folder"
    nested.mkdir()
    (tmp_path / "root.txt").write_text("root", encoding="utf-8")
    (nested / "child.txt").write_text("child", encoding="utf-8")

    class _Mesh:
        calls = 0

        async def query_complete(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("/dir must not invoke a model")

    mesh = _Mesh()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        h.tool_system = ToolSystem(workspace_root=tmp_path)
        return h

    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    try:
        result = CliRunner().invoke(cli.app, [], input="\n".join([
            f"/workspace {tmp_path}",
            "/dir",
            '/dir "nested folder"',
            "/dir missing",
            "/dir ../outside",
            "/exit",
        ]) + "\n")
    finally:
        common.set_workspace_root(None)

    assert result.exit_code == 0
    assert "root.txt" in result.output
    assert "nested folder" in result.output
    assert "child.txt" in result.output
    assert "Directory 'missing' not found" in result.output
    assert "dir error:" in result.output
    assert mesh.calls == 0


def test_max_steps_validation_and_explicit_agent_override(cli, monkeypatch):
    captured = []

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured.append(kwargs["max_steps"])
            return SimpleNamespace()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)

    result = CliRunner().invoke(cli.app, [], input="\n".join([
        "/max-steps nope",
        "/max-steps 0",
        "/max-steps 25",
        "/max-steps",
        '/agent "first"',
        '/agent "second" --max-steps 7',
        "/exit",
    ]) + "\n")
    assert result.exit_code == 0
    assert result.output.count("max-steps must be a positive integer") == 2
    assert "max steps: 25" in result.output
    assert captured == [25, 7]

    invalid = CliRunner().invoke(
        cli.app, ["agent", "do x", "--max-steps", "0"])
    assert invalid.exit_code == 2
    assert "--max-steps must be a positive integer" in invalid.output


def test_cap_question_handler_maps_choices_and_eof_to_stop(
        cli, monkeypatch, capsys):
    captured = {}

    class _CaptureFramework(_FakeFramework):
        def create_agent(self, agent_type, **kwargs):
            captured["agent"] = SimpleNamespace()
            return captured["agent"]

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.agent_framework = _CaptureFramework()
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    result = CliRunner().invoke(
        cli.app, ["agent", "do x", "--auto-approve"])
    assert result.exit_code == 0
    handler = captured["agent"].question_handler
    assert handler is cli._ask_user

    choices = ["Continue with 20 more steps", "Continue with 60 more steps", "Stop"]
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    answer = asyncio.run(handler("Reached max steps", choices, False))
    assert answer == "Continue with 20 more steps"
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert asyncio.run(handler("Reached max steps", choices, False)) == "Stop"
    output = capsys.readouterr().out
    assert "1. Continue with 20 more steps" in output
    assert "2. Continue with 60 more steps" in output
    assert "3. Stop" in output


def test_chat_settings_persist_between_sessions(cli, fake_harness, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = CliRunner()
    first = runner.invoke(cli.app, [], input="\n".join([
        "/model m2",
        "/mode write_test",
        f"/workspace {workspace}",
        "/max-steps 25",
        "/auto-approve",
        "/exit",
    ]) + "\n")
    assert first.exit_code == 0

    settings_path = tmp_path / ".kucatoo" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings == {
        "model": "m2",
        "mode": "write_test",
        "workspace": str(workspace.resolve()),
        "auto_approve": True,
        "max_steps": 25,
        "interaction_mode": "agent",
    }

    # A fresh CLI invocation restores all settings without a named /load.
    second = runner.invoke(cli.app, [], input="/exit\n")
    assert second.exit_code == 0
    assert "model: m2" in second.output
    assert f"mode: write_test · ws: {workspace.resolve()}" in second.output
    assert "steps: 25" in second.output
    assert "auto-approve: on" in second.output


def test_direct_chat_mode_uses_mesh_history_without_agent_and_persists(
        cli, monkeypatch, tmp_path):
    from model_harness.usage import UsageLog

    class _DirectMesh:
        def __init__(self):
            self.calls = []

        async def query_complete(self, prompt, model_id=None, **kwargs):
            self.calls.append(kwargs.get("messages"))
            count = len(self.calls)
            return SimpleNamespace(
                message=f"direct answer {count}", model_used="m1",
                cost_usd=0.001, tokens={"prompt": 3, "completion": 4},
                elapsed_sec=0.25)

    class _ForbiddenFramework:
        calls = 0

        def create_agent(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("direct chat must not construct an agent")

    mesh = _DirectMesh()
    framework = _ForbiddenFramework()

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        h.agent_framework = framework
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, [], input="\n".join([
        "/mode direct",
        "first",
        "second",
        "/save demo",
        "/load demo",
        "/exit",
    ]) + "\n")

    assert result.exit_code == 0
    assert "direct answer 1" in result.output
    assert "direct answer 2" in result.output
    assert "interaction -> chat" in result.output
    assert framework.calls == 0
    assert mesh.calls[0] == [{"role": "user", "content": "first"}]
    assert mesh.calls[1] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "direct answer 1"},
        {"role": "user", "content": "second"},
    ]
    settings = json.loads((tmp_path / ".kucatoo" / "settings.json").read_text(
        encoding="utf-8"))
    assert settings["interaction_mode"] == "chat"
    event = UsageLog(tmp_path / "data" / "usage.jsonl").read()[0]
    assert event["prompt_tokens"] == 3
    assert event["completion_tokens"] == 4
    assert event["duration_ms"] == 250

    restored = CliRunner().invoke(cli.app, [], input="/exit\n")
    assert "interaction: chat" in restored.output

    agentic = CliRunner().invoke(cli.app, [], input="/mode agentic\n/exit\n")
    assert "interaction -> agent" in agentic.output
    settings = json.loads((tmp_path / ".kucatoo" / "settings.json").read_text(
        encoding="utf-8"))
    assert settings["interaction_mode"] == "agent"


def test_workspace_https_adds_read_only_ref_without_moving_local_root(
        cli, fake_harness, tmp_path):
    from model_harness import references

    references.set_data_dir(tmp_path / "data")
    references.set_principal("local-cli", True)
    local_root = Path.cwd().resolve()
    try:
        result = CliRunner().invoke(cli.app, [], input=(
            "/workspace https://adaptchangeconsulting.ca/\n/workspace\n/exit\n"))
        assert result.exit_code == 0
        assert "not a directory" not in result.output
        assert "web workspace -> https://adaptchangeconsulting.ca/" in result.output
        assert f"local workspace unchanged: {local_root}" in result.output
        assert f"workspace: {local_root}" in result.output

        records = references.list_records(active_workspace=local_root)
        assert len(records) == 1
        assert records[0]["type"] == "web"
        assert records[0]["source"] == {
            "url": "https://adaptchangeconsulting.ca/"}
        assert records[0]["scope"] == "current_workspace"
        assert records[0]["read_only"] is True
    finally:
        references.clear_principal()
        references.set_data_dir(None)


def test_ref_add_list_and_manage_persistent_grants(cli, fake_harness, tmp_path):
    """/ref manages real persisted grants without fetching web sources."""
    from model_harness import references

    docs = tmp_path / "reference docs"
    docs.mkdir()
    (docs / "a.txt").write_text("reference text", encoding="utf-8")
    (tmp_path / "guide.txt").write_text("guide", encoding="utf-8")
    references.set_data_dir(tmp_path / "data")
    references.set_principal("local-cli", True)
    runner = CliRunner()
    try:
        inputs = "\n".join([
            f"/workspace {tmp_path}",
            '/ref add "reference docs" --name "Project docs"',
            "/ref guide.txt",
            "/ref add https://example.com/docs --name Web --global",
            "/ref",
            "/exit",
        ])
        result = runner.invoke(cli.app, [], input=inputs + "\n")
        assert result.exit_code == 0
        assert "Project docs" in result.output
        assert "reference added" in result.output
        assert "read-only" in result.output
        assert "https://example.com/docs" in result.output

        records = references.list_records(active_workspace=tmp_path)
        assert len(records) == 3
        local = next(r for r in records if r["name"] == "Project docs")
        shorthand = next(r for r in records if r["name"] == "guide.txt")
        web = next(r for r in records if r["name"] == "Web")
        assert local["source"]["path"] == str(docs.resolve())
        assert local["scope"] == "current_workspace"
        assert shorthand["source"]["path"] == str((tmp_path / "guide.txt").resolve())
        assert web["scope"] == "any_workspace"
        assert all(r["read_only"] for r in records)

        result = runner.invoke(cli.app, [], input=(
            f"/ref disable {local['id']}\n/ref enable {local['id']}\n"
            f"/ref remove {local['id']}\n/ref\n/exit\n"))
        assert result.exit_code == 0
        assert "reference disabled" in result.output
        assert "reference enabled" in result.output
        assert "reference removed" in result.output
        remaining = references.list_records(active_workspace=tmp_path)
        assert {r["id"] for r in remaining} == {shorthand["id"], web["id"]}
        assert (docs / "a.txt").read_text(encoding="utf-8") == "reference text"
    finally:
        references.clear_principal()
        references.set_data_dir(None)


def test_ref_reports_usage_and_source_errors(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input=(
        "/ref add\n/ref add http://example.com/docs\n/ref remove\n/exit\n"))
    assert result.exit_code == 0
    assert "Usage: /ref" in result.output
    assert "web references require an HTTPS URL" in result.output


def test_ref_preserves_unquoted_absolute_path_backslashes(cli, fake_harness, tmp_path):
    """Regression: POSIX shlex turned F:\\Kucatoo into F:Kucatoo."""
    from model_harness import references

    source = tmp_path / "KH-1"
    source.mkdir()
    references.set_data_dir(tmp_path / "data")
    references.set_principal("local-cli", True)
    try:
        # str(WindowsPath) supplies the unquoted drive/backslash form users type.
        result = CliRunner().invoke(cli.app, [], input=f"/ref {source}\n/exit\n")
        assert result.exit_code == 0
        assert "ref error" not in result.output
        records = references.list_records(active_workspace=tmp_path)
        assert len(records) == 1
        assert records[0]["source"]["path"] == str(source.resolve())
    finally:
        references.clear_principal()
        references.set_data_dir(None)


def test_build_harness_initializes_local_reference_principal(cli, monkeypatch, tmp_path):
    from model_harness import factory, references

    async def _fake_create(*, workspace_root):
        assert workspace_root == tmp_path.resolve()
        return _FakeHarness()

    monkeypatch.setattr(factory, "create_agent_harness", _fake_create)
    try:
        harness = asyncio.run(cli._build_harness(str(tmp_path)))
        assert isinstance(harness, _FakeHarness)
        assert references.current_identity() == "local-cli"
        assert references._CRAWL_CONSENT.get() is cli._crawl_consent
    finally:
        references.clear_principal()
        references.clear_crawl_consent_handler()


def test_crawl_consent_shows_robots_and_honors_no_yes_eof(
        cli, monkeypatch, capsys):
    request = {
        "url": "https://example.com/docs",
        "robots": {
            "url": "https://example.com/robots.txt",
            "allowed": False,
            "content": "User-agent: *\nDisallow: /docs",
        },
    }
    answers = iter(["n", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert cli._crawl_consent(request) is False
    assert cli._crawl_consent(request) is True
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert cli._crawl_consent(request) is False

    output = capsys.readouterr().out
    assert "robots.txt" in output
    assert "Disallow: /docs" in output
    assert "disallowed" in output
    assert "authorized" in output


def test_run_reuses_single_event_loop(cli):
    """_run must not create+close a fresh loop per call — long-lived
    httpx/OpenAI clients outlive one loop and crash on close ("Event
    loop is closed" on Windows)."""
    async def _get_loop():
        import asyncio as _a
        return _a.get_running_loop()

    try:
        l1 = cli._run(_get_loop())
        l2 = cli._run(_get_loop())
        assert l1 is l2
        assert not l1.is_closed()
    finally:
        # Leave no closed/leaked loop behind for other tests.
        if cli._loop is not None and not cli._loop.is_closed():
            cli._loop.close()
        cli._loop = None


class _HistMesh:
    """Mesh double used by the explicit tool-less compaction call."""

    def __init__(self):
        self.calls = []

    async def query_complete(self, prompt, model_id=None, **kwargs):
        self.calls.append(kwargs.get("messages"))
        return SimpleNamespace(
            message=f"answer {len(self.calls)}", model_used="m1", cost_usd=0.0)


class _HistFramework:
    """Agent double that records goals and returns numbered final answers."""

    def __init__(self, fail_first=False):
        self.goals = []
        self._fail_first = fail_first

    def create_agent(self, agent_type, **kwargs):
        return SimpleNamespace()

    async def run_agent_streaming(self, agent, goal, **kwargs):
        from model_harness.agents.dtos import AgentStep
        self.goals.append(goal)
        if self._fail_first and len(self.goals) == 1:
            raise RuntimeError("boom")
        yield AgentStep(step_number=1, output=f"answer {len(self.goals)}")


def _hist_harness(cli, monkeypatch, mesh, *, fail_first=False):
    framework = _HistFramework(fail_first=fail_first)

    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        h.agent_framework = framework
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)
    return framework


def test_chat_keeps_conversation_context(cli, monkeypatch):
    """Each agent turn receives the earlier user/assistant messages as
    context together with the current request."""
    framework = _hist_harness(cli, monkeypatch, _HistMesh())

    result = CliRunner().invoke(cli.app, [], input="first\nsecond\n/exit\n")

    assert result.exit_code == 0
    assert framework.goals[0] == "first"
    assert "USER:\nfirst" in framework.goals[1]
    assert "ASSISTANT:\nanswer 1" in framework.goals[1]
    assert framework.goals[1].endswith("CURRENT REQUEST:\nsecond")


def test_chat_clear_resets_context(cli, monkeypatch):
    framework = _hist_harness(cli, monkeypatch, _HistMesh())

    result = CliRunner().invoke(
        cli.app, [], input="first\n/clear\nsecond\n/exit\n")

    assert "conversation cleared" in result.output
    assert framework.goals == ["first", "second"]


def test_failed_turn_does_not_poison_history(cli, monkeypatch):
    """A failed agent run must not leave its user message (or a phantom
    answer) in the conversation."""
    framework = _hist_harness(
        cli, monkeypatch, _HistMesh(), fail_first=True)

    result = CliRunner().invoke(cli.app, [], input="first\nsecond\n/exit\n")

    assert result.exit_code == 0
    assert "error: boom" in result.output
    assert framework.goals == ["first", "second"]


def test_help_with_topic_chat_command(cli, fake_harness):
    result = CliRunner().invoke(
        cli.app, [], input="/help mode\n/help ref\n/exit\n")
    assert result.exit_code == 0
    assert "Usage: /mode" in result.output
    assert "write_test" in result.output
    assert "chat/direct" in result.output
    assert "agent/agentic" in result.output
    assert "Usage: /ref" in result.output
    assert "read-only reference" in result.output


def test_help_with_topic_cli_command(cli, fake_harness):
    """`/help agent` renders the agent command's own --help."""
    result = CliRunner().invoke(cli.app, [], input="/help agent\n/exit\n")
    assert result.exit_code == 0
    # Rich wraps/boxes help differently by console width, so assert on
    # tokens that survive any layout rather than the usage line.
    assert "GOAL" in result.output
    assert "--mode" in result.output


def test_help_with_unknown_topic(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input="/help bogus\n/exit\n")
    assert result.exit_code == 0
    assert "unknown command: bogus" in result.output


def test_compact_replaces_history_with_summary(cli, monkeypatch):
    """/compact sends the history for summarization, then replaces it
    with a single system message carrying the summary."""
    mesh = _HistMesh()
    framework = _hist_harness(cli, monkeypatch, mesh)

    result = CliRunner().invoke(
        cli.app, [], input="first\n/compact\nthird\n/exit\n")

    assert result.exit_code == 0
    assert "compacted" in result.output
    assert framework.goals[0] == "first"
    # The compact call contains the first agent turn plus the instruction.
    assert len(mesh.calls) == 1
    assert mesh.calls[0][:2] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer 1"},
    ]
    assert mesh.calls[0][-1]["role"] == "user"
    assert "Summarize the conversation" in mesh.calls[0][-1]["content"]
    # The next agent run receives only the system summary as prior context.
    assert "SYSTEM:\nSummary of the earlier conversation:\nanswer 1" in framework.goals[1]
    assert framework.goals[1].endswith("CURRENT REQUEST:\nthird")


def test_compact_with_empty_history(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input="/compact\n/exit\n")
    assert result.exit_code == 0
    assert "nothing to compact" in result.output


def test_session_save_list_load_delete(cli, monkeypatch, tmp_path):
    """Full session lifecycle: save → list → clear → load restores the
    conversation → delete removes the file."""
    framework = _hist_harness(cli, monkeypatch, _HistMesh())
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)

    inputs = "\n".join([
        "/max-steps 25",
        "hello there",
        "/save demo",
        "/sessions",
        "/clear",
        "/max-steps 5",
        "/load demo",
        "again",
        "/delete demo",
        "/load demo",
        "/exit",
    ])
    result = CliRunner().invoke(cli.app, [], input=inputs + "\n")

    assert result.exit_code == 0
    assert "saved 'demo' (2 messages)" in result.output
    assert "demo" in result.output
    assert "loaded 'demo' (2 messages)" in result.output
    assert "deleted 'demo'" in result.output
    assert "no session named 'demo'" in result.output
    # After /load, the next agent run receives the restored history.
    assert "USER:\nhello there" in framework.goals[-1]
    assert "ASSISTANT:\nanswer 1" in framework.goals[-1]
    assert framework.goals[-1].endswith("CURRENT REQUEST:\nagain")
    assert not (tmp_path / ".kucatoo" / "sessions" / "demo.json").exists()
    settings = json.loads((tmp_path / ".kucatoo" / "settings.json").read_text(
        encoding="utf-8"))
    assert settings["max_steps"] == 25


def test_rename_session_preserves_json_and_rejects_failures(
        cli, monkeypatch, tmp_path):
    framework = _hist_harness(cli, monkeypatch, _HistMesh())
    sessions = tmp_path / ".kucatoo" / "sessions"
    sessions.mkdir(parents=True)
    source = sessions / "demo.json"
    payload = {
        "saved_at": "2026-01-01T00:00:00",
        "model": None,
        "model_label": "registry default",
        "mode": "write_no_test",
        "workspace": str(tmp_path),
        "auto_approve": False,
        "max_steps": 25,
        "history": [{"role": "user", "content": "from demo"}],
    }
    source.write_text(json.dumps(payload), encoding="utf-8")
    original = source.read_bytes()
    destination = sessions / "other.json"
    destination.write_text("destination must survive", encoding="utf-8")

    result = CliRunner().invoke(cli.app, [], input="\n".join([
        "/rename demo main",
        "/load main",
        "/rename missing nope",
        "/rename main other",
        "/rename ../bad name",
        "/rename",
        "/exit",
    ]) + "\n")

    assert result.exit_code == 0
    assert "renamed 'demo' -> 'main'" in result.output
    assert "loaded 'main' (1 messages)" in result.output
    assert not source.exists()
    assert (sessions / "main.json").read_bytes() == original
    assert destination.read_text(encoding="utf-8") == "destination must survive"
    assert "no session named 'missing'" in result.output
    assert "session already exists: 'other'" in result.output
    assert "session names may contain" in result.output
    assert "usage: /rename <old> <new>" in result.output
    assert framework.goals == []  # /load itself does not start an agent run


def test_session_rejects_unsafe_names(cli, monkeypatch, tmp_path):
    _hist_harness(cli, monkeypatch, _HistMesh())
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)

    result = CliRunner().invoke(
        cli.app, [], input="/save ../evil\n/delete ../evil\n/exit\n")

    assert result.exit_code == 0
    assert result.output.count("session names may contain") == 2
    assert not (tmp_path / ".kucatoo" / "evil.json").exists()


def test_sessions_empty_list(cli, monkeypatch, tmp_path):
    _hist_harness(cli, monkeypatch, _HistMesh())
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)

    result = CliRunner().invoke(cli.app, [], input="/sessions\n/exit\n")

    assert "no saved sessions" in result.output
