"""
Offline tests for customer-facing instance display names (clients.py).

Covers: sanitization (whitespace/control/format normalization + the safe
charset), per-customer case-insensitive uniqueness, the memorable default
word-pair, and ensure_client storing either the provided or default name.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.web import clients as clients_store


@pytest.fixture
def store(tmp_path):
    clients_store.set_db_path(tmp_path / "data")
    yield clients_store
    clients_store.set_db_path(None)


def test_sanitize_accepts_clean_name(store):
    name, err = store.sanitize_display_name("Acme storefront")
    assert err is None
    assert name == "Acme storefront"


def test_sanitize_collapses_whitespace(store):
    name, err = store.sanitize_display_name("  Acme\t storefront \n ")
    assert err is None
    assert name == "Acme storefront"


def test_sanitize_strips_control_and_format_chars(store):
    # \u200b = zero-width space (Cf) is REMOVED; \u0000 = NUL control becomes
    # a space. Invisible/format chars never survive.
    name, err = store.sanitize_display_name("Acme\u200bstorefront\u0000x")
    assert err is None
    assert name == "Acmestorefront x"


def test_sanitize_newline_becomes_space(store):
    name, err = store.sanitize_display_name("Acme\nstorefront")
    assert err is None
    assert name == "Acme storefront"


def test_sanitize_rejects_empty(store):
    name, err = store.sanitize_display_name("   ")
    assert name is None
    assert "empty" in err


def test_sanitize_rejects_problematic_chars(store):
    name, err = store.sanitize_display_name('Acme <script> "quoted"')
    assert name is None
    assert "not allowed" in err


def test_sanitize_caps_length(store):
    name, err = store.sanitize_display_name("x" * 61)
    assert name is None
    assert "too long" in err


def test_sanitize_accepts_safe_punctuation(store):
    name, err = store.sanitize_display_name("ACME & Co. (EU) #42 / app")
    assert err is None
    assert name == "ACME & Co. (EU) #42 / app"


def test_ensure_client_gets_default_name(store):
    row = store.ensure_client("ada@example.com",
                              stripe_subscription_id="sub_1",
                              status="active")
    assert row is not None
    assert row["display_name"]
    assert len(row["display_name"]) > 3


def test_ensure_client_keeps_provided_name(store):
    row = store.ensure_client("ada@example.com",
                              stripe_subscription_id="sub_1",
                              status="active", display_name="Storefront")
    assert row["display_name"] == "Storefront"


def test_display_name_taken_case_insensitive(store):
    store.ensure_client("ada@example.com", stripe_subscription_id="sub_1",
                        status="active", display_name="Storefront")
    assert store.display_name_taken("ada@example.com", "storefront") is True
    assert store.display_name_taken("ada@example.com", "Other") is False


def test_display_name_taken_scoped_to_customer(store):
    store.ensure_client("ada@example.com", stripe_subscription_id="sub_1",
                        status="active", display_name="Storefront")
    assert store.display_name_taken("bob@example.com", "Storefront") is False


def test_display_name_taken_excludes_self(store):
    store.ensure_client("ada@example.com", stripe_subscription_id="sub_1",
                        status="active", display_name="Storefront")
    assert store.display_name_taken("ada@example.com", "Storefront",
                                    exclude_sub_id="sub_1") is False


def test_set_display_name_updates_row(store):
    store.ensure_client("ada@example.com", stripe_subscription_id="sub_1",
                        status="active", display_name="Old")
    assert store.set_display_name("sub_1", "New name") is True
    row = store.find_client("sub_1")
    assert row["display_name"] == "New name"


def test_annotate_apps_adds_display_name(store):
    """The operator fly-apps list joins display_name + customer from clients.db."""
    from model_harness.web import routes_fly
    store.ensure_client("ada@example.com", stripe_subscription_id="sub_1",
                        status="active", display_name="Acme store",
                        fly_app="kucatoo-client-a")
    apps = routes_fly._annotate_apps([{"name": "kucatoo-client-a"}])
    assert apps[0]["display_name"] == "Acme store"
    assert apps[0]["customer"] == "ada@example.com"


def test_unique_slug_format(store):
    """The slug is ``client-{32000+id:09d}-{6 lowercase letters}``."""
    import re
    from model_harness.web import routes_hosting
    slug = routes_hosting._unique_slug(5)
    assert re.fullmatch(r"client-\d{9}-[a-z]{6}", slug), slug
    assert slug.startswith("client-000032005-")  # 32000 + 5
    # The sequential part is stable; only the suffix varies.
    assert routes_hosting._unique_slug(5).startswith("client-000032005-")
