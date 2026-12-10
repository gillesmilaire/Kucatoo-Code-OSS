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
def cli():
    return _load_cli()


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

    result = CliRunner().invoke(cli.app, [], input="hello\n/exit\n")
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
    assert "Kucatoo-Code chat" in result.output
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
    for cmd in ("/help", "/models", "/model <id>", "/exit"):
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
    for expected in ("/help", "/model", "/mode", "/auto-approve",
                     "/exit", "/agent", "/ask", "/doctor", "/validate"):
        assert expected in words
    assert "/<command>" not in words  # help template, not a real command


def test_unknown_slash_is_literal_text(cli, fake_harness):
    """A slash-line that isn't a known command goes to the model as a
    normal message — the '/' is just a '/'."""
    result = CliRunner().invoke(cli.app, [], input="/totally-not-a-cmd hi\n/exit\n")
    assert result.exit_code == 0
    assert "No such command" not in result.output
    assert "hello answer" in result.output  # answered by the (fake) model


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
    """Mesh double that records the messages array of every call."""

    def __init__(self, fail_first=False):
        self.calls = []
        self._fail_first = fail_first

    async def query_complete(self, prompt, model_id=None, **kwargs):
        self.calls.append(kwargs.get("messages"))
        if self._fail_first and len(self.calls) == 1:
            raise RuntimeError("boom")
        return SimpleNamespace(
            message=f"answer {len(self.calls)}", model_used="m1", cost_usd=0.0)


def _hist_harness(cli, monkeypatch, mesh):
    async def _fake_build(workspace=None):
        h = _FakeHarness()
        h.provider_mesh = mesh
        return h
    monkeypatch.setattr(cli, "_build_harness", _fake_build)


def test_chat_keeps_conversation_context(cli, monkeypatch):
    """Each chat turn sends the full conversation (prior user+assistant
    messages plus the current line) to the model."""
    mesh = _HistMesh()
    _hist_harness(cli, monkeypatch, mesh)

    result = CliRunner().invoke(cli.app, [], input="first\nsecond\n/exit\n")

    assert result.exit_code == 0
    assert mesh.calls[0] == [{"role": "user", "content": "first"}]
    assert mesh.calls[1] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer 1"},
        {"role": "user", "content": "second"},
    ]


def test_chat_clear_resets_context(cli, monkeypatch):
    mesh = _HistMesh()
    _hist_harness(cli, monkeypatch, mesh)

    result = CliRunner().invoke(
        cli.app, [], input="first\n/clear\nsecond\n/exit\n")

    assert "conversation cleared" in result.output
    assert mesh.calls[1] == [{"role": "user", "content": "second"}]


def test_failed_turn_does_not_poison_history(cli, monkeypatch):
    """A failed query must not leave its user message (or a phantom
    answer) in the conversation."""
    mesh = _HistMesh(fail_first=True)
    _hist_harness(cli, monkeypatch, mesh)

    result = CliRunner().invoke(cli.app, [], input="first\nsecond\n/exit\n")

    assert result.exit_code == 0
    assert "error: boom" in result.output
    assert mesh.calls[1] == [{"role": "user", "content": "second"}]


def test_help_with_topic_chat_command(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input="/help mode\n/exit\n")
    assert result.exit_code == 0
    assert "Usage: /mode" in result.output
    assert "write_test" in result.output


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
    _hist_harness(cli, monkeypatch, mesh)

    result = CliRunner().invoke(
        cli.app, [], input="first\n/compact\nthird\n/exit\n")

    assert result.exit_code == 0
    assert "compacted" in result.output
    # Turn 1: just the user message.
    assert mesh.calls[0] == [{"role": "user", "content": "first"}]
    # The compact call: prior history + the summarize instruction.
    assert mesh.calls[1][-1]["role"] == "user"
    assert "Summarize the conversation" in mesh.calls[1][-1]["content"]
    # Turn 3: history is now [system summary, current message].
    assert mesh.calls[2][0]["role"] == "system"
    assert "answer 2" in mesh.calls[2][0]["content"]  # the model's summary
    assert mesh.calls[2][-1] == {"role": "user", "content": "third"}


def test_compact_with_empty_history(cli, fake_harness):
    result = CliRunner().invoke(cli.app, [], input="/compact\n/exit\n")
    assert result.exit_code == 0
    assert "nothing to compact" in result.output


def test_session_save_list_load_delete(cli, monkeypatch, tmp_path):
    """Full session lifecycle: save → list → clear → load restores the
    conversation → delete removes the file."""
    mesh = _HistMesh()
    _hist_harness(cli, monkeypatch, mesh)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)

    inputs = "\n".join([
        "hello there",
        "/save demo",
        "/sessions",
        "/clear",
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
    # After /load, the next query sees the restored history.
    assert mesh.calls[-1][0] == {"role": "user", "content": "hello there"}
    assert mesh.calls[-1][-1] == {"role": "user", "content": "again"}
    assert not (tmp_path / ".kucatoo" / "sessions" / "demo.json").exists()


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
