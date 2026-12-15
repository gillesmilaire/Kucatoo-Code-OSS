"""Offline tests for the per-principal read-only reference service."""

from __future__ import annotations

import contextvars
import json
from pathlib import Path

import pytest

from model_harness import references


@pytest.fixture(autouse=True)
def registry(tmp_path):
    references.set_data_dir(tmp_path / "data")
    references.clear_principal()
    yield tmp_path
    references.clear_principal()
    references.set_data_dir(None)


def principal(identity="alice", operator=True):
    references.set_principal(identity, operator)


def local_record(root, active, **kwargs):
    return references.add_record("Docs", "local", str(root),
                                 active_workspace=active, **kwargs)


def test_persistence_identity_isolation_and_principal_lifecycle(registry):
    root = registry / "docs"
    root.mkdir()
    principal()
    token = references.set_principal("alice", True)
    record = local_record(root, root)
    assert record["read_only"] is True
    assert record["created_at"] == record["updated_at"]
    assert references.list_records(root)[0]["id"] == record["id"]

    references.set_principal("bob", True)
    assert references.list_records(root) == []
    with pytest.raises(references.ReferenceError) as missing:
        references.read_content(record["id"], "a.txt", active_workspace=root)
    assert missing.value.status == 404

    references.clear_principal(token)
    assert [item["id"] for item in references.list_records(root)] == [record["id"]]
    references.clear_principal()
    with pytest.raises(references.ReferenceError) as denied:
        references.list_records(root)
    assert denied.value.status == 401


def test_contextvar_principal_does_not_leak_to_copied_context(registry):
    root = registry / "docs"
    root.mkdir()
    principal()
    local_record(root, root)
    context = contextvars.copy_context()
    references.clear_principal()
    assert len(context.run(references.list_records, root)) == 1
    with pytest.raises(references.ReferenceError):
        references.list_records(root)


def test_local_grant_and_use_require_current_operator(registry):
    root = registry / "docs"
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    principal(operator=False)
    with pytest.raises(references.ReferenceError) as denied:
        local_record(root, root)
    assert denied.value.status == 403

    principal()
    record = local_record(root, root)
    principal(operator=False)
    with pytest.raises(references.ReferenceError) as denied:
        references.read_content(record["id"], "a.txt", active_workspace=root)
    assert denied.value.status == 403
    assert references.list_records(root)[0]["reason"] == "operator_required"


def test_all_scopes_and_active_workspace_role(registry):
    docs = registry / "docs"
    current = registry / "current"
    other = registry / "other"
    for path in (docs, current, other):
        path.mkdir()
    (docs / "a.txt").write_text("scoped", encoding="utf-8")
    principal()
    any_record = local_record(docs, current)
    current_record = references.add_record("Current", "local", str(docs),
                                           scope="current_workspace", active_workspace=current)
    references.set_enabled(any_record["id"], False)
    references.set_enabled(current_record["id"], False)

    # The active root remains readable even if its registry entry is disabled.
    result = references.read_content(current_record["id"], "a.txt", active_workspace=docs)
    assert result == {"ok": True, "content": "scoped", "kind": "text",
                      "source": str((docs / "a.txt").resolve())}
    with pytest.raises(references.ReferenceError):
        references.read_content(current_record["id"], "a.txt", active_workspace=other)

    references.set_enabled(current_record["id"], True)
    assert references.read_content(current_record["id"], "a.txt",
                                   active_workspace=current)["content"] == "scoped"
    with pytest.raises(references.ReferenceError):
        references.read_content(any_record["id"], "a.txt", active_workspace=current)
    references.set_enabled(any_record["id"], True)
    assert references.read_content(any_record["id"], "a.txt",
                                   active_workspace=other)["content"] == "scoped"


def test_workspace_group_uses_canonical_registered_category(registry, monkeypatch):
    from model_harness.core import projects

    one = registry / "one"
    two = registry / "two"
    docs = registry / "docs"
    for path in (one, two, docs):
        path.mkdir()
    (docs / "a.txt").write_text("group", encoding="utf-8")
    monkeypatch.setattr(projects, "native_projects", lambda: [])
    monkeypatch.setattr(projects, "load_projects", lambda: [
        {"name": "One", "path": str(one), "category": "Product"},
        {"name": "Two", "path": str(two), "category": "product"},
    ])
    principal()
    record = references.add_record("Group", "local", str(docs),
                                   scope="workspace_group", active_workspace=one)
    assert record["workspace_group"] == "Product"
    assert references.read_content(record["id"], "a.txt",
                                   active_workspace=two)["content"] == "group"
    unregistered = registry / "unregistered"
    unregistered.mkdir()
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], "a.txt", active_workspace=unregistered)


def test_enable_remove_and_corruption_fail_closed(registry):
    root = registry / "docs"
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    principal()
    record = local_record(root, root)
    disabled = references.set_enabled(record["id"], False)
    assert disabled["enabled"] is False
    other = registry / "other"
    other.mkdir()
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], "a.txt", active_workspace=other)
    references.set_enabled(record["id"], True)
    assert references.remove_record(record["id"]) == {"ok": True, "id": record["id"]}
    assert references.list_records(root) == []

    store = registry / "data" / "references" / "alice.json"
    store.write_text("{not json", encoding="utf-8")
    for operation in (lambda: references.list_records(root),
                      lambda: local_record(root, root)):
        with pytest.raises(references.ReferenceError) as corrupt:
            operation()
        assert corrupt.value.status == 500
    assert store.read_text(encoding="utf-8") == "{not json"


def test_local_traversal_and_symlink_escape_are_rejected(registry):
    root = registry / "docs"
    outside = registry / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    principal()
    record = local_record(root, root)
    for path in ("../outside/secret.txt", str(secret)):
        with pytest.raises(references.ReferenceError) as escaped:
            references.read_content(record["id"], path, active_workspace=registry)
        assert escaped.value.status == 403
    try:
        (root / "escape").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable")
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], "escape/secret.txt", active_workspace=registry)
    with pytest.raises(references.ReferenceError):
        references.list_content(record["id"], active_workspace=registry)


def test_local_list_read_search_and_image_are_bounded(registry):
    root = registry / "docs"
    root.mkdir()
    (root / "a.txt").write_bytes(b"one literal\nsecond literal literal\n")
    (root / "b.md").write_text("nothing", encoding="utf-8")
    (root / "binary.bin").write_bytes(b"abc\x00literal")
    (root / "image.png").write_bytes(b"\x89PNG\r\n\x1a\nsmall")
    principal()
    record = local_record(root, root)

    listed = references.list_content(record["id"], active_workspace=root, max_entries=2)
    assert listed["ok"] is True
    assert len(listed["entries"]) == 2
    assert listed["reference"]["id"] == record["id"]
    read = references.read_content(record["id"], "a.txt", active_workspace=root)
    assert read["kind"] == "text" and read["content"].startswith("one literal")
    matches = references.search_content(record["id"], "literal", active_workspace=root,
                                        max_results=2)["matches"]
    assert len(matches) == 2
    assert matches[0] == {"path": "a.txt", "line": 1, "column": 5,
                          "text": "one literal"}
    image = references.read_image(record["id"], "image.png", active_workspace=root)
    assert image["media_type"] == "image/png"
    assert image["content"].startswith(b"\x89PNG")
    assert references.resolve_attachment(record["id"], "a.txt", active_workspace=root) == {
        "content": "one literal\nsecond literal literal\n",
        "name": "a.txt", "source": str((root / "a.txt").resolve()),
    }


def test_local_caps_and_literal_search(registry):
    root = registry / "docs"
    root.mkdir()
    large = root / "large.txt"
    large.write_bytes(b"x" * (references.MAX_FILE_BYTES + 1))
    (root / "regex.txt").write_text("a.c abc", encoding="utf-8")
    principal()
    record = local_record(root, root)
    with pytest.raises(references.ReferenceError) as oversized:
        references.read_content(record["id"], "large.txt", active_workspace=root)
    assert oversized.value.status == 413
    assert references.search_content(record["id"], "a.c", active_workspace=root)["matches"]
    assert references.search_content(record["id"], "a.*c", active_workspace=root)["matches"] == []


def test_suggestions_are_preflight_only_and_previous_workspace_is_not_granted(registry):
    previous = registry / "previous"
    active = registry / "active"
    unknown = registry / "unknown"
    for path in (previous, active):
        path.mkdir()
    (previous / "a.txt").write_text("old", encoding="utf-8")
    principal()
    record = references.add_record("Previous docs", "local", str(previous),
                                   scope="current_workspace", active_workspace=previous)
    references.set_enabled(record["id"], False)
    actions = references.suggest_references(
        f"Review Previous docs and {unknown} and https://example.com/new",
        active_workspace=active)
    assert [item["action"] for item in actions] == ["enable", "add", "add"]
    assert actions[0]["reference_id"] == record["id"]
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], "a.txt", active_workspace=active)
    references.set_enabled(record["id"], True)
    # Merely having been active before does not make this current-scope record usable.
    with pytest.raises(references.ReferenceError):
        references.read_content(record["id"], "a.txt", active_workspace=active)


def test_registry_writes_use_unique_temp_files_and_leave_no_partial_json(registry):
    root = registry / "docs"
    root.mkdir()
    principal()
    first = local_record(root, root)
    second = references.add_record("Second", "local", str(root), active_workspace=root)
    store = registry / "data" / "references" / "alice.json"
    payload = json.loads(store.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert {item["id"] for item in payload["records"]} == {first["id"], second["id"]}
    assert list(store.parent.glob("*.tmp")) == []


def test_directory_access_resolves_root_and_nested_folder_without_contents(registry):
    root = registry / "docs"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (nested / "guide.txt").write_text("do not inline this", encoding="utf-8")
    principal()
    record = local_record(root, root)

    root_access = references.resolve_directory_access(
        record["id"], active_workspace=registry)
    assert root_access == {
        "reference_id": record["id"], "name": "Docs", "path": "",
        "root": str(root.resolve()),
    }
    assert "do not inline" not in str(root_access)
    nested_access = references.resolve_directory_access(
        record["id"], "nested", active_workspace=registry)
    assert nested_access["path"] == "nested"
    with pytest.raises(references.ReferenceError, match="not a directory"):
        references.resolve_directory_access(
            record["id"], "nested/guide.txt", active_workspace=registry)

    single = references.add_record(
        "One file", "local", str(nested / "guide.txt"), active_workspace=registry)
    with pytest.raises(references.ReferenceError, match="local folder"):
        references.resolve_directory_access(single["id"], active_workspace=registry)
    references.set_enabled(record["id"], False)
    other = registry / "other"
    other.mkdir()
    with pytest.raises(references.ReferenceError, match="disabled"):
        references.resolve_directory_access(record["id"], active_workspace=other)


def test_folder_access_excludes_common_secrets_and_dependency_trees(registry):
    root = registry / "docs"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (root / "guide.txt").write_text("needle visible", encoding="utf-8")
    (nested / "visible.txt").write_text("needle nested", encoding="utf-8")
    for relative in (".env", ".env.local", "id_rsa", "private.pem", "nested/.env"):
        (root / relative).write_text("needle secret", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "package.txt").write_text("needle dependency", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("needle git", encoding="utf-8")
    principal()
    record = local_record(root, root)

    listed = references.list_content(record["id"], active_workspace=registry)
    assert {entry["path"] for entry in listed["entries"]} == {"guide.txt", "nested"}
    assert listed["excluded"] >= 6
    for path in (".env", ".env.local", "id_rsa", "private.pem", "nested/.env"):
        with pytest.raises(references.ReferenceError) as denied:
            references.read_content(record["id"], path, active_workspace=registry)
        assert denied.value.status == 403
    matches = references.search_content(record["id"], "needle", active_workspace=registry)
    assert {match["path"] for match in matches["matches"]} == {
        "guide.txt", "nested/visible.txt",
    }
    assert matches["excluded"] >= 6

    # An operator can still deliberately register one explicit file; the new
    # guard applies to broad folder grants, not existing single-file references.
    explicit = references.add_record(
        "Explicit env", "local", str(root / ".env"), active_workspace=registry)
    assert references.read_content(
        explicit["id"], active_workspace=registry)["content"] == "needle secret"


def test_protected_folder_roots_cannot_be_reregistered_to_bypass_exclusions(registry):
    docker = registry / ".docker"
    kube_child = registry / ".kube" / "child"
    docker.mkdir()
    kube_child.mkdir(parents=True)
    (docker / "config.json").write_text("credential", encoding="utf-8")
    principal()
    for protected in (docker, kube_child):
        with pytest.raises(references.ReferenceError, match="folder root is excluded"):
            references.add_record(
                "Protected", "local", str(protected), active_workspace=registry)
        # Runtime authorization also protects legacy registry entries created
        # before protected roots were rejected at registration.
        with pytest.raises(references.ReferenceError, match="folder root is excluded"):
            references._local_target(
                {"source": {"path": str(protected)}}, "", registry)

    explicit = references.add_record(
        "Explicit config", "local", str(docker / "config.json"), active_workspace=registry)
    assert references.read_content(
        explicit["id"], active_workspace=registry)["content"] == "credential"


def test_local_pdf_read_and_search_use_bounded_text_extraction(registry, monkeypatch):
    root = registry / "docs"
    root.mkdir()
    (root / "guide.pdf").write_bytes(b"%PDF-1.4\n\x00binary")
    principal()

    class _Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class _Reader:
        is_encrypted = False

        def __init__(self, stream):
            self.pages = [_Page("alpha beta"), _Page("second page")]

    monkeypatch.setattr("pypdf.PdfReader", _Reader)
    monkeypatch.setattr(references, "MAX_PDF_PAGES", 1)
    monkeypatch.setattr(references, "MAX_PDF_CHARS", 5)
    record = references.add_record(
        "PDF", "local", str(root / "guide.pdf"), active_workspace=registry)

    result = references.read_content(record["id"], active_workspace=registry)
    assert result["kind"] == "text"
    assert result["content"].startswith("alpha")
    assert "PDF truncated" in result["content"]
    matches = references.search_content(
        record["id"], "alpha", active_workspace=registry)["matches"]
    assert matches[0]["path"] == "guide.pdf"


def test_encrypted_pdf_is_rejected(registry, monkeypatch):
    root = registry / "docs"
    root.mkdir()
    (root / "locked.pdf").write_bytes(b"%PDF-1.7\nencrypted")
    principal()

    class _Reader:
        is_encrypted = True
        pages = []

        def __init__(self, stream):
            pass

        def decrypt(self, password):
            return 0

    monkeypatch.setattr("pypdf.PdfReader", _Reader)
    record = references.add_record(
        "Locked", "local", str(root / "locked.pdf"), active_workspace=registry)
    with pytest.raises(references.ReferenceError, match="encrypted PDF") as denied:
        references.read_content(record["id"], active_workspace=registry)
    assert denied.value.status == 415
