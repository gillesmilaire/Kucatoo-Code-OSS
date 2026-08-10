# wiki-update — saved prompt

Run this prompt (agent mode, write_test) to bring docs/wiki up to date with
the code. Weekly cadence is a good default; to automate it, create a
schedule in the app's Workflows tab pointing at this prompt.

---

Update the technical wiki in docs/wiki to match the current code.

1. Read `docs/wiki/.wiki-state.json` for `last_commit`; run
   `git diff --stat <last_commit>..HEAD` (if the file or sha is missing,
   use `git log -5 --oneline` to pick a reasonable base).
2. For each wiki page, compare the changed paths against the page's
   `sources:` front matter. Only edit pages whose sources intersect the
   diff — do not rewrite unaffected pages.
3. For each affected page: read the current code at the changed paths,
   update the prose to match reality, and set `verified_at:` to today's
   date. Keep pages under ~250 lines; keep mermaid diagrams valid
   (≤15 nodes, no double-quoted labels).
4. If the diff touched `model_harness/tools/` or any `routes_*.py` /
   `app.py` route, run `venv\Scripts\python.exe scripts\wiki_tables.py`
   to regenerate the AUTO tables.
5. Help-sync pass: review the incoming changes for user-facing behavior
   or features (new/changed UI tabs, API endpoints, settings, shortcuts,
   workflows). If any exist, update `templates/help.html` accordingly —
   it is a hand-authored page with a `<nav class="help-toc">`; match its
   existing style and section structure, and only touch the relevant
   sections (add a TOC entry if you add a section). Do not rewrite
   unrelated parts of the page.
6. Finish with a summary: which pages changed and why, followed by a
   "Help impact" heading listing every help.html change you made — or
   "Help impact: none" if there were no user-facing changes. (The
   harness writes the review diff to docs/wiki/history/ and advances
   docs/wiki/.wiki-state.json itself after a successful run — you do
   not need to create diff files or update .wiki-state.json.)
