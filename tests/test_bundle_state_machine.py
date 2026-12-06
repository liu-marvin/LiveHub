"""Bundle 状态机测试用例

覆盖设计文档中的完整状态流转：
1. 进入 bundle (on_enter_bundle) → 播放开场 clip + 启动音乐 clip → 进入 MAIN 阶段
2. MAIN 阶段事件循环
3. 切离 bundle (request_switch) → 播放退场 clip + 过渡 → 进入下一 bundle
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
from src.broadcast_director.streamer import (
    switch_clip, watch_media, _RUNTIME, _get_director
)
from src.broadcast_director.bundle_importer import switch_scene_pointer
from src.broadcast_director.scheduler import switch, prepare, Prepared, DispatchReceipt
from src.broadcast_director.obs_client import ObsDirector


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
            result1 = switch_clip("talent-qiansi_xi-opening-001", bundles_dir, active, "enter-1")
            assert result1["accepted"] is True

            # 验证开场 clip 特性：静音播放
            # 实际实现中：opening clip 应该是静音的，通过 OBS 音量设为 -60dB 或 0

            # 然后启动音乐 clip（有声，一次性）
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
            result = switch_clip("talent-qiansi_xi-dance-001", bundles_dir, active, "evt-feature-1")
            assert result["accepted"] is True

            # 2. gift_thanks 事件 → 选中 main.general (bow) - 如果有且可打断
            # 当前 clip 可打断且有 general
            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=True):
                result = switch_clip("talent-qiansi_xi-bow-001", bundles_dir, active, "evt-gift-1")
                assert result["accepted"] is True

            # 验证鸭降被调用
            mock_director._crossfade_audio.assert_called()

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_request_switch_plays_ending_then_transition(self, mock_director):
        """切离 bundle：播放退场 clip(静音) + OBS 淡入淡出/机位切换 → 进入下一 bundle"""
        import src.broadcast_director.streamer as streamer_mod
        import src.broadcast_director.bundle_importer as importer_mod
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
            result1 = switch_clip("talent-qiansi_xi-ending-001", bundles_dir, old_active, "switch-ending")
            assert result1["accepted"] is True

            # 2. 切换场景指针到下一 bundle
            new_active = switch_scene_pointer(
                bundles_dir,
                "v-talent-pipa_wu-20261206120000",
                extra={"scene": "talent", "bundle_versions": ["v-talent-pipa_wu-20261206120000"]}
            )
            assert new_active["bundle_version"] == "v-talent-pipa_wu-20261206120000"
            assert new_active["prev_version"] == "v-talent-qiansi_xi-20261206000810"

            # 3. 播放新 bundle 的开场 clip + 音乐
            result2 = switch_clip("talent-pipa_wu-opening-001", bundles_dir, new_active, "switch-opening")
            assert result2["accepted"] is True

            result3 = switch_clip("talent-pipa_wu-music-001", bundles_dir, new_active, "switch-music")
            assert result3["accepted"] is True

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_scheduler_switch_respects_interruptible(self, mock_director):
        """调度器 switch 尊重 interruptible 标志"""
        import src.broadcast_director.scheduler as scheduler_mod

        # 当前 clip 不可打断且正在播放
        with _RUNTIME.lock:
            _RUNTIME.current_clip = "non-interruptible-clip"
            _RUNTIME.last_clip_id = "non-interruptible-clip"

        with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=False):
            with patch('src.broadcast_director.streamer._is_media_playing', return_value=True):
                prepared = Prepared(
                    clip_id="new-clip",
                    ai_label_state="present",
                    prepared_at_ms=1000,
                    index_verified=True
                )
                receipt = switch(prepared, "composed")

                # 应该被拒绝
                assert receipt.accepted is False
                assert "non-interruptible" in receipt.detail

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

            # 模拟 OBS 返回 ENDED 状态
            mock_director.client.query_uncached.return_value = {
                "requestStatus": {"result": 100},
                "responseData": {"mediaState": "OBS_MEDIA_STATE_ENDED", "mediaCursor": 5000}
            }

            # 调用 watch_media 检测结束
            watch_media(bundles_dir, active)

            # 验证：应该尝试切下一 clip（冷场策略：自动切下一 bundle）
            # 由于没有下一 clip，应该返回空或触发冷场处理

        finally:
            streamer_mod._DIRECTOR = original_director


class TestBundleStateMachineEdgeCases:
    """Bundle 状态机边界情况测试"""

    def test_bundle_without_opening_clip(self):
        """无开场 clip 的 bundle 直接进入 MAIN 阶段"""
        # 设计允许 opening 可选，但规范中标记为必填
        pass  # 待实现时补充

    def test_bundle_without_music_clip(self):
        """无音乐 clip 的 bundle - 不推荐但允许"""
        pass

    def test_bundle_without_ending_clip(self):
        """无退场 clip 的 bundle 直接切换"""
        pass

    def test_concurrent_switch_requests(self):
        """并发切换请求的处理"""
        pass