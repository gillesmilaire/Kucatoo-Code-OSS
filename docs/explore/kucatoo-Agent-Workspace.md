# kucatoo-Agent-Workspace — Detailed UI Description

**Source:** Screenshot provided to the describe agent (no workspace image file matched by
content inspection — self-assigned filename per the task's instruction to "pick a sensible
name yourself"). The capture is the **Kucatoo-Code** agent workspace, dark theme, rendered as
a maximized desktop **Windows** application window.

The image is a full-UI capture showing the agent's primary "studio" screen: an LLM model
picker, a prompt/response editing surface, and a right-hand operator/instance-management
panel. Layout is a three-column workspace plus a top application bar and a bottom status bar.

> Note on granularity: structural layout and legible labels are described precisely; where the
> capture resolution renders micro-text too small to read reliably, this is flagged rather than
> guessed, so the description stays faithful to what is actually visible.

---

## 1. Window frame

- Native Windows 10/11 desktop window chrome: a thin dark title bar with the app title
  **Kucatoo-Code** and the standard **minimize / maximize / close** glyphs at the far right.
- The window is drawn near full screen (content spans edge to edge), with the app's own
  near-black theme filling the client area.

---

## 2. Top application bar (full width)

Runs left to right across the top of the client area.

- **Far-left identifier cluster**: a small square icon bearing the glyph **11** (a badge /
  agent-count chip), immediately followed by a teal **AI** pill. This is the agent/run
  identity indicator.
- **Breadcrumb / navigation row** (left of center): **Workspace · Projects · root** — a
  segmented path/context selector — followed by a **New** button and a **saved**/
  **state** dropdown or status chip.
- **Temperature control (center-right)**: labelled **TEMPERATURE** with a horizontal
  slider/track and the current value **0.28**; a small vertical dot marks the position.
- **Theme toggle**: a segmented **Dark | Light** control (Dark is active in this capture).
- **Top-right action cluster** (a row of primary buttons): **Create Agent**, **Publish**
  (emphasised/teal), **Deploy Agent**, **Upgrade**, **Waitlist**, **History**. The
  **Publish** button reads as the highlighted/primary action.
- **Brand (far right)**: **Kucatoo-Code** wordmark with a green/teal logo chip, sitting in
  the corner of the bar.

---

## 3. Left panel — MODEL picker

A dark, scrollable vertical list headed **MODEL**. Each row shows: the model name (bold),
a per-model price (a `$` amount), a small vendor/version badge, and a toggled selection
radio/switch. One row (DeepSeek V4 Flash) is **expanded** with a description sub-panel.

Rows, top to bottom as visible:

| Model | Price | Badge / notes |
|---|---|---|
| Kimi K3 | $3.48 | MoE, `kimi-latest` |
| Kimi K3 256K | $3.96 | `256k` (long-context variant) |
| Kimi-for-coding | $2.44 | `for-coding` |
| Kimi K2.7 HighSpeed | $2.47 | `k2.7-highspeed` |
| DeepSeek V4 Pro | $3.36 | text |
| **DeepSeek V4 Flash** | **$6.35** | **expanded**; sub-panel shows a short
  description and the model id (e.g. `deepseek-v4-flash`) |
| DeepSeek V4 Flash Voice | $3.95 | voice-capable variant |
| GLM 5.2 | $5.14 | |
| GLM 5.2 Flash | $5.14 | |
| GLM 5.2 Code | $5.08 | text |
| Owen 3.8 Max | $3.26 | text |
| Owen 3.8 Max | $3.27 | text (second/near-identical roster entry —
  low-confidence read) |
| MiniMax M3 | $18.60 | (note: listed a visibly higher price than the
  others) |

- The **DeepSeek V4 Flash** row is expanded into a sub-panel containing an explanatory
  line of the form *"DeepSeek V4 Flash — fast, cost-effective … only …"*, reinforcing the
  selected model's description.
- Vendor badges are small coloured chips; exact badge text is sub-20px and not reliably
  legible at this resolution.

---

## 4. Middle — PROMPT / RESPONSE panes

Two equal-width large dark panels, both **empty** (no conversation text rendered at capture
time).

- **PROMPT pane (left)** — header row of icon buttons across the top, reading roughly:
  a help/`?` icon, a **+** (add), a hammer/wrench (tools), a **zap** (auto/run), a cycle/
  refresh glyph, and a **New** dropdown at the right. The body is the empty dark theme
  surface.
- **RESPONSE pane (right)** — header row with **Plans** (list/plan toggle) on the left, an
  up-triangle glyph, and a **⏸ Abort** control (rendered red) on the right. The body is
  likewise empty.

The **Abort** control in the RESPONSE pane is the only strongly-coloured (red) control in
the middle column, indicating a run can be paused/stopped.

---

## 5. Right panel — operator / instance views

A tabbed panel occupying the right column, with a tab strip across the top:

**Tools · Files · Memory · Skills · Files · Usage · Audio · Status · History**

(Note: **Files** appears twice in the visible tab strip — a likely duplication or an
overlap artifact.)

Beneath the tabs, from top to bottom:

### 5a. Annotation + chart region
- A one-line annotation/subtitle across the top (grey/amber, rendered unusually and partly
  garbled — reads approximately as *"ai application sdk downloads to pass usage invoices
  with git downloads 68% - total - prompt and monitor the checkout data in
  D:\Backup\Application"*). It is an informational/tooltip line rather than a control.
- Buttons **Refresh** and **Run backup**.
- A large **grey rounded rectangle / circle placeholder** on the right — an empty chart or
  preview surface (no data plotted).
- Small node/network status indicators on the left of this region: **VPN** and **HTTP**
  (both green/healthy), with an **https** label.

### 5b. Fly.io / shell controls row
A row of buttons:

**Fly.io · Access Shell · Upgrade · Add Output · RCA** (and a **Shutdown**-style action),
some emphasised in green/teal. These gate the operator's access to the deployment target
and VM shell.

### 5c. My Instances
A green **My Instances** section header with a table of deployed instances.

- **Column headers**: Health · Instance · Tier · URL · Custom domain · Status · Actions.
- **Search / filter row**: a text field placeholder *"Search name, URL, or domain"*, plus
  buttons **All tiers**, **Create instance** (green/primary), and **Manage billing**.
- **Tier filter pills**: **Free** and **Pro** and **Scale** (green/teal chips).
- **Table rows** (names rendered with namespace/build suffixes; several exact values are
  small and partially illegible) include, among others:
  - Kucatoo Code (build `…0.9`)
  - Kucatoo AI Multi-tenant (build `…0.9`)
  - a **SUSPEND**-ed instance (build `10-11`)
  - Kucatoo 7.2V Open …
  - App-site `114`
  - Ska-Ponto-2 (`09-13`)
  - Node-Nedge-5 (`13`)
  - VM-Deploy `100`
  - DA-Ted (`30`)
  - Deprecated Kucatoo 0.3 Multi-Modal Control (`77C`)
  - Each row carries status chips (e.g. `pending_delete`, region like `fra`, IP/URL, and a
    date) and per-row action buttons (**Open**, **Rename** / **Delete**).

### 5d. Fly.io client VMs
A green **Fly.io client VMs** section header with buttons **Refresh** and **Provision**.

- Rows list client VMs/regions with an instance line, tier/region indicator, and action
  buttons. Visible examples:
  - `fragos.dev` — initializer, region `fra`/`busier`, `client-…-ortaas.kucatoo.ai`; actions
    **Standby / Restart**.
  - `kucatoo-code` — `fly-prod`, `fra`, `stops=2025-09-11 01:01:02`, `42GB`; actions include
    a **Refresh** menu (▾) / **Clone**.
  - `kucatoo-pay` — `fly-prod`, `fra`, `2025-09-11 01:04:55`, `4GB`; actions include **View**
    / **Refund**.

---

## 6. Bottom status line

A thin dark bar along the bottom.

- **Bottom-left telemetry**: **LAST TOKEN** (`…`), **ELAPSED** (`…`), **CTX 4.6K**
  (context usage), and a cost/rate figure reading **`123.4 - /1M`** (per-million-token
  price/usage), with a **new** indicator.
- **Bottom-center**: a green pill/badge (reads approximately **Gemoto**) next to **new**.
- **Bottom-right footer**: **Kucatoo-Code** version string (e.g. `v…` — exact build number
  is too small to read reliably) and a faint line **Terms of Service · Privacy · Refund
  Policy**.

---

## 7. Notable observations

1. **This is a post-AppSnap build.** The capture differs from the version already documented
   in `docs/explore/AppSnap2026-09-01.md` (which was `images/AppSnap2026-09-01.png`):
   the earlier build showed TEMPERATURE **0.29**, model picker entries `GLM 5.3` / `Qwen
   2.5/3.7 Max`, and tabs `Files·Goal·Memory·Skills·Usage·Audio·Stats·History`. This capture
   shows TEMPERATURE **0.28**, `Kimi-for-coding` / `DeepSeek V4 Flash` / `GLM 5.2` / `Owen
   3.8 Max` in the picker, and an added **Create Agent / Publish / Deploy Agent / Upgrade /
   Waitlist** cluster in the top bar — consistent with a newer, agentoriented release.
2. **Agent-first framing.** The top-bar **Create Agent** button and the teal **AI** chip
   indicate the surface is oriented toward creating and managing LLM agents rather than a
   single-chat console.
3. **Operator/instance tooling is co-located.** The right column mixes an empty chart
   placeholder, deployment/shell access (Fly.io, Access Shell, RCA, Add Output), the
   **My Instances** registry (free/pro/scale tiers) and **Fly.io client VMs** — a dense
   operator console sitting beside the model/prompt workspace.
4. **Empty working panes.** PROMPT and RESPONSE are both blank at capture, so this is a
   fresh/untouched workspace rather than a mid-conversation state.
5. **Low-confidence sub-text.** Micro-labels (version strings, some instance namespace tokens,
   vendor badges, and the garbled annotation line) are flagged rather than asserted; the
   structural/navigation content is the reliable signal.

---

*Filename self-assigned per the request to describe the provided screenshot and pick a
sensible name ("kucatoo-" prefix + descriptive workspace name). No workspace image file was
verified as byte-matching this capture.*
