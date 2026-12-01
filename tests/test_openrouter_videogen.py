"""Offline tests for the OpenRouter Seedance submit/poll/download adapter."""

from __future__ import annotations

import json
import urllib.error

import pytest

from model_harness.tools.ported import common as ported_common
from model_harness.tools.ported import openrouter_videogen as video

FAKE_VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42offline-openrouter-video"
JOB_ID = "job-abc/123"
POLL_URL = "https://openrouter.ai/api/v1/videos/job-abc%2F123"
CONTENT_URL = "https://openrouter.ai/api/v1/videos/job-abc%2F123/content?index=0"
SECRET = "offline-openrouter-secret"


def _response(status="completed", **extra):
    job = {"id": JOB_ID, "status": status}
    if status == "completed":
        job.update({
            "unsigned_urls": [CONTENT_URL],
            "usage": {"cost": 0.25, "is_byok": False},
        })
    job.update(extra)
    return 200, json.dumps(job)


@pytest.fixture(autouse=True)
def _workspace(monkeypatch, tmp_path):
    old = ported_common.WORKSPACE_ROOT
    ported_common.set_workspace_root(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    yield
    ported_common.set_workspace_root(old)


@pytest.fixture
def mock_http(monkeypatch):
    calls = {"post": [], "get": [], "download": []}
    state = {"responses": [_response("pending"), _response()]}

    def fake_post(url, headers, payload):
        calls["post"].append({"url": url, "headers": headers, "payload": payload})
        return 202, json.dumps({"id": JOB_ID, "status": "pending"})

    def fake_get(url, headers):
        calls["get"].append({"url": url, "headers": headers})
        index = min(len(calls["get"]), len(state["responses"])) - 1
        return state["responses"][index]

    def fake_download(url, headers):
        calls["download"].append({"url": url, "headers": headers})
        return FAKE_VIDEO_BYTES

    monkeypatch.setattr(video, "_post_json", fake_post)
    monkeypatch.setattr(video, "_get_json", fake_get)
    monkeypatch.setattr(video, "_download", fake_download)
    calls["set_responses"] = lambda rows: state.update({"responses": rows})
    return calls


def test_verified_models_and_order_are_closed():
    assert video.MODELS == (
        "bytedance/seedance-2.5-flash",
        "bytedance/seedance-2.0-mini",
        "bytedance/seedance-2.5",
        "bytedance/seedance-2.0",
        "bytedance/seedance-2.0-fast",
    )
    assert set(video.MODEL_METADATA) == set(video.MODELS)


def test_submit_poll_download_and_source_preserving_defaults(
    mock_http, tmp_path
):
    ported_common.set_workspace_root(tmp_path)
    result = video.video_query("a red panda", poll_interval=0)

    assert result["ok"] is True
    assert result["provider"] == "openrouter"
    assert result["model"] == "bytedance/seedance-2.5-flash"
    assert result["task_id"] == JOB_ID
    assert result["ratio"] == "adaptive"
    assert result["duration"] == 5
    assert result["usage"] == {"cost": 0.25, "is_byok": False}
    assert SECRET not in repr(result)

    assert len(mock_http["post"]) == 1
    post = mock_http["post"][0]
    assert post["url"] == "https://openrouter.ai/api/v1/videos"
    assert post["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert post["payload"] == {
        "model": "bytedance/seedance-2.5-flash",
        "prompt": "a red panda",
        "duration": 5,
        "resolution": "720p",
    }
    assert "aspect_ratio" not in post["payload"]
    assert "frame_images" not in post["payload"]
    assert "input_references" not in post["payload"]

    assert [row["url"] for row in mock_http["get"]] == [POLL_URL, POLL_URL]
    assert all(row["headers"]["Authorization"] == f"Bearer {SECRET}"
               for row in mock_http["get"])
    assert mock_http["download"] == [{
        "url": CONTENT_URL,
        "headers": {
            "Authorization": f"Bearer {SECRET}",
            "Content-Type": "application/json",
        },
    }]
    saved = list((tmp_path / "videos").glob("openrouter_seedance-2.5-flash_*.mp4"))
    assert len(saved) == 1
    assert saved[0].read_bytes() == FAKE_VIDEO_BYTES
    assert result["filename"] == saved[0].name
    assert result["saved_path"] == str(saved[0])


def test_audio_can_be_disabled_for_copyright_sensitive_prompts(mock_http):
    result = video.video_query("original silent animation", generate_audio=False, poll_interval=0)
    assert result["ok"] is True
    assert mock_http["post"][0]["payload"]["generate_audio"] is False


@pytest.mark.parametrize(
    "model,expected",
    [
        ("bytedance/seedance-2.5", "1080p"),
        ("bytedance/seedance-2.0", "1080p"),
        ("bytedance/seedance-2.5-flash", "720p"),
        ("bytedance/seedance-2.0-mini", "720p"),
        ("bytedance/seedance-2.0-fast", "720p"),
    ],
)
def test_legacy_2k_mapping(mock_http, model, expected):
    result = video.video_query(
        "p", model=model, resolution="2K", ratio="16:9", poll_interval=0
    )
    assert result["ok"] is True
    payload = mock_http["post"][0]["payload"]
    assert payload["resolution"] == expected
    assert payload["aspect_ratio"] == "16:9"


def test_legacy_768p_and_automatic_duration(mock_http):
    result = video.video_query(
        "p", model="bytedance/seedance-2.5", resolution="768P",
        duration=-1, ratio="adaptive", poll_interval=0,
    )
    assert result["ok"] is True
    payload = mock_http["post"][0]["payload"]
    assert payload["resolution"] == "720p"
    assert payload["duration"] == -1
    assert "aspect_ratio" not in payload


def test_frame_images_payload(mock_http):
    first = "data:image/png;base64,FIRST"
    last = "data:image/png;base64,LAST"
    result = video.video_query(
        "animate", first_frame=first, last_frame=last,
        resolution="480p", duration=8, ratio="adaptive", poll_interval=0,
    )
    assert result["ok"] is True
    payload = mock_http["post"][0]["payload"]
    assert payload["frame_images"] == [
        {"type": "image_url", "image_url": {"url": first},
         "frame_type": "first_frame"},
        {"type": "image_url", "image_url": {"url": last},
         "frame_type": "last_frame"},
    ]
    assert "input_references" not in payload
    assert "aspect_ratio" not in payload


def test_input_references_payload(mock_http):
    result = video.video_query(
        "match the references",
        reference_images=["data:image/png;base64,IMG"],
        reference_videos=["data:video/mp4;base64,VID"],
        reference_audios=["data:audio/wav;base64,AUD"],
        ratio="9:16", poll_interval=0,
    )
    assert result["ok"] is True
    payload = mock_http["post"][0]["payload"]
    assert payload["input_references"] == [
        {"type": "image_url",
         "image_url": {"url": "data:image/png;base64,IMG"}},
        {"type": "video_url",
         "video_url": {"url": "data:video/mp4;base64,VID"}},
        {"type": "audio_url",
         "audio_url": {"url": "data:audio/wav;base64,AUD"}},
    ]
    assert payload["aspect_ratio"] == "9:16"
    assert "frame_images" not in payload


@pytest.mark.parametrize(
    "kwargs,fragment",
    [
        ({"model": "bytedance/not-verified"}, "unsupported"),
        ({"duration": 3}, "duration"),
        ({"duration": True}, "integer"),
        ({"model": "bytedance/seedance-2.0-mini", "duration": 16}, "duration"),
        ({"model": "bytedance/seedance-2.0-mini", "duration": -1}, "duration"),
        ({"model": "bytedance/seedance-2.5-flash", "duration": 31}, "duration"),
        ({"resolution": "4K"}, "resolution"),
        ({"model": "bytedance/seedance-2.5", "resolution": "4K"}, "resolution"),
        ({"model": "bytedance/seedance-2.0-fast", "resolution": "1080p"}, "resolution"),
        ({"ratio": "9:21"}, "aspect ratio"),
        ({"ratio": "2:1"}, "aspect ratio"),
        ({"last_frame": "data:image/png;base64,LAST"}, "first_frame"),
        ({"first_frame": "data:image/png;base64,FIRST",
          "reference_images": ["data:image/png;base64,REF"]}, "mutually exclusive"),
        ({"reference_images": ["x"] * 10}, "at most 9"),
        ({"reference_videos": ["x"] * 4}, "at most 3"),
        ({"reference_audios": ["x"] * 4}, "at most 3"),
        ({"reference_audios": ["x"]}, "cannot be sent alone"),
        ({"reference_images": ["x"] * 9, "reference_videos": ["x"] * 3,
          "reference_audios": ["x"]}, "12 reference files"),
    ],
)
def test_validation_rejects_before_http(mock_http, kwargs, fragment):
    result = video.video_query("p", **kwargs)
    assert result["ok"] is False
    assert fragment in result["message"]
    assert mock_http["post"] == []
    assert mock_http["get"] == []
    assert mock_http["download"] == []


def test_empty_and_overlong_prompts_rejected(mock_http):
    for prompt in ("   ", "x" * 7001):
        result = video.video_query(prompt)
        assert result["ok"] is False
    assert mock_http["post"] == []


def test_missing_api_key(mock_http, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    result = video.video_query("p")
    assert result["ok"] is False
    assert "OPENROUTER_API_KEY" in result["message"]
    assert mock_http["post"] == []


def test_previous_job_id_is_explicitly_unsupported(mock_http):
    result = video.video_query("p", previous_job_id=JOB_ID)
    assert result["ok"] is False
    assert "previous_job_id" in result["message"]
    assert "not supported" in result["message"]
    assert mock_http["post"] == []


@pytest.mark.parametrize("status", ["failed", "cancelled", "expired"])
def test_terminal_failures_do_not_download(mock_http, status):
    mock_http["set_responses"]([
        _response(status, error=f"offline {status} detail"),
    ])
    result = video.video_query("p", poll_interval=0)
    assert result["ok"] is False
    assert status in result["message"]
    assert f"offline {status} detail" in result["message"]
    assert result["task_id"] == JOB_ID
    assert mock_http["download"] == []


def test_http_error_is_redacted_and_not_raised(mock_http, monkeypatch):
    monkeypatch.setattr(video, "_post_json", lambda *args: (
        400, json.dumps({"error": {"message": f"bad key {SECRET}"}}),
    ))
    result = video.video_query("p")
    assert result["ok"] is False
    assert "HTTP 400" in result["message"]
    assert "[redacted]" in result["message"]
    assert SECRET not in repr(result)


@pytest.mark.parametrize(
    "body,fragment",
    [
        ("not-json", "submit response"),
        (json.dumps({"status": "pending"}), "missing job id"),
        (json.dumps([]), "submit response"),
    ],
)
def test_malformed_submit_response(mock_http, monkeypatch, body, fragment):
    monkeypatch.setattr(video, "_post_json", lambda *args: (202, body))
    result = video.video_query("p")
    assert result["ok"] is False
    assert fragment in result["message"]
    assert mock_http["get"] == []


@pytest.mark.parametrize(
    "body,fragment",
    [
        ("not-json", "poll response"),
        (json.dumps([]), "poll response"),
        (json.dumps({"status": "mystery"}), "unexpected OpenRouter job status"),
    ],
)
def test_malformed_poll_response(mock_http, body, fragment):
    mock_http["set_responses"]([(200, body)])
    result = video.video_query("p", poll_interval=0)
    assert result["ok"] is False
    assert fragment in result["message"]
    assert mock_http["download"] == []


def test_completed_without_unsigned_url(mock_http):
    mock_http["set_responses"]([
        _response("completed", unsigned_urls=[]),
    ])
    result = video.video_query("p", poll_interval=0)
    assert result["ok"] is False
    assert "unsigned video URL" in result["message"]
    assert mock_http["download"] == []


def test_download_credentials_never_go_to_another_host(mock_http):
    mock_http["set_responses"]([
        _response("completed", unsigned_urls=["https://evil.example/steal"]),
    ])
    result = video.video_query("p", poll_interval=0)
    assert result["ok"] is False
    assert "safe unsigned video URL" in result["message"]
    assert mock_http["download"] == []


def test_bounded_poll_timeout(mock_http):
    mock_http["set_responses"]([_response("pending")])
    result = video.video_query("p", poll_interval=0, timeout=0)
    assert result["ok"] is False
    assert "timed out" in result["message"]
    assert len(mock_http["get"]) == 1


@pytest.mark.parametrize("stage", ["submit", "poll", "download"])
def test_network_failures_return_errors(mock_http, monkeypatch, stage):
    def fail(*args):
        raise urllib.error.URLError("offline")

    if stage == "submit":
        monkeypatch.setattr(video, "_post_json", fail)
    elif stage == "poll":
        monkeypatch.setattr(video, "_get_json", fail)
    else:
        monkeypatch.setattr(video, "_download", fail)
    result = video.video_query("p", poll_interval=0)
    assert result["ok"] is False
    assert "Error:" in result["message"]
    assert "URLError" in result["message"]
