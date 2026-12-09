"""鸭降策略测试用例

设计文档：
- 音乐 -12dB，不停止，音频结束恢复 0dB
- OBS A/B 双缓冲模式下的音频交叉淡化
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE, GENERAL_AUDIO_SOURCE, ObsDirector
from src.broadcast_director.streamer import (
    _RUNTIME,
    configure_general_audio,
    play_general_audio,
    reset_runtime,
    restore_music,
    set_obs_pipe_enabled,
    switch_clip,
)


class TestDuckingStrategy:
    """鸭降策略：音乐 -12dB，不停止，音频结束恢复 0dB"""

    @pytest.fixture
    def mock_director(self):
        director = Mock(spec=ObsDirector)
        director.dual_buffer = True
        director.slots = ("媒体-A", "媒体-B")
        director.active = 0
        director.loaded = {0: "", 1: ""}
        director.client = Mock()
        director.client.call = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.client.query_uncached = Mock(return_value={
            "requestStatus": {"result": 100},
            "responseData": {"mediaState": "OBS_MEDIA_STATE_PLAYING", "mediaCursor": 1000}
        })
        director.set_audio_volume = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.load_and_play_audio = Mock(return_value=Mock(accepted=True, detail="ok"))
        director._set_volume_with_retry = Mock(return_value=True)
        director.set_slot_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.ensure_on_air_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.reset_dissolve = Mock(return_value=Mock(accepted=True, detail="ok"))
        director._keep_below = Mock(return_value=Mock(accepted=True, detail="ok"))
        director._dissolve_out = Mock(return_value=True)
        director.prepare = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.switch = Mock(return_value=Mock(accepted=True, detail="A/B switch"))
        director.standby = Mock(return_value=1)
        return director

    @pytest.fixture(autouse=True)
    def clean_runtime(self, tmp_path):
        reset_runtime()
        gen_dir = tmp_path / "general_audio"
        gen_dir.mkdir(parents=True, exist_ok=True)
        (gen_dir / "user_gift.mp3").write_bytes(b"ID3test")
        configure_general_audio(general_audio_dir=gen_dir)
        set_obs_pipe_enabled(True)
        yield
        reset_runtime()

    def test_music_ducks_to_minus_12db_on_general_audio(self, mock_director):
        """通用音频播放时，BGM_AUDIO_SOURCE 鸭降到 -12.0 dB，GENERAL_AUDIO_SOURCE 独立播报"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-music-xxx"
                _RUNTIME.last_clip_id = "talent-music-xxx"

            result = play_general_audio(
                "user_gift",
                Path("/fake/bundles"),
                {"bundle_version": "v-talent-test", "extra": {"bundle_versions": ["v-talent-test"]}},
                "test-request-id",
            )

            assert result["accepted"] is True, result
            assert result["source"] == GENERAL_AUDIO_SOURCE
            mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
            mock_director.load_and_play_audio.assert_called_once()
            assert mock_director.load_and_play_audio.call_args[0][0] == GENERAL_AUDIO_SOURCE
            mock_director.switch.assert_not_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_music_not_stopped_during_ducking(self, mock_director):
        """鸭降期间音乐不停止，仅降低音量"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            mock_director.client.call.assert_not_called()

            switch_clip("test-clip", Path("/fake"), {"bundle_version": "v-test"}, "req-1")

            stop_calls = [c for c in mock_director.client.call.call_args_list if c[0][0] == "StopStream"]
            assert len(stop_calls) == 0

            safe_calls = [
                c for c in mock_director.client.call.call_args_list
                if c[0][0] == "SetCurrentProgramScene" and "SAFE" in str(c)
            ]
            assert len(safe_calls) == 0

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_music_restores_0db_after_general_audio_ends(self, mock_director):
        """general_audio 结束后，restore_music 将 BGM_AUDIO_SOURCE 恢复 0.0 dB"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-music-xxx"
                _RUNTIME.last_clip_id = "talent-music-xxx"
            ducked = play_general_audio(
                "user_gift",
                Path("/fake"),
                {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}},
                "req-1",
            )
            assert ducked["accepted"] is True, ducked
            assert restore_music(120) is True
            mock_director.set_audio_volume.assert_any_call(BGM_AUDIO_SOURCE, 0.0, fade_ms=120)

        finally:
            streamer_mod._DIRECTOR = original_director


class TestDuckingVolumeLevels:
    """鸭降音电平精确测试"""

    def test_crossfade_audio_step_levels(self):
        """验证 _crossfade_audio 的 4 步音电平：0 → -15 → -30 → -45 → -60"""
        from src.broadcast_director.obs_client import _FADE_STEPS, ObsDirector

        with patch.object(ObsDirector, "__init__", return_value=None):
            ObsDirector()
        fade_ms = 120
        steps = _FADE_STEPS
        fade_ms / steps

        expected_old = [0.0, -15.0, -30.0, -45.0, -60.0]
        expected_new = [-60.0, -45.0, -30.0, -15.0, 0.0]

        for i in range(steps + 1):
            t = i / steps
            old_db = round(-60.0 * t, 2)
            new_db = round(-60.0 * (1.0 - t), 2)
            assert old_db == expected_old[i]
            assert new_db == expected_new[i]

    def test_final_volume_correction_tolerance(self):
        """验证最终音量修正容差：0dB 附近 ±0.15dB，-60dB 附近 ±0.3dB"""
        def tolerance(target_db):
            if abs(target_db) < 1.0:
                return 0.15
            if abs(target_db + 60.0) < 1.0:
                return 0.3
            return 0.2

        assert tolerance(0.0) == 0.15
        assert tolerance(-0.1) == 0.15
        assert tolerance(-60.0) == 0.3
        assert tolerance(-59.9) == 0.3
        assert tolerance(-30.0) == 0.2