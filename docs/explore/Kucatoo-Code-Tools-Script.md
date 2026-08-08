# Narration Script — The Kucatoo-Code Control Console

> **Companion document:** `Kucatoo-Code-Tools.md` (region-by-region screen
> description with code references). This script is a spoken walkthrough of
> the same page, written for a screen-capture video or audio guide.
> Cues: **[ON SCREEN]** = what the viewer sees · **[ACTION]** = mouse/keyboard
> move to perform while speaking · *(beat)* = pause.
>
> **Presenter notes:** speak at ~140 wpm; total runtime ≈ 5–6 minutes. The
> console is dark-themed with a green accent — say "the green glow" whenever
> pointing at an active control. Per the brief, the *contents* of the History
> list are never read aloud; only the tab's purpose is narrated.

---

## SCENE 1 — Cold open (≈ 0:25)

**[ON SCREEN]** Full console, dark theme, four columns side by side.

**NARRATOR:**
"This is Kucatoo-Code — a control console for a multi-model A.I. harness.
One screen, four columns: you pick a **model** on the left, type a **prompt**,
watch the **response** stream in the middle, and manage everything else —
tools, sites, memory, skills, files, usage, status and history — in the
console on the right. Everything you see is rendered in a high-contrast dark
theme with a green accent, and the whole layout is live: every button on this
page does something. Let's walk the page, top to bottom, left to right."

---

## SCENE 2 — The header: global controls (≈ 1:00)

**[ON SCREEN]** Header row 1. **[ACTION]** Sweep the pointer slowly left → right.

**NARRATOR:**
"The top bar carries the global controls. Far left, the **theme button** —
it reads *Dark* right now; one click flips the console to a light
high-contrast theme, and the choice is remembered. Next to it, the **font
stepper**: minus and plus around a number — here it's been raised to
nineteen for readability.

**[ACTION]** Hover Direct / Agent.

"Then the big fork in the road: **Direct** versus **Agent**. *Direct* sends
your prompt straight to the model and streams the answer back — a normal
chat. *Agent* hands the prompt to a reasoning loop that can think, call
tools, and work in steps. Beside it sit the four **agent modes** — Explore,
Plan, Write & Test, and Write-no-test — which decide what an agent run is
allowed to do: from strictly read-only investigation all the way to writing
and testing code. The little **EXPLORE** badge echoes whichever mode is
active.

**[ACTION]** Hover the temperature slider, then the server buttons.

"Centre of the bar, the **temperature slider** — zero to two, *sent with each
query*. It snaps to each model's default; right now it reads zero-point-two
zero. On the right, **Start, Stop and Restart** drive the web server itself
through a supervisor, with a **status dot** that glows green when the server
answers. And finally the branding — the little red devil logo, the name
*Kucatoo-Code*, and a role badge: *owner*."

---

## SCENE 3 — Auxiliary pages & the workspace bar (≈ 0:45)

**[ON SCREEN]** Header row 2, then the workspace bar.

**NARRATOR:**
"A second row links the companion pages: **Vision** for image generation,
**Video** for video generation, and **Help** — a full illustrated guide that
opens in its own tab so it can sit beside the app.

**[ACTION]** Point at each workspace control in turn.

"Below that, the **workspace bar**. A workspace is simply a project folder:
the *Workspaces / Projects* toggle chooses the source list, the **root**
button opens a tree picker for the active workspace, **New** creates one,
**Subdir** scopes writes to a sub-folder, and **Stats** unfolds a per-project
scoreboard — queries, tokens, cost and elapsed time. Everything the agent
does to files stays inside the workspace you pick here."

---

## SCENE 4 — Column 1: choosing a model (≈ 0:50)

**[ON SCREEN]** Model column. **[ACTION]** Scroll the list; rest on the
selected DeepSeek V4 Flash tile.

**NARRATOR:**
"Column one is the **model rack**. Every configured model gets a tile —
Kimi K3 and its 256K sibling, kimi-for-coding, Kimi K2.7 HighSpeed, DeepSeek
V4 Pro and Flash, GLM 5.2 Code, and more below the fold. Each tile shows the
model's default temperature as a little *t-equals* pill, and its provider
underneath. A *no-key* badge would warn you a provider key is missing.

**[ACTION]** Click DeepSeek V4 Flash.

"Clicking a tile selects it — see the **green glow** — writes the model's
description under the list, and snaps the temperature slider to that model's
default. The **Model options** row at the bottom adapts to the model: a
reasoning-**effort** dropdown, a **vision** checkbox to switch image input
off, and — on thinking-capable models — a thinking toggle and an image-attach
button."

---

## SCENE 5 — Column 2: the prompt, and talking to memory (≈ 1:00)

**[ON SCREEN]** Prompt column with the typed line.

**NARRATOR:**
"Column two is where you talk to the harness. The header packs the utilities:
a **plus** for a brand-new session, **copy**, **save**, and a **folder** icon
that opens the save directory; a **Voice** chip that arms the wake word
*'computer'* for hands-free editing, and a **question-mark** button that
opens the voice-command cheat sheet. On speech-capable browsers a microphone
appears for assisted dictation, and the green **Run** button — or
Control-Enter — sends the query.

**[ACTION]** Gesture at the typed line.

"The text in the box is a nice teaching example: *'note that Yuping arrived
from China in 1997.'* Phrases that lead with *remember*, *note that*, *don't
forget* and friends are intercepted **before** the model is called: the app
extracts the fact and proposes storing it — no tokens spent. You can also
drag-and-drop files onto this panel to attach them as context."

---

## SCENE 6 — Column 3: the response, alerts, and the memory card (≈ 1:00)

**[ON SCREEN]** Response column; pointer walks the header icons.

**NARRATOR:**
"Column three streams the answer. Its header: **Pause** freezes a stream
mid-run; the amber **bell** and the green **speaking-head** toggle *beep* and
*spoken* alerts for approvals and questions; the **loudspeaker** reads
finished answers aloud; then **copy**, **save**, and the **magnifier**, which
sends the prompt-and-response pair to an A.I. analysis panel.

**[ACTION]** Point at the response text, then the card below it.

"Here the response confirms what we saw in the prompt column: *'Proposed
memory — confirm with Remember, or Dismiss to keep chatting.'* And at the
bottom sits the **memory proposal card** — amber title *'Remember this?'*,
the extracted fact, and two buttons. **Remember** stores it in the tiered
memory store and stamps the card *'Remembered'* with the memory's I.D.;
**Dismiss** keeps it in this conversation only. The same spot hosts
Approve-and-Deny cards whenever an agent wants to write a file or run code."

---

## SCENE 7 — Column 4: the capability console (≈ 1:10)

**[ON SCREEN]** Right-hand tab strip. **[ACTION]** Click through the tabs
briefly, ending on History.

**NARRATOR:**
"The fourth column is a console-within-the-console, with eight tabs.
**Tools** lists every tool the agent can use, lets you tick which ones are
enabled, and — with the *Examples* toggle on — fills a runner with a
ready-made call you can fire with **Run tool**. **Sites** is the control
panel for the whole Kucatoo site family: start and stop by port, watch live
status dots, and stage releases from dev to beta to prod. **Memory** gives
you semantic *Recall* and *Remember* over the short-, medium- and long-term
stores. **Skills** runs prebuilt capabilities like summarizer or translator.
**Files** is a full workspace explorer and editor — zip, backup, restore,
gitignore, delete. **Usage** totals cost per project; **Status** shows
provider health and capabilities — plus guest-access links for the owner.

**[ACTION]** Rest on the History tab; do **not** point at individual entries.

"And **History** — the tab on screen — records every completed run
automatically: mode, time, model, duration. One click on an entry reloads
its prompt and response; **Refresh** re-reads the log, and **Analyze series**
asks an A.I. to review the whole sequence of runs for patterns."

---

## SCENE 8 — Closing (≈ 0:20)

**[ON SCREEN]** Pull back to the full console.

**NARRATOR:**
"Model, prompt, response, console — wrapped in one dark, keyboard-friendly
screen: Control-Enter to run, Control-Enter to recall, and a Help tab one
click away. That's the Kucatoo-Code control console. *(beat)* Go talk to
your models."

---

## Appendix — Terminology & sync notes

- Say "**harness**" for the backend (provider mesh + agents + tools + memory);
  "**console**" for this page (`templates/index.html`).
- Keep wording in sync with `templates/help.html` §1–§15 and with the
  companion description file `Kucatoo-Code-Tools.md`.
- Pronunciations: *Kucatoo* = "koo-ka-too"; *DeepSeek* = "deep-seek";
  *GLM* = "G-L-M"; *Kimi* = "kee-mee".
- If re-recording after UI changes, re-check: header control order
  (`index.html:14-165`), prompt toolbar (`index.html:243-333`), response
  toolbar (`index.html:433-493`), tab list (`index.html:538-547`).
