"""
Imagegen Tools — Test Suite

Covers the two DashScope image tools ported from Kucatoo
(``model_harness.tools.ported.imagegen``):

  - generate_image: happy path (endpoint/model/auth/body/save), missing
    API key, invalid size, API-level error response
  - edit_image: happy path (data-URL payload, edited save), missing
    input file, path traversal rejection

All tests run OFFLINE: HTTP is mocked at the module boundary
(``_post_json`` / ``_download``) and DASHSCOPE_API_KEY is set via
``monkeypatch``. No network, no real API key.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_imagegen_tools.py -v
"""

from __future__ import annotations

import base64
import json

import pytest

from model_harness.tools.ported import common as ported_common
from model_harness.tools.ported import imagegen
from model_harness.tools.ported.imagegen import register_imagegen_tools
from model_harness.tools.registry import ToolRegistry

FAKE_IMAGE_URL = "https://cdn.example.com/fake.png"
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image-bytes"


def _ok_response(url: str = FAKE_IMAGE_URL) -> tuple[int, str]:
    body = {
        "output": {
            "choices": [
                {"message": {"content": [{"image": url}]}}
            ]
        }
    }
    return 200, json.dumps(body)


@pytest.fixture(autouse=True)
def _restore_workspace_root():
    """Restore the ported common WORKSPACE_ROOT after each test."""
    old = ported_common.WORKSPACE_ROOT
    yield
    # Via the setter (not direct assignment) so the builtin tool family's
    # WORKSPACE_ROOT — kept in sync by the setter — is restored too.
    ported_common.set_workspace_root(old)


@pytest.fixture
def registry(tmp_path):
    """ToolRegistry with only the imagegen tools, rooted at tmp_path."""
    reg = ToolRegistry()
    register_imagegen_tools(reg, workspace_root=tmp_path)
    return reg


@pytest.fixture
def mock_http(monkeypatch):
    """Mock _post_json/_download; returns a recorder for assertions."""
    calls = {"post": [], "download": []}

    def fake_post(url, headers, payload):
        calls["post"].append({"url": url, "headers": headers, "payload": payload})
        return _ok_response()

    def fake_download(url):
        calls["download"].append(url)
        return FAKE_PNG_BYTES

    monkeypatch.setattr(imagegen, "_post_json", fake_post)
    monkeypatch.setattr(imagegen, "_download", fake_download)
    return calls


# ================================================================
# generate_image
# ================================================================


class TestGenerateImage:
    def test_happy_path(self, registry, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        fn = registry.get("generate_image").fn

        result = fn("a red panda", size="1024*1024", seed="42")

        # Exactly one POST, to the right endpoint with the auth header.
        assert len(mock_http["post"]) == 1
        post = mock_http["post"][0]
        assert post["url"] == imagegen._ENDPOINT
        assert post["url"].endswith("/multimodal-generation/generation")
        assert post["headers"]["Authorization"] == "Bearer test-key-123"
        assert post["headers"]["Content-Type"] == "application/json"

        # Body shape: model / messages / parameters.
        payload = post["payload"]
        assert payload["model"] == "qwen-image-max"
        messages = payload["input"]["messages"]
        assert messages == [
            {"role": "user", "content": [{"text": "a red panda"}]}
        ]
        params = payload["parameters"]
        assert params["size"] == "1024*1024"
        assert params["seed"] == 42
        assert params["n"] == 1
        assert params["prompt_extend"] is True
        assert params["watermark"] is False

        # The image URL was downloaded and saved under images/.
        assert mock_http["download"] == [FAKE_IMAGE_URL]
        saved = list((tmp_path / "images").glob("generated_*.png"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == FAKE_PNG_BYTES

        # Returned path is workspace-relative.
        rel = result.replace("\\", "/")
        assert "images/generated_" in rel
        assert not result.startswith(str(tmp_path))

    def test_missing_api_key(self, registry, mock_http, monkeypatch):
        monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
        fn = registry.get("generate_image").fn

        result = fn("a red panda")

        assert result.startswith("Error:")
        assert "DASHSCOPE_API_KEY" in result
        assert mock_http["post"] == []

    def test_invalid_size(self, registry, mock_http, monkeypatch):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        fn = registry.get("generate_image").fn

        result = fn("a red panda", size="large")

        assert result.startswith("Error:")
        assert "size" in result
        assert mock_http["post"] == []

    def test_api_error_response(self, registry, mock_http, monkeypatch):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        error_body = json.dumps(
            {"code": "InvalidParameter", "message": "prompt is too long"}
        )
        monkeypatch.setattr(
            imagegen, "_post_json",
            lambda url, headers, payload: (200, error_body),
        )
        fn = registry.get("generate_image").fn

        result = fn("a red panda")

        assert result.startswith("Error:")
        assert "prompt is too long" in result


# ================================================================
# edit_image
# ================================================================


class TestEditImage:
    def test_happy_path(self, registry, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        src_bytes = b"\x89PNG\r\n\x1a\nsource-image"
        (tmp_path / "input.png").write_bytes(src_bytes)
        fn = registry.get("edit_image").fn

        result = fn("input.png", "make the sky purple")

        assert len(mock_http["post"]) == 1
        payload = mock_http["post"][0]["payload"]
        assert payload["model"] == "qwen-image-edit-plus"

        content = payload["input"]["messages"][0]["content"]
        expected_data_url = (
            "data:image/png;base64,"
            + base64.b64encode(src_bytes).decode("ascii")
        )
        assert content[0] == {"image": expected_data_url}
        assert content[1] == {"text": "make the sky purple"}

        # Edit parameters: no size, no seed.
        params = payload["parameters"]
        assert "size" not in params
        assert "seed" not in params
        assert params["n"] == 1

        saved = list((tmp_path / "images").glob("edited_*.png"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == FAKE_PNG_BYTES
        assert "images" in result and "edited_" in result

    def test_missing_input_file(self, registry, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        fn = registry.get("edit_image").fn

        result = fn("does_not_exist.png", "make it blue")

        assert result.startswith("Error:")
        assert mock_http["post"] == []

    def test_path_traversal_rejected(self, registry, mock_http, monkeypatch):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key-123")
        fn = registry.get("edit_image").fn

        result = fn("../outside.png", "make it blue")

        assert result.startswith("Error:")
        assert mock_http["post"] == []
