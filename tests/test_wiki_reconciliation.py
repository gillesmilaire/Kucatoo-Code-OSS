"""
Reconciliation checks: derived surfaces must match their canonical sources.

Guards the stale-metadata class of bug (derived state lagging canonical
state — the Argus assurance-snapshot failure mode):
  - wiki AUTO tables (tools / routes) are what scripts/wiki_tables.py
    would generate right now
  - every internal page link in the wiki targets an existing page
  - every code path a wiki page declares in its `sources:` front matter
    actually exists
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WIKI = ROOT / "docs" / "wiki"
from scripts.wiki_tables import routes_table, tools_table  # noqa: E402


def _auto_section(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(
        r"<!-- AUTO:" + re.escape(name) + r" -->\n(.*?)<!-- /AUTO:"
        + re.escape(name) + r" -->",
        text, re.DOTALL)
    assert m, f"{path.name}: missing AUTO:{name} markers"
    return m.group(1).strip()


class TestWikiAutoTables:
    """AUTO fragments are regenerated from the live registry/URL map —
    a mismatch means someone changed tools/routes without re-running
    scripts/wiki_tables.py (fix: run it)."""

    def test_tools_table_fresh(self):
        assert _auto_section(WIKI / "tools.md", "tools") == tools_table()

    def test_routes_table_fresh(self):
        assert _auto_section(WIKI / "web-ui-api.md", "routes") == routes_table()


class TestWikiLinks:
    def test_internal_links_target_existing_pages(self):
        pages = {p.stem for p in WIKI.glob("*.md")}
        missing = []
        for path in WIKI.glob("*.md"):
            text = path.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([a-zA-Z0-9_-]+)\.md\)", text):
                if target not in pages:
                    missing.append(f"{path.name} -> {target}.md")
        assert not missing, "dead wiki links: " + ", ".join(missing)

    def test_declared_sources_exist(self):
        missing = []
        for path in WIKI.glob("*.md"):
            if path.stem == "wiki-update-prompt":
                continue  # maintenance scaffolding, not a content page
            text = path.read_text(encoding="utf-8")
            m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
            assert m, f"{path.name}: no front matter"
            sm = re.search(r"^sources:\s*\[(.*?)\]", m.group(1))
            if not sm:
                continue
            for src in sm.group(1).split(","):
                src = src.strip()
                if src and not (ROOT / src).exists():
                    missing.append(f"{path.name}: {src}")
        assert not missing, "wiki sources that don't exist: " + ", ".join(missing)
