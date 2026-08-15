"""
H6 skills satellite server — the first MCP satellite (MCP-Arc.md §3.3).

A stdio MCP server exposing the harness's committed skill catalog and
execution to ANY MCP client (this harness bridging a remote instance,
Claude Desktop, another dsh/Kucatoo instance...). Run it with::

    python -m model_harness.mcp.skills_server [--data-dir DIR] \\
        [--workspace DIR]

Protocol: MCP 2024-11-05 over stdio (one JSON-RPC message per line on
stdin/stdout; logging goes to stderr only — stdout is protocol-only).

Tools exposed:
  - ``skills_list``   → committed skills (id, name, description, type,
                        version, parameters). Candidates (uncommitted)
                        and deprecated skills are excluded — the
                        verification-gated admission policy travels with
                        the satellite.
  - ``skill_execute`` → dispatch through the same SkillLibrary/SkillExecutor
                        the core harness uses (timeouts, sandboxed Jinja2
                        rendering, composite depth limits, admission gate).
                        v1 scope: TOOL and COMPOSITE skills execute
                        server-side (a ToolSystem is built against
                        --workspace); AGENT and MEMORY skills need the
                        full core harness and return a clear error.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from model_harness.mcp.protocol import (
    M_INITIALIZE,
    M_PING,
    M_TOOLS_CALL,
    M_TOOLS_LIST,
    N_INITIALIZED,
    initialize_params,
)

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "kucatoo-skills", "version": "1.0.0"}

# stderr only — stdout is the protocol channel.
logging.basicConfig(
    stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("mcp_skills_server")

_TOOLS = [
    {
        "name": "skills_list",
        "description": (
            "List the committed skills available on this satellite "
            "(id, description, parameters). Candidate (unverified) and "
            "deprecated skills are excluded."
        ),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "skill_execute",
        "description": (
            "Execute a skill by id with a JSON object of parameters "
            "(see skills_list for each skill's parameters)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Skill id from skills_list.",
                },
                "params": {
                    "type": "object",
                    "description": "Skill parameters ({} when none).",
                },
            },
            "required": ["skill_id"],
        },
    },
]


def _build_library(data_dir: Path, workspace: Path) -> Any:
    """Build the SkillLibrary this satellite serves from."""
    from model_harness.skills import SkillLibrary
    from model_harness.tools.system import ToolSystem

    ts = ToolSystem(workspace_root=workspace)
    return SkillLibrary(
        harness=None,
        tool_system=ts,
        agent_framework=None,
        memory_manager=None,
        storage_path=str(data_dir / "skills"),
    )


def _skills_list(library: Any) -> list[dict]:
    out = []
    for skill in library.registry.list_skills():
        out.append({
            "id": skill.id,
            "name": skill.name,
            "description": skill.description,
            "type": skill.skill_type.value,
            "version": skill.version,
            "parameters": [p.to_dict() for p in skill.parameters],
        })
    return out


def _skill_execute(library: Any, args: dict) -> str:
    import asyncio

    skill_id = str(args.get("skill_id", "")).strip()
    if not skill_id:
        raise ValueError("skill_id is required")
    params = args.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError as exc:
            raise ValueError(f"params must be a JSON object: {exc}") from exc
    skill = library.get_skill(skill_id)
    if skill is None:
        raise ValueError(
            f"unknown skill {skill_id!r} (use skills_list; candidates "
            f"are not executable until committed)"
        )
    if skill.skill_type.value in ("agent", "memory"):
        raise ValueError(
            f"skill {skill_id!r} is {skill.skill_type.value}-type: it needs "
            f"the full core harness (agent framework / memory systems) and "
            f"is not executable over this satellite (v1 scope: TOOL and "
            f"COMPOSITE skills)"
        )
    result = asyncio.run(library.execute_skill(skill_id, params))
    if not result.success:
        raise ValueError(f"skill failed: {result.error or 'unknown error'}")
    output = result.output
    if isinstance(output, (dict, list)):
        output = json.dumps(output, ensure_ascii=False, default=str)
    return str(output) if output is not None else "(no output)"


def _tool_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _tool_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def handle_request(library: Any, method: str, params: Any) -> Any:
    """Dispatch one JSON-RPC request; raises ValueError for tool errors."""
    if method == M_PING:
        return {}
    if method == "tools/list":
        return {"tools": _TOOLS}
    if method == M_TOOLS_LIST:
        return {"tools": _TOOLS}
    if method == M_TOOLS_CALL:
        name = str((params or {}).get("name", ""))
        args = dict((params or {}).get("arguments") or {})
        if name == "skills_list":
            return _tool_result(json.dumps(_skills_list(library)))
        if name == "skill_execute":
            try:
                return _tool_result(_skill_execute(library, args))
            except ValueError as exc:
                return _tool_error(str(exc))
        raise ValueError(f"unknown tool {name!r}")
    if method == M_INITIALIZE:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
    raise ValueError(f"unknown method {method!r}")


def serve(library: Any, stdin: Any = None, stdout: Any = None) -> None:
    """Read newline-delimited JSON-RPC from stdin, write to stdout."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        rid = msg.get("id")
        method = msg.get("method", "")
        if rid is None:
            # Notification (notifications/initialized, ...) — no reply.
            logger.debug("notification: %s", method)
            continue
        try:
            result = handle_request(library, method, msg.get("params"))
            response = {"jsonrpc": "2.0", "id": rid, "result": result}
        except ValueError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # never kill the server on one call
            logger.exception("request failed: %s", method)
            response = {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32000, "message": f"{type(exc).__name__}: {exc}"},
            }
        stdout.write(json.dumps(response) + "\n")
        stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="skills-server",
        description="Kucatoo H6 skills MCP satellite server (stdio)",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Harness data dir (skills catalog at <data-dir>/skills; "
        "default: $DATA_DIR or ./data)",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="Workspace root for TOOL-skill file access (default: cwd)",
    )
    parser.add_argument(
        "--self-test", action="store_true",
        help="Run a quick offline self-check (list skills) and exit",
    )
    args = parser.parse_args(argv)

    import os

    data_dir = Path(
        args.data_dir or os.environ.get("DATA_DIR") or "data"
    )
    workspace = Path(args.workspace or os.getcwd())
    library = _build_library(data_dir, workspace)
    logger.info(
        "skills satellite serving %d skill(s) from %s (workspace %s)",
        library.registry.count(), data_dir / "skills", workspace,
    )
    if args.self_test:
        print(json.dumps(_skills_list(library), indent=2))
        return 0
    serve(library)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
