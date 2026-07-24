"""Session-wide test configuration.

The developer ``.env`` in the repo root sets ``SKILLDAG_ENABLED=true``
(loaded via ``load_dotenv`` in ``model_harness/web/app.py`` when the web
routes module is imported). With no SkillDAG server running, every agent
run and direct-mode stream then pays a real HTTP connect timeout
(~2-5s per call) against ``localhost:8000`` — that alone accounted for
the bulk of the test-suite runtime and made tests depend on local
network behaviour.

Tests must be fully offline, so force the SkillDAG integration off for
the whole session. ``load_dotenv`` does not override variables already
present in the environment, and ``SkillDagConfig.load()`` re-reads the
environment on every call, so setting these here is sufficient.
``tests/test_skilldag.py`` clears/overrides these vars with its own
monkeypatch fixture, so it is unaffected.
"""

import os

os.environ.setdefault("SKILLDAG_ENABLED", "false")
os.environ["SKILLDAG_ENABLED"] = "false"
os.environ["SKILLDAG_ENRICH_ENABLED"] = "false"
os.environ["SKILLDAG_MINE_ENABLED"] = "false"
