# Secret & Credential Handling

This document tracks the secret-handling requirements for the Model Harness
project. It was created as part of fixing review finding **C4** (private TLS
key committed to git).

## What was fixed

- `certs/*.pem` and `certs/*.key` are now in `.gitignore` and removed from the
  git index (`git rm --cached`). The files remain on disk for local use.
- `.env` remains gitignored (it was already correctly excluded; the API keys
  inside were **not** in git history).
- Standard Python hygiene entries (`__pycache__/`, `*.pyc`, `.pytest_cache/`,
  runtime `data/`, `logs/`, `schedules/`, `venv/`) were added to `.gitignore`.

## What still requires manual operator action ⚠️

The key (`certs/key.pem`) was tracked across **138 commits**, so removing it
from the current index does **not** remove it from history. Anyone with access
to the repository history can still recover it. The following steps are
**irreversible and outward-facing**, so they are left to the repository owner:

1. **Purge the key from git history.** Use `git filter-repo` (recommended) or
   BFG Repo-Cleaner:
   ```bash
   # With git-filter-repo:
   pip install git-filter-repo
   git filter-repo --path certs/key.pem --invert-paths
   # Force-push the rewritten history to all remotes:
   git push --force --all
   git push --force --tags
   ```
   Coordinate with anyone who has a clone — they must re-clone after the
   rewrite.

2. **Rotate the certificate/key pair.** Treat `certs/key.pem` as compromised
   and issue a new certificate. Updating git history does not undo any prior
   exposure.

3. **Audit the API keys in `.env`** (`DEEPSEEK_API_KEY`, `GLM_API_KEY`,
   `KIMI_API_KEY`, etc.). These were never tracked by git (verified), but if
   they were shared through any other channel, rotate them as a precaution.

4. **Notify collaborators** to drop stale refs (`git reflog expire --expire=now
   --all && git gc --prune=now`) after re-cloning.
