"""The builtin tools' workspace root must follow the LIVE workspace.

Live 2026-09-28: an agent run inside the active project P1-Test wrote
``fib.py`` into the DEFAULT workspace (/data/workspace) while every other
tool (reads, tests, run_command) resolved the active project — the builtin
``WORKSPACE_ROOT`` global had gone stale while the ported root followed the
activation. The fix makes the live root the single source of truth; these
tests pin that contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from model_harness.tools import builtin
from model_harness.tools.ported import common as ported_common


@pytest.fixture(autouse=True)
def _clean_roots():
    saved_builtin = builtin.WORKSPACE_ROOT
    saved_ported = ported_common.WORKSPACE_ROOT
    yield
    builtin.WORKSPACE_ROOT = saved_builtin
    ported_common.WORKSPACE_ROOT = saved_ported


def test_builtin_follows_the_activation_even_when_its_global_is_stale(tmp_path):
    """The exact live failure: builtin pinned to the OLD root (stale),
    the activation pin moved to the project — builtin must follow."""
    default_ws = tmp_path / "default-workspace"
    project_ws = tmp_path / "P1-Test"
    default_ws.mkdir()
    project_ws.mkdir()

    builtin.WORKSPACE_ROOT = default_ws            # stale registration pin
    ported_common.WORKSPACE_ROOT = project_ws      # the live activation

    assert builtin._get_workspace_root().resolve() == project_ws.resolve()


def test_write_file_lands_in_the_live_workspace(tmp_path):
    """End to end: a builtin write_file must land inside the active
    workspace, never in the stale one (fib.py was orphaned by this)."""
    default_ws = tmp_path / "default-workspace"
    project_ws = tmp_path / "P1-Test"
    default_ws.mkdir()
    project_ws.mkdir()

    builtin.WORKSPACE_ROOT = default_ws
    ported_common.WORKSPACE_ROOT = project_ws

    from model_harness.tools.builtin import _resolve_path

    target = _resolve_path("fib.py", "write_file")
    assert target.resolve().is_relative_to(project_ws.resolve())
    assert not target.resolve().is_relative_to(default_ws.resolve())


def test_standalone_pin_still_wins_when_nothing_is_live(tmp_path):
    """Standalone ToolSystem use (explicit ws, no web app, nothing ever
    activated): the registration pin remains the root."""
    explicit = tmp_path / "standalone"
    explicit.mkdir()
    ported_common.WORKSPACE_ROOT = None           # nothing live
    builtin.WORKSPACE_ROOT = explicit

    assert builtin._get_workspace_root().resolve() == explicit.resolve()


def test_scoped_guest_override_wins_over_everything(tmp_path):
    scoped = tmp_path / "guest-sandbox"
    scoped.mkdir()
    ported_common._SCOPED_ROOT.set(scoped)
    try:
        assert builtin._get_workspace_root().resolve() == scoped.resolve()
    finally:
        ported_common._SCOPED_ROOT.set(None)
