# Two-Repo Topology — Build Runbook (private-until-trademark)

Status: **READY — all decisions made.**  ·  2026-09-01

Builds the open-core topology while **both** repos stay private (trademark
gate, `open-core-principles-2026-09-01.md` §5). Nothing here exposes code;
the only future action is the visibility flip.

## Target topology

| Repo | Visibility | Role |
|---|---|---|
| `kucatoo-code-commercial` | **private** (forever) | source of truth — today's `master` |
| `gillesmilaire/Kucatoo-Code` | **private** until trademark, then public | generated MIT export |
| `Kucatoo-Pay` | private (existing) | untouched |

Current state: `dev` worktree on `master`; `origin` points at
`gillesmilaire/Kucatoo-Code` (which will become the OSS target). Secrets are
gitignored and **never entered history** (verified 2026-09-01), so force-push
suffices — no repo recreation needed.

## Phase 0 — prerequisites (once)

```bat
:: create the private commercial repo in the GitHub web UI (gh not installed)
::   https://github.com/new  ->  name: kucatoo-code-commercial  ->  Private
::   do NOT add README/.gitignore/LICENSE (we push existing history)
```

## Phase 1 — repoint `dev`/`prod` at the private commercial repo

```bat
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev

:: keep the existing remote as the OSS target under a clear name
git remote rename origin oss

:: the private commercial repo becomes the new origin (source of truth)
git remote add origin https://github.com/gillesmilaire/kucatoo-code-commercial.git

:: push master (and any stage-* branches you want mirrored)
git push -u origin master
git push -u origin stage-beta

:: verify
git remote -v
```

`beta`/`prod` worktrees share the same `.git`, so the remote change applies
repo-wide — no separate step needed.

## Phase 2 — generate the OSS export and push it (still private)

```bat
cd F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev

:: export to a scratch dir (NOT a clone — a generated build artifact)
python scripts/export_oss.py --dest ..\kucatoo-code-oss --check

:: init the export as its own repo on branch `main`, commit the snapshot
cd ..\kucatoo-code-oss
git init -b main
git add -A
git commit -m "MIT harness export from kucatoo-code-commercial@<SOURCE_SHA>"

:: point it at the OSS target
git remote add oss https://github.com/gillesmilaire/Kucatoo-Code.git

:: force-push the clean export over any existing history
git push -f oss main

:: add the private-status README note (see below)
```

Record `<SOURCE_SHA>` with `git rev-parse HEAD` in `dev` before exporting. The
`<SOURCE_SHA>` placeholder above is decision §4.3 (mirrored + source hash).

## Phase 3 — test the OSS export before the flip

The gate is **test-gated**, not registration-gated
(`open-core-principles-2026-09-01.md` §5.3). Before the flip:

1. **Trademark applications filed** (Canada; US at month 4–5, §44(d)).
2. **Commercial deployed live and tested** (go-live precedes the flip).
3. **OSS export install-tested:**
   - `git clone` the private `gillesmilaire/Kucatoo-Code` repo,
   - install it (`pip install -r requirements.txt`),
   - run the OSS test subset (`pytest` — 47 tests, no web imports),
   - run `run_evals.py --demo` and `test_recall.py` as smoke checks,
   - repeat on a fresh instance (e.g. a fly micro VM) to prove the install
     path is portable.
4. **When tests are satisfied → flip** (Phase 4 below).

## Phase 4 — the flip (gated, do NOT run yet)

```bat
:: ONLY after Phase 3 milestones 1–4 are satisfied:
gh repo edit gillesmilaire/Kucatoo-Code --visibility public
```

Registration may still be pending at flip time — filing + tested installs are
the gate; registration strengthens rights afterwards.

## Private-status README note

While the OSS repo is private, add this to its `README.md` so a future-you
doesn't wonder why it's hidden:

```markdown
> **Private pending public release.** This is the open-source (MIT)
> harness export. It will be made public once the release gate is
> satisfied: trademark applications filed, commercial live and tested,
> and this export install-tested locally and on an instance (see
> docs/plan/open-core-principles-2026-09-01.md §5.3). Do not commit here
> directly — it is re-generated from the private `kucatoo-code-commercial`
> repo on each release.
```

## Cadence (after first push)

1. Private repo is upstream — commit only there.
2. On each release: re-run Phase 2 (export → commit with source SHA →
   force-push to `oss`).
3. Never commit to the public repo directly.

## Safety notes

- Both repos private now → no leak window during setup.
- `scripts/` secrets were gitignored, never in history (verified) → force-push
  is safe; no history purge needed.
- The export dir (`..\kucatoo-code-oss`) is a generated artifact, not a twin
  clone — per AGENTS.md it is not a directory twin and is safe to delete/rebuild.
