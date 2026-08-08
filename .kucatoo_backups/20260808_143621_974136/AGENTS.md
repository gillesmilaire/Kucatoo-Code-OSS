# AGENTS.md — Kucatoo-Code

Guidance for AI assistants working in this repo. Salvaged 2026-08-06 from a
file-based assistant-memory experiment (docs/assistant-memory/, since
removed) — only the durable rules were worth keeping.

## Source of truth

- The live dev source is **this tree**: `F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Code\dev`.
- `D:\kucatoo-code\` is docs/data storage only (memory docs, saved
  prompts/responses, harness-data). Its code copies are **stale** — never
  verify app behavior against them.
- Deploys go to Fly.io (`kucatoo-code.fly.dev`, alias `coder.kucatoo.ai`)
  from the `prod` worktree via `fly deploy`; see `D:\kucatoo-code\Fly-IO-DNS.md`.

## Never twin directories

Never create a duplicate of a directory tree — no robocopy/xcopy workarounds,
no second `git clone` of the user's trees, no junction/symlink twins. Twins
diverge and obscure the source of truth (the D:-vs-F: staleness problem came
from exactly this). If a second copy ever seems necessary, stop and ask the
user first. If you discover an unexpected twin, flag it — do not delete it
unprompted (it may hold unmerged work).

## F: drive access anomalies are not hardware failure

Intermittent ENOENT / "cannot find path" on `F:\Kucatoo\...` from tool
subprocesses is a tool-side access anomaly (seen from Qwen Code's process
tree). The drive itself was verified healthy on 2026-08-06 (SMART clean,
wear 0, chkdsk clean, event log clean). On failure: retry, try an alternate
shell, or ask the user — never diagnose the disk from these failures alone.
