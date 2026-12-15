"""Workspace ZIP archives and bounded, explicitly confirmed HTTP(S) transfers."""

from __future__ import annotations

import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import requests

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_ENTRIES = 1000
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_COMPRESSION_RATIO = 1000


class ArchiveError(Exception):
    """Safe, user-facing archive or transfer failure."""


def _root(workspace: str | os.PathLike) -> Path:
    try:
        root = Path(workspace).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ArchiveError("workspace must be an existing directory") from exc
    if not root.is_dir():
        raise ArchiveError("workspace must be an existing directory")
    return root


def _contained(root: Path, value: str | os.PathLike, *, existing: bool = False) -> Path:
    raw = Path(value).expanduser()
    try:
        target = raw.resolve(strict=existing) if raw.is_absolute() else (
            root / raw).resolve(strict=existing)
        target.relative_to(root)
        return target
    except ValueError as exc:
        raise ArchiveError("archive path is outside the active workspace") from exc
    except (OSError, RuntimeError) as exc:
        raise ArchiveError("archive path is unavailable") from exc


def _new_file(path: Path) -> Path:
    if path.suffix.lower() != ".zip":
        raise ArchiveError("archive destination must use the .zip extension")
    if path.exists():
        raise ArchiveError(f"destination already exists: {path}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ArchiveError("could not create archive destination directory") from exc
    return path


def zip_path(source: str, output: str | None = None, *,
             workspace: str | os.PathLike) -> dict[str, Any]:
    """Create a new ZIP from a workspace file or directory."""
    root = _root(workspace)
    source_path = _contained(root, source, existing=True)
    if not source_path.is_file() and not source_path.is_dir():
        raise ArchiveError("ZIP source must be an existing file or directory")
    output_path = _contained(root, output or f"{source_path.name or root.name}.zip")
    output_path = _new_file(output_path)
    output_resolved = output_path.resolve()
    files = [source_path] if source_path.is_file() else sorted(
        (path for path in source_path.rglob("*") if path.is_file()),
        key=lambda path: str(path).casefold())
    if len(files) > MAX_ENTRIES:
        raise ArchiveError("too many files for one archive")
    if any(path.is_symlink() for path in files):
        raise ArchiveError("symbolic links are not included in archives")

    entries = 0
    try:
        with zipfile.ZipFile(
                output_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                if path.resolve() == output_resolved:
                    continue
                if path.stat().st_size > MAX_MEMBER_BYTES:
                    raise ArchiveError("source file exceeds the archive member limit")
                arcname = (path.name if source_path.is_file()
                           else path.relative_to(source_path).as_posix())
                archive.write(path, arcname)
                entries += 1
        if output_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ArchiveError("archive exceeds the size limit")
    except Exception as exc:
        output_path.unlink(missing_ok=True)
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError("could not create ZIP archive") from exc
    return {"output": str(output_path), "entries": entries,
            "bytes": output_path.stat().st_size}


def _member_parts(info: zipfile.ZipInfo) -> tuple[str, ...]:
    name = info.filename.replace("\\", "/")
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or re.match(r"^[A-Za-z]:", name)
            or any(part in {"", ".", ".."} for part in path.parts)):
        raise ArchiveError("archive contains an unsafe member path")
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        raise ArchiveError("archive contains a symbolic link")
    if info.file_size > MAX_MEMBER_BYTES:
        raise ArchiveError("archive member exceeds the expanded size limit")
    if (info.file_size > 1024 * 1024 and info.file_size > max(
            1, info.compress_size) * MAX_COMPRESSION_RATIO):
        raise ArchiveError("archive member has a suspicious compression ratio")
    return path.parts


def unzip_path(archive: str, output: str | None = None, *,
               workspace: str | os.PathLike) -> dict[str, Any]:
    """Validate and extract a ZIP into a newly created workspace directory."""
    root = _root(workspace)
    archive_path = _contained(root, archive, existing=True)
    if not archive_path.is_file():
        raise ArchiveError("ZIP input must be an existing file")
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ArchiveError("archive exceeds the size limit")
    output_path = _contained(root, output or str(
        Path(archive).with_suffix("")))
    if output_path.exists():
        raise ArchiveError(f"destination already exists: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(
        prefix=".kucatoo-unzip-", dir=output_path.parent))
    entries = 0
    expanded = 0
    actual_expanded = 0
    try:
        with zipfile.ZipFile(archive_path) as source:
            members = source.infolist()
            if len(members) > MAX_ENTRIES:
                raise ArchiveError("archive contains too many entries")
            checked = []
            for info in members:
                parts = _member_parts(info)
                expanded += info.file_size
                if expanded > MAX_EXPANDED_BYTES:
                    raise ArchiveError("archive exceeds the expanded size limit")
                checked.append((info, parts))
            for info, parts in checked:
                if info.is_dir():
                    continue
                target = temporary.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(info) as reader, target.open("xb") as writer:
                    member_actual = 0
                    while chunk := reader.read(1024 * 1024):
                        member_actual += len(chunk)
                        actual_expanded += len(chunk)
                        if (member_actual > MAX_MEMBER_BYTES
                                or actual_expanded > MAX_EXPANDED_BYTES):
                            raise ArchiveError("expanded archive content exceeds limits")
                        writer.write(chunk)
                entries += 1
        temporary.rename(output_path)
    except Exception as exc:
        import shutil
        shutil.rmtree(temporary, ignore_errors=True)
        if isinstance(exc, ArchiveError):
            raise
        raise ArchiveError("could not extract ZIP archive") from exc
    return {"output": str(output_path), "entries": entries,
            "expanded_bytes": expanded}


def _transfer_url(value: str) -> str:
    """Validate a direct, explicitly confirmed HTTP(S) transfer URL.

    Unlike crawler/reference reads, this local CLI feature deliberately allows
    private hosts and URL userinfo. Callers must never log the returned URL.
    """
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        if (parsed.scheme.lower() not in {"http", "https"}
                or not parsed.hostname
                or any(ord(char) < 32 for char in url)):
            raise ArchiveError("transfer URL must use HTTP or HTTPS")
        # Accessing port validates malformed/out-of-range network locations.
        _ = parsed.port
        return url
    except ArchiveError:
        raise
    except ValueError as exc:
        raise ArchiveError("transfer URL is invalid") from exc


def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.cookies.clear()
    return session


def upload_archive(archive: str, url: str, *,
                   workspace: str | os.PathLike) -> dict[str, Any]:
    """PUT an existing workspace ZIP to a confirmed HTTP(S) endpoint."""
    root = _root(workspace)
    archive_path = _contained(root, archive, existing=True)
    if not archive_path.is_file() or archive_path.suffix.lower() != ".zip":
        raise ArchiveError("upload source must be an existing ZIP file")
    size = archive_path.stat().st_size
    if size > MAX_ARCHIVE_BYTES:
        raise ArchiveError("archive exceeds the upload size limit")
    target_url = _transfer_url(url)
    session = _session()
    response = None
    try:
        with archive_path.open("rb") as handle:
            response = session.put(
                target_url, data=handle, headers={
                    "Content-Type": "application/zip",
                    "Content-Length": str(size),
                }, timeout=30, allow_redirects=False)
        status = int(response.status_code)
        if status < 200 or status >= 300:
            raise ArchiveError(f"upload failed with HTTP {status}")
    except ArchiveError:
        raise
    except (requests.RequestException, OSError) as exc:
        raise ArchiveError("archive upload failed") from exc
    finally:
        if response is not None:
            response.close()
    return {"output": str(archive_path), "url": target_url, "bytes": size,
            "status": int(response.status_code)}


def download_archive(url: str, output: str | None = None, *,
                     workspace: str | os.PathLike) -> dict[str, Any]:
    """Download a bounded confirmed HTTP(S) resource into a new workspace ZIP."""
    root = _root(workspace)
    source_url = _transfer_url(url)
    filename = PurePosixPath(urlsplit(source_url).path).name or "download.zip"
    output_path = _new_file(_contained(root, output or filename))
    session = _session()
    response = None
    created = False
    try:
        response = session.get(
            source_url, headers={"Accept": "application/zip"}, timeout=30,
            allow_redirects=False, stream=True)
        status = int(response.status_code)
        if status < 200 or status >= 300:
            raise ArchiveError(f"download failed with HTTP {status}")
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_ARCHIVE_BYTES:
            raise ArchiveError("download exceeds the archive size limit")
        total = 0
        with output_path.open("xb") as handle:
            created = True
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise ArchiveError("download exceeds the archive size limit")
                handle.write(chunk)
    except Exception as exc:
        if created:
            output_path.unlink(missing_ok=True)
        if isinstance(exc, ArchiveError):
            raise
        if isinstance(exc, (requests.RequestException, OSError, ValueError)):
            raise ArchiveError("archive download failed") from exc
        raise
    finally:
        if response is not None:
            response.close()
    return {"output": str(output_path), "url": source_url, "bytes": total,
            "status": status}
