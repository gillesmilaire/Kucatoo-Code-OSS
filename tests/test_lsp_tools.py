"""
LSP Tools — Test Suite

Covers ``model_harness.lsp`` (client / manager / tools) and the three
ported LSP tools (lsp_definition, lsp_references, lsp_diagnostics):

  - Real client handshake against a fake stdio LSP server
    (tests/fake_lsp_server.py) driven through the REAL LspClient /
    LspManager by pointing HARNESS_LSP_PYTHON_CMD at sys.executable and
    HARNESS_LSP_PYTHON_ARGS at the fake server script
  - Definition happy path for both normalized shapes (Location and
    LocationLink), references with include_declaration, diagnostics
    collection (latest batch wins; empty batch vs no event)
  - Error strings: identifier not found, unsupported extension, server
    binary not installed, invalid identifier
  - Shutdown/exit cleanliness (no leaked server processes)
  - One opt-in integration test against a real pylsp (skips when pylsp
    is not installed)

All tests run OFFLINE — the fake server is a local subprocess speaking
Content-Length JSON-RPC; no network, no pip installs.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_lsp_tools.py -v
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from model_harness.lsp import manager as lsp_manager
from model_harness.lsp.client import LspClient, LspClientError
from model_harness.lsp.manager import _path_to_uri
from model_harness.lsp.tools import register_lsp_tools
from model_harness.tools.ported import common as ported_common
from model_harness.tools.registry import ToolRegistry

FAKE_SERVER = str(Path(__file__).parent / "fake_lsp_server.py")

SAMPLE_PY = (
    "def greet(name):\n"
    "    return f'hi {name}'\n"
    "\n"
    "\n"
    "def main():\n"
    "    print(greet('bob'))\n"
)
# "greet" occurs at (line 0, char 4) and (line 5, char 10), 0-based.


# ================================================================
# Fixtures
# ================================================================


@pytest.fixture(autouse=True)
def _restore_workspace_root():
    """Restore the ported common WORKSPACE_ROOT after each test."""
    old = ported_common.WORKSPACE_ROOT
    yield
    # Via the setter so the synced builtin WORKSPACE_ROOT is restored too.
    ported_common.set_workspace_root(old)


@pytest.fixture(autouse=True)
def _reset_lsp_manager():
    """Shut down + drop the shared LspManager after each test so no
    fake-server subprocess leaks between tests."""
    yield
    lsp_manager.reset_default_manager()


@pytest.fixture
def workspace(tmp_path):
    """A tmp workspace with a marker file and a sample Python module."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'fake-ws'\n", encoding="utf-8"
    )
    (tmp_path / "main.py").write_text(SAMPLE_PY, encoding="utf-8")
    return tmp_path


@pytest.fixture
def registry(workspace):
    """ToolRegistry with only the LSP tools, rooted at the workspace."""
    reg = ToolRegistry()
    register_lsp_tools(reg, workspace_root=workspace)
    return reg


@pytest.fixture
def fake_server(monkeypatch):
    """Route the python LSP spec at the fake server script."""
    monkeypatch.setenv("HARNESS_LSP_PYTHON_CMD", sys.executable)
    monkeypatch.setenv("HARNESS_LSP_PYTHON_ARGS", FAKE_SERVER)


def _definition_env(monkeypatch, workspace, line="0", char="4"):
    """Script the fake server to answer definition/references with a
    single Location inside main.py."""
    uri = _path_to_uri(str(workspace / "main.py"))
    monkeypatch.setenv("FAKE_LSP_DEF_TARGET_URI", uri)
    monkeypatch.setenv("FAKE_LSP_DEF_LINE", line)
    monkeypatch.setenv("FAKE_LSP_DEF_CHARACTER", char)
    return uri


# ================================================================
# Client-level handshake (real LspClient <-> fake server)
# ================================================================


class TestClientHandshake:
    def test_initialize_echo_and_shutdown(self, workspace):
        client = LspClient(
            server_name="fake-python",
            command=sys.executable,
            args=[FAKE_SERVER],
            cwd=str(workspace),
        )
        try:
            client.start()
            caps = client.initialize(
                root_uri=_path_to_uri(str(workspace)),
                capabilities={},
            )
            assert caps["capabilities"]["textDocumentSync"] == 1
            assert client.is_ready

            result = client.send_request(
                "echo", {"hello": "world"}, timeout=10.0
            )
            assert result == {"echoed": {"hello": "world"}}
        finally:
            client.shutdown()
        assert client.state == LspClient.STATE_STOPPED
        # The fake server must have exited (shutdown + exit handshake).
        assert client._proc is not None
        assert client._proc.poll() is not None


# ================================================================
# lsp_definition
# ================================================================


class TestLspDefinition:
    def test_location_shape(self, fake_server, registry, workspace,
                            monkeypatch):
        _definition_env(monkeypatch, workspace, line="0", char="4")
        out = registry.get("lsp_definition").fn("greet", "main.py")
        assert "1 definition(s) of 'greet':" in out
        assert "main.py:1:5: def greet(name):" in out

    def test_location_link_shape(self, fake_server, registry, workspace,
                                 monkeypatch):
        uri = _path_to_uri(str(workspace / "main.py"))
        monkeypatch.setenv("FAKE_LSP_DEF_RESPONSE", json.dumps({
            "targetUri": uri,
            "targetRange": {
                "start": {"line": 5, "character": 4},
                "end": {"line": 5, "character": 22},
            },
            "targetSelectionRange": {
                "start": {"line": 5, "character": 10},
                "end": {"line": 5, "character": 15},
            },
        }))
        out = registry.get("lsp_definition").fn("greet", "main.py")
        assert "1 definition(s) of 'greet':" in out
        # targetSelectionRange start, 1-based for display.
        assert "main.py:6:11:" in out
        assert "print(greet('bob'))" in out

    def test_no_definitions(self, fake_server, registry, workspace):
        # Fake server with no FAKE_LSP_DEF_* config answers null.
        out = registry.get("lsp_definition").fn("greet", "main.py")
        assert out == "No definition of 'greet' found in 'main.py'."

    def test_occurrence_index_clamped(self, fake_server, registry,
                                      workspace, monkeypatch):
        _definition_env(monkeypatch, workspace)
        # Way past the last occurrence — clamped, not an error.
        out = registry.get("lsp_definition").fn(
            "greet", "main.py", occurrence_index=99
        )
        assert "1 definition(s) of 'greet':" in out

    def test_identifier_not_found(self, registry):
        out = registry.get("lsp_definition").fn("zzz_missing", "main.py")
        assert out == "Error: identifier 'zzz_missing' not found in main.py"

    def test_invalid_name(self, registry):
        out = registry.get("lsp_definition").fn("not an ident", "main.py")
        assert out == "Error: 'not an ident' is not a valid identifier"


# ================================================================
# lsp_references
# ================================================================


class TestLspReferences:
    def test_include_declaration(self, fake_server, registry, workspace,
                                 monkeypatch):
        _definition_env(monkeypatch, workspace, line="0", char="4")
        monkeypatch.setenv("FAKE_LSP_DROP_DECL", "1")
        fn = registry.get("lsp_references").fn

        out = fn("greet", "main.py", include_declaration=True)
        assert "1 reference(s) to 'greet':" in out
        assert "main.py:1:5: def greet(name):" in out

        out = fn("greet", "main.py", include_declaration=False)
        assert out == "No references to 'greet' found in 'main.py'."


# ================================================================
# lsp_diagnostics
# ================================================================

_TWO_DIAGS = json.dumps([
    {
        "range": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 0, "character": 5},
        },
        "severity": 1,
        "message": "undefined name 'x'",
        "source": "fake",
    },
    {
        "range": {
            "start": {"line": 5, "character": 4},
            "end": {"line": 5, "character": 9},
        },
        "severity": 2,
        "message": "unused variable",
        "source": "fake",
    },
])


class TestLspDiagnostics:
    def test_collects_diagnostics(self, fake_server, registry, workspace,
                                  monkeypatch):
        monkeypatch.setenv("FAKE_LSP_DIAGNOSTICS", _TWO_DIAGS)
        out = registry.get("lsp_diagnostics").fn("main.py", wait_seconds=0.8)
        assert (
            "2 diagnostic(s) for 'main.py' "
            "(errors: 1, warnings: 1, information: 0, hints: 0):" in out
        )
        assert "main.py:1:1: [error] undefined name 'x'" in out
        assert "main.py:6:5: [warning] unused variable" in out

    def test_latest_batch_wins(self, fake_server, registry, workspace,
                               monkeypatch):
        monkeypatch.setenv("FAKE_LSP_DIAGNOSTICS", _TWO_DIAGS)
        monkeypatch.setenv("FAKE_LSP_DIAGNOSTICS_2", json.dumps([
            {
                "range": {
                    "start": {"line": 1, "character": 4},
                    "end": {"line": 1, "character": 10},
                },
                "severity": 2,
                "message": "second batch",
            },
        ]))
        out = registry.get("lsp_diagnostics").fn("main.py", wait_seconds=0.8)
        assert "1 diagnostic(s) for 'main.py'" in out
        assert "main.py:2:5: [warning] second batch" in out
        assert "undefined name" not in out

    def test_empty_batch_means_clean(self, fake_server, registry,
                                     workspace, monkeypatch):
        monkeypatch.setenv("FAKE_LSP_DIAGNOSTICS", "[]")
        out = registry.get("lsp_diagnostics").fn("main.py", wait_seconds=0.8)
        assert "empty batch" in out
        assert "may still be initializing" not in out

    def test_no_event_within_window(self, fake_server, registry, workspace):
        out = registry.get("lsp_diagnostics").fn("main.py", wait_seconds=0.5)
        assert "may still be initializing" in out
        assert "0.5s" in out

    def test_unsupported_extension(self, registry, workspace):
        (workspace / "notes.txt").write_text("hello", encoding="utf-8")
        out = registry.get("lsp_diagnostics").fn("notes.txt")
        assert out.startswith("Error: no language server for 'notes.txt'")
        assert ".py/.pyi" in out


# ================================================================
# Server-missing / shutdown behavior
# ================================================================


class TestServerMissing:
    def test_server_not_installed(self, registry, monkeypatch):
        monkeypatch.setenv(
            "HARNESS_LSP_PYTHON_CMD", "definitely-not-installed-lsp-xyz"
        )
        out = registry.get("lsp_definition").fn("greet", "main.py")
        assert out == (
            "Error: language server 'definitely-not-installed-lsp-xyz' "
            "for Python is not installed or not on PATH "
            "(set HARNESS_LSP_PYTHON_CMD to override)"
        )

    def test_references_server_not_installed(self, registry, monkeypatch):
        monkeypatch.setenv(
            "HARNESS_LSP_PYTHON_CMD", "definitely-not-installed-lsp-xyz"
        )
        out = registry.get("lsp_references").fn("greet", "main.py")
        assert out.startswith("Error: language server ")
        assert "HARNESS_LSP_PYTHON_CMD" in out


class TestShutdownCleanliness:
    def test_manager_shutdown_leaves_no_process(self, fake_server,
                                                registry, workspace,
                                                monkeypatch):
        _definition_env(monkeypatch, workspace)
        out = registry.get("lsp_definition").fn("greet", "main.py")
        assert "1 definition(s)" in out

        mgr = lsp_manager.get_default_manager()
        procs = [e.client._proc for e in list(mgr._entries.values())]
        assert procs and all(p is not None for p in procs)

        mgr.shutdown_all()
        for p in procs:
            assert p.poll() is not None  # exited — no leaked process
        with pytest.raises(LspClientError):
            mgr.get_client_for(str(workspace), "python")


# ================================================================
# Integration: real pylsp (opt-in — skips when pylsp is absent)
# ================================================================


@pytest.mark.skipif(shutil.which("pylsp") is None,
                    reason="pylsp not installed")
def test_real_pylsp_definition(registry, workspace):
    out = registry.get("lsp_definition").fn(
        "greet", "main.py", occurrence_index=1
    )
    assert "definition(s) of 'greet'" in out
    assert "main.py:1:5" in out
