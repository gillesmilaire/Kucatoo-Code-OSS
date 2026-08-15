#!/usr/bin/env python3
"""Regenerate the AUTO tables in docs/wiki (tools.md, web-ui-api.md).

Run from the project root:

    venv/Scripts/python.exe scripts/wiki_tables.py

Only the sections between <!-- AUTO:name --> and <!-- /AUTO:name -->
markers are replaced; everything else in the pages is hand-written.
This keeps the tool list and the URL map in the wiki honest by
construction — they are dumped from the live registry and Flask app.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WIKI = ROOT / "docs" / "wiki"


def tools_table() -> str:
    """Markdown table of every registered tool (builtins + ported)."""
    import tempfile

    from model_harness.skills import SkillLibrary
    from model_harness.skills.agent_tool import register_skill_tool
    from model_harness.tools.system import ToolSystem
    ts = ToolSystem(workspace_root=ROOT / "workspace")
    # The full factory additionally registers use_skill (§2.3) after the
    # skill library exists — mirror that registration so the table stays
    # honest about the default harness surface.
    register_skill_tool(
        ts,
        SkillLibrary(
            tool_system=ts,
            storage_path=tempfile.mkdtemp(prefix="wiki-skills-"),
            load_builtins=False,
        ),
    )
    # Same for the subagent task tool (registered by the full factory
    # after the agent framework exists).
    from model_harness.agents.subagent import register_subagent_tool
    register_subagent_tool(ts, agent_framework=object())
    rows = ["| Tool | Read-only | Needs confirmation | Description |",
            "|---|---|---|---|"]
    for name in sorted(ts.registry.tool_names()):
        tool = ts.registry.get(name)
        spec = tool.spec
        desc = (spec.description or "").split("\n")[0].strip()
        if len(desc) > 110:
            desc = desc[:107] + "..."
        rows.append("| `%s` | %s | %s | %s |" % (
            name,
            "yes" if spec.read_only else "no",
            "yes" if getattr(tool, "requires_confirmation", False) else "no",
            desc))
    return "\n".join(rows)


def routes_table() -> str:
    """Markdown table of every Flask route (excludes /static)."""
    from model_harness.web.app import create_app
    app = create_app()
    seen = set()
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith("/static/"):
            continue
        methods = ",".join(sorted(
            m for m in rule.methods if m in ("GET", "POST", "PUT", "DELETE")))
        seen.add((rule.rule, methods))
    rows = ["| Route | Methods |", "|---|---|"]
    for rule, methods in sorted(seen):
        rows.append("| `%s` | %s |" % (rule, methods))
    return "\n".join(rows)


def replace_section(path: Path, name: str, content: str) -> bool:
    if not path.exists():
        print("skip %s: no such file" % path.name)
        return False
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"(<!-- AUTO:" + re.escape(name) + r" -->)\n.*?"
        r"(<!-- /AUTO:" + re.escape(name) + r" -->)",
        re.DOTALL)
    new, n = pattern.subn(
        lambda m: m.group(1) + "\n" + content + "\n" + m.group(2), text)
    if not n:
        print("skip %s: no AUTO:%s markers" % (path.name, name))
        return False
    path.write_text(new, encoding="utf-8")
    print("updated %s section AUTO:%s" % (path.name, name))
    return True


def main() -> None:
    replace_section(WIKI / "tools.md", "tools", tools_table())
    replace_section(WIKI / "web-ui-api.md", "routes", routes_table())


if __name__ == "__main__":
    main()
