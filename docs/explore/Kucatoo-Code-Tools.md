# Kucatoo-Code — Control Console: Screen Description

> **Purpose:** A detailed, region-by-region description of the Kucatoo-Code web
> console as captured in the attached screenshot, intended as source material
> for a help file. Every control below is cross-referenced to the code that
> renders it (`templates/index.html`, `static/js/app.js`, `static/css/style.css`)
> and, where relevant, to the in-app help page (`templates/help.html`).
>
> **Screenshot state (at a glance):** Dark high-contrast theme · UI font size
> raised to **19** · **Direct** mode active · agent-mode selector on
> **Explore** (badge reads `EXPLORE`) · temperature **0.20** · server **running**
> (green dot) · signed-in role **owner** · active workspace **root** · model
> **DeepSeek V4 Flash** selected · a *memory proposal* flow just completed in
> the Response column · right-hand console showing the **History** tab.
>
> Note: per the task brief, the *contents* of the History list are ignored
> here; only the tab's chrome and purpose are described.

---

## 1. Overall layout & visual language

- **Theme:** near-black background, white text, bright **spring-green accent**
  for active/primary controls, **amber/orange** for warnings, thin light-grey
  borders around every panel. The whole console uses a **monospace** typeface.
  The theme toggle and font size are persisted across reloads
  (`help.html §14`).
- **Structure (top → bottom):**
  1. **Header row 1** – global controls (theme, font, mode, temperature,
     server, branding).
  2. **Header row 2** – `Vision` / `Video` / `Help` page links.
  3. **Workspace bar** – workspace source toggle, workspace picker, New /
     Subdir… / Stats.
  4. **Main grid – four columns:** `MODEL` | `PROMPT` | `RESPONSE` |
     **capability console** (tabbed).
  5. **Footer** – per-run stats (tokens / elapsed / cost); below the crop of
     the screenshot.
- **Dynamic columns:** while voice commands are in use a **Voice** column can
  appear between Model and Prompt (`index.html:221-237`), and in Tools/Skills
  *Examples* mode a **Tool runner / Skill runner** side panel appears to the
  right of the console (`index.html:838-856`). Neither is visible in this
  capture.
- A **rainbow counter-rotating-ellipse loader with a seconds timer**
  (`index.html:794-830`) overlays the console column during long operations;
  hidden in this capture.

---

## 2. Header row 1 — global controls (left → right)

| # | Control (as seen) | What it is / does | Code reference |
|---|-------------------|-------------------|----------------|
| 1 | `❋ Dark` button | High-contrast **theme toggle** (dark ⇄ light). Label shows the current theme; remembered across reloads. | `index.html:19-27` (`#themeToggle`); `help.html §14` |
| 2 | `−  19  +` stepper | **Font-size** adjuster; the number (19 here, default 16) is the current size. | `index.html:29-37` (`#fontDecrease/#fontSizeValue/#fontIncrease`) |
| 3 | `Direct` (green) / `Agent` | **Query mode toggle.** *Direct* = single-shot streaming completion; *Agent* = multi-step reasoning loop (react / planner / reflective). Direct is active in the shot. | `index.html:40-45`; `help.html §3` |
| 4 | `Explore` (lit) / `Plan` / `Write & Test` / `Write (no test)` | **Agent-mode selector** — what an agent run may do: read-only investigation / read-only planning with questions / full write+test / write without tests. Explore is lit. | `index.html:48-63`; `help.html §3` |
| 5 | `EXPLORE` pill badge | Uppercase green badge echoing the **active agent mode** (CSS `text-transform: uppercase`). | `index.html:64-65` (`#agentModeBadge`); `style.css:1291-1302` |
| 6 | `TEMPERATURE [0.20]` + slider + "sent with each query" | **Temperature slider** (0–2, step 0.05); value shown in a boxed readout; snaps to the selected model's default (0.20 for DeepSeek). Sent with every query. | `index.html:79-92`; `help.html §14` |
| 7 | `Start` `Stop` `Restart` | **Server controls** — talk to the supervisor (`server_manager.py`, port 5001) so they work even from a stale page; hidden in remote deployments. | `index.html:109-119` |
| 8 | green dot | **Server status dot** — green = server answering. | `index.html:120-122` (`#serverStatusDot`) |
| 9 | white chip w/ red devil logo + `Kucatoo-Code` | **Branding** — `static/kucatoo_logo.png` + app title. | `index.html:123-127` |
| 10 | `owner` pill | **Role badge** — the signed-in access role (owner / guest). Owners additionally see guest-link issuance in the Status tab. | `index.html:128` (`#roleBadge`); `index.html:765-776` |

*Conditional (not shown):* an **API token** password field appears only when
the server has `API_TOKEN` set (`index.html:96-103`).

## 3. Header row 2 — auxiliary pages

- `Vision` — opens `/vision` (Qwen image generation & editing) in a new tab.
- `Video` — opens `/video` (MiniMax video generation) in a new tab.
- `Help` — opens `/help`, the built-in illustrated guide (`templates/help.html`),
  in a new tab so it can sit beside the app.
- Code: `index.html:67-75`.

## 4. Workspace bar

| Control | Purpose |
|---------|---------|
| `Workspace` label + `Workspaces` (green) / `Projects` | Source toggle: folders under the workspace root vs. project roots from Kucatoo-Sites `projects.json`. |
| `root ▾` | **Workspace tree picker** — the active workspace (here the root); every sub-directory is selectable; agentic file writes stay inside it. |
| `New` | Create a new workspace folder under the root. |
| `Subdir…` | Scope the active workspace to a subdirectory. |
| `Stats` | Toggle a per-workspace stats panel (queries, tokens, cost, elapsed, per-model breakdown). |

Code: `index.html:135-164`; behaviour in `help.html §10`.

## 5. Column 1 — MODEL

- Card titled **MODEL** with a scrollable list; each entry is a bordered tile:
  **bold model name** left, **`t=X.XX` pill** right (the model's default
  temperature), and a muted meta line `model-id · provider`
  (e.g. `deepseek-v4-flash · deepseek`). A `no key` badge appears when the
  provider key is missing; a `default` badge marks the fallback model.
  Rendering: `app.js:543-588` (`renderModels`), template `index.html:171-214`.
- **Visible entries (top → bottom):** Kimi K3 (t=1.00), Kimi K3 256K (t=1.00),
  kimi-for-coding (t=1.00), Kimi K2.7 HighSpeed (t=1.00), DeepSeek V4 Pro
  (t=0.20), **DeepSeek V4 Flash (t=0.20) — selected**, GLM 5.2 Code (t=0.20,
  partially scrolled).
- **Selection style:** the active model gets a bright green border + glow
  (`help.html §1`: "it gets a green glow"); selecting it snaps the header
  temperature slider to the model default (`app.js:590-611 selectModel`).
- **Footer of the card:**
  - Description line — here: *"DeepSeek V4 Flash - fast, cost-effective
    variant"* (`#modelDescription`).
  - **MODEL OPTIONS** row (capability-driven, `index.html:186-211`,
    `app.js:616-660`): `effort: default` dropdown (`reasoning_effort`,
    visible for models that expose efforts), a **vision** checkbox (per-model
    client-side override when the key lacks vision permission), plus — for
    other models — an image-attach 📎 button and a *thinking* checkbox (Kimi
    K2.7-style). In the shot the vision box is **unticked** and effort is at
    default.

## 6. Column 2 — PROMPT

Header toolbar (left → right as captured):

| Icon | Control | Purpose |
|------|---------|---------|
| `✚` | New session (`#newSessionBtn`) | Clears response/thinking/trace, starts a clean conversation context. |
| `⎘` | Copy prompt (`#copyPromptBtn`) | Prompt → clipboard. |
| `💾` | Save prompt (`#savePromptBtn`) | Saves to the `/prompts` directory. |
| `📁` | Open save folder (`#promptSaveDirLink`) | Opens the prompt save directory in the OS file manager. |
| `● Voice: off` | Wake chip (`#voiceWakeChip`) | Arms/disarms always-listening for the "computer …" wake word; hidden on browsers without the Web Speech API. |
| `?` | Voice help (`#voiceHelpBtn`) | Toggles the voice-commands cheat-sheet / wide Voice column. |

(`index.html:243-333`. Depending on browser/capability the header can also
show a **Trace** toggle (Agent mode), a 🎙 **dictation** mic, a 📄
**attach-file** button and the green **Run** button — `Ctrl/Cmd+Enter` also
runs; the Run button is not inside this capture's crop.)

Body: a large monospace **textarea** containing the single line
`note that Yuping arrived from China in 1997` — a *memory trigger phrase*
("note that…") that the app intercepts **before** calling the model
(`help.html §6`). The panel is also a **drop zone** for attaching files as
context, and can host the two-pane **assisted-dictation** panel (Raw
transcript / Interpreted draft) and, in Agent mode, the live **Agent trace**
feed with agent-type dropdown, steps/time limits and auto-approve checkbox
(`index.html:335-425`).

## 7. Column 3 — RESPONSE

Header toolbar (left → right as captured):

| Icon | Control | Purpose |
|------|---------|---------|
| `Pause` | Pause/Resume (`#pauseQueryBtn`) | Freezes the stream mid-run (client-side); becomes Resume. |
| `🔔` (amber, lit) | Beep alerts (`#alertBeepBtn`) | Audible beep on approvals/questions; click to mute. Amber = active. |
| `🗣` (green, lit) | Spoken alerts (`#alertSpeechBtn`) | Speech-synthesised announcements for approvals/questions. |
| `🔊` | Speak (`#speakBtn`) | TTS — reads finished direct-mode answers aloud. |
| `⎘` | Copy response (`#copyResponseBtn`) | Response → clipboard. |
| `💾` | Save response (`#saveResponseBtn`) | Saves to `/responses` (+ companion `.trace.txt` when a trace exists). |
| `🔍` | Analyze (`#analyzeResponseBtn`) | Opens the side **Trace/Response Analysis** panel — AI review of prompt+response (and trace when present). |

(`index.html:433-493`.)

Body (read-only streaming textarea) currently shows the **direct-mode memory
proposal acknowledgement**:
`Proposed memory: "Yuping arrived from China in 1997" — confirm with Remember, or Dismiss to keep chatting.`

**Interaction card (bottom of column):** a bordered card with an amber,
uppercase title **`REMEMBER THIS?`** (JS text "Remember this?", uppercased +
amber via `style.css:1394-1401`), the extracted fact
*"Yuping arrived from China in 1997"*, and — because the user already clicked
**Remember** — the settled italic note
*`Remembered ✓ (id: mem_94a003c839c2)`*. Before settling the card offers
**Remember** (stores via `POST /api/memory/remember`, importance 0.7) and
**Dismiss** ("Not stored — kept in conversation context.").
Code: `app.js:3276-3344` (`renderMemoryProposalCard`); concept in
`help.html §6`. The same interaction area also hosts agent **Approve/Deny**
permission cards and **question forms** during agent runs
(`index.html:527-529`).

Other possible occupants: a collapsible **Thinking** block (models that emit
reasoning deltas) and a mid-run **inject-instruction bar**
(`index.html:496-525`).

## 8. Column 4 — Capability console (tabbed)

Tab strip: **Tools · Sites · Memory · Skills · Files · Usage · Status ·
History** (`index.html:538-547`). The active tab gets a green underline —
**History** is active in the shot.

- **History panel (as captured):** hint line *"Every completed run is
  recorded automatically. Click an entry to reload its prompt and response."*;
  a full-width green **Refresh** button; an outlined **Analyze series**
  button (AI review of the workspace's prompt/response sequence,
  `help.html §4`); then the scrollable run list — each entry a bordered card
  with a green left rule, the prompt text, and a meta line
  `MODE  timestamp · model · elapsed s` where the mode badge is uppercase
  green (`DIRECT`, or `AGENT:reflective` for agent runs;
  `app.js:2503-2541`, `style.css:1268-1273`). *Entry contents intentionally
  not described per brief.*
- **Tools:** checkbox tool list (enables tools for Agent runs) + **Examples**
  toggle & *Reset examples* (clicking a tool name fills the runner from
  `Tools-Examples/<tool>.json`) + a **Run tool** runner (tool name + JSON
  args + output pane). `index.html:552-572`; `help.html §5`.
- **Sites:** registry of the Kucatoo site family — live status dots,
  start/stop by port, launch logs, dev→beta→prod git-worktree staging,
  Promote, Run backup; rainbow spinner for slow jobs. `index.html:575-624`;
  `help.html §13`.
- **Memory:** semantic **Recall** box + **Remember** box over the tiered
  STM/MTM/LTM store. `index.html:627-641`; `help.html §6, §15`.
- **Skills:** browse/run prebuilt skills (summarizer, translator,
  code_review…) with the same Examples toggle pattern backed by
  `Skills-Examples/`. `index.html:644-704`; `help.html §8`.
- **Files:** workspace file explorer/editor — breadcrumbs, select-all,
  Add-to-context, Zip, Backup, Restore, ±.gitignore, Delete, New
  folder/file; opening it widens the column. `index.html:707-744`;
  `help.html §12`.
- **Usage:** per-project cost/token tracking with drill-down per query.
  `index.html:747-755`.
- **Status:** live harness snapshot (capabilities, per-model circuit-breaker
  health, cumulative cost) + owner-only **guest access link** issuer.
  `index.html:758-777`; `help.html §9`.

## 9. Footer (below the screenshot crop)

Stats strip: *Last tokens*, elapsed time, cumulative cost and context size —
updated after each run (`index.html:861+`; `help.html §2`).

## 10. Cheat-sheet for the help-file author

- Authoritative feature prose already exists in `templates/help.html`
  (15 sections: models, prompt/response, Direct vs Agent, trace, tools,
  memory, dictation/voice, skills, status, workspaces, context files, Files
  tab, Sites tab, tips, memory landscape) — reuse its wording to stay in sync.
- Key element IDs for screenshots/callouts: `themeToggle`, `fontSizeValue`,
  `modeDirect/modeAgent`, `agentMode*`, `agentModeBadge`,
  `temperatureSlider/Value`, `serverStartBtn…`, `roleBadge`,
  `workspaceTreeBtn`, `modelList`, `effortSelect`, `visionToggle`,
  `promptInput`, `voiceWakeChip`, `runQueryBtn`, `responseOutput`,
  `alertBeepBtn`, `alertSpeechBtn`, `speakBtn`, `analyzeResponseBtn`,
  `refreshHistoryBtn`, `analyzeSeriesBtn`, `historyList`.
- Behaviour gotchas worth documenting: Kimi temperatures are locked to the
  thinking state (1.0 thinking / 0.6 not); memory trigger phrases must *lead*
  the prompt; Direct mode ignores tools; the Files tab re-flows the grid;
  History/Usage are per-workspace; server controls vanish in remote mode.
