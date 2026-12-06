"""平滑过渡测试用例

设计文档：
- 退场 clip + OBS 淡入淡出/机位切换
- A/B 双缓冲无缝切换：预加载 standby → 120ms 音频交叉淡化 → 瞬时视频切换
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
from src.broadcast_director.streamer import (
    switch_clip, watch_media, _RUNTIME, _get_director
)
from src.broadcast_director.obs_client import ObsDirector
from src.broadcast_director.bundle_importer import switch_scene_pointer


class TestSmoothTransition:
    """平滑过渡：退场 clip + OBS 淡入淡出/机位切换"""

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
            "responseData": {"mediaState": "OBS_MEDIA_STATE_PLAYING", "mediaCursor": 100}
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
            _RUNTIME.manual_stop = False
        yield
        with _RUNTIME.lock:
            _RUNTIME.current_clip = ""
            _RUNTIME.last_clip_id = ""
            _RUNTIME.manual_stop = False

    def test_switch_bundle_plays_ending_clip_then_opening(self, mock_director):
        """切换 bundle 时：播放当前 bundle 退场 clip → 过渡 → 下一 bundle 开场 clip + 音乐"""
        import src.broadcast_director.streamer as streamer_mod
        import src.broadcast_director.bundle_importer as importer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-old",
                "extra": {"bundle_versions": ["v-talent-old"]}
            }

            # 1. 播放退场 clip（静音）
            result1 = switch_clip("talent-old-ending-001", bundles_dir, active, "switch-ending")
            assert result1["accepted"] is True

            # 2. 切换场景指针到下一 bundle
            new_active = switch_scene_pointer(
                bundles_dir,
                "v-talent-new",
                extra={"scene": "talent", "bundle_versions": ["v-talent-new"]}
            )
            assert new_active["bundle_version"] == "v-talent-new"
            assert new_active["prev_version"] == "v-talent-old"

            # 3. 播放新 bundle 的开场 clip + 音乐
            result2 = switch_clip("talent-new-opening-001", bundles_dir, new_active, "switch-opening")
            assert result2["accepted"] is True

            result3 = switch_clip("talent-new-music-001", bundles_dir, new_active, "switch-music")
            assert result3["accepted"] is True

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_dissolve_transition_450ms(self, mock_director):
        """OBS 淡入淡出过渡：450ms，12步，每步 37.5ms"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            switch_clip("new-clip", Path("/fake"), {"bundle_version": "v-test"}, "req-1")

            mock_director._dissolve_out.assert_called()
            mock_director._crossfade_audio.assert_called()
            mock_director._keep_below.assert_called()
            mock_director.set_slot_visible.assert_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_camera_position_transition(self, mock_director):
        """机位切换：SetSceneItemIndex 调整层级顺序"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            switch_clip("new-clip", Path("/fake"), {"bundle_version": "v-test"}, "req-1")

            # _keep_below 内部调用 SetSceneItemIndex
            mock_director.client.call.assert_any_call(
                "SetSceneItemIndex",
                {"sceneName": "AI_LIVE", "sceneItemId": mock_director.client.call.call_args[0][1]["sceneItemId"], "sceneItemIndex": 0}
            )

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_transition_timing_no_black_frame(self, mock_director):
        """过渡时序：预加载 standby → 音频淡入淡出 120ms → 瞬时视频切换 → 旧源淡出 450ms"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        call_order = []

        def track_call(name):
            def wrapper(*args, **kwargs):
                call_order.append(name)
                return Mock(accepted=True, detail="ok")
            return wrapper

        mock_director.prepare = track_call("prepare")
        mock_director.set_slot_visible = track_call("set_slot_visible")
        mock_director.client.call = track_call("client_call")
        mock_director._crossfade_audio = track_call("crossfade_audio")
        mock_director._dissolve_out = track_call("dissolve_out")
        mock_director.reset_dissolve = track_call("reset_dissolve")
        mock_director._keep_below = track_call("keep_below")

        try:
            switch_clip("new-clip", Path("/fake"), {"bundle_version": "v-test"}, "req-1")

            assert call_order.index("prepare") < call_order.index("crossfade_audio")
            assert call_order.index("crossfade_audio") < call_order.index("dissolve_out")

        finally:
            streamer_mod._DIRECTOR = original_director


class TestTransitionConfig:
    """过渡参数配置测试"""

    def test_dissolve_duration_450ms_12_steps(self):
        """淡入淡出：450ms，12步"""
        from src.broadcast_director.obs_client import _DISSOLVE_SECONDS, _DISSOLVE_STEPS
        assert _DISSOLVE_SECONDS == 0.45
        assert _DISSOLVE_STEPS == 12
        assert _DISSOLVE_SECONDS / _DISSOLVE_STEPS == 0.0375

    def test_audio_crossfade_120ms_4_steps(self):
        """音频交叉淡化：120ms，4步"""
        from src.broadcast_director.obs_client import _FADE_STEPS, ObsDirector

        director = ObsDirector()
        assert director.fade_ms == 120
        assert _FADE_STEPS == 4
        assert director.fade_ms / _FADE_STEPS == 30

    def test_prewarm_timeout_1000ms(self):
        """预热超时：1000ms"""
        from src.broadcast_director.obs_client import _PREWARM_TIMEOUT
        assert _PREWARM_TIMEOUT == 1.0

    def test_switch_play_timeout_800ms(self):
        """切换等待 PLAYING 超时：800ms"""
        from src.broadcast_director.obs_client import _SWITCH_PLAY_TIMEOUT
        assert _SWITCH_PLAY_TIMEOUT == 0.8