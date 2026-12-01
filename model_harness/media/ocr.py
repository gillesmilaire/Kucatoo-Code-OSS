"""DeepSeek OCR client for ``POST /v1/tools/ocr``.

The provider accepts at most 100 MiB and 1,000 pages and may spend 180 seconds
on recognition. Local validation happens before upload, page truncation remains
visible, and no Files API object is created. Provider ``usage`` is returned for
reference only; it is not a billing signal.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from pathlib import Path

from model_harness.core.provider_keys import resolve_provider_key
from model_harness.media._multipart import encode_multipart

logger = logging.getLogger(__name__)

OCR_URL = "https://api.deepseek.com/v1/tools/ocr"
_HTTP_TIMEOUT = 180.0
MAX_BYTES = 100 * 1024 * 1024
MAX_PROVIDER_PAGES = 1000
MAX_RENDER_CHARS = 200_000
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

PURPOSE_TEXT = "text_recognition"
PURPOSE_LAYOUT = "rich_layout_recognition"
PURPOSES = (PURPOSE_TEXT, PURPOSE_LAYOUT)
SUPPORTED_SUFFIXES = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif",
    ".tiff", ".doc", ".docx", ".ppt", ".pptx",
})

_MISSING_KEY_MESSAGE = (
    "OCR is unavailable: no DeepSeek key is configured. Add one in "
    "Settings → API keys to enable text extraction from scans and images."
)


def is_supported(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_SUFFIXES


def recognize(
    path: str | Path,
    *,
    purpose: str = PURPOSE_TEXT,
    timeout: float = _HTTP_TIMEOUT,
    transport=None,
) -> dict:
    """Recognize one local document; never raise for expected failures.

    ``transport`` is an offline-test seam taking ``(url, body, headers,
    timeout)`` and returning ``(status, response_text)``.
    """
    purpose = (purpose or PURPOSE_TEXT).strip()
    if purpose not in PURPOSES:
        purpose = PURPOSE_TEXT
    file_path = Path(path)
    if not file_path.exists():
        return _fail(f"file not found: {file_path}")
    if not file_path.is_file():
        return _fail(f"not a file: {file_path}")
    if not is_supported(file_path):
        return _fail(
            f"OCR does not accept '{file_path.suffix or 'no extension'}'. "
            "Supported: PDF, Word, PowerPoint, and images."
        )
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        return _fail(f"cannot inspect {file_path.name}: {exc}")
    if size > MAX_BYTES:
        return _fail(
            f"OCR file is {size / (1024 * 1024):.1f} MiB; the provider "
            "limit is 100 MiB."
        )
    page_count = _local_pdf_page_count(file_path)
    if page_count is not None and page_count > MAX_PROVIDER_PAGES:
        return _fail(
            f"PDF has {page_count} pages; DeepSeek OCR accepts at most "
            f"{MAX_PROVIDER_PAGES} pages per request. Split the document first."
        )

    api_key = resolve_provider_key("deepseek")
    if not api_key:
        return _fail(_MISSING_KEY_MESSAGE, missing_key=True)
    try:
        content = file_path.read_bytes()
    except OSError as exc:
        return _fail(f"cannot read {file_path.name}: {exc}")

    body, content_type = encode_multipart(
        [("purpose", purpose)], file_field="file",
        filename=file_path.name, content=content,
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": content_type,
    }
    transport = transport or _urllib_transport
    try:
        timeout = max(1.0, min(float(timeout), _HTTP_TIMEOUT))
        status, text = transport(OCR_URL, body, headers, timeout)
    except Exception as exc:
        return _fail(f"OCR request failed: {type(exc).__name__}: {exc}")
    if status != 200:
        return _fail(
            _api_error(status, text), credential_error=status in (401, 403)
        )
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError, TypeError):
        return _fail(f"OCR returned non-JSON: {str(text)[:200]}")
    if not isinstance(payload, dict):
        return _fail(f"OCR returned unexpected JSON: {str(payload)[:200]}")

    raw_pages = payload.get("pages") or []
    reported_count = payload.get("page_count")
    page_count = reported_count if isinstance(reported_count, int) else len(raw_pages)
    if page_count > MAX_PROVIDER_PAGES or len(raw_pages) > MAX_PROVIDER_PAGES:
        return _fail(
            f"OCR returned more than the supported {MAX_PROVIDER_PAGES} pages."
        )
    pages = []
    truncated = []
    for item in raw_pages:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        finish = str(item.get("finish_reason") or "")
        pages.append({
            "index": index if isinstance(index, int) else len(pages),
            "text": str(item.get("text") or ""),
            "finish_reason": finish,
        })
        if finish == "length":
            truncated.append(pages[-1]["index"])
    return {
        "ok": True,
        "id": payload.get("id"),
        "purpose": payload.get("purpose") or purpose,
        "page_count": page_count,
        "pages": pages,
        "truncated_pages": truncated,
        "usage": payload.get("usage"),
        "missing_key": False,
        "credential_error": False,
        "error": None,
    }


def _local_pdf_page_count(path: Path) -> int | None:
    """Read a PDF's page count when pypdf is available; otherwise defer."""
    if path.suffix.lower() != ".pdf":
        return None
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            return None
        return len(reader.pages)
    except Exception:
        return None


def _urllib_transport(url: str, body: bytes, headers: dict, timeout: float):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                return 0, "OCR response exceeded the 16 MiB local limit"
            return resp.status, content.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(64 * 1024).decode("utf-8", errors="replace")
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"


def _api_error(status: int, text: str) -> str:
    snippet = (text or "").strip().replace("\n", " ")[:300]
    if status == 0:
        return f"OCR request failed: {snippet}"
    if status in (401, 403):
        return (
            f"OCR was rejected (HTTP {status}) - check the DeepSeek key in "
            f"Settings → API keys. {snippet}"
        )
    if status == 429:
        return "OCR is rate limited right now (HTTP 429) - try again shortly."
    if status in (503, 504):
        return f"OCR service is busy or timed out (HTTP {status}) - try again shortly."
    return f"OCR failed (HTTP {status}): {snippet}"


def _fail(
    message: str, *, missing_key: bool = False, credential_error: bool = False
) -> dict:
    if not missing_key:
        logger.info("OCR failed: %s", message)
    return {
        "ok": False, "id": None, "purpose": None, "page_count": 0,
        "pages": [], "truncated_pages": [], "usage": None,
        "missing_key": missing_key,
        "credential_error": credential_error or missing_key,
        "error": message,
    }


def has_text(result: dict) -> bool:
    return any(
        str(page.get("text") or "").strip()
        for page in (result.get("pages") or [])
        if isinstance(page, dict)
    )


def pages_to_text(
    result: dict, *, start_page: int = 1, max_pages: int = 40,
    max_chars: int = 20000,
) -> tuple:
    """Render a bounded, multi-pass page excerpt with OCR truncation flags."""
    pages = result.get("pages") or []
    total = int(result.get("page_count") or len(pages))
    start = max(1, int(start_page or 1))
    max_pages = max(1, min(int(40 if max_pages is None else max_pages), MAX_PROVIDER_PAGES))
    max_chars = max(1, min(int(20000 if max_chars is None else max_chars), MAX_RENDER_CHARS))
    truncated_idx = set(result.get("truncated_pages") or [])
    parts: list[str] = []
    used = 0
    first = last = None
    for page in pages:
        index = int(page.get("index", 0))
        number = index + 1
        if number < start:
            continue
        if len(parts) >= max_pages or used >= max_chars:
            break
        marker = " (truncated by OCR)" if index in truncated_idx else ""
        chunk = f"--- page {number}{marker} ---\n{page.get('text', '')}"
        parts.append(chunk)
        used += len(chunk)
        first = number if first is None else first
        last = number
    return "\n\n".join(parts), first, last, total, sorted(truncated_idx)


__all__ = [
    "MAX_BYTES", "MAX_PROVIDER_PAGES", "OCR_URL", "PURPOSES",
    "PURPOSE_LAYOUT", "PURPOSE_TEXT", "SUPPORTED_SUFFIXES", "has_text",
    "is_supported", "pages_to_text", "recognize",
]
