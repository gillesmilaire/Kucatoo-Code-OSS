# kucatoo-AppSnap2026-09-01-light — Detailed UI Description

**Source:** `images/AppSnap2026-09-01-light.png` — a **light-theme** capture of the
**Kucatoo-Code** app workspace (coder.kucatoo.ai), rendered as a maximized desktop web
application window. Filename per the task's `kucatoo-` prefix rule.

This is the **light / default-day** counterpart of `images/AppSnap2026-09-01.png` (the
dark-theme capture). The underlying product is the same agent "studio" surface — a
three-column workspace (LLM model picker on the left, prompt/response editors in the
middle, operator / instance-management dashboard on the right) plus a top application bar
and a bottom status bar — but with a **white / near-white background, dark text, and
green accent** palette rather than the near-black dark theme.

> **Detail sources.** The task asks that a more detailed view of some sections be read from
> the other attached files. Three zoomed-in crops accompany this capture and are used below
> to expand section-level detail: `images/C1_Model-rail.png` (left MODEL panel),
> `images/C2_Composer.png` (middle composer), and `images/C3_Right-dashboard.png` (right
> operator dashboard).

> **Note on granularity.** Structural layout and legible labels are described precisely.
> Where the capture renders micro-text or a system/annotation line too small or garbled to
> read reliably, this is **flagged rather than guessed**, so the description stays faithful
> to what is actually visible.

---

## 1. Window frame

- The window is drawn near full screen (content spans edge to edge), with the app's own
  light theme filling the client area — a white page area with a thin grey window border.
- There is no heavy native chrome visible; the capture is dominated by the application
  surface itself.

---

## 2. Top application bar (full width)

Runs left to right across the top of the client area on a **light** band.

**Left cluster (mode + action):**

- A small segmented toggle labelled **Light | Dark** — **Light** is the active segment in
  this capture (the light theme toggle).
- A black-bordered input / value box showing **17** (an agent-count / run badge value).
- A green **Agent** button (primary action for creating an agent).
- A **Explore** button (neutral/light-grey).
- Mode / capability buttons: **Plan**, **Write & Test**, **Write (no test)**, with
  **EXPLORE** highlighted green (the active mode flag), then **Vision**, **Video**,
  **Help**.
- Below this row: the breadcrumb / context selector **Workspace · Projects · root**,
  followed by **+ New**, **Subtasks**, and **Status** (a dropdown with a chevron).

**Right cluster (controls + brand):**

- **TEMPERATURE** label with a horizontal slider and the numeric value **0.20** — the
  global sampling temperature slider (a small dot marks the current position).
- A search field with a placeholder that reads approximately *"search web or query"*
  (search box for the web / query layer).
- A **Voice** pill/toggle.
- A green **Create** button (primary action).
- A numeric/id chip **12345** (an account or run identifier).
- The **Kucatoo-Code** wordmark (dark text with a small green/teal logo chip) at the far
  right corner of the bar.

**Informational banner (top, spanning the middle):** a faint green / accent strip carrying
a system account/port note. The exact wording is small and partly garbled at this
resolution; it reads approximately as an account-status / port message (the product's
footer references **port 8000**). This is a status/annotation line rather than a control.

---

## 3. Left panel — MODEL picker
*(detailed view: `images/C1_Model-rail.png`)*

A light, scrollable vertical list headed **MODEL**. Each card/row shows the **model name
(bold)** at top-left, a **temperature chip `t=X.XX`** at top-right, and a second line giving
the **model id · vendor**. The selected row is highlighted with a **green border**.

Rows, top to bottom as visible:

| Model | Temp chip | Model id · vendor |
|---|---|---|
| Kimi K3 | `t=1.00` | *kimi* | *(top row partially cut off at the top of the capture)* |
| **Kimi K3 256K** | `t=1.00` | `k3-256k · kimi` |
| **kimi-for-coding** | `t=1.00` | `kimi-for-coding · kimi` |
| **Kimi K2.7 HighSpeed** | `t=1.00` | `kimi-for-coding-highspeed · kimi` |
| **DeepSeek V4 Pro** | `t=0.20` | `deepseek-v4-pro · deepseek` |
| **DeepSeek V4 Flash** | `t=0.20` | `deepseek-v4-flash · deepseek` — **selected** (green border highlight) |
| **DeepSeek V4 Flash Vision** | `t=0.20` | `deepseek-v4-flash-vision-exp · deepseek` |
| **GLM 5.3** | `t=0.20` | `glm-5.3 · glm` |
| **GLM 5.3 Flash** | `t=0.20` | `glm-5.3-flash · glm` |
| **GLM 5.2 Code** | `t=0.20` | `glm-5.2 · glm` |
| **Qwen 3.8 Max** | `t=0.20` | `qwen3.8-max · qwen` — with a **red `no key` tag** |
| **Qwen 3.7 Max** | `t=0.20` | `qwen3.7-max · qwen` — with a **red `no key` tag** |

**Selected card detail.** The **DeepSeek V4 Flash** card is the active selection (green
outline). Beneath the roster, in the expanded/description area, the following appears:

- A one-line tooltip/description: **"DeepSeek V4 Flash — fast, cost-effective variant
  (text-only)"**.
- A **MODEL OPTIONS:** label with an **`effort: default`** dropdown — a per-model
  configuration control (reasoning-effort setting).

**Notable detail anomalies:**
- The **Kimi** family (Kimi K3 256K, kimi-for-coding, Kimi K2.7 HighSpeed) carries the
  higher **`t=1.00`** temperature chip, whereas DeepSeek / GLM / Qwen carry **`t=0.20`**.
- Both **Qwen** rows are tagged **`no key`** in red, indicating a missing API key for the
  Qwen provider — the only rows showing a key/availability warning in this roster.
- The roster uses **`t=` (temperature) chips** rather than per-call pricing, distinguishing
  this capture from the dark-theme one (which listed `$` amounts).

---

## 4. Middle — PROMPT / RESPONSE panes
*(detailed view: `images/C2_Composer.png`)*

Two tall panels sit side by side, both **empty** at capture time (no conversation text
rendered).

- **PROMPT pane (left)** — header row of icon buttons across the top, reading roughly: a
  help/`?` icon, a **+** (add), a hammer/wrench (tools), a **zap** (auto/run), a
  cycle/refresh glyph, and a **New** dropdown at the right. The body is empty with the
  light-theme surface and the faint placeholder text **"Type your prompt here..."** along
  the top edge.
- **RESPONSE pane (right)** — header row with a **Pause** button, a page/plan glyph, a
  **Voice off** toggle, and a **⏸ Abort**-type control. The body is empty with the faint
  placeholder text **"Response will stream here."** along the top edge.

A thin **green vertical divider** separates the PROMPT and RESPONSE panes (visible in the
`C2_Composer` crop). Both panes are blank at capture, so this is a **fresh / untouched
workspace** rather than a mid-conversation state.

---

## 5. Right panel — operator / dashboard
*(detailed view: `images/C3_Right-dashboard.png`)*

A tabbed/docked panel occupying the right column.

### 5a. Tab strip
Across the top: **Tools · Files · Memory · Skills · Files · Usage · Audio · Status ·
History** (note **Files** appears twice in the visible strip — an apparent duplication or
overlap artifact).

### 5b. Backup / restore row
- Buttons **Refresh** and **Run backup**.
- A status/annotation line under them (partly small/garbled, reads approximately as a
  backup timestamp line — e.g. *"2023-09-0… backup (0/2)"*) — this is a status note
  rather than a control, flagged as low-confidence.

### 5c. Services registry
A vertical list of **running services**, each drawn as a bordered row: the **service name ·
port** on the left, and three small toggle chips **dev · beta · prod** on the right. Rows,
top to bottom:

| Service | Port |
|---|---|
| Kucatoo-Code | :5000 |
| Kucatoo AI Multi-Tenant | :7777 |
| SkillDAG | :8000 |
| Kucatoo T2V 12V | :1188 |
| Apps-Pids | :5759 |
| Tele-Prompter | :56650 |
| BaseLayer Studio | :5158 |
| Voice Master | :18000 |
| AI-Tutor | :15050 |

Each row exposes **dev / beta / prod** environment toggles.

### 5d. My instances
A green **My instances** section header, with a search/filter row: a text field with the
placeholder *"Search name, URL, or domain"*, an **All tiers** button, a green **Create
instance** button, and a **Manage billing** button.

- **Column headers:** Health · Instance · Tier · URL · Custom domain · Status · Actions.
- **Table row (visible):** a green health dot, instance **Frank**, tier **micro (fra)**,
  URL **client-000032006-lhtaok.kucatoo.ai**, custom domain **—**, status
  **pending_deletion**, with per-row actions **Open** and **Rename**.

### 5e. Fly.io client VMs
A green **Fly.io client VMs** section header, with **Refresh** and **Provision** buttons.
VM rows (each a bordered card):

- **Frank** — `kucatoo-client-000032006-lhtaok · deployed · micro 256 MB / 1 GB ·
  gilles.milaire@gmail.com · ⚠ pending deletion …` — actions **Destroy**, **Tier**.
- **kucatoo-code** — `deployed · deployed 2026-09-01T13:32:06Z` — action **Destroy**.
- **kucatoo-pay** — `deployed · deployed 2026-09-01T13:55:54Z` — action **Destroy**.

---

## 6. Bottom status line

A thin light bar along the bottom.

- **Bottom-left telemetry:** **LAST TOKENS — ELAPSED — STATUS `idle` — CONTEXT — `/1M`**
  (context/usage counters; the value is at a baseline/idle state at capture).
- **Bottom-left note:** **"AI can make mistakes — verify important information."** (a
  standard disclaimer line).
- **Bottom-right footer:** **Kucatoo-Code · port 8000** (app name + port), above a faint
  line **Terms of Service · Privacy Policy · Refund Policy**.

---

## 7. Notable observations

1. **Light theme.** The dominant palette is a white/near-white background with dark text and
   green accents (buttons, section headers, the selected model border, the PROMPT/RESPONSE
   divider). This is the light counterpart to the dark capture `AppSnap2026-09-01.png`.
2. **Global temperature set to 0.20.** The top-bar TEMPERATURE slider reads **0.20**; the
   model cards confirm a split — the Kimi family at `t=1.00`, the DeepSeek/GLM/Qwen family
   at `t=0.20`.
3. **DeepSeek V4 Flash is the selected model** (green highlight), with a text-only
   description and an **`effort: default`** model option.
4. **Qwen provider is unavailable** — both **Qwen 3.8 Max** and **Qwen 3.7 Max** carry a red
   **`no key`** tag.
5. **Operator/instance tooling is co-located.** The right column mixes a services registry
   (dev/beta/prod toggles), a **My instances** table (with a `pending_deletion` instance),
   and **Fly.io client VMs** (deployment history), forming a dense operator console beside
   the model/prompt workspace.
6. **Empty working panes.** PROMPT and RESPONSE are both blank at capture, and the status
   shows **`idle`** — a fresh/untouched workspace rather than a mid-conversation state.
7. **Low-confidence sub-text.** Micro-labels (the garbled banner text, the backup status
   line, some VM timestamps, and the version/build strings) are flagged rather than
   asserted; the structural/navigation content and the model roster are the reliable signal.

---

*Description of `images/AppSnap2026-09-01-light.png` (light-theme capture of the
Kucatoo-Code agent workspace), written to `docs/explore/kucatoo-AppSnap2026-09-01-light.md`
per the task's `kucatoo-` naming rule. Section-level detail drawn from the attached crops
`C1_Model-rail.png`, `C2_Composer.png`, and `C3_Right-dashboard.png`.*
