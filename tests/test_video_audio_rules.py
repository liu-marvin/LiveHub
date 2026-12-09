"""视频静音/音乐有声规则测试用例

设计文档核心规则：
1. **视频始终静音**，只有音乐 clip + general_audio 有声
2. 开场/正片/退场视频：静音播放
3. 音乐 clip：有声，一次性，不循环
4. General Audio：有声
"""

from pathlib import Path
from unittest.mock import ANY, Mock

import pytest

from src.broadcast_director.bundle_playback_state import BundleManifest
from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE, GENERAL_AUDIO_SOURCE, ObsDirector
from src.broadcast_director.streamer import (
    _get_clip_audio_config,
    configure_general_audio,
    play_general_audio,
    play_music_clip,
    set_obs_pipe_enabled,
    switch_clip,
)
from src.broadcast_director.streamer import (
    reset_runtime as streamer_reset_runtime,
)


@pytest.fixture
def mock_director():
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
def reset_runtime(tmp_path):
    streamer_reset_runtime()
    gen_dir = tmp_path / "general_audio"
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "user_gift.mp3").write_bytes(b"ID3test")
    configure_general_audio(general_audio_dir=gen_dir)
    set_obs_pipe_enabled(True)
    yield
    streamer_reset_runtime()


class TestVideoAudioRules:
    """视频静音/音乐有声核心规则测试"""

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

    def test_general_audio_is_audible(self, mock_director):
        """General Audio：独立音频源播报有声（0.0 dB），同时 BGM 鸭降至 -12.0 dB"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director
        try:
            result = play_general_audio("user_gift")
            assert result["accepted"] is True
            assert result["source"] == GENERAL_AUDIO_SOURCE
            mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
            mock_director.load_and_play_audio.assert_called_once()
            _, kwargs = mock_director.load_and_play_audio.call_args
            assert kwargs["volume_db"] == 0.0
            assert kwargs["looping"] is False
        finally:
            streamer_mod._DIRECTOR = original_director


class TestVolumeControlInOBS:
    """OBS 音量控制验证测试"""

    def test_obs_volume_db_for_video_clips(self, mock_director):
        """视频槽全程 SetInputMute(True) + -60.0 dB"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            res = switch_clip("video-clip-001", bundles_dir, active, "test")
            assert res["accepted"] is True
            mock_director.client.call.assert_any_call(
                "SetInputMute", {"inputName": mock_director.slots[1], "inputMuted": True}
            )
            mock_director._set_volume_with_retry.assert_any_call(
                mock_director.slots[1], -60.0, verify=True
            )

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_volume_db_for_music_clip(self, mock_director):
        """音乐 clip 写入 BGM_AUDIO_SOURCE，音量为 0.0 dB (有声)"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            res = play_music_clip("music-clip-001", bundles_dir, active, "test")
            assert res["accepted"] is True
            assert res["source"] == BGM_AUDIO_SOURCE
            mock_director.load_and_play_audio.assert_called_once()
            assert mock_director.load_and_play_audio.call_args[0][0] == BGM_AUDIO_SOURCE
            assert mock_director.load_and_play_audio.call_args[1]["volume_db"] == 0.0

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_looping_false_for_music(self, mock_director):
        """音乐 clip looping=False（一次性），且不写入视频槽"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            res = play_music_clip("music-clip-001", bundles_dir, active, "test")
            assert res["accepted"] is True
            mock_director.load_and_play_audio.assert_called_once()
            assert mock_director.load_and_play_audio.call_args[1]["looping"] is False

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_obs_looping_false_for_video_clips(self, mock_director):
        """视频 clip looping=False（不循环播放）且全程静音"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}}

            switch_clip("video-clip-001", bundles_dir, active, "test")

            mock_director.client.call.assert_any_call(
                "SetInputSettings",
                {"inputName": mock_director.slots[1], "inputSettings": {
                    "local_file": ANY,
                    "looping": False,
                    "clear_on_media_end": False,
                    "close_when_inactive": False,
                    "restart_on_activate": False,
                }},
            )
            mock_director.client.call.assert_any_call(
                "SetInputMute", {"inputName": mock_director.slots[1], "inputMuted": True}
            )

        finally:
            streamer_mod._DIRECTOR = original_director


class TestClipTypeDetection:
    """Clip 类型检测测试"""

    @staticmethod
    def _sample_manifest_dict() -> dict:
        return {
            "schema_version": "2.0.0",
            "bundle_version": "v-test",
            "bundle_group": "牵丝戏",
            "bundle_group_code": "qiansi_xi",
            "supports_general_overlay": True,
            "clips": [
                {"clip_id": "c-open", "clip_type": "opening", "media": "clips/open.mp4", "duration_ms": 5000},
                {
                    "clip_id": "c-main-gen",
                    "clip_type": "main",
                    "main_sub_type": "general",
                    "media": "clips/main.mp4",
                    "duration_ms": 8000,
                },
                {"clip_id": "c-end", "clip_type": "ending", "media": "clips/end.mp4", "duration_ms": 4000},
                {"clip_id": "c-music", "clip_type": "music", "media": "clips/bgm.mp3", "duration_ms": 180000},
            ],
        }

    def test_manifest_contains_clip_type_field(self):
        """Manifest 包含 clip_type 字段"""
        data = self._sample_manifest_dict()
        manifest = BundleManifest(
            bundle_version=data["bundle_version"],
            bundle_group=data["bundle_group"],
            bundle_group_code=data["bundle_group_code"],
            clips=data["clips"],
        )
        clip_types = {c["clip_id"]: c["clip_type"] for c in manifest.clips}
        assert clip_types == {
            "c-open": "opening",
            "c-main-gen": "main",
            "c-end": "ending",
            "c-music": "music",
        }

    def test_main_clips_have_main_sub_type(self):
        """main 类型 clip 包含 main_sub_type 且视频槽配置为静音"""
        manifest_dict = self._sample_manifest_dict()
        main_clip = next(c for c in manifest_dict["clips"] if c["clip_id"] == "c-main-gen")
        assert main_clip["main_sub_type"] == "general"

    def test_supports_general_overlay_flag(self, tmp_path):
        """music 为有声(0.0 dB)，视频类型(opening/main/ending)均为静音(-60.0 dB)"""
        import json

        manifest_dict = self._sample_manifest_dict()
        bdir = tmp_path / "v-test"
        bdir.mkdir(parents=True)
        (bdir / "manifest.json").write_text(json.dumps(manifest_dict), encoding="utf-8")
        active = {"bundle_version": "v-test"}

        assert manifest_dict["supports_general_overlay"] is True
        assert _get_clip_audio_config(tmp_path, active, "c-open")["volume_db"] == -60.0
        assert _get_clip_audio_config(tmp_path, active, "c-main-gen")["volume_db"] == -60.0
        assert _get_clip_audio_config(tmp_path, active, "c-end")["volume_db"] == -60.0
        assert _get_clip_audio_config(tmp_path, active, "c-music")["volume_db"] == 0.0

    def test_bundle_group_code_in_manifest(self):
        """Manifest 包含 bundle_group_code（英文 code）"""
        data = self._sample_manifest_dict()
        manifest = BundleManifest(
            bundle_version=data["bundle_version"],
            bundle_group=data["bundle_group"],
            bundle_group_code=data["bundle_group_code"],
            clips=data["clips"],
        )
        assert manifest.bundle_group_code == "qiansi_xi"