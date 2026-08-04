
"""
Videogen — Test Suite

Covers the MiniMax-H3 video generation backend
(``model_harness.tools.ported.videogen``) and its web routes
(``model_harness.web.routes_video``):

  - video_query: t2v happy path (create payload, task polling, download,
    save), i2v first/last-frame content parts, r2v reference content
    parts, input validation (prompt length, reference limits, frames vs
    references exclusivity), missing API key, create/task errors,
    cancellation, poll timeout
  - video_regenerate: 768P→2K payload and validation
  - h3_context_ir: prompt-enhancement payload and enhanced_prompt result
  - routes: /api/video/query + /api/video/regenerate +
    /api/video/enhance-prompt validation + success mapping,
    /videos serving

All tests run OFFLINE: HTTP is mocked at the module boundary
(``_post_json`` / ``_get_json`` / ``_download``) and MINIMAX_API_KEY is
set via ``monkeypatch``. No network, no real API key.

Run with:
    venv\\Scripts\\python.exe -m pytest tests/test_videogen_tools.py -v
"""

from __future__ import annotations

import json

import pytest

from model_harness.tools.ported import common as ported_common
from model_harness.tools.ported import videogen

FAKE_VIDEO_URL = "https://cdn.example.com/fake.mp4"
FAKE_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42fake-video-bytes"


def _create_response(task_id: str = "task-123") -> tuple[int, str]:
    return 200, json.dumps({"task_id": task_id})


def _task_response(status: str, **extra) -> tuple[int, str]:
    task = {
        "id": "task-123",
        "model": "MiniMax-H3",
        "status": status,
        "created_at": 1,
        "updated_at": 2,
        "resolution": "2K",
        "duration": 5,
        "ratio": "16:9",
        "task_type": "generation",
        "modality": "video",
        "usage": {
            "total_seconds": 5,
            "input_seconds": 0,
            "output_seconds": 5,
            "input_image_count": 0,
        },
    }
    task.update(extra)
    return 200, json.dumps({"task": task})


def _succeeded(**extra) -> tuple[int, str]:
    return _task_response(
        "succeeded", content={"url": FAKE_VIDEO_URL}, **extra
    )


@pytest.fixture(autouse=True)
def _restore_workspace_root():
    """Restore the ported common WORKSPACE_ROOT after each test."""
    old = ported_common.WORKSPACE_ROOT
    yield
    # Via the setter (not direct assignment) so the builtin tool family's
    # WORKSPACE_ROOT — kept in sync by the setter — is restored too.
    ported_common.set_workspace_root(old)


@pytest.fixture
def mock_http(monkeypatch):
    """Mock _post_json/_get_json/_download with scripted task statuses."""
    calls = {"post": [], "get": [], "download": []}
    state = {"task_responses": [_task_response("queued"), _succeeded()]}

    def fake_post(url, headers, payload):
        calls["post"].append({"url": url, "headers": headers, "payload": payload})
        return _create_response()

    def fake_get(url, headers):
        calls["get"].append({"url": url, "headers": headers})
        responses = state["task_responses"]
        if len(calls["get"]) <= len(responses):
            return responses[len(calls["get"]) - 1]
        return responses[-1]

    def fake_download(url):
        calls["download"].append(url)
        return FAKE_MP4_BYTES

    monkeypatch.setattr(videogen, "_post_json", fake_post)
    monkeypatch.setattr(videogen, "_get_json", fake_get)
    monkeypatch.setattr(videogen, "_download", fake_download)
    calls["set_task_responses"] = lambda responses: state.update(
        {"task_responses": responses}
    )
    return calls


# ================================================================
# video_query — happy paths
# ================================================================


class TestVideoQueryHappyPath:
    def test_t2v_happy_path(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)

        result = videogen.video_query(
            "a red panda", ratio="16:9", poll_interval=0
        )

        assert result["ok"] is True
        assert result["model"] == "MiniMax-H3"
        assert result["task_id"] == "task-123"
        assert result["ratio"] == "16:9"
        assert result["duration"] == 5
        assert result["usage"]["output_seconds"] == 5

        # One POST to the create endpoint with the auth header.
        assert len(mock_http["post"]) == 1
        post = mock_http["post"][0]
        assert post["url"] == videogen._CREATE_ENDPOINT
        assert post["headers"]["Authorization"] == "Bearer test-key-123"
        assert post["headers"]["Content-Type"] == "application/json"
        assert post["payload"] == {
            "model": "MiniMax-H3",
            "content": [{"type": "text", "text": "a red panda"}],
            "resolution": "2K",
            "duration": 5,
            "ratio": "16:9",
        }

        # Polled until succeeded (queued, then succeeded).
        assert len(mock_http["get"]) == 2
        assert all(
            g["url"] == videogen._QUERY_ENDPOINT.format(task_id="task-123")
            for g in mock_http["get"]
        )

        # The video URL was downloaded and saved under videos/.
        assert mock_http["download"] == [FAKE_VIDEO_URL]
        saved = list((tmp_path / "videos").glob("h3_*.mp4"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == FAKE_MP4_BYTES
        assert result["filename"] == saved[0].name
        assert result["saved_path"] == str(saved[0])

    def test_i2v_frames_content_parts(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)

        first = "data:image/png;base64,FIRST"
        last = "data:image/png;base64,LAST"
        result = videogen.video_query(
            "pull focus",
            first_frame=first,
            last_frame=last,
            resolution="768P",
            duration=8,
            ratio="adaptive",
            poll_interval=0,
        )

        assert result["ok"] is True
        content = mock_http["post"][0]["payload"]["content"]
        assert content == [
            {"type": "text", "text": "pull focus"},
            {
                "type": "image_url",
                "image_url": {"url": first},
                "role": "first_frame",
            },
            {
                "type": "image_url",
                "image_url": {"url": last},
                "role": "last_frame",
            },
        ]
        payload = mock_http["post"][0]["payload"]
        assert payload["resolution"] == "768P"
        assert payload["duration"] == 8
        assert payload["ratio"] == "adaptive"

    def test_r2v_reference_content_parts(
        self, mock_http, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)

        result = videogen.video_query(
            "keep the subject",
            reference_images=["data:image/png;base64,REF1",
                              "data:image/png;base64,REF2"],
            reference_videos=["data:video/mp4;base64,VID"],
            reference_audios=["data:audio/wav;base64,AUD"],
            ratio="adaptive",  # r2v allows adaptive
            poll_interval=0,
        )

        assert result["ok"] is True
        content = mock_http["post"][0]["payload"]["content"]
        assert content == [
            {"type": "text", "text": "keep the subject"},
            {"type": "image_url",
             "image_url": {"url": "data:image/png;base64,REF1"},
             "role": "reference_image"},
            {"type": "image_url",
             "image_url": {"url": "data:image/png;base64,REF2"},
             "role": "reference_image"},
            {"type": "video_url",
             "video_url": {"url": "data:video/mp4;base64,VID"},
             "role": "reference_video"},
            {"type": "audio_url",
             "audio_url": {"url": "data:audio/wav;base64,AUD"},
             "role": "reference_audio"},
        ]


# ================================================================
# video_query — validation and failures
# ================================================================


class TestVideoQueryValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"resolution": "4K"},
            {"duration": 3},
            {"duration": 16},
            {"duration": 5.5},
            {"ratio": "2:1"},
            {"last_frame": "data:image/png;base64,X"},
            {"ratio": "adaptive"},  # t2v requires an explicit ratio
        ],
    )
    def test_invalid_inputs_rejected_before_http(
        self, mock_http, monkeypatch, kwargs
    ):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        result = videogen.video_query("a prompt", **kwargs)
        assert result["ok"] is False
        assert result["message"].startswith("Error:")
        assert mock_http["post"] == []
        assert mock_http["get"] == []

    def test_empty_prompt_rejected(self, mock_http, monkeypatch):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        result = videogen.video_query("   ", ratio="16:9")
        assert result["ok"] is False
        assert mock_http["post"] == []

    def test_prompt_too_long_rejected(self, mock_http, monkeypatch):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        result = videogen.video_query(
            "x" * (videogen.PROMPT_MAX_CHARS + 1), ratio="16:9"
        )
        assert result["ok"] is False
        assert "7000" in result["message"]
        assert mock_http["post"] == []

    @pytest.mark.parametrize(
        "kwargs,fragment",
        [
            # frames and references are mutually exclusive
            (
                {"first_frame": "data:image/png;base64,F",
                 "reference_images": ["data:image/png;base64,R"]},
                "mutually exclusive",
            ),
            # reference count limits
            (
                {"reference_images": ["data:image/png;base64,R"] * 10,
                 "ratio": "16:9"},
                "at most 9 reference images",
            ),
            (
                {"reference_videos": ["data:video/mp4;base64,V"] * 4,
                 "ratio": "16:9"},
                "at most 3 reference videos",
            ),
            (
                {"reference_images": ["data:image/png;base64,R"],
                 "reference_audios": ["data:audio/wav;base64,A"] * 4,
                 "ratio": "16:9"},
                "at most 3 reference audios",
            ),
            # 12 files total
            (
                {"reference_images": ["data:image/png;base64,R"] * 9,
                 "reference_videos": ["data:video/mp4;base64,V"] * 3,
                 "reference_audios": ["data:audio/wav;base64,A"],
                 "ratio": "16:9"},
                "12 reference files in total",
            ),
            # audio cannot be sent alone
            (
                {"reference_audios": ["data:audio/wav;base64,A"],
                 "ratio": "16:9"},
                "reference audio cannot be sent alone",
            ),
        ],
    )
    def test_reference_validation_rejected_before_http(
        self, mock_http, monkeypatch, kwargs, fragment
    ):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        result = videogen.video_query("a prompt", **kwargs)
        assert result["ok"] is False
        assert fragment in result["message"]
        assert mock_http["post"] == []

    def test_missing_api_key(self, mock_http, monkeypatch):
        monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
        result = videogen.video_query("a prompt", ratio="16:9")
        assert result["ok"] is False
        assert "MINIMAX_API_KEY" in result["message"]
        assert mock_http["post"] == []


class TestVideoQueryFailures:
    def test_create_http_error(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        monkeypatch.setattr(
            videogen, "_post_json",
            lambda url, headers, payload: (
                400, json.dumps({"type": "error", "error": {
                    "type": "bad_request_error",
                    "message": "invalid params (2013)",
                }}),
            ),
        )
        result = videogen.video_query("a prompt", ratio="16:9")
        assert result["ok"] is False
        assert "HTTP 400" in result["message"]

    def test_task_failed(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([
            _task_response(
                "failed",
                error={"code": "1026",
                       "message": "video description contains "
                                  "sensitive content"},
            ),
        ])
        result = videogen.video_query("a prompt", ratio="16:9",
                                      poll_interval=0)
        assert result["ok"] is False
        assert "failed" in result["message"]
        assert "sensitive content" in result["message"]
        assert "(code 1026)" in result["message"]
        assert result["task_id"] == "task-123"
        assert mock_http["download"] == []

    def test_task_cancelled(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([_task_response("cancelled")])
        result = videogen.video_query("a prompt", ratio="16:9",
                                      poll_interval=0)
        assert result["ok"] is False
        assert "cancelled" in result["message"]

    def test_poll_timeout(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([_task_response("queued")])
        result = videogen.video_query(
            "a prompt", ratio="16:9", poll_interval=0, timeout=0.02
        )
        assert result["ok"] is False
        assert "timed out" in result["message"]
        assert result["task_id"] == "task-123"

    def test_succeeded_without_url(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([
            _task_response("succeeded", content={}),
        ])
        result = videogen.video_query("a prompt", ratio="16:9",
                                      poll_interval=0)
        assert result["ok"] is False
        assert "no video URL" in result["message"]
        assert mock_http["download"] == []


# ================================================================
# video_regenerate (768P → 2K)
# ================================================================


class TestVideoRegenerate:
    def test_happy_path(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)

        result = videogen.video_regenerate(
            "a red panda",
            base_video="https://cdn.example.com/h3-768p.mp4",
            poll_interval=0,
        )

        assert result["ok"] is True
        post = mock_http["post"][0]
        assert post["url"] == videogen._REGEN_CREATE_ENDPOINT
        assert post["payload"] == {
            "model": "MiniMax-H3",
            "content": [
                {"type": "text", "text": "a red panda"},
                {"type": "video_url",
                 "video_url": {"url": "https://cdn.example.com/h3-768p.mp4"},
                 "role": "base_video"},
            ],
            "resolution": "2K",
        }
        assert mock_http["download"] == [FAKE_VIDEO_URL]
        assert result["filename"]

    @pytest.mark.parametrize(
        "kwargs,fragment",
        [
            ({"base_video": ""}, "base_video"),
            ({"base_video": "https://x/v.mp4",
              "prompt_override": "x" * 7001}, "7000"),
        ],
    )
    def test_validation(self, mock_http, monkeypatch, kwargs, fragment):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        prompt = kwargs.pop("prompt_override", "a prompt")
        result = videogen.video_regenerate(prompt, **kwargs)
        assert result["ok"] is False
        assert fragment in result["message"]
        assert mock_http["post"] == []

    def test_missing_api_key(self, mock_http, monkeypatch):
        monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
        result = videogen.video_regenerate("p", base_video="https://x/v.mp4")
        assert result["ok"] is False
        assert "MINIMAX_API_KEY" in result["message"]


# ================================================================
# h3_context_ir (prompt enhancement)
# ================================================================


class TestH3ContextIR:
    def test_happy_path(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([
            _task_response(
                "succeeded",
                content={"prompt": "ENRICHED: a red panda, cinematic"},
                task_type="h3_context_ir",
            ),
        ])

        result = videogen.h3_context_ir(
            "a red panda", duration=8, ratio="16:9", poll_interval=0
        )

        assert result["ok"] is True
        assert result["enhanced_prompt"] == "ENRICHED: a red panda, cinematic"
        assert result["saved_path"] is None
        post = mock_http["post"][0]
        assert post["url"] == videogen._IR_CREATE_ENDPOINT
        assert post["payload"] == {
            "model": "MiniMax-H3",
            "content": [{"type": "text", "text": "a red panda"}],
            "duration": 8,
            "ratio": "16:9",
        }
        # No video is downloaded for IR tasks.
        assert mock_http["download"] == []

    def test_optional_fields_omitted(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([
            _task_response("succeeded", content={"prompt": "enriched"}),
        ])
        result = videogen.h3_context_ir("a prompt", poll_interval=0)
        assert result["ok"] is True
        payload = mock_http["post"][0]["payload"]
        assert "duration" not in payload
        assert "ratio" not in payload

    def test_succeeded_without_prompt(self, mock_http, monkeypatch, tmp_path):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        ported_common.set_workspace_root(tmp_path)
        mock_http["set_task_responses"]([
            _task_response("succeeded", content={}),
        ])
        result = videogen.h3_context_ir("a prompt", poll_interval=0)
        assert result["ok"] is False
        assert "no enhanced prompt" in result["message"]

    def test_media_validation_applies(self, mock_http, monkeypatch):
        monkeypatch.setenv("MINIMAX_API_KEY", "test-key-123")
        result = videogen.h3_context_ir(
            "a prompt",
            first_frame="data:image/png;base64,F",
            reference_images=["data:image/png;base64,R"],
        )
        assert result["ok"] is False
        assert "mutually exclusive" in result["message"]
        assert mock_http["post"] == []


# ================================================================
# Web routes
# ================================================================


@pytest.fixture
def app():
    from flask import Flask

    from model_harness.web import routes_video

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(routes_video.bp)
    return app


class TestVideoRoutes:
    def test_query_requires_prompt(self, app):
        resp = app.test_client().post(
            "/api/video/query", json={"prompt": "  "}
        )
        assert resp.status_code == 400
        assert resp.get_json()["ok"] is False

    @pytest.mark.parametrize(
        "body,fragment",
        [
            ({"prompt": "p", "resolution": "4K"}, "resolution"),
            ({"prompt": "p", "duration": 99}, "duration"),
            ({"prompt": "p", "duration": "abc"}, "duration"),
            ({"prompt": "p", "ratio": "2:1"}, "ratio"),
            (
                {"prompt": "p", "images": ["a", "b", "c"]},
                "At most 2 frame images",
            ),
            ({"prompt": "p", "images": "not-a-list"}, "images"),
        ],
    )
    def test_query_validation(self, app, body, fragment):
        resp = app.test_client().post("/api/video/query", json=body)
        assert resp.status_code == 400
        assert fragment in resp.get_json()["error"]

    def test_query_success_mapping(self, app, monkeypatch, tmp_path):
        ported_common.set_workspace_root(tmp_path)

        def fake_video_query(prompt, **kwargs):
            assert prompt == "a red panda"
            assert kwargs["first_frame"] == "data:image/png;base64,FIRST"
            assert kwargs["last_frame"] is None
            assert kwargs["resolution"] == "768P"
            assert kwargs["duration"] == 6
            assert kwargs["ratio"] == "16:9"
            return {
                "ok": True,
                "model": "MiniMax-H3",
                "message": "Video saved to workspace/videos/h3_1.mp4",
                "saved_path": "workspace/videos/h3_1.mp4",
                "filename": "h3_1.mp4",
                "task_id": "task-9",
                "ratio": "16:9",
                "duration": 6,
                "usage": {"output_seconds": 6},
            }

        monkeypatch.setattr(
            "model_harness.tools.ported.videogen.video_query",
            fake_video_query,
        )
        resp = app.test_client().post("/api/video/query", json={
            "prompt": "a red panda",
            "images": ["data:image/png;base64,FIRST"],
            "resolution": "768P",
            "duration": "6",
            "ratio": "16:9",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["model"] == "MiniMax-H3"
        assert data["video_url"] == "/videos/h3_1.mp4"
        assert data["task_id"] == "task-9"
        assert data["ratio"] == "16:9"
        assert data["duration"] == 6
        assert data["usage"] == {"output_seconds": 6}

    def test_query_backend_error_mapping(self, app, monkeypatch):
        monkeypatch.setattr(
            "model_harness.tools.ported.videogen.video_query",
            lambda prompt, **kwargs: {
                "ok": False,
                "model": "MiniMax-H3",
                "message": "Error: MINIMAX_API_KEY environment variable "
                           "is not set",
                "saved_path": None,
                "filename": None,
                "task_id": None,
                "ratio": "",
                "duration": 0,
                "usage": {},
            },
        )
        resp = app.test_client().post(
            "/api/video/query", json={"prompt": "p"}
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is False
        assert "MINIMAX_API_KEY" in data["error"]

    def test_serve_video(self, app, tmp_path):
        videos = tmp_path / "videos"
        videos.mkdir()
        (videos / "clip.mp4").write_bytes(FAKE_MP4_BYTES)
        ported_common.set_workspace_root(tmp_path)

        resp = app.test_client().get("/videos/clip.mp4")
        assert resp.status_code == 200
        assert resp.data == FAKE_MP4_BYTES

    def test_query_reference_passthrough(self, app, monkeypatch, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        seen = {}

        def fake_video_query(prompt, **kwargs):
            seen.update(kwargs)
            return {
                "ok": True, "model": "MiniMax-H3", "message": "saved",
                "saved_path": "w/videos/h3_1.mp4", "filename": "h3_1.mp4",
                "task_id": "t", "ratio": "16:9", "duration": 5,
                "usage": {}, "enhanced_prompt": None,
            }

        monkeypatch.setattr(
            "model_harness.tools.ported.videogen.video_query",
            fake_video_query,
        )
        resp = app.test_client().post("/api/video/query", json={
            "prompt": "p",
            "reference_images": ["data:image/png;base64,R"],
            "reference_videos": ["data:video/mp4;base64,V"],
            "reference_audios": ["data:audio/wav;base64,A"],
            "ratio": "16:9",
        })
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        assert seen["reference_images"] == ["data:image/png;base64,R"]
        assert seen["reference_videos"] == ["data:video/mp4;base64,V"]
        assert seen["reference_audios"] == ["data:audio/wav;base64,A"]

    @pytest.mark.parametrize(
        "body,fragment",
        [
            ({"prompt": "p", "reference_images": ["r"] * 10},
             "At most 9"),
            ({"prompt": "p", "reference_videos": ["v"] * 4},
             "At most 3"),
            ({"prompt": "p", "reference_audios": ["a"] * 4},
             "At most 3"),
            ({"prompt": "p", "reference_images": ["r"] * 9,
              "reference_videos": ["v"] * 3, "reference_audios": ["a"]},
             "12 reference files in total"),
            ({"prompt": "p", "reference_images": "nope"},
             "reference_images"),
            ({"prompt": "x" * 7001}, "7000"),
        ],
    )
    def test_query_reference_validation(self, app, body, fragment):
        resp = app.test_client().post("/api/video/query", json=body)
        assert resp.status_code == 400
        assert fragment in resp.get_json()["error"]


class TestVideoRegenerateRoute:
    def test_requires_base_video(self, app):
        resp = app.test_client().post(
            "/api/video/regenerate", json={"prompt": "p"}
        )
        assert resp.status_code == 400
        assert "base_video" in resp.get_json()["error"]

    def test_success_mapping(self, app, monkeypatch, tmp_path):
        ported_common.set_workspace_root(tmp_path)
        seen = {}

        def fake_regenerate(prompt, **kwargs):
            seen["prompt"] = prompt
            seen.update(kwargs)
            return {
                "ok": True, "model": "MiniMax-H3", "message": "saved",
                "saved_path": "w/videos/h3_2.mp4", "filename": "h3_2.mp4",
                "task_id": "t2", "ratio": "", "duration": 0,
                "usage": {"output_seconds": 5}, "enhanced_prompt": None,
            }

        monkeypatch.setattr(
            "model_harness.tools.ported.videogen.video_regenerate",
            fake_regenerate,
        )
        resp = app.test_client().post("/api/video/regenerate", json={
            "prompt": "p",
            "base_video": "https://cdn.example.com/clip-768p.mp4",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["video_url"] == "/videos/h3_2.mp4"
        assert seen["base_video"] == "https://cdn.example.com/clip-768p.mp4"


class TestEnhancePromptRoute:
    def test_success_mapping(self, app, monkeypatch):
        seen = {}

        def fake_ir(prompt, **kwargs):
            seen["prompt"] = prompt
            seen.update(kwargs)
            return {
                "ok": True, "model": "MiniMax-H3",
                "message": "Prompt enhanced by H3-Context-IR",
                "saved_path": None, "filename": None, "task_id": "t3",
                "ratio": "16:9", "duration": 5,
                "usage": {"total_tokens": 100},
                "enhanced_prompt": "ENRICHED PROMPT",
            }

        monkeypatch.setattr(
            "model_harness.tools.ported.videogen.h3_context_ir",
            fake_ir,
        )
        resp = app.test_client().post("/api/video/enhance-prompt", json={
            "prompt": "p",
            "duration": 5,
            "ratio": "16:9",
        })
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["enhanced_prompt"] == "ENRICHED PROMPT"
        assert "video_url" not in data
        assert seen["duration"] == 5
        assert seen["ratio"] == "16:9"

    def test_requires_prompt(self, app):
        resp = app.test_client().post(
            "/api/video/enhance-prompt", json={"prompt": " "}
        )
        assert resp.status_code == 400
