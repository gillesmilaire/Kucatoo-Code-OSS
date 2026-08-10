"""Wiki reader features: changed-page detection from history diffs,
heading anchors in rendered pages, and the /api/wiki/search endpoint.

All tests point ``routes_pages._WIKI_DIR`` at a tmp_path fixture, so the
real docs/wiki tree is never touched.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from flask import Flask

from model_harness.web import routes_pages

NOW = datetime(2026, 8, 9, 18, 0, 0)


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y%m%d-%H%M%S")


@pytest.fixture
def wiki_dir(tmp_path, monkeypatch):
    d = tmp_path / "wiki"
    (d / "history").mkdir(parents=True)
    monkeypatch.setattr(routes_pages, "_WIKI_DIR", d)
    return d


def _write_page(d, slug, text):
    (d / (slug + ".md")).write_text(text, encoding="utf-8")


def _write_diff(d, dt, body, suffix=""):
    name = f"{_ts(dt)}-wiki-update{suffix}.diff"
    (d / "history" / name).write_text(body, encoding="utf-8")


DIFF_BODY = """# wiki-update diff — {ts} (execution exec_abc123)

## Committed since last wiki refresh (e0ce880..HEAD)

diff --git a/docs/wiki/tools.md b/docs/wiki/tools.md
index 1111111..2222222 100644
--- a/docs/wiki/tools.md
+++ b/docs/wiki/tools.md
@@ -1 +1 @@
-old
+new

## Working-tree changes (uncommitted, incl. this run)

?? docs/wiki/new-page.md
"""


class TestChangedPages:
    def test_extracts_slugs_from_diff_and_untracked_lines(self, wiki_dir):
        when = NOW - timedelta(hours=5)
        _write_page(wiki_dir, "tools", "# Tools\n")
        _write_page(wiki_dir, "new-page", "# New Page\n")
        _write_diff(wiki_dir, when, DIFF_BODY.format(ts=_ts(when)))
        changed = routes_pages._wiki_changed_pages(now=NOW)
        assert set(changed) == {"tools", "new-page"}
        assert changed["tools"]["date"] == when.strftime("%Y-%m-%d %H:%M")
        assert changed["tools"]["recent"] is True
        assert changed["tools"]["title"] == "Tools"

    def test_older_change_within_window_is_not_recent(self, wiki_dir):
        when = NOW - timedelta(days=4)
        _write_diff(wiki_dir, when, DIFF_BODY.format(ts=_ts(when)))
        changed = routes_pages._wiki_changed_pages(now=NOW)
        assert changed["tools"]["recent"] is False

    def test_newest_diff_wins_for_a_page(self, wiki_dir):
        older = NOW - timedelta(days=3)
        newer = NOW - timedelta(days=1)
        _write_diff(wiki_dir, older, DIFF_BODY.format(ts=_ts(older)))
        _write_diff(wiki_dir, newer, DIFF_BODY.format(ts=_ts(newer)),
                    suffix="-exec_99")
        changed = routes_pages._wiki_changed_pages(now=NOW)
        assert changed["tools"]["date"] == newer.strftime("%Y-%m-%d %H:%M")
        # dict order is newest-change first
        assert list(changed)[0] == "tools"

    def test_diffs_older_than_window_are_ignored(self, wiki_dir):
        when = NOW - timedelta(days=8)
        _write_diff(wiki_dir, when, DIFF_BODY.format(ts=_ts(when)))
        assert routes_pages._wiki_changed_pages(now=NOW) == {}

    def test_history_subdir_and_prompt_page_excluded(self, wiki_dir):
        when = NOW - timedelta(hours=1)
        body = (
            "diff --git a/docs/wiki/history/20260101-000000-wiki-update.diff"
            " b/docs/wiki/history/20260101-000000-wiki-update.diff\n"
            "diff --git a/docs/wiki/wiki-update-prompt.md"
            " b/docs/wiki/wiki-update-prompt.md\n"
            "?? docs/wiki/wiki-update-prompt.md\n"
        )
        _write_diff(wiki_dir, when, body)
        assert routes_pages._wiki_changed_pages(now=NOW) == {}

    def test_fail_open_on_missing_dir_and_garbage(self, tmp_path, monkeypatch):
        monkeypatch.setattr(routes_pages, "_WIKI_DIR", tmp_path / "nope")
        assert routes_pages._wiki_changed_pages(now=NOW) == {}
        # garbage files: bad names and unparseable content are skipped
        d = tmp_path / "wiki2"
        (d / "history").mkdir(parents=True)
        monkeypatch.setattr(routes_pages, "_WIKI_DIR", d)
        (d / "history" / "random.diff").write_text("?? docs/wiki/x.md\n")
        (d / "history" / "not-a-timestamp-wiki-update.diff").write_text("x")
        (d / "history" / f"{_ts(NOW)}-wiki-update.diff").write_text(
            "garbage line\n@@@ ???\n")
        assert routes_pages._wiki_changed_pages(now=NOW) == {}


class TestHeadingAnchors:
    def test_headings_get_slug_ids(self, wiki_dir):
        _write_page(wiki_dir, "alpha",
                    "# Alpha Page\n\n## Setup Steps!\n\ntext\n")
        html = routes_pages._render_wiki("alpha")
        assert '<h1 id="alpha-page">Alpha Page</h1>' in html
        assert '<h2 id="setup-steps">Setup Steps!</h2>' in html

    def test_duplicate_headings_are_deduplicated(self, wiki_dir):
        _write_page(wiki_dir, "alpha", "## Setup\n\n## Setup\n")
        html = routes_pages._render_wiki("alpha")
        assert '<h2 id="setup">' in html
        assert '<h2 id="setup-1">' in html

    def test_inline_markup_is_stripped_from_slug(self, wiki_dir):
        _write_page(wiki_dir, "alpha", "## The `run_job` Function\n")
        html = routes_pages._render_wiki("alpha")
        assert 'id="the-run-job-function"' in html


@pytest.fixture
def client():
    app = Flask("test_wiki_pages")
    app.secret_key = "test"
    app.register_blueprint(routes_pages.bp)
    return app.test_client()


class TestWikiSearch:
    def test_match_snippet_heading_and_anchor(self, wiki_dir, client):
        _write_page(
            wiki_dir, "alpha",
            "# Alpha\n\nintro line\n\n## Setup Steps\n\n"
            "Run the flux capacitor calibration now.\n")
        data = client.get("/api/wiki/search?q=flux").get_json()
        assert data["q"] == "flux"
        assert len(data["results"]) == 1
        hit = data["results"][0]
        assert hit["slug"] == "alpha"
        assert hit["title"] == "Alpha"
        assert hit["line"] == 7
        assert hit["snippet"] == "Run the flux capacitor calibration now."
        assert hit["heading"] == "Setup Steps"
        assert hit["anchor"] == "setup-steps"

    def test_search_is_case_insensitive(self, wiki_dir, client):
        _write_page(wiki_dir, "alpha", "# Alpha\n\nFLUX everywhere\n")
        data = client.get("/api/wiki/search?q=flux").get_json()
        assert len(data["results"]) == 1

    def test_hit_before_any_heading_links_to_page(self, wiki_dir, client):
        _write_page(wiki_dir, "alpha", "flux first line\n\n# Alpha\n")
        hit = client.get("/api/wiki/search?q=flux").get_json()["results"][0]
        assert hit["heading"] is None
        assert hit["anchor"] == ""

    def test_short_query_returns_nothing(self, wiki_dir, client):
        _write_page(wiki_dir, "alpha", "# Alpha\n\na b\n")
        for q in ("", "a", " a "):
            data = client.get("/api/wiki/search", query_string={"q": q})
            assert data.get_json()["results"] == []

    def test_results_are_capped(self, wiki_dir, client):
        lines = ["# Big\n"] + [f"flux line {i}\n" for i in range(60)]
        _write_page(wiki_dir, "big", "".join(lines))
        data = client.get("/api/wiki/search?q=flux").get_json()
        assert len(data["results"]) == 50

    def test_prompt_page_and_front_matter_skipped(self, wiki_dir, client):
        _write_page(wiki_dir, "wiki-update-prompt", "flux in prompt page\n")
        _write_page(wiki_dir, "alpha",
                    "---\ntitle: flux front matter\n---\n# Alpha\n")
        data = client.get("/api/wiki/search?q=flux").get_json()
        assert data["results"] == []

    def test_fail_open_on_empty_dir(self, tmp_path, monkeypatch, client):
        monkeypatch.setattr(routes_pages, "_WIKI_DIR", tmp_path / "nope")
        data = client.get("/api/wiki/search?q=flux").get_json()
        assert data["results"] == []

    def test_fence_hash_line_is_not_a_heading(self, wiki_dir, client):
        _write_page(
            wiki_dir, "alpha",
            "# Alpha\n\n## Real Section\n\n```bash\n# flux comment\n```\n")
        hit = client.get("/api/wiki/search?q=flux").get_json()["results"][0]
        assert hit["heading"] == "Real Section"
        assert hit["anchor"] == "real-section"


class TestWikiOutline:
    def test_sections_with_matching_anchors(self, wiki_dir):
        _write_page(wiki_dir, "alpha",
                    "# Alpha Page\n\n## Directory Map\n\n### Auth Flow\n\n"
                    "#### Too Deep\n")
        outline = routes_pages._wiki_outline()
        assert len(outline) == 1
        page = outline[0]
        assert page["slug"] == "alpha"
        assert page["title"] == "Alpha Page"
        assert page["sections"] == [
            {"text": "Directory Map", "anchor": "directory-map",
             "level": 2},
            {"text": "Auth Flow", "anchor": "auth-flow", "level": 3},
        ]
        # Anchors match what the rendered page actually gets.
        html = routes_pages._render_wiki("alpha")
        assert '<h2 id="directory-map">' in html
        assert '<h3 id="auth-flow">' in html

    def test_dedup_matches_rendered_anchors(self, wiki_dir):
        _write_page(wiki_dir, "alpha", "## Setup\n\n## Setup\n")
        page = routes_pages._wiki_outline()[0]
        assert [s["anchor"] for s in page["sections"]] == ["setup", "setup-1"]

    def test_fences_and_front_matter_skipped(self, wiki_dir):
        _write_page(
            wiki_dir, "alpha",
            "---\ntitle: Alpha\n---\n# Alpha\n\n## Real\n\n"
            "```python\n# ## Fake Heading\n```\n\n## After\n")
        page = routes_pages._wiki_outline()[0]
        assert [s["text"] for s in page["sections"]] == ["Real", "After"]

    def test_index_first_and_fail_open(self, wiki_dir):
        _write_page(wiki_dir, "zeta", "# Zeta\n\n## Zed\n")
        _write_page(wiki_dir, "INDEX", "# Home\n\n## Start\n")
        outline = routes_pages._wiki_outline()
        assert outline[0]["slug"] == "INDEX"
        assert outline[0]["is_index"] is True

    def test_missing_dir_returns_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(routes_pages, "_WIKI_DIR", tmp_path / "nope")
        assert routes_pages._wiki_outline() == []
