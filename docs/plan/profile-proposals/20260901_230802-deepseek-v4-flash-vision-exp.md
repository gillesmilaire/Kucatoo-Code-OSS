# Profile optimization proposal — `deepseek-v4-flash-vision-exp` (defaults → v1)

## 1. Patterns addressed (highest severity first)

One pattern is diagnosed in the window; every claim cites evidence refs from the inlined diagnosis JSON.

### P1 — `recon-drift` (medium)
The agent's exploration drifts off the plan and over-reads, so a write task never reaches its completion step (the required output file is never produced).
**Evidence refs:** `doc-pdf-then-note` — failed the `completed` check, and also listed in `low_efficiency_tasks`.
**Profile lever: yes** — a bounded-recon prompt suffix plus write-mode completion addenda. No `temperature` or `agent.max_steps` change: the diagnosis has no evidence tying either field to the failure.

## 2. Proposed profile delta

```json
{
  "version": 1,
  "system_prompt_suffix": "Reconnaissance discipline (all modes): (1) Read the goal once and identify the single deliverable it requires plus the minimum set of files/pages needed to produce it. (2) Limit exploration to that set: read each named file once to its end, do not open unrelated files, and do not re-read material you have already captured. (3) As soon as you have the necessary input (e.g., the source document), stop exploring and produce the deliverable now.",
  "mode_addenda": {
    "write_test": "When the goal is to read a source then write an output (e.g., read a PDF then write a note): read the source once, then create the output file immediately. Do not loop back into further exploration once you hold the content you need.",
    "write_no_test": "When the goal is to read a source then write an output (e.g., read a PDF then write a note): read the source once, then create the output file immediately. Do not loop back into further exploration once you hold the content you need."
  },
  "notes": "v1: address recon-drift (evidence: eval task doc-pdf-then-note - failed `completed` check, also listed in low_efficiency_tasks). Added bounded-recon prompt suffix and write-mode completion addenda. No temperature or agent.max_steps change: no supporting evidence in the window."
}
```

## 3. Rationale (per changed field)

- **`system_prompt_suffix`** — `recon-drift` is directly steerable via the prompt. A global suffix that caps exploration to the minimum input set and instructs the agent to stop exploring and produce the deliverable once the input is captured is the most direct fix for a task that reads a source (`doc-pdf-then-note`) but never reaches the write step. Because the drift can occur in any mode, the rule is placed in the global suffix rather than a single mode addendum.
- **`mode_addenda.write_test` / `mode_addenda.write_no_test`** — the failing task is a write task (read PDF → write note), so a mode-specific "read once, then write" reinforcement targets exactly the step where `completed` failed. Both write modes are covered because the diagnosis does not record which write mode the eval ran under.
- **`notes`** — records the evidence ref (`doc-pdf-then-note`), the pattern, and that no other fields were changed.
- **Unchanged fields** — `temperature` (no low-judge or verbosity evidence in the window); `agent.max_steps` (the failure is drift/efficiency, not an exhausted step ceiling — raising it would add cost without fixing drift, lowering it could cut off completion); `tool_hints` (reserved).

## 4. Expected effect on eval metrics & verification

- **`pass_rate`**: expected to rise — the `completed` check on `doc-pdf-then-note` should pass once recon is bounded and the write step is reached.
- **`judge mean`**: no change expected (no low-judge evidence in the window); the reviewer should confirm it stays flat.
- **`cost_per_success`**: expected to fall — fewer wasted recon steps/tokens per successful task, directly addressing the `low_efficiency_tasks` flag on `doc-pdf-then-note`.

**How the reviewer should verify:** re-run the visible split of `flash_opt_suite` (do NOT use the held-out split) with profile v1 and confirm (a) `doc-pdf-then-note` passes `completed` and drops out of `low_efficiency_tasks`, and (b) no regression on the other visible tasks. The held-out split remains the adoption gate and is not referenced or optimized against here.

---

**Follow-ups for the human (out of profile scope):** if `doc-pdf-then-note` still fails after v1, the residual cause is likely tool-level (e.g., PDF content not surfaced in a re-readable form, or the note-write step needs a clearer target filename) — log it as a follow-up, not a profile change.
