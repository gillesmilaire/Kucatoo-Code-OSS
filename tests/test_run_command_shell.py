"""Narrow PowerShell routing without URL or quoted-string false positives."""

from __future__ import annotations

import os

import pytest

from model_harness.tools.ported import execution

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows shell routing")


def test_powershell_variable_and_cmdlet_syntax_route_to_powershell():
    for command in (
        "$p='file.jsonl'; (Get-Item $p).Length",
        "Get-Content file.jsonl | Measure-Object",
        "echo ok; Select-String -Path file.txt -Pattern x",
    ):
        argv = execution._shell_argv(command)
        assert argv[0] in ("pwsh", "powershell")
        assert argv[1:3] == ["-NoProfile", "-Command"]


def test_cmd_syntax_stays_on_cmd():
    for command in ("dir /b templates", "netstat -ano | findstr :5000", "echo $HOME"):
        assert execution._shell_argv(command)[:2] == ["cmd.exe", "/c"]


def test_urls_do_not_trigger_powershell_routing():
    for command in (
        "curl https://example.test/Get-Content",
        "curl https://example.test/?next=$p=Get-Item",
        "echo https://example.test/select-object",
    ):
        assert execution._shell_argv(command)[:2] == ["cmd.exe", "/c"]


def test_quoted_powershell_text_does_not_trigger_routing():
    for command in (
        '"Get-Content file.txt"',
        "echo 'Get-Item secret.txt'",
        'echo "$p=Get-Content"',
        'curl "https://example.test/Get-Content?$p=1"',
    ):
        assert execution._shell_argv(command)[:2] == ["cmd.exe", "/c"]


def test_explicit_powershell_prefix_still_strips_wrapping_quotes():
    argv = execution._shell_argv('powershell -Command "Get-Item x"')
    assert argv[3] == "Get-Item x"


def test_explicit_powershell_noprofile_routes_without_cmd():
    command = (
        "powershell -NoProfile -Command 'Get-CimInstance Win32_Process "
        "-Filter \"ProcessId=35000\" | Select-Object ProcessId,CommandLine'"
    )
    argv = execution._shell_argv(command)
    assert argv[0] in ("pwsh", "powershell")
    assert argv[1:3] == ["-NoProfile", "-Command"]
    assert argv[3].startswith("Get-CimInstance Win32_Process")
    assert "Select-Object ProcessId,CommandLine" in argv[3]


def test_process_diagnostic_cmdlets_route_to_powershell():
    for command in (
        'Get-CimInstance Win32_Process -Filter "ProcessId=35000"',
        "Get-Process -Id 35000",
        "Get-NetTCPConnection -LocalPort 15545 -State Listen",
    ):
        argv = execution._shell_argv(command)
        assert argv[0] in ("pwsh", "powershell")
        assert argv[1:3] == ["-NoProfile", "-Command"]
        assert argv[3] == command
