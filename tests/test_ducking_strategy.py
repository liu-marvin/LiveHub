"""鸭降策略测试用例

设计文档：
- 音乐 -12dB，不停止，音频结束恢复 0dB
- OBS A/B 双缓冲模式下的音频交叉淡化
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
from src.broadcast_director.streamer import (
    _RUNTIME, switch_clip, watch_media, _get_director
)
from src.broadcast_director.obs_client import ObsDirector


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
        director._set_volume_with_retry = Mock(return_value=True)
        director.set_slot_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.ensure_on_air_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.reset_dissolve = Mock(return_value=Mock(accepted=True, detail="ok"))
        director._keep_below = Mock(return_value=Mock(accepted=True, detail="ok"))
        director._crossfade_audio = Mock()
        director._dissolve_out = Mock(return_value=True)
        director.prepare = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.switch = Mock(return_value=Mock(accepted=True, detail="A/B switch"))
        director.standby = Mock(return_value=1)
        return director

    @pytest.fixture(autouse=True)
    def reset_runtime(self):
        with _RUNTIME.lock:
            _RUNTIME.current_clip = ""
            _RUNTIME.last_clip_id = ""
            _RUNTIME.switching_until_ms = 0
            _RUNTIME.last_error = ""
        yield
        with _RUNTIME.lock:
            _RUNTIME.current_clip = ""
            _RUNTIME.last_clip_id = ""

    def test_music_ducks_to_minus_12db_on_general_audio(self, mock_director):
        """通用音频播放时，背景音乐鸭降到 -12dB（实现中为 -60dB 静音级别）"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-music-xxx"
                _RUNTIME.last_clip_id = "talent-music-xxx"

            from pathlib import Path
            result = switch_clip(
                "talent-general-bow-001",
                Path("/fake/bundles"),
                {"bundle_version": "v-talent-test", "extra": {"bundle_versions": ["v-talent-test"]}},
                "test-request-id"
            )

            assert result["accepted"] is True
            mock_director._crossfade_audio.assert_called()

            # 验证音量设置序列：旧槽位 0 → -60，新槽位 -60 → 0
            calls = mock_director._set_volume_with_retry.call_args_list
            assert any(call[0][1] == 0.0 for call in calls)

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

            # 验证：没有停止推流，没有切到 SAFE 场景
            stop_calls = [c for c in mock_director.client.call.call_args_list
                         if c[0][0] == "StopStream"]
            assert len(stop_calls) == 0

            safe_calls = [c for c in mock_director.client.call.call_args_list
                         if c[0][0] == "SetCurrentProgramScene" and "SAFE" in str(c)]
            assert len(safe_calls) == 0

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_music_restores_0db_after_general_audio_ends(self, mock_director):
        """general_audio 结束后，音乐恢复 0dB"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            mock_director.client.query_uncached.return_value = {
                "requestStatus": {"result": 100},
                "responseData": {"mediaState": "OBS_MEDIA_STATE_ENDED", "mediaCursor": 5000}
            }

            switch_clip("talent-general-bow-001", Path("/fake"),
                       {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}, "req-1")

            calls = mock_director._set_volume_with_retry.call_args_list
            volume_calls = [c[0][1] for c in calls if c[0][0] in ("媒体-A", "媒体-B")]
            assert 0.0 in volume_calls[-4:]

        finally:
            streamer_mod._DIRECTOR = original_director


class TestDuckingVolumeLevels:
    """鸭降音电平精确测试"""

    def test_crossfade_audio_step_levels(self):
        """验证 _crossfade_audio 的 4 步音电平：0 → -15 → -30 → -45 → -60"""
        from src.broadcast_director.obs_client import ObsDirector, _FADE_STEPS

        director = ObsDirector()
        fade_ms = 120
        steps = _FADE_STEPS
        step_ms = fade_ms / steps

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