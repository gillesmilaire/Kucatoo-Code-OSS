"""Persistent, per-principal, read-only external reference registry.

The service is deliberately framework independent.  Every content operation
reauthorizes the record; references are never workspace roots and no content
is indexed or fetched in the background.
"""

from __future__ import annotations

import base64
import contextvars
import copy
import io
import ipaddress
import json
import mimetypes
import os
import posixpath
import re
import socket
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib import robotparser
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import filelock
import requests


class ReferenceError(Exception):
    """A reference failure safe to expose through an HTTP API."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


_PRINCIPAL: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "reference_principal", default=None)
_CRAWL_CONSENT: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "reference_crawl_consent", default=None)
_DATA_DIR: Path | None = None
_WRITE_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()

MAX_LIST_ENTRIES = 500
MAX_DEPTH = 8
MAX_FILE_BYTES = 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_SEARCH_FILES = 200
MAX_SEARCH_TOTAL_BYTES = 4 * 1024 * 1024
MAX_SEARCH_RESULTS = 100
MAX_REMOTE_BYTES = 2 * 1024 * 1024
MAX_PDF_PAGES = 40
MAX_PDF_CHARS = 20000
MAX_CRAWL_PAGES = 20
MAX_CRAWL_DEPTH = 3
MAX_CRAWL_CHARS = 100000
MAX_ROBOTS_CHARS = 8000
MAX_REDIRECTS = 5
HTTP_TIMEOUT = 15

_SCOPES = {"any_workspace", "current_workspace", "workspace_group"}
_TYPES = {"local", "web", "github", "catalog"}
_SAFE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_TEXT_TYPES = {
    "application/json", "application/xml", "application/javascript",
    "application/x-yaml", "application/yaml",
}
_GITHUB_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,98})$")
_GITHUB_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_SHA = re.compile(r"^[0-9a-fA-F]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CATALOG_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,119}$")
_CATALOG_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_URL_IN_TEXT = re.compile(r"https://[^\s<>\"'`]+", re.I)
_WINDOWS_PATH_IN_TEXT = re.compile(r"(?<!\w)[A-Za-z]:[\\/][^\s<>\"'`]+")
_POSIX_PATH_IN_TEXT = re.compile(r"(?<![\w:/])/(?:[^\s<>\"'`]+)")

# Folder grants are intentionally narrower than explicit single-file grants.
# Keep common credentials and dependency/cache trees out of every folder
# operation, including direct reads that bypass list/search discovery.
_LOCAL_EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
    ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
})
_LOCAL_EXCLUDED_FILES = frozenset({
    ".env", ".netrc", ".npmrc", ".pypirc", ".dockercfg", "id_rsa", "id_dsa",
    "id_ecdsa", "id_ed25519", "credentials", "credentials.json",
    "secrets.json", "secrets.yaml", "secrets.yml",
})
_LOCAL_EXCLUDED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx")


def set_principal(identity: str | None, is_operator: bool = False):
    """Install the request principal and return a ContextVar reset token."""
    if identity is None:
        return _PRINCIPAL.set(None)
    identity = str(identity).strip()
    if not identity or len(identity) > 256 or any(ord(c) < 32 for c in identity):
        raise ReferenceError("invalid principal identity", 400)
    return _PRINCIPAL.set({"identity": identity, "is_operator": bool(is_operator)})


def clear_principal(token=None) -> None:
    """Clear the principal, or restore the token returned by set_principal."""
    if token is None:
        _PRINCIPAL.set(None)
    else:
        _PRINCIPAL.reset(token)


def set_crawl_consent_handler(handler: Any):
    """Install the human decision callback invoked after robots retrieval."""
    return _CRAWL_CONSENT.set(handler)


def clear_crawl_consent_handler(token=None) -> None:
    if token is None:
        _CRAWL_CONSENT.set(None)
    else:
        _CRAWL_CONSENT.reset(token)


def set_data_dir(path: str | os.PathLike | None) -> None:
    """Set the registry data root; None restores environment-based resolution."""
    global _DATA_DIR
    _DATA_DIR = Path(path).expanduser().resolve() if path is not None else None


def _principal() -> dict[str, Any]:
    principal = _PRINCIPAL.get()
    if not principal or not principal.get("identity"):
        raise ReferenceError("reference service requires an authenticated principal", 401)
    return principal


def current_identity() -> str:
    """Return the authenticated registry identity without exposing role state."""
    return str(_principal()["identity"])


def require_local_operator() -> None:
    """Reauthorize operator-only discovery of server-local filesystem roots."""
    if not _principal()["is_operator"]:
        raise ReferenceError("local references require operator access", 403)


def _data_dir() -> Path:
    if _DATA_DIR is not None:
        return _DATA_DIR
    return Path(os.environ.get("DATA_DIR") or os.environ.get("HARNESS_DATA_DIR")
                or (Path.cwd() / "data")).expanduser().resolve()


def _identity_filename(identity: str) -> str:
    # Preserve ordinary Clerk/operator filenames while making separators and
    # traversal sequences harmless for arbitrary external identity providers.
    return quote(identity, safe="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.@-")


def _paths(identity: str) -> tuple[Path, Path]:
    root = _data_dir() / "references"
    stem = _identity_filename(identity)
    return root / (stem + ".json"), root / (stem + ".lock")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_record(record: Any) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise ReferenceError("reference registry is corrupt", 500)
    required = {"id", "name", "type", "enabled", "scope", "workspace_path",
                "workspace_group", "source", "created_at", "updated_at", "read_only"}
    if not required.issubset(record) or record.get("read_only") is not True:
        raise ReferenceError("reference registry is corrupt", 500)
    if record["type"] not in _TYPES or record["scope"] not in _SCOPES:
        raise ReferenceError("reference registry is corrupt", 500)
    if not isinstance(record["source"], dict) or not isinstance(record["enabled"], bool):
        raise ReferenceError("reference registry is corrupt", 500)
    return record


def _load_unlocked(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        records = raw["records"] if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            raise ValueError("records is not a list")
        return [_validate_record(record) for record in records]
    except ReferenceError:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as exc:
        raise ReferenceError("reference registry is corrupt or unreadable", 500) from exc


def _save_unlocked(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "records": records}, ensure_ascii=False,
                         indent=2, sort_keys=True) + "\n"
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent,
        prefix=path.name + ".", suffix="." + uuid.uuid4().hex + ".tmp", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise ReferenceError("could not persist reference registry", 500) from exc
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _registry_lock(identity: str):
    path, lock_path = _paths(identity)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCKS_GUARD:
        local = _WRITE_LOCKS.setdefault(str(lock_path), threading.Lock())
    return path, local, filelock.FileLock(str(lock_path), timeout=10)


def _load_records() -> tuple[list[dict[str, Any]], Path, Any]:
    identity = _principal()["identity"]
    path, local, lock = _registry_lock(identity)
    return _load_unlocked(path), path, (local, lock)


def _find_record(reference_id: str) -> dict[str, Any]:
    records = _load_unlocked(_paths(_principal()["identity"])[0])
    for record in records:
        if record["id"] == reference_id:
            return record
    raise ReferenceError("reference not found", 404)


def _canonical_catalog_source(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {
            "catalog", "catalog_id", "version", "sha256"}:
        raise ReferenceError(
            "catalog source requires exactly catalog, catalog_id, version, and sha256", 400)
    source = {key: str(value.get(key) or "").strip() for key in (
        "catalog", "catalog_id", "version", "sha256")}
    source["sha256"] = source["sha256"].lower()
    if (source["catalog"] not in {"production_runbook", "incident_learning"}
            or not _CATALOG_ID.fullmatch(source["catalog_id"])
            or not _CATALOG_VERSION.fullmatch(source["version"])
            or not _SHA256.fullmatch(source["sha256"])):
        raise ReferenceError("catalog source identifiers or digest are invalid", 400)
    return source


def _catalog_content(record: dict[str, Any], *, reviewed_only: bool = False) -> dict[str, Any]:
    """Resolve only an active exact digest; catalog records never become paths/URLs."""
    source = _canonical_catalog_source(record.get("source"))
    if reviewed_only and source["catalog"] != "production_runbook":
        raise ReferenceError("production tools require a reviewed runbook catalog reference", 403)
    try:
        if source["catalog"] == "production_runbook":
            from model_harness.web.production_knowledge import RunbookCatalog

            materialized = RunbookCatalog().active(
                source["catalog_id"], source["version"], source["sha256"])
            if materialized is None:
                raise ReferenceError(
                    "catalog reference is withdrawn, unreviewed, or has a digest mismatch", 403)
            return materialized

        if reviewed_only:
            raise ReferenceError("learning exports are not reviewed production runbooks", 403)
        from model_harness.web.production_knowledge import IncidentLearningStore

        materialized = IncidentLearningStore().get_export(
            source["catalog_id"], reference_principal=current_identity(),
            sha256=source["sha256"])
        if materialized is None:
            raise ReferenceError("incident learning reference is unavailable", 403)
        # The export digest covers canonical JSON, so return those exact bytes as text.
        return {
            **materialized,
            "content": json.dumps(materialized["content"], ensure_ascii=False,
                                  sort_keys=True, separators=(",", ":")),
            "metadata": {"title": "Incident learning"},
            "reviewer": None, "reviewed_at": materialized["created_at"],
            "review_note": "", "proof_ids": [], "active": True,
        }
    except ReferenceError:
        raise
    except Exception as exc:
        from model_harness.web.production_knowledge import KnowledgeError

        if isinstance(exc, KnowledgeError):
            raise ReferenceError(exc.message, exc.status) from exc
        raise


def require_catalog_record(reference_id: str, *, reviewed_only: bool = False) -> dict[str, Any]:
    """Authorize a catalog-only tool call and return its immutable public projection."""
    record = _find_record(reference_id)
    if record.get("type") != "catalog":
        raise ReferenceError("only catalog references are allowed for this tool", 403)
    materialized = _catalog_content(record, reviewed_only=reviewed_only)
    projected = copy.deepcopy(record)
    projected.update({
        "reviewer": materialized.get("reviewer"),
        "reviewed_at": materialized.get("reviewed_at"),
        "review_note": materialized.get("review_note", ""),
        "proof_ids": copy.deepcopy(materialized.get("proof_ids") or []),
    })
    return projected


def catalog_projection(reference_id: str, *, reviewed_only: bool = False) -> dict[str, Any]:
    record = require_catalog_record(reference_id, reviewed_only=reviewed_only)
    return {
        "reference_id": record["id"], **copy.deepcopy(record["source"]),
        "reviewer": record.get("reviewer"), "reviewed_at": record.get("reviewed_at"),
        "review_note": record.get("review_note", ""),
        "proof_ids": copy.deepcopy(record.get("proof_ids") or []),
    }


def _active_workspace(active_workspace: str | os.PathLike | None) -> Path | None:
    if active_workspace is None:
        try:
            from model_harness.tools.ported import common
            active_workspace = common.get_workspace_root()
        except (ImportError, OSError):
            return None
    try:
        path = Path(active_workspace).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError):
        return None
    return path if path.is_dir() else None


def _category_for_workspace(workspace: Path | None) -> str:
    if workspace is None:
        return ""
    try:
        from model_harness.core import projects
        entries = [*projects.native_projects(), *projects.load_projects()]
    except (ImportError, OSError):
        return ""
    for entry in entries:
        try:
            if Path(entry.get("path", "")).expanduser().resolve() == workspace:
                return str(entry.get("category") or "").strip()
        except (OSError, RuntimeError):
            continue
    return ""


def _contained(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _scope_applies(record: dict[str, Any], workspace: Path | None,
                   workspace_group: str | None = None) -> bool:
    scope = record["scope"]
    if scope == "any_workspace":
        return True
    if workspace is None:
        return False
    if scope == "current_workspace":
        try:
            return Path(record["workspace_path"]).resolve() == workspace
        except (OSError, TypeError):
            return False
    group = workspace_group if workspace_group is not None else _category_for_workspace(workspace)
    return bool(group and record.get("workspace_group")
                and group.casefold() == str(record["workspace_group"]).casefold())


def _availability(record: dict[str, Any], workspace: Path | None,
                  workspace_group: str | None = None) -> tuple[bool, str, str]:
    if record["type"] == "catalog":
        try:
            _catalog_content(record)
        except ReferenceError:
            return False, "reference", "catalog_unavailable"
    if record["type"] == "local" and not _principal()["is_operator"]:
        return False, "reference", "operator_required"
    if record["type"] == "local" and workspace is not None:
        try:
            root = Path(record["source"]["path"]).resolve(strict=True)
            if _contained(workspace, root):
                return True, "active", "active_workspace"
        except (OSError, KeyError, RuntimeError):
            pass
    if not record["enabled"]:
        return False, "reference", "disabled"
    if not _scope_applies(record, workspace, workspace_group):
        return False, "reference", "outside_workspace_scope"
    return True, "reference", "read_only"


def _authorize(record: dict[str, Any], active_workspace=None,
               workspace_group: str | None = None) -> Path | None:
    workspace = _active_workspace(active_workspace)
    if record["type"] == "catalog":
        # Preserve the specific withdrawal/digest refusal instead of collapsing it
        # into generic workspace availability.
        _catalog_content(record)
    available, _, reason = _availability(record, workspace, workspace_group)
    if not available:
        if reason == "operator_required":
            raise ReferenceError("local references require operator access", 403)
        if reason == "disabled":
            raise ReferenceError("reference is disabled", 403)
        if reason == "catalog_unavailable":
            raise ReferenceError("catalog reference is unavailable", 403)
        raise ReferenceError("reference is outside the active workspace scope", 403)
    return workspace


def list_records(active_workspace=None, workspace_group: str | None = None
                 ) -> list[dict[str, Any]]:
    """Return only this principal's records, with dynamic availability."""
    workspace = _active_workspace(active_workspace)
    result = []
    for stored in _load_unlocked(_paths(_principal()["identity"])[0]):
        record = copy.deepcopy(stored)
        available, role, reason = _availability(record, workspace, workspace_group)
        record.update({"available": available, "role": role, "reason": reason,
                       "read_only": True})
        result.append(record)
    return result


def _name(value: Any) -> str:
    name = str(value or "").strip()
    if not name or len(name) > 120 or any(ord(c) < 32 for c in name):
        raise ReferenceError("reference name must contain 1-120 printable characters", 400)
    return name


def _canonical_dir(value: Any, label: str) -> Path:
    if not value:
        raise ReferenceError(label + " is required", 400)
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ReferenceError(label + " must be an existing directory", 400) from exc
    if not path.is_dir():
        raise ReferenceError(label + " must be an existing directory", 400)
    return path


def _canonical_local_source(value: Any) -> dict[str, Any]:
    """Accept one file or a directory; files retain a fixed, isolated target."""
    if not value:
        raise ReferenceError("local reference is required", 400)
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ReferenceError(
            "local reference must be an existing file or directory", 400) from exc
    if path.is_dir():
        if _local_path_excluded(path):
            raise ReferenceError("local folder root is excluded from folder access", 403)
        return {"path": str(path)}
    if path.is_file():
        return {
            "path": str(path),
            "root": str(path.parent),
            "entry_type": "file",
        }
    raise ReferenceError("local reference must be an existing file or directory", 400)


def _parse_web_url(value: Any) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        port = parsed.port
    except ValueError as exc:
        raise ReferenceError("invalid web reference URL", 400) from exc
    if (parsed.scheme.lower() != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ReferenceError("web reference must be an HTTPS origin and path without credentials", 400)
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if not ip.is_global:
            raise ReferenceError("web reference host must be public", 403)
    except ValueError:
        if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
            raise ReferenceError("web reference host must be public", 403)
    path = parsed.path or "/"
    decoded = unquote(path)
    if "\\" in decoded or any(part in (".", "..") for part in decoded.split("/")):
        raise ReferenceError("web reference path is not canonical", 400)
    trailing = path.endswith("/")
    path = posixpath.normpath(path)
    if trailing and not path.endswith("/"):
        path += "/"
    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = "[" + host + "]"
    if port is not None and port != 443:
        netloc += ":" + str(port)
    return urlunsplit(("https", netloc, path, "", ""))


def _parse_github_source(source: Any, explicit_ref: Any = None) -> dict[str, str]:
    if isinstance(source, str):
        raw = source.strip()
        match = re.fullmatch(r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?", raw,
                             re.I)
        if match:
            owner, repo = match.groups()
        elif re.fullmatch(r"[^/\s]+/[^/\s]+", raw):
            owner, repo = raw.split("/", 1)
        else:
            raise ReferenceError("GitHub source must be public owner/repo", 400)
        ref = explicit_ref
    elif isinstance(source, dict):
        owner = source.get("owner")
        repo = source.get("repo")
        ref = source.get("ref", explicit_ref)
        if not owner or not repo and source.get("url"):
            return _parse_github_source(str(source["url"]), ref)
    else:
        raise ReferenceError("invalid GitHub source", 400)
    repo = str(repo or "")
    if repo.endswith(".git"):
        repo = repo[:-4]
    if (not _GITHUB_NAME.fullmatch(str(owner or ""))
            or not _GITHUB_REPO.fullmatch(repo)
            or repo in {".", ".."} or not str(ref or "").strip()
            or any(ord(c) < 32 for c in str(ref))):
        raise ReferenceError("GitHub owner/repo and an explicit ref are required", 400)
    return {"owner": str(owner), "repo": repo, "ref": str(ref).strip()}


def add_record(name: str | dict[str, Any], reference_type: str | None = None,
               source: Any = None, *, scope: str = "any_workspace",
               active_workspace=None, workspace_group: str | None = None,
               ref: str | None = None, **fields) -> dict[str, Any]:
    """Validate and persist a new immutable-source reference."""
    principal = _principal()
    if isinstance(name, dict):
        data = dict(name)
        name = data.pop("name", "")
        reference_type = data.pop("type", data.pop("reference_type", reference_type))
        source = data.pop("source", source)
        scope = data.pop("scope", scope)
        active_workspace = data.pop("active_workspace", active_workspace)
        workspace_group = data.pop("workspace_group", workspace_group)
        ref = data.pop("ref", ref)
        fields = {**data, **fields}
    reference_type = fields.pop("type", reference_type)
    if reference_type not in _TYPES:
        raise ReferenceError("reference type must be local, web, github, or catalog", 400)
    if scope not in _SCOPES:
        raise ReferenceError("invalid reference scope", 400)
    if "enabled" in fields or "read_only" in fields or "id" in fields:
        raise ReferenceError("id, enabled, and read_only are service controlled", 400)

    workspace = _active_workspace(active_workspace)
    bound_path = None
    bound_group = None
    if scope == "current_workspace":
        bound_path = str(_canonical_dir(workspace, "active workspace"))
    elif scope == "workspace_group":
        category = _category_for_workspace(workspace)
        bound_group = str(workspace_group or category or "").strip()
        if not bound_group or (category and bound_group.casefold() != category.casefold()):
            raise ReferenceError("workspace group must be the active registered project's category", 400)
        bound_path = str(workspace) if workspace is not None else None

    catalog_materialized = None
    if reference_type == "catalog":
        normalized_source = _canonical_catalog_source(source)
        catalog_materialized = _catalog_content({"source": normalized_source})
    elif reference_type == "local":
        if not principal["is_operator"]:
            raise ReferenceError("only an operator may grant a local reference", 403)
        raw_path = source.get("path") if isinstance(source, dict) else source
        normalized_source = _canonical_local_source(raw_path)
    elif reference_type == "web":
        raw_url = source.get("url") if isinstance(source, dict) else source
        normalized_source = {"url": _parse_web_url(raw_url)}
    else:
        normalized_source = _parse_github_source(source, ref)
        commit = _github_json(normalized_source,
                              "/commits/" + quote(normalized_source["ref"], safe=""))
        sha = str(commit.get("sha") or "") if isinstance(commit, dict) else ""
        if not _SHA.fullmatch(sha):
            raise ReferenceError("GitHub did not return a full commit id", 502)
        normalized_source["commit"] = sha.lower()

    timestamp = _now()
    record = {
        "id": uuid.uuid4().hex,
        "name": _name(name),
        "type": reference_type,
        "enabled": True,
        "scope": scope,
        "workspace_path": bound_path,
        "workspace_group": bound_group,
        "source": normalized_source,
        "created_at": timestamp,
        "updated_at": timestamp,
        "read_only": True,
    }
    if catalog_materialized is not None:
        record.update({
            "reviewer": catalog_materialized.get("reviewer"),
            "reviewed_at": catalog_materialized.get("reviewed_at"),
            "review_note": catalog_materialized.get("review_note", ""),
            "proof_ids": copy.deepcopy(catalog_materialized.get("proof_ids") or []),
        })
    path, local, lock = _registry_lock(principal["identity"])
    try:
        with local:
            with lock:
                records = _load_unlocked(path)
                records.append(record)
                _save_unlocked(path, records)
    except filelock.Timeout as exc:
        raise ReferenceError("timed out locking reference registry", 503) from exc
    return copy.deepcopy(record)


def add_catalog_record(catalog_id: str, version: str, sha256: str, *,
                       catalog: str = "production_runbook", name: str | None = None,
                       scope: str = "any_workspace", active_workspace=None,
                       workspace_group: str | None = None) -> dict[str, Any]:
    """Pin an exact active catalog digest; callers cannot supply review metadata."""
    source = _canonical_catalog_source({
        "catalog": catalog, "catalog_id": catalog_id,
        "version": version, "sha256": sha256,
    })
    materialized = _catalog_content({"source": source})
    title = name or (materialized.get("metadata") or {}).get("title") or catalog_id
    return add_record(
        title, "catalog", source, scope=scope, active_workspace=active_workspace,
        workspace_group=workspace_group)


def set_enabled(reference_id: str, enabled: bool) -> dict[str, Any]:
    """The only supported record patch; sources and scopes are immutable."""
    if not isinstance(enabled, bool):
        raise ReferenceError("enabled must be boolean", 400)
    identity = _principal()["identity"]
    path, local, lock = _registry_lock(identity)
    try:
        with local:
            with lock:
                records = _load_unlocked(path)
                for record in records:
                    if record["id"] == reference_id:
                        record["enabled"] = enabled
                        record["updated_at"] = _now()
                        _save_unlocked(path, records)
                        return copy.deepcopy(record)
    except filelock.Timeout as exc:
        raise ReferenceError("timed out locking reference registry", 503) from exc
    raise ReferenceError("reference not found", 404)


def remove_record(reference_id: str) -> dict[str, Any]:
    identity = _principal()["identity"]
    path, local, lock = _registry_lock(identity)
    try:
        with local:
            with lock:
                records = _load_unlocked(path)
                kept = [record for record in records if record["id"] != reference_id]
                if len(kept) == len(records):
                    raise ReferenceError("reference not found", 404)
                _save_unlocked(path, kept)
    except filelock.Timeout as exc:
        raise ReferenceError("timed out locking reference registry", 503) from exc
    return {"ok": True, "id": reference_id}


def _relative_path(value: Any) -> str:
    raw = str(value or "").replace("\\", "/")
    if not raw or raw == ".":
        return ""
    pure = PurePosixPath(raw)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
        raise ReferenceError("path must be relative and cannot traverse", 403)
    return pure.as_posix()


def _local_path_excluded(relative: Path | str) -> bool:
    """Return whether a folder-relative path contains a protected component."""
    parts = PurePosixPath(str(relative).replace("\\", "/")).parts
    for part in parts:
        name = part.casefold()
        if (name in _LOCAL_EXCLUDED_DIRS or name in _LOCAL_EXCLUDED_FILES
                or name.startswith(".env.") or name.endswith(_LOCAL_EXCLUDED_SUFFIXES)):
            return True
    return False


def _local_target(record: dict[str, Any], value: Any, active_workspace=None,
                  expect_dir: bool = False) -> tuple[Path, Path, Path | None]:
    workspace = _active_workspace(active_workspace)
    require_local_operator()
    source = record["source"]
    file_source = source.get("entry_type") == "file"
    raw = str(value or "")
    try:
        fixed_file = None
        if file_source:
            fixed_file = Path(source.get("path")).expanduser().resolve(strict=True)
            if not fixed_file.is_file():
                raise ReferenceError("registered reference file is unavailable", 404)
            root = fixed_file.parent
        else:
            root = _canonical_dir(source.get("path"), "local reference")
        candidate = Path(raw).expanduser() if raw else (fixed_file or root)
        if not candidate.is_absolute():
            candidate = root / _relative_path(raw)
        resolved = candidate.resolve(strict=True)
    except ReferenceError:
        raise
    except (OSError, RuntimeError, TypeError) as exc:
        raise ReferenceError("reference path does not exist", 404) from exc
    if file_source:
        if resolved != fixed_file:
            raise ReferenceError("reference path is outside its registered file", 403)
    elif _local_path_excluded(root):
        raise ReferenceError("local folder root is excluded from folder access", 403)
    elif not _contained(root, resolved):
        raise ReferenceError("reference path escapes its canonical root", 403)
    elif _local_path_excluded(resolved.relative_to(root)):
        raise ReferenceError("reference path is excluded from folder access", 403)
    active_target = workspace is not None and _contained(workspace, resolved)
    if not active_target:
        if not record["enabled"]:
            raise ReferenceError("reference is disabled", 403)
        if not _scope_applies(record, workspace):
            raise ReferenceError("reference is outside the active workspace scope", 403)
    if expect_dir and not resolved.is_dir():
        raise ReferenceError("reference path is not a directory", 400)
    return root, resolved, workspace


def resolve_directory_access(reference_id: Any, path: Any = "", *,
                             active_workspace=None) -> dict[str, str]:
    """Authorize a local folder grant and return only its agent manifest metadata."""
    record = _find_record(str(reference_id or ""))
    if record["type"] != "local" or record["source"].get("entry_type") == "file":
        raise ReferenceError("directory access requires a local folder reference", 400)
    root, target, _ = _local_target(record, path, active_workspace, expect_dir=True)
    relative = target.relative_to(root).as_posix()
    return {
        "reference_id": record["id"],
        "name": record["name"],
        "path": "" if relative == "." else relative,
        "root": str(root),
    }


def _read_file(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    try:
        if path.stat().st_size > limit:
            raise ReferenceError("reference content exceeds the size limit", 413)
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except ReferenceError:
        raise
    except OSError as exc:
        raise ReferenceError("could not read reference content", 404) from exc
    if len(data) > limit:
        raise ReferenceError("reference content exceeds the size limit", 413)
    return data


def _pdf_text(data: bytes) -> str:
    """Extract bounded text without materializing an untrusted PDF on disk."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ReferenceError("PDF reading requires pypdf", 415) from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ReferenceError("encrypted PDF requires a password", 415)
        parts = []
        truncated = len(reader.pages) > MAX_PDF_PAGES
        for page in reader.pages[:MAX_PDF_PAGES]:
            text = page.extract_text() or ""
            remaining = MAX_PDF_CHARS - sum(len(part) for part in parts)
            if remaining <= 0:
                truncated = True
                break
            if len(text) > remaining:
                text = text[:remaining]
                truncated = True
            parts.append(text)
            if truncated:
                break
        content = "\n\n".join(parts)
        if len(content) > MAX_PDF_CHARS:
            content = content[:MAX_PDF_CHARS]
            truncated = True
    except ReferenceError:
        raise
    except Exception as exc:
        raise ReferenceError("could not extract PDF text", 415) from exc
    if truncated:
        content = content.rstrip() + "\n\n[PDF truncated: extraction limit reached]"
    return content


def _text(data: bytes) -> str:
    if data.startswith(b"%PDF-"):
        return _pdf_text(data)
    if b"\x00" in data:
        raise ReferenceError("binary content is not readable as text", 415)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReferenceError("reference content is not UTF-8 text", 415) from exc


def list_content(reference_id: str, path: str = "", *, active_workspace=None,
                 max_entries: int = MAX_LIST_ENTRIES) -> dict[str, Any]:
    record = _find_record(reference_id)
    cap = min(max(1, int(max_entries)), MAX_LIST_ENTRIES)
    if record["type"] == "local":
        is_file = record["source"].get("entry_type") == "file"
        root, target, _ = _local_target(
            record, path, active_workspace, expect_dir=not is_file)
        if is_file:
            entry = {
                "name": target.name, "path": target.name, "type": "file",
                "size": target.stat().st_size,
            }
            return {"ok": True, "entries": [entry], "reference": copy.deepcopy(record)}
        entries = []
        excluded = 0
        try:
            children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
            for child in children:
                resolved = child.resolve(strict=True)
                if not _contained(root, resolved):
                    raise ReferenceError("symlink entry escapes the reference root", 403)
                relative = resolved.relative_to(root)
                if _local_path_excluded(relative):
                    excluded += 1
                    continue
                entries.append({
                    "name": child.name,
                    "path": relative.as_posix(),
                    "type": "directory" if resolved.is_dir() else "file",
                    "size": resolved.stat().st_size if resolved.is_file() else None,
                })
                if len(entries) >= cap:
                    break
        except ReferenceError:
            raise
        except OSError as exc:
            raise ReferenceError("could not list reference content", 404) from exc
        return {"ok": True, "entries": entries, "excluded": excluded,
                "reference": copy.deepcopy(record)}
    _authorize(record, active_workspace)
    if record["type"] == "catalog":
        if path:
            raise ReferenceError("catalog references contain one text document", 400)
        materialized = _catalog_content(record)
        document_path = record["source"]["catalog_id"] + ".md"
        return {"ok": True, "entries": [{
            "name": record["name"], "path": document_path, "type": "document",
            "size": len(materialized["content"].encode("utf-8")),
        }], "reference": copy.deepcopy(record)}
    if record["type"] == "web":
        if path:
            raise ReferenceError("web references do not have directory listings", 400)
        url = record["source"]["url"]
        return {"ok": True, "entries": [{"name": record["name"], "path": url,
                                         "type": "document", "url": url}],
                "reference": copy.deepcopy(record)}
    tree = _github_tree(record)
    prefix = _relative_path(path)
    prefix_with_slash = prefix + "/" if prefix else ""
    children: dict[str, dict[str, Any]] = {}
    for item in tree:
        item_path = item["path"]
        if prefix and not item_path.startswith(prefix_with_slash):
            continue
        remainder = item_path[len(prefix_with_slash):]
        if not remainder:
            continue
        first, separator, _ = remainder.partition("/")
        child_path = prefix_with_slash + first
        if separator:
            children[child_path] = {"name": first, "path": child_path,
                                    "type": "directory", "size": None}
        elif item["type"] == "blob":
            children[child_path] = {"name": first, "path": child_path,
                                    "type": "file", "size": item.get("size")}
    entries = sorted(children.values(), key=lambda e: (e["type"] != "directory", e["name"].casefold()))
    return {"ok": True, "entries": entries[:cap], "reference": copy.deepcopy(record)}


def _github_api_url(record: dict[str, Any], suffix: str) -> str:
    source = record["source"]
    return "https://api.github.com/repos/{}/{}".format(
        quote(source["owner"], safe=""), quote(source["repo"], safe="")) + suffix


def _response_bytes(response: Any, limit: int) -> bytes:
    status = int(getattr(response, "status_code", 200))
    if status == 404:
        raise ReferenceError("remote reference content not found", 404)
    if status == 403:
        raise ReferenceError("remote reference denied access", 403)
    if status < 200 or status >= 300:
        raise ReferenceError("remote reference request failed", 502)
    length = getattr(response, "headers", {}).get("Content-Length")
    if length:
        try:
            if int(length) > limit:
                raise ReferenceError("remote reference content exceeds the size limit", 413)
        except ValueError:
            raise ReferenceError("invalid remote content length", 502)
    chunks = []
    total = 0
    try:
        iterator = response.iter_content(chunk_size=65536)
        for chunk in iterator:
            if not chunk:
                continue
            total += len(chunk)
            if total > limit:
                raise ReferenceError("remote reference content exceeds the size limit", 413)
            chunks.append(bytes(chunk))
    except ReferenceError:
        raise
    except requests.RequestException as exc:
        raise ReferenceError("remote reference read failed", 502) from exc
    return b"".join(chunks)


def _session_get(url: str, accept: str) -> Any:
    session = requests.Session()
    session.trust_env = False  # no ambient proxy settings or proxy credentials
    session.cookies.clear()
    try:
        return session.get(url, headers={"Accept": accept, "User-Agent": "Kucatoo-References/1"},
                           timeout=HTTP_TIMEOUT, allow_redirects=False, stream=True)
    except requests.RequestException as exc:
        raise ReferenceError("remote reference request failed", 502) from exc


def _github_json(source: dict[str, Any], suffix: str) -> Any:
    url = _github_api_url({"source": source}, suffix)
    response = _session_get(url, "application/vnd.github+json")
    try:
        data = _response_bytes(response, MAX_REMOTE_BYTES)
    finally:
        response.close()
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise ReferenceError("GitHub returned invalid JSON", 502) from exc


def _github_tree(record: dict[str, Any]) -> list[dict[str, Any]]:
    tree = _github_json(record["source"],
                        "/git/trees/" + record["source"]["commit"] + "?recursive=1")
    if not isinstance(tree, dict) or tree.get("truncated") is not False:
        raise ReferenceError("GitHub tree is truncated or invalid", 413)
    entries = tree.get("tree")
    if not isinstance(entries, list) or len(entries) > 20000:
        raise ReferenceError("GitHub tree is invalid or too large", 413)
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ReferenceError("GitHub tree contains an invalid entry", 502)
        _relative_path(item["path"])
        if item.get("mode") == "120000" or item.get("type") == "commit":
            raise ReferenceError("GitHub symlinks and submodules are not readable", 415)
        if item.get("type") not in {"blob", "tree"}:
            raise ReferenceError("GitHub tree contains an unsupported entry", 415)
    return entries


def _github_blob(record: dict[str, Any], path: str) -> tuple[bytes, str]:
    wanted = _relative_path(path)
    matches = [item for item in _github_tree(record)
               if item["type"] == "blob" and item["path"] == wanted]
    if len(matches) != 1:
        raise ReferenceError("GitHub reference path is not a file", 404)
    item = matches[0]
    if int(item.get("size") or 0) > MAX_FILE_BYTES:
        raise ReferenceError("reference content exceeds the size limit", 413)
    sha = str(item.get("sha") or "")
    if not _SHA.fullmatch(sha):
        raise ReferenceError("GitHub blob id is invalid", 502)
    blob = _github_json(record["source"], "/git/blobs/" + sha)
    if not isinstance(blob, dict) or blob.get("encoding") != "base64":
        raise ReferenceError("GitHub blob is not base64 content", 502)
    if int(blob.get("size") or 0) > MAX_FILE_BYTES:
        raise ReferenceError("reference content exceeds the size limit", 413)
    try:
        encoded = "".join(str(blob.get("content", "")).split())
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ReferenceError("GitHub blob content is invalid", 502) from exc
    if len(data) > MAX_FILE_BYTES:
        raise ReferenceError("reference content exceeds the size limit", 413)
    return data, wanted


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in {"script", "style", "noscript", "template", "svg"}:
            self.hidden += 1
        elif not self.hidden and tag.lower() in {"p", "div", "br", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in {"script", "style", "noscript", "template", "svg"} and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag.lower() in {"p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _html_text(data: bytes, charset: str = "utf-8") -> str:
    try:
        parser = _TextExtractor()
        parser.feed(data.decode(charset or "utf-8", errors="replace"))
        parser.close()
    except (LookupError, ValueError) as exc:
        raise ReferenceError("could not extract web document text", 415) from exc
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)


def _public_host(host: str, port: int) -> None:
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ReferenceError("web destination must be public", 403)
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ReferenceError("web destination could not be resolved safely", 403) from exc
    if not addresses:
        raise ReferenceError("web destination could not be resolved safely", 403)
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address[4][0])
        except (ValueError, IndexError) as exc:
            raise ReferenceError("web destination address is invalid", 403) from exc
        if not ip.is_global:
            raise ReferenceError("web destination resolves to a non-public address", 403)


def _web_url_allowed(record: dict[str, Any], url: str, resolve: bool = True) -> str:
    normalized = _parse_web_url(url)
    base = urlsplit(record["source"]["url"])
    target = urlsplit(normalized)
    if (target.scheme, target.hostname, target.port or 443) != (
            base.scheme, base.hostname, base.port or 443):
        raise ReferenceError("web URL is outside the reference origin", 403)
    prefix = base.path
    path = target.path
    if not path.startswith(prefix) or (not prefix.endswith("/") and len(path) > len(prefix)
                                       and path[len(prefix)] != "/"):
        raise ReferenceError("web URL is outside the reference path prefix", 403)
    if resolve:
        _public_host(target.hostname, target.port or 443)
    return normalized


def _web_fetch(record: dict[str, Any], url: str, *, image: bool = False) -> tuple[bytes, str, str]:
    current = _web_url_allowed(record, url)
    accept = ("image/png,image/jpeg,image/gif,image/webp" if image else
              "text/html,text/plain,application/json,text/markdown,application/pdf")
    for _ in range(MAX_REDIRECTS + 1):
        response = _session_get(current, accept)
        try:
            status = int(getattr(response, "status_code", 200))
            if status in {301, 302, 303, 307, 308}:
                location = getattr(response, "headers", {}).get("Location")
                if not location:
                    raise ReferenceError("web redirect has no destination", 502)
                current = _web_url_allowed(record, urljoin(current, location))
                continue
            limit = MAX_IMAGE_BYTES if image else MAX_FILE_BYTES
            data = _response_bytes(response, limit)
            content_type = getattr(response, "headers", {}).get("Content-Type", "").split(";", 1)[0].strip().lower()
            if image:
                if content_type not in _SAFE_IMAGE_TYPES:
                    raise ReferenceError("web content is not a safe supported image", 415)
            elif not (content_type.startswith("text/") or content_type in _TEXT_TYPES
                      or content_type in {"text/html", "application/pdf"}):
                raise ReferenceError("web content is not readable text", 415)
            return data, content_type, current
        finally:
            response.close()
    raise ReferenceError("too many web redirects", 502)


class _CrawlLinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        href = next((value for key, value in attrs if key.lower() == "href"), None)
        if href:
            self.links.append(href)


def _crawl_links(record: dict[str, Any], data: bytes, base_url: str) -> list[str]:
    parser = _CrawlLinkParser()
    parser.feed(data.decode("utf-8", errors="replace"))
    parser.close()
    links = []
    for href in parser.links:
        try:
            absolute = urljoin(base_url, href.strip())
            parsed = urlsplit(absolute)
            if parsed.query:
                continue
            absolute = urlunsplit((
                parsed.scheme, parsed.netloc, parsed.path, "", ""))
            links.append(_web_url_allowed(record, absolute, resolve=False))
        except (ReferenceError, ValueError):
            continue
    return links


def _crawl_robots(record: dict[str, Any], start_url: str) -> dict[str, Any]:
    """Fetch only the origin's robots resource before any crawl target."""
    base = urlsplit(record["source"]["url"])
    origin = urlunsplit((base.scheme, base.netloc, "/", "", ""))
    robots_url = urljoin(origin, "robots.txt")
    result = {
        "url": robots_url, "allowed": None, "content": "", "error": None,
    }
    try:
        # A root-scoped temporary grant keeps robots at the canonical origin
        # even when the reference itself is restricted to a nested path.
        data, media_type, source = _web_fetch(
            {"source": {"url": origin}}, robots_url)
        text = _html_text(data) if media_type == "text/html" else _text(data)
        result["source"] = source
        result["content"] = text[:MAX_ROBOTS_CHARS]
        if len(text) > MAX_ROBOTS_CHARS:
            result["truncated"] = True
        parser = robotparser.RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(text.splitlines())
        result["allowed"] = parser.can_fetch("Kucatoo-Code/1.0", start_url)
    except ReferenceError as exc:
        result["error"] = exc.message
    return result


def crawl_content(reference_id: str, *, active_workspace=None,
                  max_pages: int = 10, max_depth: int = 2) -> dict[str, Any]:
    """Crawl a web reference only after robots review and explicit consent."""
    record = _find_record(reference_id)
    if record["type"] != "web":
        raise ReferenceError("website crawling requires a web reference", 400)
    _authorize(record, active_workspace)
    start_url = record["source"]["url"]
    robots = _crawl_robots(record, start_url)
    consent = _CRAWL_CONSENT.get()
    if consent is None:
        raise ReferenceError(
            "robots.txt was checked; human consent is required before crawling", 403)
    try:
        approved = bool(consent({
            "reference_id": record["id"], "name": record["name"],
            "url": start_url, "robots": robots,
        }))
    except Exception as exc:
        raise ReferenceError("crawl consent failed; no pages were fetched", 403) from exc
    if not approved:
        raise ReferenceError("crawl declined after robots.txt review", 403)

    page_cap = min(max(1, int(max_pages)), MAX_CRAWL_PAGES)
    depth_cap = min(max(0, int(max_depth)), MAX_CRAWL_DEPTH)
    queue = [(start_url, 0)]
    seen = {start_url}
    pages = []
    total_chars = 0
    truncated = False
    while queue and len(pages) < page_cap and total_chars < MAX_CRAWL_CHARS:
        url, depth = queue.pop(0)
        try:
            data, media_type, source = _web_fetch(record, url)
            content = _html_text(data) if media_type == "text/html" else _text(data)
        except ReferenceError as exc:
            pages.append({"url": url, "depth": depth, "error": exc.message})
            continue
        remaining = MAX_CRAWL_CHARS - total_chars
        if len(content) > remaining:
            content = content[:remaining]
            truncated = True
        total_chars += len(content)
        pages.append({
            "url": source, "depth": depth, "content": content,
        })
        if depth >= depth_cap or media_type != "text/html":
            continue
        for link in _crawl_links(record, data, source):
            if link not in seen:
                seen.add(link)
                queue.append((link, depth + 1))
    truncated = truncated or bool(queue)
    return {
        "ok": True, "reference_id": record["id"], "robots": robots,
        "pages": pages, "truncated": truncated,
    }


def read_content(reference_id: str, path: str | None = None, *, url: str | None = None,
                 active_workspace=None) -> dict[str, Any]:
    record = _find_record(reference_id)
    if record["type"] == "catalog":
        if url is not None:
            raise ReferenceError("catalog references do not accept URLs", 400)
        document_path = record["source"]["catalog_id"] + ".md"
        if path not in (None, "", document_path):
            raise ReferenceError("catalog references contain one text document", 400)
        _authorize(record, active_workspace)
        content = _catalog_content(record)["content"]
        source = "catalog:{catalog}/{catalog_id}@{version}#{sha256}".format(
            **record["source"])
    elif record["type"] == "local":
        if url is not None:
            raise ReferenceError("local references require a path", 400)
        root, target, _ = _local_target(record, path or "", active_workspace)
        if not target.is_file():
            raise ReferenceError("reference path is not a file", 400)
        content = _text(_read_file(target))
        source = str(target)
    elif record["type"] == "web":
        _authorize(record, active_workspace)
        target_url = url if url is not None else path
        target_url = target_url or record["source"]["url"]
        data, media_type, source = _web_fetch(record, target_url)
        if media_type == "text/html":
            charset = "utf-8"
            content = _html_text(data, charset)
        else:
            content = _text(data)
    else:
        if url is not None:
            raise ReferenceError("GitHub references require a path", 400)
        _authorize(record, active_workspace)
        data, wanted = _github_blob(record, path or "")
        content = _text(data)
        source = "https://github.com/{}/{}/blob/{}/{}".format(
            record["source"]["owner"], record["source"]["repo"],
            record["source"]["commit"], quote(wanted, safe="/"))
    return {"ok": True, "content": content, "kind": "text", "source": source}


def _search_text(text: str, query: str, source_path: str, cap: int) -> list[dict[str, Any]]:
    matches = []
    for line_number, line in enumerate(text.splitlines(), 1):
        start = 0
        while True:
            column = line.find(query, start)
            if column < 0:
                break
            matches.append({"path": source_path, "line": line_number,
                            "column": column + 1, "text": line[:1000]})
            if len(matches) >= cap:
                return matches
            start = column + max(1, len(query))
    return matches


def search_content(reference_id: str, query: str, path: str = "", *,
                   active_workspace=None, max_results: int = MAX_SEARCH_RESULTS,
                   max_files: int = MAX_SEARCH_FILES) -> dict[str, Any]:
    record = _find_record(reference_id)
    query = str(query or "")
    if not query or len(query) > 500 or "\x00" in query:
        raise ReferenceError("literal search query must contain 1-500 characters", 400)
    cap = min(max(1, int(max_results)), MAX_SEARCH_RESULTS)
    file_cap = min(max(1, int(max_files)), MAX_SEARCH_FILES)
    matches: list[dict[str, Any]] = []
    if record["type"] == "catalog":
        document_path = record["source"]["catalog_id"] + ".md"
        if path not in ("", document_path):
            raise ReferenceError("catalog references contain one text document", 400)
        _authorize(record, active_workspace)
        text = _catalog_content(record)["content"]
        return {"ok": True, "matches": _search_text(
            text, query, document_path, cap)}
    if record["type"] == "web":
        _authorize(record, active_workspace)
        target = path or record["source"]["url"]
        data, media_type, _ = _web_fetch(record, target)
        text = _html_text(data) if media_type == "text/html" else _text(data)
        return {"ok": True, "matches": _search_text(text, query, target, cap)}
    if record["type"] == "github":
        _authorize(record, active_workspace)
        prefix = _relative_path(path)
        total = 0
        count = 0
        for item in _github_tree(record):
            if item["type"] != "blob" or (prefix and not item["path"].startswith(prefix + "/")
                                          and item["path"] != prefix):
                continue
            count += 1
            if count > file_cap or total >= MAX_SEARCH_TOTAL_BYTES:
                break
            size = int(item.get("size") or 0)
            if size > MAX_FILE_BYTES or total + size > MAX_SEARCH_TOTAL_BYTES:
                continue
            try:
                data, wanted = _github_blob(record, item["path"])
                text = _text(data)
            except ReferenceError as exc:
                if exc.status == 415:
                    continue
                raise
            total += len(data)
            matches.extend(_search_text(text, query, wanted, cap - len(matches)))
            if len(matches) >= cap:
                break
        return {"ok": True, "matches": matches[:cap]}

    root, target, workspace = _local_target(record, path, active_workspace)
    total = 0
    count = 0
    excluded = 0

    def walk(directory: Path, depth: int):
        nonlocal total, count, excluded
        if depth > MAX_DEPTH or count >= file_cap or len(matches) >= cap:
            return
        try:
            children = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return
        for child in children:
            if count >= file_cap or len(matches) >= cap or total >= MAX_SEARCH_TOTAL_BYTES:
                return
            try:
                resolved = child.resolve(strict=True)
                if not _contained(root, resolved):
                    raise ReferenceError("symlink entry escapes the reference root", 403)
                rel = resolved.relative_to(root)
                if record["source"].get("entry_type") != "file" and _local_path_excluded(rel):
                    excluded += 1
                    continue
                if resolved.is_dir():
                    walk(resolved, depth + 1)
                elif resolved.is_file():
                    size = resolved.stat().st_size
                    if size > MAX_FILE_BYTES or total + size > MAX_SEARCH_TOTAL_BYTES:
                        continue
                    count += 1
                    data = _read_file(resolved)
                    total += len(data)
                    try:
                        text = _text(data)
                    except ReferenceError as exc:
                        if exc.status == 415:
                            continue
                        raise
                    matches.extend(_search_text(text, query, rel.as_posix(), cap - len(matches)))
            except ReferenceError:
                raise
            except OSError:
                continue

    if target.is_file():
        count = 1
        data = _read_file(target)
        text = _text(data)
        matches.extend(_search_text(text, query, target.relative_to(root).as_posix(), cap))
    else:
        walk(target, 0)
    return {"ok": True, "matches": matches[:cap], "excluded": excluded}


def _image_type(name: str, supplied: str = "") -> str:
    media_type = supplied or mimetypes.guess_type(name)[0] or ""
    if media_type not in _SAFE_IMAGE_TYPES:
        raise ReferenceError("only PNG, JPEG, GIF, and WebP images are supported", 415)
    return media_type


def read_image(reference_id: str, path: str | None = None, *, url: str | None = None,
               active_workspace=None) -> dict[str, Any]:
    record = _find_record(reference_id)
    if record["type"] == "catalog":
        _authorize(record, active_workspace)
        raise ReferenceError("catalog references contain only a text document", 415)
    if record["type"] == "local":
        _, target, _ = _local_target(record, path or "", active_workspace)
        data = _read_file(target, MAX_IMAGE_BYTES)
        media_type = _image_type(target.name)
        name = target.name
        source = str(target)
    elif record["type"] == "web":
        _authorize(record, active_workspace)
        target_url = url if url is not None else path
        target_url = target_url or record["source"]["url"]
        data, media_type, source = _web_fetch(record, target_url, image=True)
        name = PurePosixPath(urlsplit(source).path).name or "image"
    else:
        _authorize(record, active_workspace)
        if url is not None:
            raise ReferenceError("GitHub references require a path", 400)
        data, wanted = _github_blob(record, path or "")
        media_type = _image_type(wanted)
        name = PurePosixPath(wanted).name
        source = "https://github.com/{}/{}/blob/{}/{}".format(
            record["source"]["owner"], record["source"]["repo"],
            record["source"]["commit"], quote(wanted, safe="/"))
    return {"ok": True, "content": data, "media_type": media_type,
            "name": name, "source": source}


def resolve_attachment(reference_id: str | dict[str, Any], path: str | None = None, *,
                       url: str | None = None, active_workspace=None) -> dict[str, Any]:
    """Reauthorize and materialize one explicit attachment descriptor."""
    if isinstance(reference_id, dict):
        descriptor = reference_id
        reference_id = str(descriptor.get("reference_id") or "")
        path = descriptor.get("path", path)
        url = descriptor.get("url", url)
    result = read_content(str(reference_id), path, url=url, active_workspace=active_workspace)
    source = result["source"]
    if path:
        name = PurePosixPath(str(path).replace("\\", "/")).name
    elif url:
        name = PurePosixPath(urlsplit(url).path).name or "document"
    else:
        name = PurePosixPath(urlsplit(source).path).name or "document"
    return {"content": result["content"], "name": name, "source": source}


def _record_mentioned(record: dict[str, Any], prompt: str) -> bool:
    folded = prompt.casefold()
    if record["name"].casefold() in folded:
        return True
    source = record["source"]
    if record["type"] == "local":
        return str(source["path"]).casefold() in folded
    if record["type"] == "web":
        return str(source["url"]).casefold() in folded
    if record["type"] == "catalog":
        return (source["catalog_id"].casefold() in folded
                or source["sha256"].casefold() in folded)
    repo = source["owner"] + "/" + source["repo"]
    return repo.casefold() in folded


def suggest_references(prompt: str, *, active_workspace=None) -> list[dict[str, Any]]:
    """Suggest use/enable/add from text only, without reading any source."""
    prompt = str(prompt or "")
    records = _load_unlocked(_paths(_principal()["identity"])[0])
    workspace = _active_workspace(active_workspace)
    suggestions = []
    mentioned_ids = set()
    for record in records:
        if not _record_mentioned(record, prompt):
            continue
        mentioned_ids.add(record["id"])
        available, _, reason = _availability(record, workspace)
        action = "use" if available else ("enable" if reason == "disabled" else "add")
        item = {"action": action, "reference_id": record["id"],
                "name": record["name"], "type": record["type"]}
        if action == "add":
            item["reason"] = reason
        suggestions.append(item)

    known_local = [str(r["source"]["path"]).casefold() for r in records if r["type"] == "local"]
    raw_paths = [m.group(0).rstrip(".,;:!?)]}") for pattern in
                 (_WINDOWS_PATH_IN_TEXT, _POSIX_PATH_IN_TEXT) for m in pattern.finditer(prompt)]
    for raw in raw_paths:
        if any(raw.casefold().startswith(root) for root in known_local):
            continue
        suggestions.append({"action": "add", "type": "local", "name": Path(raw).name or raw,
                            "source": {"path": raw}, "reason": "not_registered"})
    urls = [match.group(0).rstrip(".,;:!?)]}") for match in _URL_IN_TEXT.finditer(prompt)]
    for url in urls:
        if any(_record_mentioned(record, url) for record in records):
            continue
        github = re.match(r"(?i)^https://github\.com/([^/]+)/([^/#?]+)", url)
        if github:
            suggestions.append({"action": "add", "type": "github", "name": "/".join(github.groups()),
                                "source": {"owner": github.group(1),
                                           "repo": github.group(2).removesuffix(".git")},
                                "reason": "not_registered"})
        else:
            suggestions.append({"action": "add", "type": "web", "name": urlsplit(url).hostname or url,
                                "source": {"url": url}, "reason": "not_registered"})
    return suggestions
