"""Fleet telemetry — opt-in, aggregate-only diagnostics shared with the
control plane (Phase 1 of the collective-improvement loop).

Nothing in this package runs during the live query path, and nothing is sent
unless the operator/instance opts in (``FLEET_TELEMETRY_OPT_IN``). Every step
is fail-open: telemetry errors are logged and never raised.

Privacy contract: the payload is a fixed, aggregate-only schema of numbers
(counts, token totals, cost, latency percentiles). No prompts, responses,
code, files, or free text ever leave the instance — see
``collector.validate_payload`` for the structural guard.
"""
