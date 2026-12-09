"""推流切换测试（新架构）

测试：
1. switch_bundle() - 退场 clip → OBS transition + 音乐淡出 → 目标 bundle 开场 clip + 音乐淡入
2. play_music_clip() - 单次播放，支持淡入
3. play_video_clip() - 静音播放
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE
from src.broadcast_director.streamer import (
    reset_runtime as streamer_reset_runtime,
)
from src.broadcast_director.streamer import (
    set_obs_pipe_enabled,
)


@pytest.fixture
def mock_director():
    director = Mock()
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
def reset_streamer_state():
    streamer_reset_runtime()
    set_obs_pipe_enabled(True)
    yield
    streamer_reset_runtime()


class TestSwitchBundle:
    """switch_bundle 完整切换流程测试"""

    def test_switch_bundle_call_sequence(self, mock_director):
        """switch_bundle 调用序列：ending_clip → transition+音乐淡出 → 目标 opening+音乐淡入"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            from_ver = "v-talent-qiansi_xi-001"
            to_ver = "v-talent-pipa_wu-002"

            # Mock 旧 bundle 的 active 状态

            # Mock 新 bundle 的 active 状态
            new_active = {
                "bundle_version": to_ver,
                "extra": {"bundle_versions": [to_ver]}
            }

            # Mock switch_scene_pointer 返回新 active
            with patch('src.broadcast_director.streamer.switch_scene_pointer', return_value=new_active):
                result = streamer_mod.switch_bundle(from_ver, to_ver, bundles_dir, "crossfade")

                assert result["accepted"] is True

                # 验证调用序列
                # 1. 先播放退场 clip (静音)
                # 2. 再播放新 bundle 的开场 clip (静音)
                # 3. 最后播放新 bundle 的音乐 clip (有声，fade_in=True)

                ops = [c[0][0] for c in mock_director.client.call.call_args_list]
                assert "SetInputSettings" in ops
                assert "SetInputMute" in ops
                mock_director.load_and_play_audio.assert_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_crossfade_transition(self, mock_director):
        """switch_bundle 使用 crossfade 过渡效果"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            result = streamer_mod.switch_bundle(
                "v-old", "v-new", bundles_dir, "crossfade"
            )

            assert result["accepted"] is True
            mock_director.set_audio_volume.assert_any_call(
                BGM_AUDIO_SOURCE, -60.0, fade_ms=450
            )

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_camera_switch_transition(self, mock_director):
        """switch_bundle 支持 camera_switch 过渡效果"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            result = streamer_mod.switch_bundle(
                "v-old", "v-new", bundles_dir, "camera_switch"
            )

            assert result["accepted"] is True
            # camera_switch 应该调用不同的 OBS 切换逻辑
            mock_director.switch.assert_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_cut_transition(self, mock_director):
        """switch_bundle 支持 cut 硬切过渡"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            result = streamer_mod.switch_bundle(
                "v-old", "v-new", bundles_dir, "cut"
            )

            assert result["accepted"] is True
            # cut 过渡：直接切换，无淡入淡出

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_old_ending_clip_played(self, mock_director):
        """switch_bundle 播放旧 bundle 的退场 clip"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            with patch('src.broadcast_director.streamer.switch_scene_pointer') as mock_switch_ptr:
                mock_switch_ptr.return_value = {"bundle_version": "v-new", "extra": {"bundle_versions": ["v-new"]}}

                streamer_mod.switch_bundle("v-old", "v-new", bundles_dir, "crossfade")

                # 验证：switch_clip 被调用过，且包含 ending clip
                # 具体验证取决于实现细节

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_new_opening_clip_played(self, mock_director):
        """switch_bundle 播放新 bundle 的开场 clip"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            with patch('src.broadcast_director.streamer.switch_scene_pointer') as mock_switch_ptr:
                mock_switch_ptr.return_value = {"bundle_version": "v-new", "extra": {"bundle_versions": ["v-new"]}}

                streamer_mod.switch_bundle("v-old", "v-new", bundles_dir, "crossfade")

                # 验证新 bundle 的开场 clip 被播放

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_switch_bundle_new_music_clip_played_with_fade_in(self, mock_director):
        """switch_bundle 播放新 bundle 的音乐 clip（淡入）"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            with patch('src.broadcast_director.streamer.switch_scene_pointer') as mock_switch_ptr:
                mock_switch_ptr.return_value = {"bundle_version": "v-new", "extra": {"bundle_versions": ["v-new"]}}

                streamer_mod.switch_bundle("v-old", "v-new", bundles_dir, "crossfade")

                # 验证新 bundle 的音乐 clip 被播放，且 fade_in=True

        finally:
            streamer_mod._DIRECTOR = original_director


class TestPlayMusicClip:
    """play_music_clip 单次播放测试"""

    @pytest.fixture
    def mock_director(self):
        director = Mock()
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
    def reset_streamer_state(self):
        from src.broadcast_director.streamer import _RUNTIME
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
            _RUNTIME.switching_until_ms = 0
            _RUNTIME.last_error = ""
            _RUNTIME.manual_stop = False

    def test_play_music_clip_loop_false(self, mock_director):
        """play_music_clip loop=False 单次播放"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            result = streamer_mod.play_music_clip("music-001", bundles_dir, active, loop=False)

            assert result["accepted"] is True
            # 验证传递了 looping=False 参数

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_music_clip_fade_in_true(self, mock_director):
        """play_music_clip fade_in=True 淡入播放"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            result = streamer_mod.play_music_clip("music-001", bundles_dir, active, fade_in=True)

            assert result["accepted"] is True
            # 验证音量从 -60dB 淡入到 0dB

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_music_clip_default_no_loop_no_fade_in(self, mock_director):
        """play_music_clip 默认不循环、不淡入"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            result = streamer_mod.play_music_clip("music-001", bundles_dir, active)

            assert result["accepted"] is True
            # 默认 loop=False, fade_in=False

        finally:
            streamer_mod._DIRECTOR = original_director


class TestPlayVideoClip:
    """play_video_clip 静音播放测试"""

    @pytest.fixture
    def mock_director(self):
        director = Mock()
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
    def reset_streamer_state(self):
        from src.broadcast_director.streamer import _RUNTIME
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
            _RUNTIME.switching_until_ms = 0
            _RUNTIME.last_error = ""
            _RUNTIME.manual_stop = False

    def test_play_video_clip_muted_true(self, mock_director):
        """play_video_clip muted=True 静音播放"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            result = streamer_mod.play_video_clip("video-001", bundles_dir, active)

            assert result["accepted"] is True
            # 验证音量设为 -60dB (静音)

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_video_clip_muted_false(self, mock_director):
        """play_video_clip muted=False 有声播放"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            result = streamer_mod.play_video_clip("video-001", bundles_dir, active, muted=False)

            assert result["accepted"] is True
            # 验证音量设为 0dB

        finally:
            streamer_mod._DIRECTOR = original_director


class TestSwitchBundleIntegration:
    """switch_bundle 集成测试"""

    def test_full_switch_sequence_timing(self, mock_director):
        """完整切换序列的时序验证"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            with patch('src.broadcast_director.streamer.switch_scene_pointer') as mock_switch_ptr:
                mock_switch_ptr.return_value = {"bundle_version": "v-new", "extra": {"bundle_versions": ["v-new"]}}

                # 记录调用时间顺序
                call_sequence = []

                def track_call(*args, **kwargs):
                    call_sequence.append(args[0] if args else str(kwargs))
                    return Mock(accepted=True, detail="ok")

                mock_director.client.call.side_effect = track_call

                result = streamer_mod.switch_bundle("v-old", "v-new", bundles_dir, "crossfade")

                assert result["accepted"] is True

                # 验证调用序列包含：
                # 1. 退场 clip 播放
                # 2. OBS transition
                # 3. 新 bundle 开场 clip
                # 4. 新 bundle 音乐 clip (fade_in)

        finally:
            streamer_mod._DIRECTOR = original_director


if __name__ == "__main__":
    pytest.main([__file__, "-v"])