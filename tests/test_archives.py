"""Offline tests for workspace ZIP archives and HTTPS transfers."""

from __future__ import annotations

import stat
import zipfile
from pathlib import Path

import pytest

from model_harness import archives


@pytest.fixture
def workspace(tmp_path):
    return tmp_path


def test_zip_and_unzip_round_trip_with_relative_member_names(workspace):
    (workspace / "docs").mkdir()
    (workspace / "docs" / "a.txt").write_text("alpha", encoding="utf-8")
    (workspace / "docs" / "b.md").write_text("beta", encoding="utf-8")

    created = archives.zip_path("docs", "bundle.zip", workspace=workspace)
    assert created["entries"] == 2
    with zipfile.ZipFile(workspace / "bundle.zip") as archive:
        assert archive.namelist() == ["a.txt", "b.md"]

    result = archives.unzip_path("bundle.zip", "restored", workspace=workspace)
    assert result["entries"] == 2
    assert (workspace / "restored" / "a.txt").read_text(encoding="utf-8") == "alpha"
    assert (workspace / "restored" / "b.md").read_text(encoding="utf-8") == "beta"


def test_zip_defaults_self_exclusion_and_no_overwrite(workspace):
    (workspace / "root.txt").write_text("root", encoding="utf-8")
    result = archives.zip_path(".", workspace=workspace)
    output = Path(result["output"])
    assert output.parent == workspace.resolve()
    assert output.suffix == ".zip"
    assert result["entries"] == 1
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["root.txt"]
    with pytest.raises(archives.ArchiveError, match="already exists"):
        archives.zip_path(".", output.name, workspace=workspace)


def test_zip_rejects_missing_source_and_existing_output(workspace):
    with pytest.raises(archives.ArchiveError):
        archives.zip_path("missing", workspace=workspace)
    (workspace / "existing.zip").write_bytes(b"do not replace")
    with pytest.raises(archives.ArchiveError, match="already exists"):
        archives.zip_path(".", "existing.zip", workspace=workspace)
    assert (workspace / "existing.zip").read_bytes() == b"do not replace"


@pytest.mark.parametrize("member", ["../escape.txt", "/absolute.txt", "C:/drive.txt"])
def test_unzip_rejects_traversal_absolute_and_drive_paths(workspace, member):
    with zipfile.ZipFile(workspace / "bad.zip", "w") as archive:
        archive.writestr(member, "bad")
    with pytest.raises(archives.ArchiveError, match="unsafe member path"):
        archives.unzip_path("bad.zip", "out", workspace=workspace)
    assert not (workspace / "out").exists()
    assert not (workspace.parent / "escape.txt").exists()


def test_unzip_rejects_symlinks_invalid_zip_and_expanded_limits(workspace, monkeypatch):
    with zipfile.ZipFile(workspace / "link.zip", "w") as archive:
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "target")
    with pytest.raises(archives.ArchiveError, match="symbolic link"):
        archives.unzip_path("link.zip", "out-link", workspace=workspace)
    assert not (workspace / "out-link").exists()

    (workspace / "invalid.zip").write_bytes(b"not a zip")
    with pytest.raises(archives.ArchiveError, match="could not extract"):
        archives.unzip_path("invalid.zip", "out-invalid", workspace=workspace)
    assert not (workspace / "out-invalid").exists()

    with zipfile.ZipFile(workspace / "large.zip", "w") as archive:
        archive.writestr("large.txt", "too large")
    monkeypatch.setattr(archives, "MAX_MEMBER_BYTES", 1)
    with pytest.raises(archives.ArchiveError, match="expanded size"):
        archives.unzip_path("large.zip", "out-large", workspace=workspace)
    assert not (workspace / "out-large").exists()


class _Cookies:
    def __init__(self):
        self.cleared = False

    def clear(self):
        self.cleared = True


class _Response:
    def __init__(self, body=b"", status=200, headers=None):
        self.body = body
        self.status_code = status
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size=1):
        if self.body:
            yield self.body

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, response):
        self.response = response
        self.trust_env = True
        self.cookies = _Cookies()
        self.calls = []

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        kwargs["body"] = kwargs["data"].read()
        return self.response

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.response


def test_upload_streams_zip_without_ambient_credentials(workspace, monkeypatch):
    (workspace / "bundle.zip").write_bytes(b"zip payload")
    response = _Response(status=201)
    session = _Session(response)
    monkeypatch.setattr(archives.requests, "Session", lambda: session)
    monkeypatch.setattr(
        "model_harness.references._public_host", lambda host, port: None)

    result = archives.upload_archive(
        "bundle.zip", "https://example.com/upload", workspace=workspace)

    assert result["status"] == 201
    method, url, call = session.calls[0]
    assert method == "PUT" and url == "https://example.com/upload"
    assert call["body"] == b"zip payload"
    assert call["headers"]["Content-Type"] == "application/zip"
    assert call["allow_redirects"] is False
    assert session.trust_env is False and session.cookies.cleared is True
    assert response.closed is True


def test_download_writes_new_zip_and_cleans_up_http_failure(workspace, monkeypatch):
    response = _Response(b"downloaded zip", headers={"Content-Length": "14"})
    session = _Session(response)
    monkeypatch.setattr(archives.requests, "Session", lambda: session)
    monkeypatch.setattr(
        "model_harness.references._public_host", lambda host, port: None)

    result = archives.download_archive(
        "https://example.com/bundle.zip", workspace=workspace)
    assert Path(result["output"]).read_bytes() == b"downloaded zip"
    assert result["bytes"] == 14
    assert session.calls[0][0] == "GET"
    assert session.calls[0][2]["stream"] is True
    assert session.calls[0][2]["allow_redirects"] is False
    assert response.closed is True

    failure = _Response(b"no", status=500)
    monkeypatch.setattr(archives.requests, "Session", lambda: _Session(failure))
    with pytest.raises(archives.ArchiveError, match="HTTP 500"):
        archives.download_archive(
            "https://example.com/failure.zip", "failed.zip", workspace=workspace)
    assert not (workspace / "failed.zip").exists()


def test_transfer_rejects_non_http_urls_before_creating_session(workspace, monkeypatch):
    (workspace / "bundle.zip").write_bytes(b"zip")
    monkeypatch.setattr(
        archives.requests, "Session",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected network")))
    for url in ("ftp://example.com/archive.zip", "file:///tmp/archive.zip"):
        with pytest.raises(archives.ArchiveError):
            archives.upload_archive("bundle.zip", url, workspace=workspace)
        with pytest.raises(archives.ArchiveError):
            archives.download_archive(url, "new.zip", workspace=workspace)


def test_local_http_with_embedded_credentials_is_supported(workspace, monkeypatch, capsys):
    (workspace / "bundle.zip").write_bytes(b"zip")
    upload_response = _Response(status=200)
    upload_session = _Session(upload_response)
    monkeypatch.setattr(archives.requests, "Session", lambda: upload_session)
    url = "http://test-user:test-password@127.0.0.1:5173/upload.zip"
    uploaded = archives.upload_archive("bundle.zip", url, workspace=workspace)
    assert uploaded["status"] == 200
    assert upload_session.calls[0][1] == url

    download_response = _Response(b"local zip")
    download_session = _Session(download_response)
    monkeypatch.setattr(archives.requests, "Session", lambda: download_session)
    downloaded = archives.download_archive(url, "local.zip", workspace=workspace)
    assert downloaded["bytes"] == 9
    assert download_session.calls[0][1] == url
    assert "test-password" not in capsys.readouterr().out
