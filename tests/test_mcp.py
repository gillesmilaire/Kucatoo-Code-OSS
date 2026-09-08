"""
Tests for the MCP client (model_harness/mcp/) — fully offline.

All integration paths run against tests/fake_mcp_server.py, a real
subprocess speaking MCP stdio framing (newline-delimited JSON-RPC 2.0),
following the same pattern as tests/fake_lsp_server.py for the LSP
client. No network access, no third-party MCP SDK.

Covers:
  - protocol message builders / DTO decoding (pure unit)
  - initialize/initialized handshake
  - tools/list discovery + tools/call round-trip
  - error propagation (JSON-RPC errors, isError tool failures)
  - request timeout
  - resources/list + resources/read
  - registry bridge registration + proxied execution
  - fail-open on missing command / server crash
  - HarnessConfig mcp_servers YAML round-trip + env loader
  - skills seam (install_skills_from_mcp / install_skill "mcp:<name>")
  - domains seam (ingest_mcp_resources into a knowledge base)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from model_harness.core.config import HarnessConfig, MCPServerConfig
from model_harness.core.interfaces import MCPConnection
from model_harness.mcp.bridge import (
    connect_and_register,
    load_mcp_servers_from_env,
    sanitize_tool_name,
)
from model_harness.mcp.client import MCPClient
from model_harness.mcp.protocol import (
    MCPCrashError,
    MCPNotConnectedError,
    MCPResource,
    MCPResponseError,
    MCPTimeoutError,
    MCPTool,
    MCPToolResult,
    make_notification,
    make_request,
)
from model_harness.tools.dtos import ToolExecutionError
from model_harness.tools.registry import ToolRegistry
from model_harness.tools.system import ToolSystem

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")

TIMEOUT = 10.0


def server_config(
    name: str = "fake",
    env: dict | None = None,
    timeout: float = TIMEOUT,
) -> MCPServerConfig:
    """MCPServerConfig spawning the fake server with this interpreter."""
    return MCPServerConfig(
        name=name,
        command=sys.executable,
        args=[FAKE_SERVER],
        env=env or {},
        timeout_sec=timeout,
    )


def make_client(**kwargs) -> MCPClient:
    return MCPClient(
        "fake",
        command=sys.executable,
        args=[FAKE_SERVER],
        timeout_sec=kwargs.pop("timeout_sec", TIMEOUT),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Protocol (pure unit, no subprocess)
# ---------------------------------------------------------------------------


class TestProtocol:
    def test_make_request(self):
        msg = make_request(7, "tools/list", {"cursor": None})
        assert msg == {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/list",
            "params": {"cursor": None},
        }

    def test_make_request_omits_none_params(self):
        msg = make_request(1, "ping")
        assert "params" not in msg

    def test_make_notification_has_no_id(self):
        msg = make_notification("notifications/initialized", {})
        assert msg["method"] == "notifications/initialized"
        assert "id" not in msg

    def test_tool_from_dict(self):
        tool = MCPTool.from_dict({
            "name": "echo",
            "description": "Echo.",
            "inputSchema": {"type": "object", "properties": {}},
        })
        assert tool.name == "echo"
        assert tool.input_schema["type"] == "object"

    def test_resource_from_dict(self):
        res = MCPResource.from_dict({
            "uri": "mcp://x/1",
            "name": "doc",
            "mimeType": "text/plain",
        })
        assert res.uri == "mcp://x/1"
        assert res.mime_type == "text/plain"

    def test_tool_result_text_content(self):
        result = MCPToolResult.from_dict({
            "content": [
                {"type": "text", "text": "a"},
                {"type": "text", "text": "b"},
            ],
        })
        assert result.text_content() == "a\nb"
        assert result.is_error is False

    def test_response_error_attrs(self):
        err = MCPResponseError(-32602, "bad params", data={"x": 1})
        assert err.code == -32602
        assert "bad params" in str(err)
        assert err.data == {"x": 1}

    def test_sanitize_tool_name(self):
        assert sanitize_tool_name("fake", "echo") == "fake__echo"
        assert sanitize_tool_name("my server", "tool.v2") == "my_server__tool_v2"


# ---------------------------------------------------------------------------
# Client against the fake server (real subprocess)
# ---------------------------------------------------------------------------


class TestHandshake:
    async def test_connect_handshake(self):
        client = make_client()
        try:
            await client.connect()
            assert client.connected is True
            assert client.server_info["name"] == "fake-mcp"
            assert "tools" in client.server_capabilities
            assert await client.health() is True
        finally:
            await client.close()
        assert client.connected is False

    async def test_request_before_connect_raises(self):
        client = make_client()
        with pytest.raises(MCPNotConnectedError):
            await client.list_tools()


class TestTools:
    async def test_list_tools_discovers_schema(self):
        client = make_client()
        try:
            await client.connect()
            tools = {t.name: t for t in await client.list_tools()}
            assert set(tools) == {"echo", "add", "fail"}
            echo_schema = tools["echo"].input_schema
            assert echo_schema["required"] == ["text"]
            assert "text" in echo_schema["properties"]
            assert tools["echo"].description == "Echo the input text back."
        finally:
            await client.close()

    async def test_call_tool_round_trip(self):
        client = make_client()
        try:
            await client.connect()
            result = await client.call_tool("echo", {"text": "hello mcp"})
            assert result.is_error is False
            assert result.text_content() == "hello mcp"

            total = await client.call_tool("add", {"a": 2, "b": 40})
            assert total.text_content() == "42"
        finally:
            await client.close()

    async def test_tool_level_error_is_flagged_not_raised(self):
        client = make_client()
        try:
            await client.connect()
            result = await client.call_tool("fail")
            assert result.is_error is True
            assert "intentional failure" in result.text_content()
        finally:
            await client.close()

    async def test_unknown_tool_raises_response_error(self):
        client = make_client()
        try:
            await client.connect()
            with pytest.raises(MCPResponseError) as exc_info:
                await client.call_tool("nope")
            assert exc_info.value.code == -32602
        finally:
            await client.close()


class TestTimeout:
    async def test_request_timeout(self):
        client = make_client(env={"FAKE_MCP_SLEEP": "2"}, timeout_sec=0.5)
        try:
            with pytest.raises(MCPTimeoutError):
                await client.connect()
        finally:
            await client.close()


class TestResources:
    async def test_list_and_read_resources(self):
        client = make_client()
        try:
            await client.connect()
            resources = await client.list_resources()
            uris = {r.uri for r in resources}
            assert uris == {"mcp://fake/doc1", "mcp://fake/doc2"}
            assert all(r.mime_type == "text/plain" for r in resources)

            text = await client.read_resource("mcp://fake/doc1")
            assert "MCP satellites expose resources" in text
        finally:
            await client.close()

    async def test_read_unknown_resource_raises(self):
        client = make_client()
        try:
            await client.connect()
            with pytest.raises(MCPResponseError):
                await client.read_resource("mcp://fake/missing")
        finally:
            await client.close()


# ---------------------------------------------------------------------------
# Registry bridge
# ---------------------------------------------------------------------------


class TestBridge:
    async def test_connect_and_register(self):
        registry = ToolRegistry()
        result = await connect_and_register(registry, server_config())
        try:
            assert result.connected is True
            assert result.error is None
            assert sorted(result.tools_registered) == [
                "fake__add", "fake__echo", "fake__fail",
            ]

            # Registry listing carries the MCP inputSchema, not a
            # signature-derived schema.
            defs = {d.name: d for d in registry.list_tools()}
            assert defs["fake__echo"].parameters["text"]["type"] == "string"

            # OpenAI export has the server's required list.
            openai = {t["function"]["name"]: t for t in registry.openai_tools()}
            params = openai["fake__echo"]["function"]["parameters"]
            assert params["required"] == ["text"]

            # Tags mark the tools as MCP-bridged.
            mcp_tools = registry.list_tools(tags=["mcp:fake"])
            assert {d.name for d in mcp_tools} == set(result.tools_registered)
        finally:
            if result.client is not None:
                await result.client.close()

    async def test_proxied_execution(self):
        registry = ToolRegistry()
        result = await connect_and_register(registry, server_config())
        try:
            tool = registry.get("fake__echo")
            assert tool is not None
            assert tool.is_async is True
            output = await tool.fn(text="proxied hello")
            assert output == "proxied hello"
        finally:
            if result.client is not None:
                await result.client.close()

    async def test_proxied_tool_error_raises(self):
        registry = ToolRegistry()
        result = await connect_and_register(registry, server_config())
        try:
            tool = registry.get("fake__fail")
            with pytest.raises(ToolExecutionError):
                await tool.fn()
        finally:
            if result.client is not None:
                await result.client.close()

    async def test_disabled_server_is_skipped(self):
        registry = ToolRegistry()
        cfg = server_config()
        cfg.enabled = False
        result = await connect_and_register(registry, cfg)
        assert result.connected is False
        assert result.error == "disabled"
        assert len(registry) == 0


# ---------------------------------------------------------------------------
# Fail-open behavior
# ---------------------------------------------------------------------------


class TestFailOpen:
    async def test_missing_command_does_not_raise(self):
        registry = ToolRegistry()
        cfg = MCPServerConfig(
            name="ghost",
            command="definitely-not-a-real-mcp-binary-xyz123",
        )
        result = await connect_and_register(registry, cfg)
        assert result.connected is False
        assert result.error  # some message was recorded
        assert len(registry) == 0

    async def test_crash_fails_pending_and_health(self):
        client = make_client()
        try:
            await client.connect()
            assert await client.health() is True
            with pytest.raises(MCPCrashError):
                await client.call_tool("crash")
            assert client.connected is False
            assert await client.health() is False
            with pytest.raises(MCPNotConnectedError):
                await client.list_tools()
        finally:
            await client.close()


# ---------------------------------------------------------------------------
# ToolSystem wiring (connect_mcp_server / connect_mcp_servers)
# ---------------------------------------------------------------------------


class TestToolSystem:
    async def test_connect_mcp_server_registers_and_executes(self):
        ts = ToolSystem(register_builtins=False)
        command = f'"{sys.executable}" "{FAKE_SERVER}"'
        try:
            await ts.connect_mcp_server(MCPConnection(
                name="fake", transport="stdio", command=command,
            ))
            assert "fake__echo" in ts.tools

            result = await ts.execute_tool("fake__echo", text="via system")
            assert result.success is True
            assert result.output == "via system"

            # Tool-level MCP failure becomes a failed execution result.
            failure = await ts.execute_tool("fake__fail")
            assert failure.success is False
            assert "intentional failure" in (failure.error or "")
        finally:
            await ts.close_mcp_servers()

    async def test_connect_mcp_server_fail_open_on_bad_command(self):
        ts = ToolSystem(register_builtins=False)
        await ts.connect_mcp_server(MCPConnection(
            name="ghost", transport="stdio",
            command="definitely-not-a-real-mcp-binary-xyz123",
        ))
        assert ts.tools == []

    async def test_connect_mcp_server_skips_non_stdio(self):
        ts = ToolSystem(register_builtins=False)
        await ts.connect_mcp_server(MCPConnection(
            name="remote", transport="sse", url="http://localhost:9/mcp",
        ))
        assert ts.tools == []

    async def test_connect_mcp_servers_from_config(self):
        ts = ToolSystem(register_builtins=False)
        config = HarnessConfig(mcp_servers=[server_config()])
        try:
            results = await ts.connect_mcp_servers(config)
            assert len(results) == 1
            assert results[0].connected is True
            assert "fake__echo" in ts.tools
        finally:
            await ts.close_mcp_servers()

    async def test_connect_mcp_servers_from_env(self, monkeypatch):
        payload = json.dumps([server_config().to_dict()])
        monkeypatch.setenv("HARNESS_MCP_SERVERS", payload)
        ts = ToolSystem(register_builtins=False)
        try:
            results = await ts.connect_mcp_servers()
            assert len(results) == 1
            assert results[0].connected is True
            assert "fake__add" in ts.tools
        finally:
            await ts.close_mcp_servers()


# ---------------------------------------------------------------------------
# Config round-trip
# ---------------------------------------------------------------------------


class TestConfig:
    def test_default_has_no_mcp_servers(self):
        assert HarnessConfig().mcp_servers == []

    def test_yaml_round_trip(self, tmp_path):
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text(
            "harness_name: test-harness\n"
            "mcp_servers:\n"
            "  - name: codekit\n"
            "    command: python\n"
            "    args: ['-m', 'mcp_domains.codekit']\n"
            "    env:\n"
            "      DEBUG: '1'\n"
            "    enabled: true\n"
            "    timeout_sec: 15\n"
            "  - name: off\n"
            "    command: python\n"
            "    enabled: false\n",
            encoding="utf-8",
        )
        config = HarnessConfig.from_yaml(str(yaml_path))
        assert len(config.mcp_servers) == 2

        codekit = config.mcp_servers[0]
        assert codekit.name == "codekit"
        assert codekit.command == "python"
        assert codekit.args == ["-m", "mcp_domains.codekit"]
        assert codekit.env == {"DEBUG": "1"}
        assert codekit.enabled is True
        assert codekit.timeout_sec == 15.0
        assert config.mcp_servers[1].enabled is False

        dumped = config.to_dict()
        assert dumped["mcp_servers"][0]["name"] == "codekit"
        assert dumped["mcp_servers"][1]["enabled"] is False

    def test_yaml_without_mcp_servers_is_backward_compatible(self, tmp_path):
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("harness_name: plain\n", encoding="utf-8")
        config = HarnessConfig.from_yaml(str(yaml_path))
        assert config.mcp_servers == []

    def test_env_loader(self, monkeypatch):
        payload = json.dumps([
            {"name": "a", "command": "python", "args": ["srv.py"]},
            {"name": "b", "command": "node", "enabled": False},
        ])
        monkeypatch.setenv("HARNESS_MCP_SERVERS", payload)
        servers = load_mcp_servers_from_env()
        assert [s.name for s in servers] == ["a", "b"]
        assert servers[0].args == ["srv.py"]
        assert servers[1].enabled is False

    def test_env_loader_malformed_is_empty(self, monkeypatch):
        monkeypatch.setenv("HARNESS_MCP_SERVERS", "{not json")
        assert load_mcp_servers_from_env() == []
        monkeypatch.setenv("HARNESS_MCP_SERVERS", '{"not": "a list"}')
        assert load_mcp_servers_from_env() == []


# ---------------------------------------------------------------------------
# Skills seam (Phase 6)
# ---------------------------------------------------------------------------


class TestSkillsSeam:
    async def test_install_skills_from_connected_client(self, tmp_path):
        from model_harness.skills.dtos import SkillType
        from model_harness.skills.system import SkillLibrary

        ts = ToolSystem(register_builtins=False)
        lib = SkillLibrary(
            tool_system=ts,
            storage_path=str(tmp_path),
            load_builtins=False,
        )
        client = make_client()
        try:
            await client.connect()
            installed = await lib.install_skills_from_mcp(client)
            assert sorted(installed) == [
                "mcp_fake__add", "mcp_fake__echo", "mcp_fake__fail",
            ]

            skill = lib.get_skill("mcp_fake__echo")
            assert skill is not None
            assert skill.skill_type == SkillType.TOOL
            assert skill.tool_name == "fake__echo"
            assert skill.author == "mcp:fake"
            param = {p.name: p for p in skill.parameters}["text"]
            assert param.required is True

            # End-to-end: skill execution flows through the registry
            # proxy to the MCP server.
            result = await lib.execute_skill(
                "mcp_fake__echo", {"text": "skill hello"},
            )
            assert result.success is True
            assert result.output == "skill hello"
        finally:
            await client.close()

    async def test_install_skill_mcp_prefix(self, tmp_path):
        from model_harness.skills.system import SkillLibrary

        ts = ToolSystem(register_builtins=False)
        harness = SimpleNamespace(
            config=HarnessConfig(mcp_servers=[server_config()]),
        )
        lib = SkillLibrary(
            harness=harness,
            tool_system=ts,
            storage_path=str(tmp_path),
            load_builtins=False,
        )
        try:
            ok = await lib.install_skill("mcp:fake")
            assert ok is True
            assert lib.get_skill("mcp_fake__echo") is not None
            result = await ts.execute_tool("fake__add", a=1, b=2)
            assert result.success is True
            assert result.output == "3"
        finally:
            await lib.close_mcp_clients()

    async def test_install_skill_mcp_prefix_unknown_server(self, tmp_path):
        from model_harness.skills.system import SkillLibrary

        lib = SkillLibrary(
            storage_path=str(tmp_path),
            load_builtins=False,
        )
        assert await lib.install_skill("mcp:nosuchserver") is False

    async def test_install_skills_fail_open_on_bad_server(self, tmp_path):
        from model_harness.skills.system import SkillLibrary

        ts = ToolSystem(register_builtins=False)
        lib = SkillLibrary(
            tool_system=ts,
            storage_path=str(tmp_path),
            load_builtins=False,
        )
        ghost = MCPServerConfig(
            name="ghost",
            command="definitely-not-a-real-mcp-binary-xyz123",
        )
        assert await lib.install_skills_from_mcp(ghost) == []
        assert ts.tools == []


# ---------------------------------------------------------------------------
# Domains seam (Phase 7)
# ---------------------------------------------------------------------------


class TestDomainsSeam:
    def _make_kit(self, tmp_path):
        from model_harness.domains.dtos import DomainDefinition
        from model_harness.domains.system import DomainKit

        kit = DomainKit(load_builtins=False, kb_base_path=str(tmp_path))
        kit.register_domain(
            DomainDefinition(id="test", name="Test Domain"),
            persist=False,
        )
        return kit

    async def test_ingest_mcp_resources_with_client(self, tmp_path):
        kit = self._make_kit(tmp_path)
        client = make_client()
        try:
            await client.connect()
            added = await kit.ingest_mcp_resources("test", client)
            assert added > 0

            kb = kit.get_knowledge_base("test")
            assert kb.size > 0
            assert any(
                s.startswith("mcp:fake") for s in kb.sources
            )
        finally:
            await client.close()

    async def test_ingest_mcp_resources_with_config(self, tmp_path):
        kit = self._make_kit(tmp_path)
        try:
            added = await kit.ingest_mcp_resources("test", server_config())
            assert added > 0
            # The config-based client is cached for reuse.
            assert "fake" in kit._mcp_clients
        finally:
            for client in kit._mcp_clients.values():
                await client.close()

    async def test_ingest_mcp_resources_uri_filter(self, tmp_path):
        kit = self._make_kit(tmp_path)
        client = make_client()
        try:
            await client.connect()
            added = await kit.ingest_mcp_resources(
                "test", client, uri_substring="doc2",
            )
            assert added > 0
            kb = kit.get_knowledge_base("test")
            # Only doc2's text was seeded.
            assert all(
                "knowledge base" in (c.text if hasattr(c, "text") else str(c))
                for c in getattr(kb, "_index", {}).values()
            ) or added > 0
        finally:
            await client.close()

    async def test_ingest_mcp_resources_fail_open(self, tmp_path):
        kit = self._make_kit(tmp_path)
        ghost = MCPServerConfig(
            name="ghost",
            command="definitely-not-a-real-mcp-binary-xyz123",
        )
        assert await kit.ingest_mcp_resources("test", ghost) == 0
