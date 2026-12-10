"""OpenRouter BYOK integration.

Three pieces, deliberately separate:

* :mod:`model_harness.openrouter.catalog` — the machine-readable catalogue
  (fetch / normalise / diff / cache / snapshot). Only ``refresh()`` uses the
  network; boot reads the cache or the committed snapshot.
* :mod:`model_harness.openrouter.policy` — what we offer and how it is
  configured: the curated top tier, the auto-discovered free set, the long tail
  behind an operator switch, and the derived ``ProviderConfig`` objects.
* :mod:`model_harness.openrouter.labels` — the agentic labels
  (verified / asserted / utility / unprobed) that decide whether a model may be
  handed an agent loop at all.

BYOK only: every derived config uses ``OPENROUTER_API_KEY`` and the customer's
own stored key, so Kucatoo never pays for inference and no shared key exists to
abuse. See ``docs/plan/openrouter-byok-plan-2026-09-11.md``.
"""
