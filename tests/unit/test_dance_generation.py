"""DanceGenerationProvider 单元测试"""
from __future__ import annotations

import dataclasses
import json
from unittest.mock import MagicMock, patch

import pytest

from content_factory.generation_provider import (
    DanceGenerationProvider,
    GenerationError,
    GenerationRequest,
)


@pytest.fixture
def sample_request() -> GenerationRequest:
    return GenerationRequest(
        theme="才艺互动专场",
        person_image="/tmp/person.jpg",
        background_image="/tmp/bg.jpg",
        scene_params={
            "music": "https://example.com/music.mp3",
            "dance_style": "hiphop",
        },
        clip_duration_s=15,
        count=1,
    )


@pytest.fixture
def taomi_sync_response() -> dict:
    return {
        "choreography": [
            {"beat": 0.0, "move": "起手式", "camera": "wide", "duration": 3.0, "intensity": 0.5},
            {"beat": 3.0, "move": "胸部隔离", "camera": "close_up", "duration": 2.0, "intensity": 0.8},
            {"beat": 5.0, "move": "地板动作", "camera": "low_angle", "duration": 4.0, "intensity": 1.0},
        ],
        "video_prompts": [
            "HipHop dancer, dynamic chest isolation, studio lighting, 9:16"
        ],
        "metadata": {
            "bpm": 128,
            "structure": [{"section": "intro", "start": 0, "end": 4}, {"section": "verse", "start": 4, "end": 15}],
            "difficulty": "medium",
            "key_frames": [0.0, 3.0, 5.0],
        },
    }


def test_dance_provider_sync_success(sample_request, taomi_sync_response):
    """同步返回结果的完整路径"""
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = taomi_sync_response
        mock_post.return_value = mock_resp

        provider = DanceGenerationProvider(
            taomi_endpoint="https://api.taomi.example",
            api_key="test-key",
        )
        scripts = provider.generate(sample_request, "/tmp/out")

        assert len(scripts) == 1
        script = scripts[0]
        assert script.slot_values.get("dance_choreography") is not None
        assert script.slot_values.get("dance_metadata") is not None
        choreo = json.loads(script.slot_values["dance_choreography"])
        assert len(choreo) == 3
        meta = json.loads(script.slot_values["dance_metadata"])
        assert meta["bpm"] == 128


def test_dance_provider_missing_music_raises(sample_request):
    """缺少 music 抛 GenerationError"""
    req = dataclasses.replace(sample_request, scene_params={"dance_style": "hiphop"})
    provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
    with pytest.raises(GenerationError, match="requires scene_params"):
        provider.generate(req, "/tmp/out")


def test_dance_provider_missing_person_image_raises(sample_request):
    """缺少 person_image 抛 GenerationError"""
    req = dataclasses.replace(sample_request, person_image="")
    provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
    with pytest.raises(GenerationError, match="requires person_image"):
        provider.generate(req, "/tmp/out")


def test_dance_provider_http_error_raises(sample_request):
    """HTTP 非 200 抛 GenerationError"""
    import httpx
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Internal Server Error"
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500 Server Error", request=MagicMock(), response=mock_resp
        )
        mock_post.return_value = mock_resp

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
        with pytest.raises(GenerationError, match="Taomi API HTTP error"):
            provider.generate(sample_request, "/tmp/out")


def test_dance_provider_empty_video_prompts_raises(sample_request):
    """taomi 返回空 video_prompts 抛 GenerationError"""
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"choreography": [], "video_prompts": [], "metadata": {}}
        mock_post.return_value = mock_resp

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
        with pytest.raises(GenerationError, match="empty video_prompts"):
            provider.generate(sample_request, "/tmp/out")


def test_dance_provider_timeout_raises(sample_request):
    """taomi 超时抛 GenerationError"""
    import httpx
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_post.side_effect = httpx.TimeoutException("timeout")

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key", timeout_s=5.0)
        with pytest.raises(GenerationError, match="Taomi API timeout"):
            provider.generate(sample_request, "/tmp/out")


def test_dance_provider_network_error_raises(sample_request):
    """taomi 网络错误抛 GenerationError"""
    import httpx
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_post.side_effect = httpx.RequestError("connection failed", request=None)

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
        with pytest.raises(GenerationError, match="Taomi API network error"):
            provider.generate(sample_request, "/tmp/out")


def test_dance_provider_invalid_json_raises(sample_request):
    """taomi 返回非 JSON 抛 GenerationError"""
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.side_effect = json.JSONDecodeError("Expecting value", "", 0)
        mock_post.return_value = mock_resp

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
        with pytest.raises(GenerationError, match="invalid JSON"):
            provider.generate(sample_request, "/tmp/out")


def test_dance_provider_missing_keys_raises(sample_request):
    """taomi 缺少必需键抛 GenerationError"""
    with patch("content_factory.generation_provider.httpx.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"choreography": []}  # 缺少 video_prompts 和 metadata
        mock_post.return_value = mock_resp

        provider = DanceGenerationProvider("https://api.taomi.example", "test-key")
        with pytest.raises(GenerationError, match="missing required keys"):
            provider.generate(sample_request, "/tmp/out")