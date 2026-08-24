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

import pytest

# Python 3.13 on Windows now honours the ``mode`` argument to os.mkdir /
# os.makedirs by writing a matching DACL (owner-only for 0o700), where every
# earlier Python ignored it. pytest creates its temp dirs with mode=0o700 for
# POSIX privacy; on Windows that drops the inherited ACL and denies Docker
# Desktop's file-sharing read access to the bind-mounted tmp path, so docker
# tests fail with "CreateFile ...: Access is denied". Restore the pre-3.13
# behaviour here: ignore the mode on Windows so temp dirs inherit a normal,
# Docker-readable ACL. POSIX is unaffected and keeps 0o700.
if os.name == "nt":
    _real_mkdir = os.mkdir
    _real_makedirs = os.makedirs

    def _mkdir(path, mode=0o777, *, dir_fd=None):
        return _real_mkdir(path, dir_fd=dir_fd)

    def _makedirs(name, mode=0o777, exist_ok=False):
        return _real_makedirs(name, exist_ok=exist_ok)

    os.mkdir = _mkdir
    os.makedirs = _makedirs

os.environ.setdefault("SKILLDAG_ENABLED", "false")
os.environ["SKILLDAG_ENABLED"] = "false"
os.environ["SKILLDAG_ENRICH_ENABLED"] = "false"
os.environ["SKILLDAG_MINE_ENABLED"] = "false"

# The developer .env may enable Clerk sign-in enforcement; tests must stay
# friction-free by default. app.py loads .env with override=True at import
# time, so a plain os.environ preset here would be clobbered — enforce it
# per-test via monkeypatch, after all imports. Tests that exercise the flag
# set it explicitly themselves.
@pytest.fixture(autouse=True)
def _clerk_require_signin_off(monkeypatch):
    monkeypatch.setenv("CLERK_REQUIRE_SIGNIN", "false")
    # The developer .env may also carry Google OAuth keys (sign-in gate /
    # Drive backup): with them present, page gating activates and breaks
    # open-by-default fixtures. Tests that exercise Google set the keys
    # explicitly themselves.
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)


@pytest.fixture(autouse=True)
def _conftest_restore_workspace_root():
    """Restore the pinned/scoped workspace root after every test.

    Some tests boot app components that pin the root as a side effect
    (e.g. route registration or ToolSystem(workspace_root=...) building
    against the cwd or a tmp dir). Without a restore, later tests inherit
    that pin — and any feature writing per-workspace state (the dead-end
    log) then leaks files into the repo root. Distinct name on purpose:
    test modules defining their own ``_restore_workspace_root`` autouse
    fixture would shadow a same-named conftest fixture (test_modes.py
    does exactly that, and only restores the builtin tools' global).
    """
    from model_harness.tools.ported import common as ported_common

    prev = ported_common.WORKSPACE_ROOT
    yield
    ported_common.set_workspace_root(prev)
    ported_common.set_scoped_root(None)
