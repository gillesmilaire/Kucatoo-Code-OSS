# Design Prompt: Voice Command System (Wake Words + Command Words)

> **Status: design exploration only — do NOT implement yet.**
> Produce the functional design and user-interaction flow described below,
> then stop for review. Code comes later, after the design is agreed.

---

## 1. Context

App: `F:\dev\Kucatoo\Kucatoo-Code` — a Flask webapp (4-column layout) that
drives LLM queries and agent runs over SSE. Frontend is a single
`static/js/app.js` IIFE; markup in `templates/index.html`; styles in
`static/css/style.css`.

### Audio support that ALREADY exists (build on it, don't replace it)

- **STT = browser Web Speech API only** (`rec.continuous = true`,
  `interimResults = true`, auto-restart on `onend`) — Chrome/Edge only,
  depends on Google's speech service. No `getUserMedia`/`MediaRecorder`
  anywhere; audio never reaches the server.
- **Dictation panel** (Column 2, under `#promptInput`,
  `templates/index.html:291-311`): raw transcript + interpreted draft
  panes, "Use as prompt"/"Clear", hint line. Mic button 🎙 with pulsing
  rec-dot in the Prompt header.
- **A wake word already exists**: utterances starting with `computer`
  are diverted to edit commands and never enter the draft
  (`handleFinalUtterance`, `app.js:3703-3721`).
- **Push-to-talk command mode**: hold Space while dictating → panel
  border highlights, hint swaps, utterances become edit instructions;
  2.5 s latch on keyup (`app.js:3591-3617`).
- **Local command matcher** (`LOCAL_COMMANDS`, `app.js:3730-3773`):
  normalized (`toLowerCase`, strip trailing punctuation) exact-match
  command words like `'use as prompt'`, `'clear draft'` — no model call.
- **Server assist** `POST /api/stt/assist` (`routes_stt.py`): cleanup +
  edit modes via `deepseek-v4-flash`, fail-open (returns raw text on any
  error; disabled → 404, client tolerates).
- **TTS**: `speakResponse` (whole replies, 🔊 toggle), `speakAlert`
  (approval/question/finish/error cues) — gated by the new 🔔/🗣
  toggles in the Response header.
- **Beep cues**: AudioContext `beepSequence`, armed on first user
  gesture; approval/question/finish/error vocabulary already defined.
- **Prefs**: one localStorage blob `model-harness-prefs` via
  `loadLocalPrefs()`/`saveLocalPrefs()`; server audio prefs in harness
  YAML (`stt_assist_enabled`, `stt_assist_model`).

### Known constraints to design around

- Chrome/Edge only; Firefox gets no voice UI today (button hidden).
- Mic permission is implicit in `rec.start()`; denial gives a generic
  toast with no recovery guidance.
- No global keyboard-shortcut dispatcher — handlers are ad hoc per
  element; voice commands will parallel this, so a dispatcher pattern
  for commands is part of the design.
- `speakEnabled` and the wake word are currently not configurable/persisted.

---

## 2. Goal

Extend the existing dictation-scoped voice control into an **app-wide
voice command system**: the user speaks a wake word + command word to
drive the app hands-free — before, during, and after a query run —
with clear visual and audible feedback.

---

## 3. Design questions to explore and answer

### 3.1 Wake word model

- Keep `"computer"` (already trained into the UI copy) or make the wake
  word configurable (text input, persisted in prefs)? Cost/benefit of
  each.
- Scope: should wake-word listening work only while the dictation panel
  is active (today's model), or is there an **always-listening mode**
  (mic stays hot without the dictation panel open)? Always-listening
  raises: battery/privacy indicator requirements, Chrome's network STT
  running constantly, accidental triggers. Recommend a default.
- Wake feedback: what does the user see/hear the instant the wake word
  is recognized (border highlight exists — is a beep + hint swap
  enough, or a dedicated "listening for command…" state)?

### 3.2 Command vocabulary

Propose the full command table (phrase → action → feedback →
confirmation needed?). Candidates, grouped:

- **Run control:** "run query" / "stop" / "pause" / "resume" /
  "new session"
- **Approvals (the killer feature — hands-free agent runs):**
  "approve" / "deny" / "approve all" (auto-approve toggle) — these act
  on the topmost pending `permission_request` card
- **Questions:** "answer …" → focus the question card's input and
  dictate the answer; "choose option one/two/three" for choice cards
- **Mode/model:** "agent mode" / "direct mode" / "plan mode" /
  "write mode" / "model next" / "model previous" / "use model …"
- **Output:** "read response" / "stop reading" / "repeat that" /
  "copy response" / "save response"
- **Trace/console:** "show trace" / "clear trace" / "analyze trace" /
  "open files" / "open tools"
- **Dictation itself:** "use as prompt" / "clear draft" (existing —
  keep working unchanged)

For each: exact spoken form(s), ambiguity handling, whether it needs a
confirmation beep/verbal ack, and whether it is local (regex/exact
match, zero latency) or assist-model-routed.

### 3.3 Matching architecture

- Local matcher first (extend `LOCAL_COMMANDS`), assist model only for
  free-form payloads (e.g. "answer <free text>"). Confirm this split
  and define the fallback when the assist model is down (fail-open like
  `routes_stt.py` — a voice command must never break the run).
- Prefix vs anywhere matching: `"computer approve"` only, or also
  `"computer, approve that"`? Propose the grammar (wake + optional
  filler + command + optional payload).

### 3.4 GUI / UI functional design

- **Home:** the dictation panel is the established audio surface —
  extend it (third pane? status line? command log?) rather than
  inventing a new panel. Propose the exact layout changes.
- **Listening state indicator:** rec-dot exists for dictation; design
  the states: off / dictating / wake-armed / command-captured /
  command-executed / command-rejected. Colors, icons, where they live
  (Prompt header vs Response header vs footer status).
- **Feedback per command:** toast vs spoken ack vs beep — define which
  commands get which, respecting the 🔔/🗣 toggles (they must gate
  voice-command feedback too).
- **Approval flow by voice:** when a permission card appears, the
  verbal alert already fires; design the hands-free loop:
  alert → user says "computer approve" → card resolves → run resumes.
  What shows on the card while voice is armed? How is a voice-approval
  visually distinguished from a clicked one (audit trail)?
- **Discoverability:** a "voice commands" cheat sheet (help.html
  section? hint line cycling? `?` popover) and onboarding for mic
  permission (explain + re-enable guidance on `not-allowed` instead of
  today's bare toast).

### 3.5 User interaction flows (write these out step by step)

1. First-time enable: turn on voice commands → permission prompt →
   success/failure paths.
2. Hands-free agent run: start run by voice → approval alert →
   "computer approve" → finish cue → "computer read response".
3. Mid-run steering: "computer inject <free text>" → confirmation that
   it queued (existing inject bar mirrors it).
4. Error paths: unrecognized command, ambiguous command, STT network
   down, assist model down, permission revoked mid-session.
5. Exit: "computer stop listening" / closing the mic — what state
   persists across reloads (prefs: enabled?, wake word, feedback
   choices).

### 3.6 Safety

- Which commands demand extra confirmation (destructive: "clear all",
  "delete file", "stop" mid-write)? Voice has no undo — define the
  confirm pattern (spoken "are you sure?" → "yes/no").
- Rate/repeat protection: same command fired twice by STT duplication
  (the app already dedups repeated agent tool calls — mirror that idea).

---

## 4. Deliverables (design docs, no code)

1. **Command table** — every command: spoken form, action, match type
   (local/assist), feedback, confirmation, edge cases.
2. **State machine** — listening states and transitions (diagram or
   table), including how it composes with the existing dictation
   command mode and Space push-to-talk.
3. **UI change list** — exact elements added/changed in
   `templates/index.html` / `style.css` / `app.js` (names, placement,
   behavior), including the permission-onboarding flow.
4. **Flow walkthroughs** — the five flows from 3.5 written end to end.
5. **Open questions** — anything that needs a product decision before
   implementation, with your recommendation for each.

Ground every proposal in the existing code (cite file:line). Where the
existing pattern already solves something (wake prefix routing, local
matcher, fail-open assist, alert toggles), say "reuse" instead of
redesigning it.
