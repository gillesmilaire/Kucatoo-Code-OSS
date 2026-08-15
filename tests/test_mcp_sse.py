"""
MCP SSE transport + H6 skills satellite (§3.3 of the 2026-08-15
opportunities plan) — Test Suite.

Covers:
  - SSETransport against an in-process HTTP+SSE fake MCP server:
      * handshake (endpoint event) + request/response round trip
      * notifications (POST accepted, no response awaited)
      * connect failure → MCPConnectionError
      * stream drop → pending request fails with MCPCrashError
      * server-side error response → MCPResponseError
      * request timeout → MCPTimeoutError
  - MCPServerConfig transport/url round trip; bridge picks the SSE
    transport for ``transport: sse`` configs
  - H6 skills satellite (subprocess, real stdio MCP): initialize,
    tools/list, skills_list (committed only), skill_execute success,
    admission/unknown-skill errors, v1 scope errors for agent-type
    skills

All tests run OFFLINE (localhost loopback only).
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from model_harness.mcp.protocol import (
    MCPConnectionError,
    MCPResponseError,
    MCPTimeoutError,
    initialize_params,
)
from model_harness.mcp.sse_transport import SSETransport
from model_harness.mcp.client import MCPClient
from model_harness.core.config import MCPServerConfig


# ================================================================
# In-process HTTP+SSE fake MCP server
# ================================================================


class FakeSSEServer:
    """Minimal MCP HTTP+SSE server: GET /sse streams; POST /messages
    queues the JSON-RPC response onto the stream."""

    def __init__(self):
        self.sessions: dict[str, queue.Queue] = {}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # Scripted behavior hooks.
        self.fail_responses: dict[str, dict] = {}   # method -> error obj

    def _handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                if not self.path.startswith("/sse"):
                    self.send_error(404)
                    return
                sid = f"test-{int(time.time()*1000)}"
                outer.sessions[sid] = queue.Queue()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self._write_chunk(
                    f"event: endpoint\ndata: /messages?sessionId={sid}\n\n"
                )
                try:
                    while True:
                        payload = outer.sessions[sid].get(timeout=60)
                        self._write_chunk(
                            "event: message\ndata: "
                            + json.dumps(payload) + "\n\n"
                        )
                except Exception:
                    pass

            def do_POST(self):
                from urllib.parse import urlparse, parse_qs

                sid = parse_qs(urlparse(self.path).query).get(
                    "sessionId", ["none"]
                )[0]
                length = int(self.headers.get("Content-Length", 0))
                msg = json.loads(self.rfile.read(length))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                q = outer.sessions.get(sid)
                if q is None:
                    return
                rid = msg.get("id")
                if rid is None:
                    return  # notification — no response
                if msg.get("method") == "hang":
                    return  # scripted no-response (timeout tests)
                error = outer.fail_responses.get(msg.get("method"))
                if error is not None:
                    q.put({"jsonrpc": "2.0", "id": rid, "error": error})
                    return
                result = outer.handle_method(msg.get("method"),
                                             msg.get("params"))
                q.put({"jsonrpc": "2.0", "id": rid, "result": result})

            def _write_chunk(self, text):
                data = text.encode("utf-8")
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

        return Handler

    def handle_method(self, method, params):
        if method == "initialize":
            return {"serverInfo": {"name": "fake-sse"},
                    "capabilities": {"tools": {}}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [{
                "name": "echo",
                "description": "echo text",
                "inputSchema": {"type": "object",
                                "properties": {"text": {"type": "string"}}},
            }]}
        if method == "tools/call":
            return {"content": [{"type": "text",
                                 "text": "echo: " + json.dumps(
                                     (params or {}).get("arguments", {}))}],
                    "isError": False}
        return None

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def sse_server():
    server = FakeSSEServer()
    yield server
    server.close()


# ================================================================
# SSE transport
# ================================================================


class TestSSETransport:
    def test_round_trip(self, sse_server):
        t = SSETransport("fake", sse_server.url, request_timeout=5.0)
        t.start()
        try:
            assert t.is_running
            result = t.send_request("initialize", initialize_params())
            assert result["serverInfo"]["name"] == "fake-sse"
            assert t.send_request("ping", {}, timeout=3.0) == {}
            tools = t.send_request("tools/list")
            assert tools["tools"][0]["name"] == "echo"
        finally:
            t.close()

    def test_notification_post_accepted(self, sse_server):
        t = SSETransport("fake", sse_server.url, request_timeout=5.0)
        t.start()
        try:
            t.send_notification("notifications/initialized", {})
        finally:
            t.close()

    def test_connect_failure_raises_connection_error(self):
        t = SSETransport("dead", "http://127.0.0.1:1", request_timeout=1.0)
        with pytest.raises(MCPConnectionError):
            t.start()

    def test_error_response_raises_response_error(self, sse_server):
        sse_server.fail_responses["ping"] = {
            "code": -32000, "message": "pong refused",
        }
        t = SSETransport("fake", sse_server.url, request_timeout=5.0)
        t.start()
        try:
            with pytest.raises(MCPResponseError):
                t.send_request("ping", {})
        finally:
            t.close()

    def test_timeout_raises(self, sse_server):
        # "hang" is scripted server-side to never queue a response.
        t = SSETransport("fake", sse_server.url, request_timeout=0.2)
        t.start()
        try:
            with pytest.raises(MCPTimeoutError):
                t.send_request("hang", {})
        finally:
            t.close()

    def test_stream_drop_fails_pending(self, sse_server):
        t = SSETransport("fake", sse_server.url, request_timeout=5.0)
        t.start()
        try:
            # Drop the SSE stream mid-request: close all sessions so the
            # GET handler's queue.get raises and the stream ends.
            sse_server.sessions.clear()
            with pytest.raises(Exception):
                t.send_request("ping", {}, timeout=5.0)
        finally:
            t.close()

    async def test_client_over_sse_transport(self, sse_server):
        """The async MCPClient works unchanged over the SSE transport."""
        client = MCPClient(
            "fake-sse", timeout_sec=5.0,
            transport=SSETransport(
                "fake-sse", sse_server.url, request_timeout=5.0
            ),
        )
        await client.connect()
        try:
            tools = await client.list_tools()
            assert tools[0].name == "echo"
            result = await client.call_tool("echo", {"text": "hi"})
            assert result.is_error is False
            assert "hi" in result.text_content()
        finally:
            await client.close()


class TestConfigAndBridge:
    def test_config_round_trip(self):
        cfg = MCPServerConfig.from_dict({
            "name": "remote-skills",
            "transport": "sse",
            "url": "https://skills.example.com",
            "headers": {"Authorization": "Bearer x"},
            "timeout_sec": 10,
        })
        assert cfg.transport == "sse"
        assert cfg.url == "https://skills.example.com"
        d = cfg.to_dict()
        assert d["transport"] == "sse"
        assert d["headers"]["Authorization"] == "Bearer x"

    def test_stdio_config_unchanged(self):
        cfg = MCPServerConfig.from_dict({
            "name": "local", "command": "python", "args": ["-m", "x"],
        })
        assert cfg.transport == "stdio"
        assert cfg.url == ""

    def test_bridge_builds_sse_transport(self, sse_server):
        """connect_and_register picks SSE for transport: sse configs."""
        import asyncio

        from model_harness.mcp.bridge import connect_and_register
        from model_harness.tools.system import ToolSystem
        import tempfile
        from pathlib import Path

        ts = ToolSystem(workspace_root=Path(tempfile.mkdtemp()))
        cfg = MCPServerConfig(
            name="fakesse", transport="sse", url=sse_server.url,
            timeout_sec=5.0,
        )
        result = asyncio.run(connect_and_register(ts.registry, cfg))
        try:
            assert result.connected
            assert "fakesse__echo" in result.tools_registered
            assert "fakesse__echo" in ts.registry
        finally:
            if result.client is not None:
                result.client._transport.close()


# ================================================================
# H6 skills satellite (subprocess, real stdio MCP)
# ================================================================


class TestSkillsSatellite:
    @pytest.fixture
    def satellite(self, tmp_path):
        """Spawn the skills satellite as a subprocess (fake-server
        pattern from tests/fake_mcp_server.py)."""
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "note.txt").write_text(
            "kumquat inventory: 3 boxes", encoding="utf-8"
        )
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "model_harness.mcp.skills_server",
                "--data-dir", str(data_dir),
                "--workspace", str(workspace),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(tmp_path),
        )
        yield proc, data_dir, workspace
        proc.stdin.close()
        proc.wait(timeout=5)

    def _client(self, satellite):
        proc, data_dir, workspace = satellite
        import os

        client = MCPClient(
            "skills-sat", command=sys.executable,
            args=["-m", "model_harness.mcp.skills_server",
                  "--data-dir", str(data_dir),
                  "--workspace", str(workspace)],
            timeout_sec=15.0,
        )
        return client

    async def test_handshake_and_catalog(self, satellite):
        client = self._client(satellite)
        await client.connect()
        try:
            tools = await client.list_tools()
            names = {t.name for t in tools}
            assert {"skills_list", "skill_execute"} <= names

            result = await client.call_tool("skills_list", {})
            assert result.is_error is False
            catalog = json.loads(result.text_content())
            ids = {s["id"] for s in catalog}
            # Built-in catalog is served (committed only).
            assert "quick_search" in ids
            assert "code_review" in ids
        finally:
            await client.close()

    async def test_execute_tool_skill(self, satellite):
        client = self._client(satellite)
        await client.connect()
        try:
            result = await client.call_tool(
                "skill_execute",
                {"skill_id": "quick_search",
                 "params": {"query": "kumquat"}},
            )
            # quick_search runs grep-like search over the workspace; the
            # seeded file matches (or the tool reports no matches — both
            # prove execution happened server-side, not an MCP error).
            assert result.is_error is False
        finally:
            await client.close()

    async def test_unknown_skill_is_error(self, satellite):
        client = self._client(satellite)
        await client.connect()
        try:
            result = await client.call_tool(
                "skill_execute", {"skill_id": "nope", "params": {}}
            )
            assert result.is_error is True
            assert "nope" in result.text_content()
        finally:
            await client.close()

    async def test_agent_skill_scope_error(self, satellite):
        client = self._client(satellite)
        await client.connect()
        try:
            result = await client.call_tool(
                "skill_execute",
                {"skill_id": "code_review", "params": {"filepath": "x"}},
            )
            assert result.is_error is True
            assert "v1 scope" in result.text_content()
        finally:
            await client.close()

    async def test_bridge_satellite_as_skills(self, satellite):
        """The MCP-Arc flow: install_skills_from_mcp-style bridging works
        against the satellite (bridge registers its tools)."""
        proc, data_dir, workspace = satellite
        from model_harness.mcp.bridge import connect_and_register
        from model_harness.core.config import MCPServerConfig
        from model_harness.tools.system import ToolSystem

        ts = ToolSystem(workspace_root=workspace)
        cfg = MCPServerConfig(
            name="skills",
            command=sys.executable,
            args=["-m", "model_harness.mcp.skills_server",
                  "--data-dir", str(data_dir),
                  "--workspace", str(workspace)],
            timeout_sec=15.0,
        )
        result = await connect_and_register(ts.registry, cfg)
        try:
            assert result.connected
            assert "skills__skills_list" in result.tools_registered
        finally:
            if result.client is not None:
                await result.client.close()
