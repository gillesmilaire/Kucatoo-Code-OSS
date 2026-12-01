"""Offline DeepSeek OCR transport, limits, page semantics, and tool fallback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from model_harness.core import user_keys
from model_harness.media import ocr
from model_harness.media._multipart import encode_multipart
from model_harness.tools.dtos import PathTraversalError
from model_harness.tools.registry import ToolRegistry


@pytest.fixture(autouse=True)
def _clean_overrides():
    user_keys.clear_user_key_overrides()
    yield
    user_keys.clear_user_key_overrides()


@pytest.fixture()
def no_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return monkeypatch


@pytest.fixture()
def with_key(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    return monkeypatch


def _png(tmp_path: Path, name: str = "scan.png") -> Path:
    path = tmp_path / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    return path


def _transport(status: int, payload):
    calls = []

    def fake(url, body, headers, timeout):
        calls.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
        return status, payload if isinstance(payload, str) else json.dumps(payload)

    fake.calls = calls
    return fake


def _ok_payload(pages, purpose="text_recognition"):
    return {
        "id": "ocr-abc", "object": "ocr.result", "purpose": purpose,
        "page_count": len(pages),
        "pages": [
            {"index": i, "text": text, "finish_reason": finish}
            for i, (text, finish) in enumerate(pages)
        ],
        "usage": {"input_tokens": 10, "output_tokens": 20},
    }


def _tools(tmp_path):
    from model_harness.tools import builtin
    registry = ToolRegistry()
    builtin.register_builtin_tools(registry, workspace_root=tmp_path)
    return registry


class TestMultipart:
    def test_purpose_precedes_file_and_binary_is_preserved(self):
        body, content_type = encode_multipart(
            [("purpose", "text_recognition")], file_field="file",
            filename="a.pdf", content=b"\x00PDFDATA\xff",
        )
        assert content_type.startswith("multipart/form-data; boundary=")
        assert body.index(b'name="purpose"') < body.index(b'name="file"')
        assert b"\x00PDFDATA\xff" in body

    def test_content_type_and_quoted_filename(self):
        body, _ = encode_multipart(
            [], file_field="file", filename='we"ird.png', content=b"x"
        )
        assert b'filename="we\\"ird.png"' in body
        assert b"Content-Type: image/png" in body


class TestRecognize:
    def test_success_and_provider_timeout(self, tmp_path, with_key):
        transport = _transport(200, _ok_payload([("hello", "stop")]))
        result = ocr.recognize(_png(tmp_path), transport=transport)
        assert result["ok"] and result["pages"][0]["text"] == "hello"
        assert transport.calls[0]["url"].endswith("/v1/tools/ocr")
        assert transport.calls[0]["headers"]["Authorization"] == "Bearer sk-test"
        assert transport.calls[0]["timeout"] == 180.0

    def test_length_finish_reason_is_visible(self, tmp_path, with_key):
        result = ocr.recognize(
            _png(tmp_path),
            transport=_transport(200, _ok_payload([("full", "stop"), ("cut", "length")])),
        )
        assert result["truncated_pages"] == [1]

    def test_layout_purpose_and_unknown_fallback(self, tmp_path, with_key):
        transport = _transport(200, _ok_payload([("x", "stop")]))
        ocr.recognize(_png(tmp_path), purpose="rich_layout_recognition", transport=transport)
        assert b"rich_layout_recognition" in transport.calls[0]["body"]
        ocr.recognize(_png(tmp_path), purpose="bogus", transport=transport)
        assert b"bogus" not in transport.calls[-1]["body"]

    def test_missing_key_is_actionable_without_call(self, tmp_path, no_key):
        transport = _transport(200, _ok_payload([("x", "stop")]))
        result = ocr.recognize(_png(tmp_path), transport=transport)
        assert not result["ok"] and result["missing_key"] and result["credential_error"]
        assert "Settings" in result["error"] and "DEEPSEEK_API_KEY" not in result["error"]
        assert transport.calls == []

    def test_unsupported_and_missing_files_cost_no_call(self, tmp_path, with_key):
        path = tmp_path / "thing.exe"
        path.write_bytes(b"MZ")
        transport = _transport(200, _ok_payload([]))
        assert "does not accept" in ocr.recognize(path, transport=transport)["error"]
        assert "not found" in ocr.recognize(tmp_path / "none.pdf", transport=transport)["error"]
        assert transport.calls == []

    def test_size_limit_precedes_read_and_upload(self, tmp_path, no_key):
        path = tmp_path / "huge.pdf"
        with path.open("wb") as handle:
            handle.truncate(ocr.MAX_BYTES + 1)
        transport = _transport(200, _ok_payload([]))
        result = ocr.recognize(path, transport=transport)
        assert not result["ok"] and "100 MiB" in result["error"]
        assert transport.calls == []

    def test_pdf_page_work_limit_precedes_upload(self, tmp_path, with_key, monkeypatch):
        path = tmp_path / "many.pdf"
        path.write_bytes(b"%PDF")
        monkeypatch.setattr(ocr, "_local_pdf_page_count", lambda _path: 1001)
        transport = _transport(200, _ok_payload([]))
        result = ocr.recognize(path, transport=transport)
        assert "1000 pages" in result["error"]
        assert transport.calls == []

    @pytest.mark.parametrize("status,needle", [(401, "Settings"), (429, "rate limited"), (503, "busy")])
    def test_http_errors(self, tmp_path, with_key, status, needle):
        result = ocr.recognize(_png(tmp_path), transport=_transport(status, "no"))
        assert not result["ok"] and needle in result["error"]
        assert result["credential_error"] is (status == 401)

    def test_non_json_and_empty_pages(self, tmp_path, with_key):
        assert "non-JSON" in ocr.recognize(
            _png(tmp_path), transport=_transport(200, "<html>")
        )["error"]
        result = ocr.recognize(
            _png(tmp_path), transport=_transport(200, _ok_payload([]))
        )
        assert result["ok"] and result["pages"] == []


class TestPagesToText:
    def _result(self, pages, truncated=()):
        return {
            "page_count": len(pages),
            "pages": [{"index": i, "text": text, "finish_reason": "stop"} for i, text in enumerate(pages)],
            "truncated_pages": list(truncated),
        }

    def test_multipage_bounds_and_truncation(self):
        body, first, last, total, truncated = ocr.pages_to_text(
            self._result(["a", "b", "c"], truncated=[1]), start_page=2, max_pages=1
        )
        assert (first, last, total, truncated) == (2, 2, 3, [1])
        assert "page 2 (truncated by OCR)" in body and "page 3" not in body

    def test_work_limits_are_positive_and_bounded(self):
        body, first, _last, _total, _ = ocr.pages_to_text(
            self._result(["a", "b"]), max_pages=0, max_chars=0
        )
        assert first == 1 and "page 2" not in body


class TestReadPdfFallback:
    def _blank_pdf(self, tmp_path):
        pypdf = pytest.importorskip("pypdf")
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=200, height=200)
        path = tmp_path / "scanned.pdf"
        with path.open("wb") as handle:
            writer.write(handle)
        return path

    def test_blank_pdf_uses_ocr(self, tmp_path, monkeypatch, with_key):
        self._blank_pdf(tmp_path)
        tools = _tools(tmp_path)
        monkeypatch.setattr(ocr, "recognize", lambda *args, **kwargs: {
            "ok": True, "purpose": "text_recognition", "page_count": 1,
            "pages": [{"index": 0, "text": "SCANNED TEXT", "finish_reason": "stop"}],
            "truncated_pages": [], "error": None,
        })
        out = tools.get("read_pdf").fn(filepath="scanned.pdf")
        assert "SCANNED TEXT" in out and "[OCR text_recognition" in out

    def test_empty_text_escalates_once_to_layout(self, tmp_path, monkeypatch, with_key):
        self._blank_pdf(tmp_path)
        tools = _tools(tmp_path)
        calls = []

        def fake(*args, **kwargs):
            purpose = kwargs["purpose"]
            calls.append(purpose)
            text = "LAYOUT TEXT" if purpose == ocr.PURPOSE_LAYOUT else ""
            return {"ok": True, "purpose": purpose, "page_count": 1,
                    "pages": [{"index": 0, "text": text}], "truncated_pages": []}

        monkeypatch.setattr(ocr, "recognize", fake)
        assert "LAYOUT TEXT" in tools.get("read_pdf").fn(filepath="scanned.pdf")
        assert calls == [ocr.PURPOSE_TEXT, ocr.PURPOSE_LAYOUT]

    def test_credential_error_never_makes_duplicate_call(self, tmp_path, monkeypatch, with_key):
        self._blank_pdf(tmp_path)
        tools = _tools(tmp_path)
        calls = []

        def fake(*args, **kwargs):
            calls.append(kwargs["purpose"])
            return {"ok": False, "credential_error": True, "error": "bad key"}

        monkeypatch.setattr(ocr, "recognize", fake)
        out = tools.get("read_pdf").fn(filepath="scanned.pdf")
        assert "bad key" in out and calls == [ocr.PURPOSE_TEXT]

    def test_text_pdf_never_calls_ocr(self, tmp_path, monkeypatch, with_key):
        pypdf = pytest.importorskip("pypdf")
        path = tmp_path / "text.pdf"
        path.write_bytes(b"placeholder")

        class Page:
            def extract_text(self):
                return "REAL TEXT"

        class Reader:
            def __init__(self, *_args):
                self.pages = [Page()]
                self.is_encrypted = False

        monkeypatch.setattr(pypdf, "PdfReader", Reader)
        called = []
        monkeypatch.setattr(ocr, "recognize", lambda *a, **k: called.append(1))
        out = _tools(tmp_path).get("read_pdf").fn(filepath="text.pdf")
        assert "REAL TEXT" in out and called == []


class TestOcrTool:
    def test_tool_timeout_exceeds_provider_ceiling(self, tmp_path):
        tools = _tools(tmp_path)
        assert tools.get("ocr_file").timeout_sec > 180
        assert tools.get("read_pdf").timeout_sec > 180
        assert tools.get("ocr_file").spec.read_only

    def test_direct_tool_returns_text(self, tmp_path, monkeypatch):
        _png(tmp_path)
        monkeypatch.setattr(ocr, "recognize", lambda *a, **k: {
            "ok": True, "purpose": "text_recognition", "page_count": 1,
            "pages": [{"index": 0, "text": "INVOICE 42"}], "truncated_pages": [],
        })
        out = _tools(tmp_path).get("ocr_file").fn(filepath="scan.png")
        assert "INVOICE 42" in out and "[OCR text_recognition: pages 1-1 of 1]" in out

    def test_workspace_scope_is_enforced(self, tmp_path):
        with pytest.raises(PathTraversalError):
            _tools(tmp_path).get("ocr_file").fn(filepath="../outside.png")
