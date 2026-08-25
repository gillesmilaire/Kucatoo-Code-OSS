"""
Offline tests for the file explorer routes (``model_harness/web/routes_files.py``).

Covers every endpoint: list / read / write (+auto-backup) / mkdir / delete /
zip (valid archive, exclusion rules) / backup / backups listing / restore
(content verified) / upload (multipart) / gitignore add+remove, plus path
traversal rejection on each path-taking endpoint and image reads.

All paths are confined to a tmp_path workspace pinned via
``ported_common.set_workspace_root``; nothing touches the real
D:/kucatoo-code workspace.
"""

from __future__ import annotations

import io
import os
import sys
import zipfile

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_api_auth.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.tools.ported import common as ported_common
from model_harness.web import routes_workspaces
from model_harness.web.routes import register_routes


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Isolated workspace root + data dir; module state restored after."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data_dir = tmp_path / "data"
    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    prev_data_dir = routes_workspaces._DATA_DIR
    prev_root = ported_common.WORKSPACE_ROOT
    routes_workspaces.set_data_dir(data_dir)
    ported_common.set_workspace_root(workspace)
    yield {"ws": workspace, "data_dir": data_dir, "tmp": tmp_path}
    routes_workspaces._DATA_DIR = prev_data_dir
    ported_common.set_workspace_root(prev_root)


@pytest.fixture
def app(ws_env):
    flask_app = Flask("test_files_routes")
    flask_app.secret_key = "test"
    flask_app.config["STORAGE_PATHS"] = {
        "data_dir": ws_env["data_dir"],
        "prompts_dir": ws_env["data_dir"] / "prompts",
        "responses_dir": ws_env["data_dir"] / "responses",
        "log_dir": ws_env["data_dir"] / "logs",
    }
    register_routes(flask_app)
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def seeded(ws_env):
    """A workspace with a couple of files and excluded dirs."""
    ws = ws_env["ws"]
    (ws / "hello.txt").write_text("hello world", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "note.md").write_text("# notes\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "HEAD").write_text("ref: x", encoding="utf-8")
    (ws / "venv").mkdir()
    (ws / "venv" / "lib.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "m.pyc").write_bytes(b"\x00\x01")
    return ws_env


# ──────────────────────────────────────────────────────────────────────
# List / read
# ──────────────────────────────────────────────────────────────────────

class TestList:
    def test_list_root(self, client, seeded):
        resp = client.get("/api/files/list")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        names = [e["name"] for e in data["entries"]]
        assert "hello.txt" in names
        assert "sub" in names
        # Auto-generated dirs hidden by default.
        assert ".git" not in names
        assert "venv" not in names
        assert "__pycache__" not in names

    def test_list_subdir(self, client, seeded):
        data = client.get("/api/files/list?path=sub").get_json()
        names = [e["name"] for e in data["entries"]]
        assert names == ["note.md"]

    def test_list_not_a_directory(self, client, seeded):
        resp = client.get("/api/files/list?path=hello.txt")
        assert resp.status_code == 404


class TestRead:
    def test_read_text(self, client, seeded):
        resp = client.get("/api/files/read?path=hello.txt")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data == {"ok": True, "kind": "text", "content": "hello world"}

    def test_read_missing_file(self, client, seeded):
        resp = client.get("/api/files/read?path=nope.txt")
        assert resp.status_code == 404

    def test_read_binary_rejected(self, client, seeded):
        (seeded["ws"] / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")
        resp = client.get("/api/files/read?path=bin.dat")
        assert resp.status_code == 400

    def test_read_image_returns_kind_image(self, client, seeded):
        pytest.importorskip("PIL")
        from PIL import Image

        Image.new("RGB", (4, 4), (255, 0, 0)).save(seeded["ws"] / "pic.png")
        resp = client.get("/api/files/read?path=pic.png")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["kind"] == "image"
        assert "pic.png" in data["url"]

    def test_image_endpoint_serves_png(self, client, seeded):
        pytest.importorskip("PIL")
        from PIL import Image

        Image.new("RGB", (4, 4), (0, 255, 0)).save(seeded["ws"] / "pic.png")
        resp = client.get("/api/files/image?path=pic.png")
        assert resp.status_code == 200
        assert resp.data[:8] == b"\x89PNG\r\n\x1a\n"


# ──────────────────────────────────────────────────────────────────────
# Write / mkdir / delete
# ──────────────────────────────────────────────────────────────────────

class TestWriteMkdirDelete:
    def test_write_new_file(self, client, ws_env):
        resp = client.post(
            "/api/files/write",
            json={"path": "new.txt", "content": "fresh"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert "backup_id" not in data  # nothing to back up
        assert (ws_env["ws"] / "new.txt").read_text() == "fresh"

    def test_write_overwrite_makes_auto_backup(self, client, ws_env):
        ws = ws_env["ws"]
        (ws / "f.txt").write_text("v1", encoding="utf-8")
        resp = client.post(
            "/api/files/write", json={"path": "f.txt", "content": "v2"}
        )
        assert resp.status_code == 200
        backup_id = resp.get_json()["backup_id"]
        assert (ws / "f.txt").read_text() == "v2"
        backup_copy = ws / ".kucatoo_backups" / backup_id / "f.txt"
        assert backup_copy.read_text() == "v1"

    def test_write_requires_content(self, client):
        resp = client.post("/api/files/write", json={"path": "x.txt"})
        assert resp.status_code == 400

    def test_mkdir(self, client, ws_env):
        resp = client.post("/api/files/mkdir", json={"path": "a/b/c"})
        assert resp.status_code == 200
        assert (ws_env["ws"] / "a" / "b" / "c").is_dir()

    def test_mkdir_existing_rejected(self, client, seeded):
        resp = client.post("/api/files/mkdir", json={"path": "sub"})
        assert resp.status_code == 400

    def test_delete_file_and_dir(self, client, seeded):
        resp = client.post(
            "/api/files/delete", json={"paths": ["hello.txt", "sub"]}
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert not (seeded["ws"] / "hello.txt").exists()
        assert not (seeded["ws"] / "sub").exists()

    def test_delete_missing_reports_warning(self, client, seeded):
        resp = client.post("/api/files/delete", json={"paths": ["nope.txt"]})
        data = resp.get_json()
        assert data["ok"] is False
        assert data["warnings"]

    def test_delete_workspace_root_rejected(self, client, seeded):
        resp = client.post("/api/files/delete", json={"paths": ["."]})
        data = resp.get_json()
        assert data["ok"] is False
        assert seeded["ws"].is_dir()


# ──────────────────────────────────────────────────────────────────────
# Zip
# ──────────────────────────────────────────────────────────────────────

class TestZip:
    def test_zip_valid_archive_with_exclusions(self, client, seeded):
        resp = client.post("/api/files/zip", json={"paths": ["."]})
        assert resp.status_code == 200
        assert resp.mimetype == "application/zip"
        zf = zipfile.ZipFile(io.BytesIO(resp.data))
        assert zf.testzip() is None  # valid archive
        names = set(zf.namelist())
        assert "hello.txt" in names
        assert "sub/note.md" in names
        assert zf.read("hello.txt") == b"hello world"
        # Excluded dirs/files must not appear.
        assert not any(
            n.startswith((".git", "venv", "__pycache__")) or n.endswith(".pyc")
            for n in names
        )

    def test_zip_single_file(self, client, seeded):
        resp = client.post("/api/files/zip", json={"paths": ["sub/note.md"]})
        assert resp.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
        assert names == ["sub/note.md"]

    def test_zip_no_valid_paths_rejected(self, client, seeded):
        resp = client.post("/api/files/zip", json={"paths": ["nope"]})
        assert resp.status_code == 400

    def test_zip_empty_paths_rejected(self, client):
        resp = client.post("/api/files/zip", json={"paths": []})
        assert resp.status_code == 400


# ──────────────────────────────────────────────────────────────────────
# Backup / restore
# ──────────────────────────────────────────────────────────────────────

class TestBackupRestore:
    def test_backup_and_restore_file(self, client, seeded):
        ws = seeded["ws"]
        resp = client.post("/api/files/backup", json={"paths": ["hello.txt"]})
        assert resp.status_code == 200
        backup_id = resp.get_json()["backup_id"]
        backup_copy = ws / ".kucatoo_backups" / backup_id / "hello.txt"
        assert backup_copy.read_text() == "hello world"

        # Mutate, then restore and verify content.
        (ws / "hello.txt").write_text("corrupted", encoding="utf-8")
        resp = client.post(
            "/api/files/restore",
            json={"path": "hello.txt", "backup_id": backup_id},
        )
        assert resp.status_code == 200
        assert (ws / "hello.txt").read_text() == "hello world"

    def test_backup_dir_excludes_venv(self, client, seeded):
        resp = client.post("/api/files/backup", json={"paths": ["."]})
        backup_id = resp.get_json()["backup_id"]
        backed = seeded["ws"] / ".kucatoo_backups" / backup_id
        assert (backed / "hello.txt").is_file()
        assert not (backed / "venv").exists()
        assert not (backed / "__pycache__").exists()

    def test_backups_listing(self, client, seeded):
        resp = client.post("/api/files/backup", json={"paths": ["hello.txt"]})
        backup_id = resp.get_json()["backup_id"]
        data = client.get("/api/files/backups?path=hello.txt").get_json()
        assert data["ok"] is True
        ids = [b["backup_id"] for b in data["backups"]]
        assert backup_id in ids

    def test_backups_listing_empty(self, client, seeded):
        data = client.get("/api/files/backups?path=hello.txt").get_json()
        assert data["backups"] == []

    def test_restore_missing_backup(self, client, seeded):
        resp = client.post(
            "/api/files/restore",
            json={"path": "hello.txt", "backup_id": "20990101_000000_000000"},
        )
        assert resp.status_code == 404

    def test_restore_bad_backup_id_rejected(self, client, seeded):
        resp = client.post(
            "/api/files/restore",
            json={"path": "hello.txt", "backup_id": "../evil"},
        )
        assert resp.status_code == 400

    def test_download_backup_zip(self, client, seeded):
        resp = client.post("/api/files/backup", json={"paths": ["hello.txt", "sub"]})
        backup_id = resp.get_json()["backup_id"]
        resp = client.get(f"/api/files/backups/{backup_id}/download")
        assert resp.status_code == 200
        assert resp.mimetype == "application/zip"
        with zipfile.ZipFile(io.BytesIO(resp.data)) as zf:
            names = set(zf.namelist())
        assert "hello.txt" in names
        assert "sub/note.md" in names

    def test_download_backup_missing(self, client, seeded):
        resp = client.get("/api/files/backups/20990101_000000_000000/download")
        assert resp.status_code == 404

    def test_download_backup_bad_id_rejected(self, client, seeded):
        resp = client.get("/api/files/backups/.evil/download")
        assert resp.status_code == 400

    def test_backup_no_valid_paths_rejected(self, client, seeded):
        resp = client.post("/api/files/backup", json={"paths": ["nope"]})
        assert resp.status_code == 400


# ──────────────────────────────────────────────────────────────────────
# Upload / gitignore
# ──────────────────────────────────────────────────────────────────────

class TestUploadGitignore:
    def test_upload_multipart(self, client, seeded):
        resp = client.post(
            "/api/files/upload",
            data={
                "path": "sub",
                "files": [
                    (io.BytesIO(b"upload-one"), "one.txt"),
                    (io.BytesIO(b"upload-two"), "two.txt"),
                ],
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert sorted(data["saved"]) == ["sub/one.txt", "sub/two.txt"]
        assert (seeded["ws"] / "sub" / "one.txt").read_text() == "upload-one"

    def test_upload_strips_directory_from_filename(self, client, seeded):
        resp = client.post(
            "/api/files/upload",
            data={"files": (io.BytesIO(b"x"), "../evil.txt")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        # Only the basename lands, inside the workspace.
        assert (seeded["ws"] / "evil.txt").is_file()
        assert not (seeded["ws"].parent / "evil.txt").exists()

    def test_upload_no_files_rejected(self, client, seeded):
        resp = client.post(
            "/api/files/upload",
            data={"path": "."},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400

    def test_gitignore_add_and_remove(self, client, seeded):
        resp = client.post(
            "/api/files/gitignore",
            json={"action": "add", "paths": ["hello.txt", "sub"]},
        )
        assert resp.status_code == 200
        gitignore = (seeded["ws"] / ".gitignore").read_text(encoding="utf-8")
        assert "hello.txt" in gitignore.splitlines()
        assert "sub" in gitignore.splitlines()

        resp = client.post(
            "/api/files/gitignore",
            json={"action": "remove", "paths": ["hello.txt"]},
        )
        assert resp.status_code == 200
        lines = (seeded["ws"] / ".gitignore").read_text(
            encoding="utf-8"
        ).splitlines()
        assert "hello.txt" not in lines
        assert "sub" in lines

    def test_gitignore_add_idempotent(self, client, seeded):
        for _ in range(2):
            client.post(
                "/api/files/gitignore",
                json={"action": "add", "paths": ["hello.txt"]},
            )
        lines = (seeded["ws"] / ".gitignore").read_text(
            encoding="utf-8"
        ).splitlines()
        assert lines.count("hello.txt") == 1

    def test_gitignore_bad_action_rejected(self, client, seeded):
        resp = client.post(
            "/api/files/gitignore",
            json={"action": "nuke", "paths": ["hello.txt"]},
        )
        assert resp.status_code == 400


# ──────────────────────────────────────────────────────────────────────
# Path traversal — rejected on every endpoint that takes a path
# ──────────────────────────────────────────────────────────────────────

class TestTraversal:
    @pytest.fixture
    def outside(self, ws_env):
        """A secret file just outside the workspace."""
        target = ws_env["tmp"] / "secret.txt"
        target.write_text("top secret", encoding="utf-8")
        return target

    def test_list_traversal(self, client, outside):
        resp = client.get("/api/files/list?path=..")
        assert resp.status_code == 400

    def test_read_traversal(self, client, outside):
        for raw in ("../secret.txt", str(outside)):
            resp = client.get(f"/api/files/read?path={raw}")
            assert resp.status_code == 400, raw

    def test_image_traversal(self, client, outside):
        resp = client.get("/api/files/image?path=../secret.txt")
        assert resp.status_code == 400

    def test_write_traversal(self, client, outside):
        for raw in ("../pwned.txt", str(outside)):
            resp = client.post(
                "/api/files/write", json={"path": raw, "content": "x"}
            )
            assert resp.status_code == 400, raw
        assert outside.read_text() == "top secret"
        assert not (outside.parent / "pwned.txt").exists()

    def test_mkdir_traversal(self, client, outside):
        resp = client.post("/api/files/mkdir", json={"path": "../evil"})
        assert resp.status_code == 400

    def test_delete_traversal(self, client, outside):
        resp = client.post(
            "/api/files/delete", json={"paths": ["../secret.txt"]}
        )
        data = resp.get_json()
        assert data["ok"] is False
        assert outside.is_file()

    def test_zip_traversal_skipped(self, client, seeded, outside):
        resp = client.post(
            "/api/files/zip", json={"paths": ["hello.txt", "../secret.txt"]}
        )
        assert resp.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
        assert names == ["hello.txt"]

    def test_backup_traversal(self, client, seeded, outside):
        resp = client.post("/api/files/backup", json={"paths": ["../secret.txt"]})
        assert resp.status_code == 400

    def test_backups_list_traversal(self, client, seeded):
        resp = client.get("/api/files/backups?path=../secret.txt")
        assert resp.status_code == 400

    def test_restore_traversal(self, client, seeded):
        resp = client.post(
            "/api/files/restore",
            json={"path": "../secret.txt", "backup_id": "20260101_000000_000000"},
        )
        assert resp.status_code == 400

    def test_upload_traversal(self, client, seeded):
        resp = client.post(
            "/api/files/upload",
            data={
                "path": "..",
                "files": (io.BytesIO(b"x"), "f.txt"),
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400

    def test_gitignore_traversal(self, client, seeded):
        resp = client.post(
            "/api/files/gitignore",
            json={"action": "add", "paths": ["../secret.txt"]},
        )
        assert resp.status_code == 400
