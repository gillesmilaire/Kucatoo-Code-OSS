"""
Fake LSP server used by tests/test_lsp_tools.py.

Adapted from the Kucatoo reference app's
``_archived_scripts/tmp_wave5_fake_lsp_server.py``. Speaks the LSP
framing (Content-Length headers + JSON body) over stdio and implements
just enough methods to exercise the real LspClient/LspManager:

  * initialize       -> returns capabilities + sends a window/logMessage
                        notification.
  * initialized      -> ack notification (no response).
  * echo             -> returns params verbatim (custom method).
  * crash            -> exits the process immediately.
  * shutdown         -> returns null.
  * exit             -> sys.exit(0).
  * textDocument/didOpen/didChange/didClose/didSave
                     -> notifications, no response. didOpen optionally
                        triggers publishDiagnostics (see below).
  * textDocument/definition  -> result configured by env vars:
        FAKE_LSP_DEF_RESPONSE (raw JSON for the result field) overrides
        everything when set. Otherwise FAKE_LSP_DEF_TARGET_URI +
        FAKE_LSP_DEF_LINE/CHARACTER produce a single Location. When
        nothing is configured the result is null.
  * textDocument/references -> same as definition but always a list.
        When FAKE_LSP_DROP_DECL=1 and the request's
        context.includeDeclaration is false, returns [] instead.

Diagnostics (pushed after didOpen):
  FAKE_LSP_DIAGNOSTICS    raw JSON array for the diagnostics field
                          ("[]" publishes an empty batch).
  FAKE_LSP_DIAGNOSTICS_2  optional second batch pushed immediately
                          after the first (latest-batch-wins tests).
  FAKE_LSP_DIAGNOSTICS_DELAY  optional float seconds before pushing.
"""

from __future__ import annotations

import json
import os
import sys
import threading


def _read_message(stdin):
    headers = {}
    while True:
        line = stdin.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        text = line.decode("ascii", errors="replace").strip()
        if ":" in text:
            k, v = text.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", "0") or "0")
    body = b""
    while len(body) < length:
        chunk = stdin.read(length - len(body))
        if not chunk:
            return None
        body += chunk
    return json.loads(body.decode("utf-8", errors="replace"))


def _write_message(stdout, payload):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    stdout.write(header + body)
    stdout.flush()


def main():
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    while True:
        msg = _read_message(stdin)
        if msg is None:
            return

        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params")

        if method == "initialize":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "capabilities": {"textDocumentSync": 1},
                    "serverInfo": {"name": "fake-lsp", "version": "0.0.1"},
                },
            })
            # Push a server notification right after initialize.
            _write_message(stdout, {
                "jsonrpc": "2.0",
                "method": "window/logMessage",
                "params": {"type": 3, "message": "fake-lsp ready"},
            })
            continue

        if method == "initialized":
            continue  # notification — no response

        if method == "echo":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": {"echoed": params},
            })
            continue

        if method == "crash":
            os._exit(11)

        if method == "shutdown":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": None,
            })
            continue

        if method == "exit":
            sys.exit(0)

        if method in ("textDocument/didOpen", "textDocument/didChange",
                      "textDocument/didClose", "textDocument/didSave"):
            # Notifications — no response. didOpen optionally triggers a
            # publishDiagnostics push so lsp_diagnostics can observe
            # deterministic diagnostics in tests.
            if method == "textDocument/didOpen":
                _maybe_push_diagnostics(stdout, params)
            continue

        if method == "textDocument/definition":
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": _build_definition_result(),
            })
            continue

        if method == "textDocument/references":
            result = _build_definition_result()
            # references must always be a list (or null).
            if isinstance(result, dict):
                result = [result]
            elif result is None:
                result = []
            if os.environ.get("FAKE_LSP_DROP_DECL") == "1":
                ctx = (params or {}).get("context") or {}
                if not ctx.get("includeDeclaration", True):
                    result = []
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "result": result,
            })
            continue

        # Unknown method.
        if rid is not None:
            _write_message(stdout, {
                "jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"unknown {method!r}"},
            })


def _build_definition_result():
    """Resolve the textDocument/definition response from env config."""
    raw = os.environ.get("FAKE_LSP_DEF_RESPONSE")
    if raw:
        try:
            return json.loads(raw)
        except Exception:
            return None
    target_uri = os.environ.get("FAKE_LSP_DEF_TARGET_URI")
    if not target_uri:
        return None
    try:
        line = int(os.environ.get("FAKE_LSP_DEF_LINE", "0"))
    except Exception:
        line = 0
    try:
        char = int(os.environ.get("FAKE_LSP_DEF_CHARACTER", "0"))
    except Exception:
        char = 0
    try:
        end_line = int(os.environ.get("FAKE_LSP_DEF_END_LINE", str(line)))
    except Exception:
        end_line = line
    try:
        end_char = int(
            os.environ.get("FAKE_LSP_DEF_END_CHARACTER", str(char + 1))
        )
    except Exception:
        end_char = char + 1
    return {
        "uri": target_uri,
        "range": {
            "start": {"line": line, "character": char},
            "end": {"line": end_line, "character": end_char},
        },
    }


def _maybe_push_diagnostics(stdout, didopen_params):
    """Emit textDocument/publishDiagnostics on didOpen.

    Configured by env var ``FAKE_LSP_DIAGNOSTICS`` (raw JSON) — if set,
    its value is used as the ``diagnostics`` array verbatim. Optional
    ``FAKE_LSP_DIAGNOSTICS_2`` pushes a second batch right after the
    first; optional ``FAKE_LSP_DIAGNOSTICS_DELAY`` (seconds, default 0)
    lets tests exercise the wait-for-diagnostics window.
    """
    raw = os.environ.get("FAKE_LSP_DIAGNOSTICS")
    if not raw:
        return
    try:
        diags = json.loads(raw)
    except Exception:
        return
    if not isinstance(diags, list):
        return

    diags2 = None
    raw2 = os.environ.get("FAKE_LSP_DIAGNOSTICS_2")
    if raw2:
        try:
            parsed2 = json.loads(raw2)
            if isinstance(parsed2, list):
                diags2 = parsed2
        except Exception:
            pass

    try:
        delay = float(os.environ.get("FAKE_LSP_DIAGNOSTICS_DELAY", "0") or "0")
    except Exception:
        delay = 0.0

    uri = ""
    if isinstance(didopen_params, dict):
        td = didopen_params.get("textDocument") or {}
        if isinstance(td, dict):
            uri = td.get("uri") or ""

    def _push():
        if delay > 0:
            try:
                threading.Event().wait(delay)
            except Exception:
                pass
        for batch in (diags, diags2):
            if batch is None:
                continue
            try:
                _write_message(stdout, {
                    "jsonrpc": "2.0",
                    "method": "textDocument/publishDiagnostics",
                    "params": {"uri": uri, "diagnostics": batch},
                })
            except Exception:
                pass

    if delay > 0:
        threading.Thread(target=_push, daemon=True).start()
    else:
        _push()


if __name__ == "__main__":
    main()
