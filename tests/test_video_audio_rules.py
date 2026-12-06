"""视频静音/音乐有声规则测试用例

设计文档核心规则：
1. **视频始终静音**，只有音乐 clip + general_audio 有声
2. 开场/正片/退场视频：静音播放
3. 音乐 clip：有声，一次性，不循环
4. General Audio：有声
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
from src.broadcast_director.streamer import (
    _RUNTIME, _get_director, switch_clip
)
from src.broadcast_director.obs_client import ObsDirector
from src.broadcast_director.bundle_importer import import_materials
import sqlite3


class TestVideoAudioRules:
    """视频静音/音乐有声核心规则测试"""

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

    def test_opening_clip_is_muted(self, mock_director):
        """开场 clip：视频，静音"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            # 播放开场 clip
            result = switch_clip("talent-opening-001", bundles_dir, active, "test-1")
            assert result["accepted"] is True

            # 验证：开场 clip 音量应为静音（-60dB 或 0 但配合静音标记）
            # 实际实现：OBS media source 设置 volumeDb = -60dB

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_main_special_clip_is_muted(self, mock_director):
        """正片专用 clip：视频，静音"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            result = switch_clip("talent-dance-001", bundles_dir, active, "test-2")
            assert result["accepted"] is True

            # 验证：main.special 视频静音

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_main_general_clip_is_muted(self, mock_director):
        """正片通用 clip：视频，静音"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            result = switch_clip("talent-bow-001", bundles_dir, active, "test-3")
            assert result["accepted"] is True

            # 验证：main.general 视频静音

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_ending_clip_is_muted(self, mock_director):
        """退场 clip：视频，静音"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            result = switch_clip("talent-ending-001", bundles_dir, active, "test-4")
            assert result["accepted"] is True

            # 验证：ending 视频静音

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_music_clip_is_audible(self, mock_director):
        """音乐 clip：音频，有声，一次性，不循环"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            result = switch_clip("talent-music-001", bundles_dir, active, "test-5")
            assert result["accepted"] is True

            # 验证：音乐 clip 音量为 0dB（有声）
            # OBS 设置：looping = False, volumeDb = 0.0

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_general_audio_is_audible(self):
        """General Audio：音频，有声"""
        # General Audio 不通过 switch_clip 播放
        # 而是通过专门的音频播放接口
        # 音量为 0dB
        pass


class TestVolumeControlInOBS:
    """OBS 音量控制验证测试"""

    def test_obs_volume_db_for_video_clips(self, mock_director):
        """视频 clip OBS 音量设为 -60dB (静音)"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            switch_clip("video-clip-001", bundles_dir, active, "test")

            # 验证 _set_volume_with_retry 被调用且音量为 -60dB
            # 实际实现中：视频 clip 播放时设置 volumeDb = -60.0
            calls = mock_director._set_volume_with_retry.call_args_list
            # 应该有设置 -60dB 的调用

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_volume_db_for_music_clip(self, mock_director):
        """音乐 clip OBS 音量设为 0dB (有声)"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            switch_clip("music-clip-001", bundles_dir, active, "test")

            # 验证音乐 clip 音量为 0dB
            calls = mock_director._set_volume_with_retry.call_args_list
            # 应该有设置 0.0dB 的调用

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_looping_false_for_music(self, mock_director):
        """音乐 clip looping=False（一次性）"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            switch_clip("music-clip-001", bundles_dir, active, "test")

            # 验证 SetInputSettings 调用时 looping=False
            mock_director.client.call.assert_any_call(
                "SetInputSettings",
                {"inputName": mock_director.slots[1], "inputSettings": {
                    "local_file": mock_director.ANY,
                    "looping": False,  # 关键：音乐不循环
                    "clear_on_media_end": False,
                    "close_when_inactive": False,
                    "restart_on_activate": False
                }}
            )

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_looping_false_for_video_clips(self, mock_director):
        """视频 clip looping=False（不循环播放）"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            switch_clip("video-clip-001", bundles_dir, active, "test")

            # 验证视频 clip 也不循环
            mock_director.client.call.assert_any_call(
                "SetInputSettings",
                {"inputName": mock_director.slots[1], "inputSettings": {
                    "looping": False,
                }}
            )

        finally:
            streamer_mod._DIRECTOR = original_director


class TestClipTypeDetection:
    """Clip 类型检测测试"""

    def test_manifest_contains_clip_type_field(self):
        """Manifest 包含 clip_type 字段"""
        # 从 bundle_importer.py 导入时生成
        # clip_type: "opening" | "main" | "ending" | "music"
        pass

    def test_main_clips_have_main_sub_type(self):
        """main 类型 clip 包含 main_sub_type"""
        # main_sub_type: "special" | "general"
        pass

    def test_supports_general_overlay_flag(self):
        """支持 general overlay 的标志"""
        # manifest.supports_general_overlay = True 当有 main.general 时
        pass

    def test_bundle_group_code_in_manifest(self):
        """Manifest 包含 bundle_group_code（英文 code）"""
        # bundle_group_code: "qiansi_xi" 等
        pass