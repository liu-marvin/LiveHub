"""全局通用音频鸭降测试（新架构）

测试：
1. play_general_audio() - 非阻塞：背景音乐 -12dB → 播放音频 → 立即返回
2. 状态机集成 - on_global_event() 只产出单个 action，不改变 bundle 状态
3. 音乐不停止，仅降低音量
4. MEDIA_ENDED 由 watch_media 恢复 0dB，且不触发调度续播
"""

from unittest.mock import Mock

import pytest


class TestPlayGeneralAudio:
    """play_general_audio 核心鸭降逻辑测试"""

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
        director.set_audio_volume = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.load_and_play_audio = Mock(return_value=Mock(accepted=True, detail="ok"))
        director.mute_audio_source = Mock(return_value=Mock(accepted=True, detail="ok"))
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
    def reset_streamer_state(self, tmp_path):
        from src.broadcast_director import streamer as streamer_mod

        streamer_mod.reset_runtime()
        gen_dir = tmp_path / "general_audio"
        gen_dir.mkdir(parents=True, exist_ok=True)
        for name in ("gift_thanks", "user_enter", "user_like", "user_gift", "user_share", "user_follow"):
            (gen_dir / f"{name}.mp3").write_bytes(b"ID3test")
        streamer_mod.configure_general_audio(general_audio_dir=gen_dir)
        streamer_mod.set_obs_pipe_enabled(True)
        yield
        streamer_mod.reset_runtime()

    def test_play_general_audio_ducks_music_to_minus_12db(self, mock_director):
        """通用音频播放时，BGM_AUDIO_SOURCE 鸭降到 -12.0 dB，GENERAL_AUDIO_SOURCE 独立播报"""
        import src.broadcast_director.streamer as streamer_mod
        from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE, GENERAL_AUDIO_SOURCE
        from src.broadcast_director.streamer import _RUNTIME

        with _RUNTIME.lock:
            _RUNTIME.current_clip = "talent-music-001"
            _RUNTIME.last_clip_id = "talent-music-001"

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            result = streamer_mod.play_general_audio("gift_thanks")

            assert result["accepted"] is True
            assert result["source"] == GENERAL_AUDIO_SOURCE
            mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
            mock_director.load_and_play_audio.assert_called_once()
            assert mock_director.load_and_play_audio.call_args[0][0] == GENERAL_AUDIO_SOURCE
            mock_director.switch.assert_not_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_general_audio_does_not_restore_inline(self, mock_director):
        """D3：播放动作立即返回，音量恢复留给后续 restore_music / restore_general_audio_duck"""
        import src.broadcast_director.streamer as streamer_mod
        from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE
        from src.broadcast_director.streamer import _RUNTIME

        with _RUNTIME.lock:
            _RUNTIME.current_clip = "talent-music-001"
            _RUNTIME.last_clip_id = "talent-music-001"

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            result = streamer_mod.play_general_audio("gift_thanks")
            assert result["accepted"] is True

            mock_director.set_audio_volume.assert_called_once_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
            with _RUNTIME.lock:
                assert _RUNTIME.pending_restore is True
                assert _RUNTIME.pending_restore_source == BGM_AUDIO_SOURCE
                assert _RUNTIME.current_clip == "talent-music-001"

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_general_audio_music_not_stopped(self, mock_director):
        """鸭降期间音乐与推流不停止，且不抢占视频槽"""
        import src.broadcast_director.streamer as streamer_mod
        from src.broadcast_director.streamer import _RUNTIME

        with _RUNTIME.lock:
            _RUNTIME.current_clip = "talent-music-001"
            _RUNTIME.last_clip_id = "talent-music-001"

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            streamer_mod.play_general_audio("gift_thanks")

            stop_calls = [c for c in mock_director.client.call.call_args_list if c[0][0] == "StopStream"]
            assert len(stop_calls) == 0

            safe_calls = [
                c for c in mock_director.client.call.call_args_list
                if c[0][0] == "SetCurrentProgramScene" and "SAFE" in str(c)
            ]
            assert len(safe_calls) == 0
            mock_director.switch.assert_not_called()

            with _RUNTIME.lock:
                assert _RUNTIME.current_clip == "talent-music-001"

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_play_general_audio_all_event_types(self, mock_director):
        """所有 5 种通用事件类型都能触发 BGM 鸭降与 GENERAL_AUDIO_SOURCE 播报"""
        import src.broadcast_director.streamer as streamer_mod
        from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE, GENERAL_AUDIO_SOURCE
        from src.broadcast_director.streamer import _RUNTIME

        with _RUNTIME.lock:
            _RUNTIME.current_clip = "talent-music-001"
            _RUNTIME.last_clip_id = "talent-music-001"

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        event_types = ["user_enter", "user_like", "user_gift", "user_share", "user_follow"]

        try:
            for event_type in event_types:
                mock_director.set_audio_volume.reset_mock()
                mock_director.load_and_play_audio.reset_mock()

                result = streamer_mod.play_general_audio(event_type)
                assert result["accepted"] is True, f"Event {event_type} should be accepted"
                mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
                assert mock_director.load_and_play_audio.call_args[0][0] == GENERAL_AUDIO_SOURCE

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_missing_general_audio_does_not_duck(self, mock_director):
        """资产缺失时直接返回 accepted=False，绝不误触发 -12.0 dB 鸭降"""
        import src.broadcast_director.streamer as streamer_mod

        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director
        try:
            result = streamer_mod.play_general_audio("non_existent_event")
            assert result["accepted"] is False
            mock_director.set_audio_volume.assert_not_called()
            mock_director.load_and_play_audio.assert_not_called()
        finally:
            streamer_mod._DIRECTOR = original_director

    def test_restore_general_audio_duck_without_scheduling(self, monkeypatch, mock_director):
        """restore_general_audio_duck 恢复 BGM 0.0 dB，不触发任何调度钩子"""
        import src.broadcast_director.streamer as streamer_mod
        from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE

        with streamer_mod._RUNTIME.lock:
            streamer_mod._RUNTIME.current_clip = "talent-music-001"
            streamer_mod._RUNTIME.last_clip_id = "talent-music-001"
            streamer_mod._RUNTIME.pending_restore = True
            streamer_mod._RUNTIME.pending_restore_source = BGM_AUDIO_SOURCE

        monkeypatch.setattr(streamer_mod, "_DIRECTOR", mock_director)
        monkeypatch.setattr(streamer_mod, "_get_director", lambda: mock_director)
        assert not hasattr(streamer_mod, "_CLIP_ENDED_HOOK")

        streamer_mod.restore_general_audio_duck()

        mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, 0.0, fade_ms=120)
        with streamer_mod._RUNTIME.lock:
            assert streamer_mod._RUNTIME.pending_restore is False
            assert streamer_mod._RUNTIME.current_clip == "talent-music-001"


class TestGeneralAudioIndex:
    """General Audio 索引测试"""

    def test_general_audio_index_has_five_types(self):
        """General Audio 索引包含 5 种固定类型"""
        from src.broadcast_director.selector import GENERAL_AUDIO_INDEX

        expected_types = ["user_enter", "user_like", "user_gift", "user_share", "user_follow"]

        for event_type in expected_types:
            assert event_type in GENERAL_AUDIO_INDEX
            assert GENERAL_AUDIO_INDEX[event_type] is not None
            assert GENERAL_AUDIO_INDEX[event_type].startswith("general-")

    def test_general_audio_index_clip_ids_format(self):
        """General Audio clip_id 格式正确"""
        from src.broadcast_director.selector import GENERAL_AUDIO_INDEX

        for event_type, clip_id in GENERAL_AUDIO_INDEX.items():
            assert clip_id.startswith("general-")
            assert event_type in clip_id or clip_id.endswith(f"-{event_type}")


class TestStateMachineGlobalEventIntegration:
    """状态机集成 on_global_event 测试"""

    def test_on_global_event_calls_ducking_not_switch(self):
        """on_global_event 只产出单个音频动作，不切换 bundle 状态"""
        from src.broadcast_director.bundle_state_machine import BundlePlaybackState

        manifest = {
            "bundle_version": "v-talent-test",
            "bundle_group": "test",
            "keywords": ["test"],
            "interruptible": True,
            "cold_scene_trigger_ms": 5000,
            "clips": [
                {"clip_id": "op-001", "clip_type": "opening"},
                {"clip_id": "main-001", "clip_type": "main", "clip_struct_type": "special"},
                {"clip_id": "music-001", "clip_type": "music", "duration_ms": 180000},
            ]
        }

        state = BundlePlaybackState(manifest)
        state.on_enter_bundle()

        original_phase = state.phase

        # 调用 on_global_event
        actions = state.on_global_event("gift_thanks")

        # phase 不应改变
        assert state.phase == original_phase

        # D3：只产出单个 play_general_audio action，不再派发独立鸭降/恢复动作
        from src.broadcast_director.bundle_state_machine import ScheduleActionType
        action_types = [a.action_type for a in actions]
        assert len(actions) == 1
        assert ScheduleActionType.PLAY_GENERAL_AUDIO in action_types
        assert ScheduleActionType.DUCK_MUSIC not in action_types
        assert ScheduleActionType.RESTORE_MUSIC not in action_types

        # 不应有 SWITCH_BUNDLE 动作
        assert ScheduleActionType.SWITCH_BUNDLE not in action_types

    def test_on_global_event_correct_event_type_passed(self):
        """on_global_event 传递正确的 event_type"""
        from src.broadcast_director.bundle_state_machine import BundlePlaybackState

        manifest = {
            "bundle_version": "v-talent-test",
            "bundle_group": "test",
            "keywords": ["test"],
            "interruptible": True,
            "cold_scene_trigger_ms": 5000,
            "clips": [
                {"clip_id": "op-001", "clip_type": "opening"},
                {"clip_id": "main-001", "clip_type": "main"},
                {"clip_id": "music-001", "clip_type": "music", "duration_ms": 180000},
            ]
        }

        state = BundlePlaybackState(manifest)
        state.on_enter_bundle()

        for event_type in ["user_enter", "user_like", "user_gift", "user_share", "user_follow"]:
            actions = state.on_global_event(event_type)

            audio_action = next(a for a in actions if a.action_type.value == "play_general_audio")
            assert audio_action.event_type == event_type


if __name__ == "__main__":
    pytest.main([__file__, "-v"])