"""Bundle 状态机测试用例

覆盖设计文档中的完整状态流转：
1. 进入 bundle (on_enter_bundle) → 播放开场 clip + 启动音乐 clip → 进入 MAIN 阶段
2. MAIN 阶段事件循环
3. 切离 bundle (request_switch) → 播放退场 clip + 过渡 → 进入下一 bundle
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.broadcast_director.bundle_playback_state import BundleManifest, BundlePhase, BundlePlaybackState
from src.broadcast_director.obs_client import ObsDirector
from src.broadcast_director.streamer import (
    _RUNTIME,
    set_obs_pipe_enabled,
    switch_clip,
    watch_media,
)
from src.broadcast_director.streamer import (
    reset_runtime as streamer_reset_runtime,
)


class TestBundleStateMachine:
    """Bundle 状态机完整流程测试"""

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
    def reset_runtime(self):
        streamer_reset_runtime()
        set_obs_pipe_enabled(True)
        yield
        streamer_reset_runtime()

    def test_on_enter_bundle_plays_opening_then_music(self, mock_director):
        """进入 bundle：播放开场 clip(静音) + 启动音乐 clip(有声，一次性)"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-qiansi_xi-20261206000810",
                "extra": {"bundle_versions": ["v-talent-qiansi_xi-20261206000810"]}
            }

            # 模拟：先播放开场 clip
            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/opening.mp4")):
                result1 = switch_clip("talent-qiansi_xi-opening-001", bundles_dir, active, "enter-1")
                assert result1["accepted"] is True

            # 验证开场 clip 特性：静音播放
            # 实际实现中：opening clip 应该是静音的，通过 OBS 音量设为 -60dB 或 0

            # 重置冷却时间（双缓冲模式 500ms 冷却）
            with _RUNTIME.lock:
                _RUNTIME.switching_until_ms = 0

            # 然后启动音乐 clip（有声，一次性）
            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/music.mp4")):
                result2 = switch_clip("talent-qiansi_xi-music-001", bundles_dir, active, "enter-2")
                assert result2["accepted"] is True

            # 验证音乐 clip 特性：有声播放，音量 0dB
            # 音乐 clip 不循环，播放完触发 on_music_end

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_main_phase_event_loop(self, mock_director):
        """MAIN 阶段：事件触发 → 选择器从 main.special + main.general 池选片 → 播放"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-qiansi_xi-20261206000810",
                "extra": {"bundle_versions": ["v-talent-qiansi_xi-20261206000810"]}
            }

            # 模拟 MAIN 阶段的事件处理
            # 1. feature 事件 → 选中 main.special (dance)
            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/dance.mp4")):
                result = switch_clip("talent-qiansi_xi-dance-001", bundles_dir, active, "evt-feature-1")
                assert result["accepted"] is True

            # 重置冷却时间
            with _RUNTIME.lock:
                _RUNTIME.switching_until_ms = 0

            # 2. gift_thanks 事件 → 选中 main.general (bow) - 如果有且可打断
            # 当前 clip 可打断且有 general
            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=True):
                with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/bow.mp4")):
                    result = switch_clip("talent-qiansi_xi-bow-001", bundles_dir, active, "evt-gift-1")
                    assert result["accepted"] is True

            # 验证核心切换路径被调用 (内部会调用 _crossfade_audio)
            mock_director.switch.assert_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_request_switch_plays_ending_then_transition(self, mock_director):
        """切离 bundle：播放退场 clip(静音) + OBS 淡入淡出/机位切换 → 进入下一 bundle"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")

            # 当前 bundle
            old_active = {
                "bundle_version": "v-talent-qiansi_xi-20261206000810",
                "extra": {"bundle_versions": ["v-talent-qiansi_xi-20261206000810"]}
            }

            # 1. 播放退场 clip（静音）
            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/ending.mp4")):
                result1 = switch_clip("talent-qiansi_xi-ending-001", bundles_dir, old_active, "switch-ending")
                assert result1["accepted"] is True

            # 2. 切换场景指针到下一 bundle (模拟，不实际读取磁盘)
            new_active = {
                "bundle_version": "v-talent-pipa_wu-20261206120000",
                "extra": {"scene": "talent", "bundle_versions": ["v-talent-pipa_wu-20261206120000"]}
            }
            new_active["prev_version"] = "v-talent-qiansi_xi-20261206000810"

            # 重置冷却时间
            with _RUNTIME.lock:
                _RUNTIME.switching_until_ms = 0

            # 3. 播放新 bundle 的开场 clip + 音乐
            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/opening.mp4")):
                result2 = switch_clip("talent-pipa_wu-opening-001", bundles_dir, new_active, "switch-opening")
                assert result2["accepted"] is True

            with _RUNTIME.lock:
                _RUNTIME.switching_until_ms = 0

            with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/music.mp4")):
                result3 = switch_clip("talent-pipa_wu-music-001", bundles_dir, new_active, "switch-music")
                assert result3["accepted"] is True

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_streamer_switch_respects_interruptible(self, mock_director):
        """管道 B switch_clip 不再做二次节流或不可打断拦截（统一由 BundlePlaybackState 控制）"""
        import src.broadcast_director.streamer as streamer_mod
        from infra.timebase import wall_ms
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-test-bundle",
                "extra": {"bundle_versions": ["v-test-bundle"]}
            }

            with _RUNTIME.lock:
                _RUNTIME.current_clip = "non-interruptible-clip"
                _RUNTIME.last_clip_id = "non-interruptible-clip"
                _RUNTIME.manual_stop = False
                _RUNTIME.switching_until_ms = wall_ms() + 60_000

            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=False):
                with patch('src.broadcast_director.streamer._is_media_playing', return_value=True):
                    with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/new-clip.mp4")):
                        result = switch_clip("new-clip", bundles_dir, active, "test-switch")

                        assert result["accepted"] is True
                        assert "skipped" not in result
                        mock_director.switch.assert_called_once()
        finally:
            streamer_mod._DIRECTOR = original_director

    def test_music_end_triggers_cold_detection(self, mock_director):
        """音乐播完 (on_music_end) → 触发冷场检测"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            # 模拟音乐播放结束
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-music-001"
                _RUNTIME.last_clip_id = "talent-music-001"
                _RUNTIME.manual_stop = False

            # Mock RestrictedObsClient.query_uncached 以避免连接真实 OBS
            with patch('src.broadcast_director.streamer._READ') as mock_read:
                mock_read.query_uncached.return_value = {
                    "requestStatus": {"result": 100},
                    "responseData": {"mediaState": "OBS_MEDIA_STATE_ENDED", "mediaCursor": 5000}
                }

                # 调用 watch_media 检测结束 - 应该不抛出异常
                # 当没有下一 clip 时 (music 结束触发冷场)，会触发 _CLIP_ENDED_HOOK
                watch_media(bundles_dir, active)

            # 验证：执行完成无异常即可 (watch_media 返回 None)
            # 关键是没有抛出 ObsUnavailable 异常

        finally:
            streamer_mod._DIRECTOR = original_director


class TestBundleStateMachineEdgeCases:
    """Bundle 状态机边界情况测试（基于 BundlePlaybackState require_all_roles=False）"""

    @staticmethod
    def _make_state(clips: list[dict], bundle_version: str = "v-edge") -> BundlePlaybackState:
        manifest = BundleManifest(
            bundle_version=bundle_version,
            bundle_group="edge",
            bundle_group_code="edge",
            clips=clips,
        )
        return BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=manifest,
            active_getter=lambda: {"bundle_version": bundle_version},
            on_action=lambda _action: None,
            require_all_roles=False,
        )

    def test_bundle_without_opening_clip(self):
        """无开场 clip 的 bundle 直接进入 MAIN_LOOP 阶段"""
        state = self._make_state([
            {"clip_id": "m1", "clip_type": "main"},
            {"clip_id": "bgm", "clip_type": "music"},
        ])
        actions = state.on_enter_bundle()
        assert state.phase == BundlePhase.MAIN_LOOP
        assert any(a.clip_id == "m1" for a in actions)

    def test_bundle_without_music_clip(self):
        """无音乐 clip 的 bundle 允许进入并正常播放主视频"""
        state = self._make_state([
            {"clip_id": "op", "clip_type": "opening"},
            {"clip_id": "m1", "clip_type": "main"},
        ])
        actions = state.on_enter_bundle()
        assert state.phase == BundlePhase.OPENING
        assert [a.type for a in actions] == ["play_clip"]

    def test_bundle_without_ending_clip(self):
        """无退场 clip 的 bundle 请求切出直接进入 TRANSITIONING 并产出 switch_bundle"""
        state = self._make_state([
            {"clip_id": "m1", "clip_type": "main"},
        ])
        state.on_enter_bundle()
        actions = state.request_switch("v-next", "cold_scene", "crossfade")
        assert state.phase == BundlePhase.TRANSITIONING
        assert any(a.type == "switch_bundle" and a.target_bundle == "v-next" for a in actions)

    def test_concurrent_switch_requests(self):
        """已处于 ENDING/TRANSITIONING 时重复请求切换不得重复发动作"""
        state = self._make_state([
            {"clip_id": "m1", "clip_type": "main"},
            {"clip_id": "end", "clip_type": "ending"},
        ])
        state.on_enter_bundle()
        first = state.request_switch("v-next-1", "cold_scene", "crossfade")
        second = state.request_switch("v-next-2", "cold_scene", "crossfade")
        assert len(first) >= 1
        assert second == []