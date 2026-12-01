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
def _no_ambient_api_token(monkeypatch):
    """Clear the developer .env's live API token and operator allowlist.

    ``model_harness.web.auth.configured_token()`` prefers
    ``KUCATOO_API_TOKEN`` over the deprecated ``API_TOKEN`` fallback, and
    the repo's ``.env`` sets the real one. With it present, every test
    that expects an open app — or that sets its own ``API_TOKEN`` — gets
    a 401 instead: a purely local failure mode (CI has no ``.env``) that
    inflated the local baseline and masked real regressions.

    ``auth_google`` likewise prefers ``OPERATOR_ALLOWED_EMAILS`` over the
    ``ALLOWED_EMAILS`` the OAuth tests set, which silently rejected their
    owner email locally. Tests that exercise either set them themselves.
    """
    monkeypatch.delenv("KUCATOO_API_TOKEN", raising=False)
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.delenv("OPERATOR_ALLOWED_EMAILS", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_image_env(monkeypatch):
    """Clear the developer .env's Bailian token-plan image overrides
    (2026-10-21): with them present, every test asserting the DEFAULT
    DashScope endpoint/key gets the token-plan URL instead. Tests that
    exercise the overrides set them explicitly
    (test_token_plan_endpoint_overrides does).
    """
    monkeypatch.delenv("DASHSCOPE_IMAGE_BASE_URL", raising=False)
    monkeypatch.delenv("DASHSCOPE_IMAGE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_deployment_config(monkeypatch):
    """Clear the developer .env's deployment-shaped billing and dispatch config.

    These decide GATING behaviour, and the developer ``.env`` now carries real
    values for them, so the local baseline silently diverged from CI's (CI has
    no ``.env``). Two concrete failures this caused:

    - ``pay_hub.configured()`` became True once ``PAY_HUB_URL`` +
      ``PAY_HUB_API_KEY`` were set for local billing work, which made
      ``routes_fly``'s provisioning subscription gate live. Tests that post no
      ``customer`` then got **402 instead of 200** — the *product* was right and
      the *test environment* was wrong.
    - ``KUCATOO_WORKER_TOKEN_TEST1/2`` broke a target-registry test that asserts
      no credential is configured.

    Tests that exercise any of these set them explicitly — 29 call sites already
    do — so clearing the ambient values costs nothing and makes local match CI.

    A fixture is required rather than a shell preset: ``app.py`` calls
    ``load_dotenv(override=True)`` at import time, which clobbers a plain
    ``os.environ`` assignment made before collection.
    """
    for name in ("PAY_HUB_URL", "PAY_HUB_API_KEY", "PAY_HUB_PRODUCT",
                 "STRIPE_SECRET_KEY", "STRIPE_PRICE_ID",
                 "STRIPE_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    # The host-row authority (2026-10-24): when set, a publish ADOPTS another
    # instance's row instead of provisioning, so tests that expect the
    # provisioning path must run without it. Adoption tests set both.
    for name in ("HOST_AUTHORITY_URL", "HOST_AUTHORITY_TOKEN",
                 "HOST_PUBLISH_GATE", "HOST_PLAN_CHANGE"):
        monkeypatch.delenv(name, raising=False)
    # Real infra credentials in the developer .env (fly org token +
    # Alibaba DNS keys, since 2026-10-21) silently change fail-open code
    # paths into live network calls (test_admin_users' staleness probe
    # hit the real Fly API and marked fake apps stale). Tests that need
    # them set them explicitly.
    for name in ("FLY_API_TOKEN", "ALIBABA_ACCESS_KEY_ID",
                 "ALIBABA_ACCESS_KEY_SECRET"):
        monkeypatch.delenv(name, raising=False)
    # The dispatch credentials are per-target and named by convention, so match
    # the family rather than a list that would rot as targets are added.
    for name in [k for k in os.environ if k.startswith("KUCATOO_WORKER_TOKEN")]:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_harness_store(monkeypatch, tmp_path_factory):
    """Point every test at a throwaway data dir, never the developer's.

    ``dev/.env`` sets ``DATA_DIR=D:/kucatoo-code/harness-data`` — a real
    store. Left alone, the suite *reads* persisted Settings flags from it (a
    local ``review_pass_enabled: true`` overrode a test's own config default
    and failed ``test_review_pass``) and *writes* test flags back into it
    (``feature_flags.set_flag``), clobbering the developer's settings.
    Function-scoped, so a test that sets its own ``DATA_DIR`` still wins, and
    ``monkeypatch`` restores the ``.env`` value afterwards. The directory is
    created *beside* ``tmp_path`` (not inside it): several tests treat
    ``tmp_path`` as the workspace root and assert it is empty.
    """
    data = tmp_path_factory.mktemp("harness-store")
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("HARNESS_DATA_DIR", str(data))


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
    from model_harness.tools import builtin as builtin_tools
    from model_harness.tools.ported import common as ported_common

    prev = ported_common.WORKSPACE_ROOT
    prev_builtin = builtin_tools.WORKSPACE_ROOT
    yield
    # Direct restoration avoids resolving through pathlib while a test has
    # monkeypatched os.name (PosixPath cannot be instantiated on Windows).
    ported_common.WORKSPACE_ROOT = prev
    builtin_tools.WORKSPACE_ROOT = prev_builtin
    ported_common.set_scoped_root(None)
