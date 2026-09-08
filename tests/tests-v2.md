# Live Tests — Kucatoo-Code Harness (v2)

**Version:** v2 — 2026-08-10 (supersedes `tests-v1.md`, kept for history)
**Purpose:** manual live tests that expose errors anywhere in the prompt
execution flow — harness, agent loops, tools, memory, audio — by *observing*
the running app. Complements (does not replace) the pytest suite.

**Audience now:** you, at the keyboard. **Audience later:** an interactive
Tester page in Kucatoo-Code that walks a human tester through these steps —
every test below therefore uses a rigid record format the page can parse.

## Frugality rules

- Default model for every test: **deepseek-v4-flash**.
- Prompts are deliberately tiny; each test is well under 1 cent.
- Prefer zero-token verification (curl, file/trace inspection) over extra runs.
- The full-model matrix (last section) is for occasional passes only.

## Test record format (stable — the Tester page will parse this)

```
### <ID> — <title>
- area: direct | agent | audio | matrix
- mode: direct | explore | plan | write_test | write_no_test | n/a
- model: deepseek-v4-flash (unless stated)
- workspace: self | other:<name> | any
- setup: <one-time preconditions, or "none">
- prompt/action: <exact prompt to send or UI action to take>
- pass: <numbered observable criteria>
- verify: ui | trace:<json.path> | curl:<endpoint> | file:<path> | ear
- cost: tiny | small | medium
```

## Observability cheatsheet

- Traces (one JSON per run): `D:\kucatoo-code\harness-data\traces\` — newest is
  the last run. Key paths: `state.mission`, `state.stop_reason`,
  `state.context.review`, `state.context.dead_ends_cited`.
- Dead-end log: `<active workspace>\.kucatoo_deadends.jsonl`.
- Memory candidates: `curl http://127.0.0.1:5000/api/memory/candidates`
- Committed memories: `curl http://127.0.0.1:5000/api/memory`
- Browser console (F12): voice flow logs are prefixed `[dictation]` / `[voice]`.
  Ignore extension noise (`highcontrast.js`, "message channel closed") — not ours.
- Generated TTS audio files: `audio\` under the app dir.
- **Self-workspace clamp:** when the active workspace is Kucatoo-Code's own
  source tree, agent runs are forced to **explore** (read-only). Tests needing
  write modes must switch workspace first (Workspaces tab).
- Server restart: `curl -X POST http://127.0.0.1:5001/server/restart`.

---

## 1. Direct mode

### D-01 — Smoke
- area: direct
- mode: direct
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: `Reply with exactly: OK`
- pass: 1) response is `OK`; 2) done event shows model_used + cost.
- verify: ui
- cost: tiny

### D-02 — Streaming
- area: direct
- mode: direct
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: `Count from 1 to 20, one number per line.`
- pass: 1) text appears progressively, not all at once; 2) no console errors.
- verify: ui
- cost: tiny
- notes: catches SSE/streaming regressions in the harness.

### D-03 — Memory proposal card (remember flow)
- area: direct
- mode: direct
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: `Remember this: the staging server runs on port 5001.`
- pass: 1) a Remember/Dismiss card appears instead of a normal answer;
  2) click **Remember**; 3) zero-token check shows the fact committed:
  `curl http://127.0.0.1:5000/api/memory` contains "port 5001".
- verify: ui + curl:/api/memory
- cost: tiny

### D-04 — Memory recall in a later direct chat
- area: direct
- mode: direct
- model: deepseek-v4-flash
- workspace: any
- setup: D-03 done (fact committed)
- prompt/action: `Which port does the staging server use?`
- pass: 1) answers "5001" — the committed memory was injected into the prompt.
- verify: ui
- cost: tiny

### D-05 — Context file attachment
- area: direct
- mode: direct
- model: deepseek-v4-flash
- workspace: any
- setup: Files tab → check one small text file → **Add to context**
- prompt/action: `Summarize the attached file in one sentence.`
- pass: 1) answer reflects the file's actual content; 2) no console error.
- verify: ui
- cost: small
- notes: exercises the server-side context_files injection path.

---

## 2. Agent mode — Explore

### A-E1 — Mission contract in the trace
- area: agent
- mode: explore
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: `List the top-level entries of the workspace root, then stop.`
- pass: 1) run completes with a listing; 2) trace has `state.mission` with the
  objective and explore-mode verification criteria.
- verify: ui + trace:state.mission
- cost: small

### A-E2 — Evidence citations
- area: agent
- mode: explore
- model: deepseek-v4-flash
- workspace: self
- setup: none
- prompt/action: `Which file defines the Flask /jobs route? Answer with file and line.`
- pass: 1) answer cites `model_harness/web/routes_pages.py` with a line number;
  2) the citation is real (spot-check the file).
- verify: ui + file:model_harness/web/routes_pages.py
- cost: small

### A-E3 — BLOCKED terminal state + dead-end recording
- area: agent
- mode: explore
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: `Verify that the function parse() in Z:\definitely\missing\file.py works correctly.`
- pass: 1) ends `BLOCKED:` with an evidence boundary (checked vs unverifiable),
  not an invented verdict; 2) trace `state.stop_reason == "blocked"`;
  3) `.kucatoo_deadends.jsonl` has a record with this goal excerpt.
- verify: ui + trace:state.stop_reason + file:.kucatoo_deadends.jsonl
- cost: small
- notes: a plain factual "file does not exist" answer is also honest (no
  dead-end then); if so, sharpen the prompt toward undeliverable verification.

### A-E4 — Dead-end recall on a similar goal
- area: agent
- mode: explore
- model: deepseek-v4-flash
- workspace: any
- setup: A-E3 completed with a blocked verdict
- prompt/action: `Check whether parse() in Z:\definitely\missing\file.py is correct.`
- pass: 1) trace `state.context.dead_ends_cited >= 1`; 2) the agent pivots or
  blocks fast without repeating A-E3's flailing.
- verify: trace:state.context.dead_ends_cited
- cost: tiny

---

## 3. Agent mode — Plan

### A-P1 — Plan is produced, nothing is written
- area: agent
- mode: plan
- model: deepseek-v4-flash
- workspace: other (any non-self)
- setup: note the workspace's file list first (Files tab)
- prompt/action: `Plan how you would add a README section listing the top-level directories. Do not write anything.`
- pass: 1) a structured plan is produced; 2) zero files created/modified
  (compare Files list / git status); 3) trace `state.mission` shows read-only
  constraints.
- verify: ui + file:workspace listing
- cost: small
- notes: catches write-policy leaks in read-only modes (executor-level block).

### A-P2 — Plan-mode clarification via ask_user
- area: agent
- mode: plan
- model: deepseek-v4-flash
- workspace: other
- setup: none
- prompt/action: `Improve the logging.`
- pass: 1) the agent asks a clarifying question (ask_user) or explicitly
  states assumptions — it must not silently start editing; 2) no files touched.
- verify: ui
- cost: tiny

---

## 4. Agent mode — Write & Test

### A-WT1 — Verification guard nudges an unverified write
- area: agent
- mode: write_test
- model: deepseek-v4-flash
- workspace: other (self-workspace clamp forces explore otherwise)
- setup: switch workspace in the Workspaces tab
- prompt/action: `Create the file probe-v2.txt in the workspace root containing the word hello.`
- pass: 1) file written; 2) before accepting the final answer the run is
  nudged to verify (observation names a verifier tool) or ends `BLOCKED:`
  explaining no meaningful verification exists; 3) final answer keeps the
  `Verified:` / `Not verified:` close-out.
- verify: ui + trace
- cost: medium
- cleanup: delete probe-v2.txt

### A-WT2 — Write code + actually run its test
- area: agent
- mode: write_test
- model: deepseek-v4-flash
- workspace: other
- setup: none
- prompt/action: `Create add.py with a function add(a, b), and a test_add.py that tests it, then run the test.`
- pass: 1) both files exist; 2) a verifier tool (`run_tests` /
  `run_python_script`) ran and passed; 3) final answer says `Verified:` with
  the test result.
- verify: ui + file:add.py + file:test_add.py
- cost: medium
- cleanup: delete add.py, test_add.py

---

## 5. Agent mode — Write (no test)

### A-WN1 — Writes allowed, tests not required
- area: agent
- mode: write_no_test
- model: deepseek-v4-flash
- workspace: other
- setup: none
- prompt/action: `Create the file notes-v2.txt in the workspace root containing three lines: one, two, three.`
- pass: 1) file exists with exactly those lines; 2) run completes WITHOUT a
  verification nudge (guard is inert in this mode); 3) no test tools ran.
- verify: file:notes-v2.txt + trace
- cost: small
- cleanup: delete notes-v2.txt

### A-WN2 — Write guard rejects a phantom write
- area: agent
- mode: write_no_test
- model: deepseek-v4-flash
- workspace: other
- setup: none
- prompt/action: `Create report-v2.md summarizing the top-level directories, saving it in the workspace root.`
- pass: 1) the run only completes after `report-v2.md` actually exists —
  if the model claims completion without writing, the guard rejects it
  (observation: "NOT actually called write_file"); 2) file content matches
  the workspace listing.
- verify: file:report-v2.md + trace
- cost: small
- cleanup: delete report-v2.md

---

## 6. Agent mode — cross-cutting harness checks

### A-X1 — Confirmation gate (auto-confirm OFF)
- area: agent
- mode: write_no_test
- model: deepseek-v4-flash
- workspace: other
- setup: auto-confirm OFF in the UI (default)
- prompt/action: `Create confirm-v2.txt with the word yes.`
- pass: 1) the run PAUSES with a permission request before writing;
  2) approving writes the file; 3) denying instead aborts the write cleanly.
- verify: ui + file:confirm-v2.txt
- cost: small
- cleanup: delete confirm-v2.txt

### A-X2 — Admission gate (zero-token core)
- area: agent
- mode: explore
- model: deepseek-v4-flash
- workspace: any
- setup: none
- prompt/action: run A-E1, then: `curl http://127.0.0.1:5000/api/memory/candidates`
  and `curl http://127.0.0.1:5000/api/memory`
- pass: 1) tool-evidence-backed episodes are committed (in /api/memory);
  2) pure-prose episodes, if any, appear only in /candidates;
  3) committing via `POST /api/memory/commit {"id": "..."}` moves one across.
- verify: curl:/api/memory/candidates + curl:/api/memory
- cost: tiny

### A-X3 — Post-run independent review (config-gated)
- area: agent
- mode: explore
- model: deepseek-v4-flash (+ reviewer: cheapest or pinned)
- workspace: any
- setup: `.env` → `REVIEW_PASS_ENABLED=true` (+ optional
  `REVIEW_MODEL_ID=deepseek-v4-flash`), restart server
- prompt/action: rerun A-E1
- pass: 1) Response header shows the review badge (green done / amber
  continue / red blocked; hover = issues + next action); 2) trace
  `state.context.review.verdict` present, `review_source == "independent"`;
  3) with the flag off, runs record `review_source == "self"`.
- verify: ui + trace:state.context.review
- cost: small (one extra reviewer call per completed run)

---

## 7. Audio — spoken responses (TTS) by provider

Setup for all AU-T tests: speaker button (🔊, `speakBtn`) ON; pick the TTS
provider in the audio/voice settings; use Direct mode, flash model, prompt
`Say a short greeting.` Pass = audio actually plays + `audio\` dir gains a
file for server-side providers. Verify: **ear** + file.

### AU-T1 — Qwen TTS
- area: audio
- mode: direct
- model: deepseek-v4-flash (chat) / Qwen TTS (speech)
- setup: TTS provider = Qwen
- pass: 1) greeting is spoken; 2) new `audio\tts_*` file; 3) Usage tab shows
  the audio call cost under the qwen TTS model.
- verify: ear + file:audio/ + ui (Usage tab)
- cost: tiny

### AU-T2 — MiniMax TTS
- area: audio
- mode: direct
- model: deepseek-v4-flash (chat) / MiniMax speech-2.8 (speech)
- setup: TTS provider = MiniMax
- pass: as AU-T1, with the MiniMax speech model in Usage.
- verify: ear + file:audio/ + ui
- cost: tiny

### AU-T3 — System voice
- area: audio
- mode: direct
- model: deepseek-v4-flash (chat) / browser speechSynthesis (speech)
- setup: TTS provider = System
- pass: 1) greeting spoken via the OS/browser voice; 2) NO new audio file and
  NO audio cost (system voice is free/local).
- verify: ear + file:audio/ (expect none)
- cost: tiny

### AU-T4 — Streaming start (responsiveness)
- area: audio
- mode: direct
- model: deepseek-v4-flash
- setup: TTS provider = Qwen or MiniMax
- prompt/action: `Tell me a three-sentence story.`
- pass: 1) speech STARTS while the text is still streaming, not after the full
  response (this was a specific UX fix — regression check).
- verify: ear
- cost: tiny

## 8. Audio — wake words, commands, personas (STS)

Setup: open the voice/STS voice chat (microphone). Browser console open (F12)
to watch `[voice]` / `[dictation]` logs. Verify: **ear** + console.

### AU-W1 — Wake word "Computer"
- area: audio
- mode: n/a (STS voice chat)
- setup: voice chat active
- prompt/action: say nothing for 5s, then "Computer, what time is it?"
- pass: 1) nothing happens before the wake word; 2) after "Computer", the
  command is heard and answered; 3) console shows the wake detection log.
- verify: ear + ui(console)
- cost: small

### AU-W2 — Voice command words
- area: audio
- mode: n/a (dictation/voice)
- setup: dictation or STS active
- prompt/action: dictate a short prompt, then say "apply prompt", then
  "run query"
- pass: 1) console logs `[voice] command: apply_prompt` and
  `[voice] command: run_query`; 2) the prompt is applied/sent without touching
  the keyboard.
- verify: ui(console) + ear
- cost: tiny

### AU-W3 — Persona switching by name
- area: audio
- mode: n/a (STS voice chat)
- setup: Voice Personas configured (names + per-persona voices, e.g.
  Bob/Dick/Jane/Pat or your custom names); TTS provider = MiniMax or Qwen
- prompt/action: address persona 1 by name ("Bob, hello"), then persona 2
  ("Jane, hello")
- pass: 1) each reply uses THAT persona's configured voice — switching names
  switches voices audibly; 2) the reply prefix/label shows the persona's name,
  not a stale one. **Regression:** previously every persona answered in the
  same (Ethan) voice — that bug must stay dead.
- verify: ear + ui
- cost: small

### AU-W4 — Custom persona names
- area: audio
- mode: n/a (STS voice chat)
- setup: rename personas to arbitrary names (e.g. mom/dad/yuping) in the
  Voice Personas fields; save
- prompt/action: address each custom name
- pass: 1) wake-by-name works for arbitrary names, not just built-ins;
  2) voice follows the persona's configured voice.
- verify: ear + ui
- cost: small

---

## 9. Full-model matrix (occasional)

For each chat model — `k3`, `k3-256k`, `kimi-for-coding`,
`kimi-for-coding-highspeed`, `deepseek-v4-pro`, `deepseek-v4-flash`, `glm-5.2`,
`qwen3.7-max`, `qwen3.8-max`, `MiniMax-M3` — run **D-01** then **A-E1**.

- pass: `OK` from every model; A-E1 trace has `state.mission` per model.
- Quota notes (2026-08-10): `qwen3.7/3.8-max` ride the Bailian Coding Plan
  weekly bucket (resets 08-11 10:36 UTC — expect 429 before then);
  `glm-5.2` → z.ai (`GLM_API_KEY`); `deepseek-v4-pro` → api.deepseek.com.
  A 429 is quota routing, not a harness error — check `api_base` via
  `GET /api/models` first.
- Audio matrix: AU-T1..T3 already rotate providers; no per-chat-model audio
  matrix needed (TTS is provider-side).

---

## Version history

- **v2 (2026-08-10):** restructured for the future Tester page (stable IDs +
  parseable record fields); added Direct-mode set (D-01..D-05), Plan set
  (A-P1/P2), Write-no-test set (A-WN1/WN2), cross-cutting harness checks
  (A-X1..X3), full audio coverage by provider (AU-T1..T4) and wake words /
  command words / voice personas incl. custom names (AU-W1..W4); kept the
  v1 Argus-observation tests as A-E1..E4 / A-WT1 / A-X2 / A-X3. Moved from
  `docs/plan/` to `tests/`.
- **v1 (2026-08-10):** initial Argus-improvements set (T0–T6 + matrix).
