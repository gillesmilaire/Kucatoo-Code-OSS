"""
Fake MCP server used by tests/test_mcp.py.

Speaks the MCP stdio framing (newline-delimited JSON-RPC 2.0 — one JSON
message per line) and implements just enough of the MCP surface to
exercise the real MCPClient / bridge / seams:

  * initialize          -> returns protocolVersion + capabilities +
                           serverInfo.
  * notifications/initialized -> ack notification (no response).
  * ping                -> returns {}.
  * tools/list          -> three tools: ``echo`` (text: string,
                           required), ``add`` (a/b: number), and
                           ``fail`` (always returns isError: true).
  * tools/call          -> echo/add/fail dispatch; unknown tool name ->
                           JSON-RPC error -32602 (invalid params).
  * resources/list      -> two text resources (mcp://fake/doc1, doc2).
  * resources/read      -> returns the resource text; unknown uri ->
                           JSON-RPC error -32602.
  * crash               -> exits the process immediately (custom tool).

Environment knobs:
  FAKE_MCP_SLEEP   float seconds to sleep BEFORE answering any request
                   (timeout tests).

Nothing besides JSON-RPC messages is ever written to stdout.
"""

from __future__ import annotations

import json
import os
import sys
import time

_TOOLS = [
    {
        "name": "echo",
        "description": "Echo the input text back.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "add",
        "description": "Add two numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "a": {"type": "number"},
                "b": {"type": "number"},
            },
            "required": ["a", "b"],
        },
    },
    {
        "name": "fail",
        "description": "Always fails with isError.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_RESOURCES = {
    "mcp://fake/doc1": {
        "uri": "mcp://fake/doc1",
        "name": "doc1",
        "description": "First fake document.",
        "mimeType": "text/plain",
        "text": "Fake domain knowledge: MCP satellites expose resources.",
    },
    "mcp://fake/doc2": {
        "uri": "mcp://fake/doc2",
        "name": "doc2",
        "description": "Second fake document.",
        "mimeType": "text/plain",
        "text": "Domain kits read MCP resources into their knowledge base.",
    },
}


def _read_message(stdin):
    line = stdin.readline()
    if not line:
        return None
    line = line.strip()
    if not line:
        return {}
    return json.loads(line.decode("utf-8", errors="replace"))


def _write_message(stdout, payload):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    stdout.write(body + b"\n")
    stdout.flush()


def _text_result(text, is_error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if is_error:
        result["isError"] = True
    return result


def _call_tool(params):
    name = (params or {}).get("name")
    args = (params or {}).get("arguments") or {}

    if name == "echo":
        return _text_result(str(args.get("text", "")))
    if name == "add":
        total = args.get("a", 0) + args.get("b", 0)
        return _text_result(str(total))
    if name == "fail":
        return _text_result("intentional failure", is_error=True)
    if name == "crash":
        os._exit(11)
    # Unknown tool -> protocol-level error.
    return {
        "error": {"code": -32602, "message": f"unknown tool {name!r}"},
    }


def main():
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    try:
        sleep_sec = float(os.environ.get("FAKE_MCP_SLEEP", "0") or "0")
    except ValueError:
        sleep_sec = 0.0

    while True:
        msg = _read_message(stdin)
        if msg is None:
            return
        if not msg:
            continue

        if sleep_sec > 0:
            time.sleep(sleep_sec)

        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params")

        if method == "initialize":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "fake-mcp", "version": "0.0.1"},
                },
            })
            continue

        if method == "notifications/initialized":
            continue  # notification — no response

        if method == "ping":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid, "result": {},
            })
            continue

        if method == "tools/list":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid, "result": {"tools": _TOOLS},
            })
            continue

        if method == "tools/call":
            outcome = _call_tool(params)
            if "error" in outcome:
                _write_message(stdout, {
                    "jsonrpc": "2.0", "id": rid, "error": outcome["error"],
                })
            else:
                _write_message(stdout, {
                    "jsonrpc": "2.0", "id": rid, "result": outcome,
                })
            continue

        if method == "resources/list":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "resources": [
                        {k: v for k, v in r.items() if k != "text"}
                        for r in _RESOURCES.values()
                    ],
                },
            })
            continue

        if method == "resources/read":
            uri = (params or {}).get("uri")
            resource = _RESOURCES.get(uri)
            if resource is None:
                _write_message(stdout, {
                    "jsonrpc": "2.0", "id": rid,
                    "error": {
                        "code": -32602,
                        "message": f"unknown resource {uri!r}",
                    },
                })
            else:
                _write_message(stdout, {
                    "jsonrpc": "2.0", "id": rid,
                    "result": {
                        "contents": [{
                            "uri": uri,
                            "mimeType": resource["mimeType"],
                            "text": resource["text"],
                        }],
                    },
                })
            continue

        # Unknown method.
        if rid is not None:
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"unknown {method!r}"},
            })


if __name__ == "__main__":
    main()
