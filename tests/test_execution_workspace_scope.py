"""Offline workspace-scope tests for ported command execution.

All shell launches are mocked. These checks cover lexical command screening
and canonical working-directory containment; they are not a substitute for
OS isolation when arbitrary code execution is allowed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from model_harness.tools import builtin as builtin_module
from model_harness.tools.ported import common as ported_common
from model_harness.tools.system import ToolSystem


@pytest.fixture(autouse=True)
def _restore_workspace_roots():
    old_builtin = builtin_module.WORKSPACE_ROOT
    old_ported = ported_common.WORKSPACE_ROOT
    old_scoped = ported_common._SCOPED_ROOT.get()
    yield
    builtin_module.WORKSPACE_ROOT = old_builtin
    ported_common.WORKSPACE_ROOT = old_ported
    ported_common._SCOPED_ROOT.set(old_scoped)


@pytest.fixture
def tool_system(tmp_path):
    return ToolSystem(workspace_root=tmp_path)


@pytest.fixture
def spawned(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(stdout="mock-ok\n", stderr="", returncode=0)

    monkeypatch.setattr(ported_common.subprocess, "run", fake_run)
    return calls


def test_run_subprocess_defaults_to_live_workspace(tmp_path, spawned):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ported_common.set_workspace_root(workspace)

    result = ported_common.run_subprocess(["tool"], tool_name="test")

    assert result == "mock-ok"
    assert Path(spawned[0][1]["cwd"]) == workspace.resolve()


def test_run_subprocess_refuses_external_cwd_before_spawning(tmp_path, spawned):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    ported_common.set_workspace_root(workspace)

    result = ported_common.run_subprocess(
        ["tool"], tool_name="test", cwd=outside,
    )

    assert "outside_workspace" in result
    assert not spawned


def test_run_subprocess_uses_scoped_root_over_stale_pin(tmp_path, spawned):
    stale = tmp_path / "stale"
    live = tmp_path / "live"
    stale.mkdir()
    live_subdir = live / "sub"
    live_subdir.mkdir(parents=True)
    ported_common.set_workspace_root(stale)
    ported_common.set_scoped_root(live)

    refused = ported_common.run_subprocess(
        ["tool"], tool_name="test", cwd=stale,
    )
    allowed = ported_common.run_subprocess(
        ["tool"], tool_name="test", cwd=live_subdir / "..",
    )

    assert "outside_workspace" in refused
    assert allowed == "mock-ok"
    assert len(spawned) == 1
    assert Path(spawned[0][1]["cwd"]) == live.resolve()


def test_run_subprocess_resolves_symlinked_cwd(tmp_path, spawned):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlinks unavailable: {exc}")
    ported_common.set_workspace_root(workspace)

    result = ported_common.run_subprocess(
        ["tool"], tool_name="test", cwd=link,
    )

    assert "outside_workspace" in result
    assert not spawned


@pytest.mark.parametrize("command", [
    "echo hello",
    "echo one && echo two",
    "type notes.txt",
    "type sub/../notes.txt",
    "cd sub && echo hello",
    "pushd sub && echo hello",
    "Set-Location -Path sub",
    "powershell -Command \"Set-Location -Path sub; echo hello\"",
    "echo hello > artifacts/out.txt",
    "echo https://example.com/a/b",
])
async def test_run_command_allows_in_workspace_commands(
    tool_system, tmp_path, spawned, command,
):
    (tmp_path / "sub").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "notes.txt").write_text("note", encoding="utf-8")

    result = await tool_system.execute_tool(
        "run_command", confirm=True, cmd=command,
    )

    assert result.success, result.error
    assert "outside_workspace" not in str(result.output)
    assert len(spawned) == 1


async def test_run_command_allows_absolute_path_inside_workspace(
    tool_system, tmp_path, spawned,
):
    inside = tmp_path / "notes with spaces.txt"
    inside.write_text("note", encoding="utf-8")

    result = await tool_system.execute_tool(
        "run_command", confirm=True, cmd=f'type "{inside}"',
    )

    assert result.success, result.error
    assert "outside_workspace" not in str(result.output)
    assert len(spawned) == 1


async def test_run_command_respects_canonical_relative_cwd(
    tool_system, tmp_path, spawned,
):
    sub = tmp_path / "sub"
    sub.mkdir()

    allowed = await tool_system.execute_tool(
        "run_command", confirm=True, cmd="type ../notes.txt", cwd="sub",
    )
    refused = await tool_system.execute_tool(
        "run_command", confirm=True, cmd="type ../../outside.txt", cwd="sub",
    )

    assert "outside_workspace" not in str(allowed.output)
    assert "outside_workspace" in str(refused.output)
    assert len(spawned) == 1
    assert Path(spawned[0][1]["cwd"]) == sub.resolve()


@pytest.mark.parametrize("command", [
    "type /etc/passwd",
    r"type C:\outside\secret.txt",
    r"type \\server\share\secret.txt",
    "echo one && type /etc/passwd",
    "type ../outside.txt",
    "cd /etc",
    "cd",
    "pushd ../outside",
    "Set-Location -Path /etc",
    "Set-Location -Path:C:/outside",
    "powershell -Command \"Set-Location -Path /etc; echo no\"",
    "sh -c 'cd ../outside'",
    "tool --output=/tmp/outside.txt",
    "tool --input=../outside.txt",
    "echo secret > /tmp/outside.txt",
    "echo secret >../outside.txt",
    "type <../outside.txt",
    "echo 'unterminated",
])
async def test_run_command_refuses_external_or_unverifiable_paths(
    tool_system, spawned, command,
):
    result = await tool_system.execute_tool(
        "run_command", confirm=True, cmd=command,
    )

    assert result.success, result.error
    assert "outside_workspace" in str(result.output)
    assert not spawned


async def test_run_command_refuses_external_cwd_before_spawning(
    tool_system, tmp_path, spawned,
):
    result = await tool_system.execute_tool(
        "run_command", confirm=True, cmd="echo no", cwd=str(tmp_path.parent),
    )

    assert "outside_workspace" in str(result.output)
    assert not spawned


@pytest.mark.parametrize("command", [
    "cd linked",
    "echo secret > linked/out.txt",
])
async def test_run_command_resolves_symlinked_targets(
    tool_system, tmp_path, spawned, command,
):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    link = tmp_path / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlinks unavailable: {exc}")

    result = await tool_system.execute_tool(
        "run_command", confirm=True, cmd=command,
    )

    assert "outside_workspace" in str(result.output)
    assert not spawned
