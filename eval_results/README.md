# eval_results/ — ad-hoc A/B eval runs (2026-07, SkillDAG arms)

Historical, hand-run eval outputs. These predate the structured eval-run
store and do **not** follow its filename convention — treat them as
frozen evidence for the SkillDAG demotion decision
(`MCP-Arc.md §10`, 2026-08-15), not as living data.

New eval runs are persisted by the harness itself under
`<DATA_DIR>/eval_runs/` with the filename convention
`<UTCstamp>_<model_id>[_profilev<N>].json`
(`model_harness/evals/report.py:save_eval_report`) — the directory the
profile-optimization loop reads its history from. Do not add files here.
