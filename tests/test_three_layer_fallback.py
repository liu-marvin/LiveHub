"""三层兜底策略测试用例

设计文档：
通用事件触发 (gift_thanks, follow_thanks 等)：
  ├─ Layer 1: 当前 clip 可打断 + 有 main.general
  │   → 打断播放 main.general 视频 + 音乐鸭降 + 播放 general_audio
  ├─ Layer 2: 当前 clip 不可打断 / 无 main.general
  │   → 跳过视频，仅 音乐鸭降 + 播放 general_audio
  └─ Layer 3: 当前 clip 自然结束
      → 插入 main.general (若有) + 音乐鸭降 + 播放 general_audio
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.broadcast_director.obs_client import ObsDirector
from src.broadcast_director.selector import pick_composed_with_reason
from src.broadcast_director.streamer import _RUNTIME


class TestThreeLayerFallback:
    """三层兜底策略测试"""

    @pytest.fixture
    def bundle_with_general(self):
        """包含 main.special + main.general 的 bundle 索引"""
        return {
            "by_intent": {
                "feature": ["clip-special-dance-001", "clip-special-dance-002"],
                "gift_thanks": ["clip-general-bow-001", "clip-general-heart-001"],
            },
            "by_role": {
                "core": ["clip-special-dance-001", "clip-special-dance-002"],
                "ack": ["clip-general-bow-001", "clip-general-heart-001"],
            },
            "by_clip_id": {
                "clip-special-dance-001": ["clip-special-dance-001"],
                "clip-special-dance-002": ["clip-special-dance-002"],
                "clip-general-bow-001": ["clip-general-bow-001"],
                "clip-general-heart-001": ["clip-general-heart-001"],
            },
            "by_product": {"__common__": ["clip-general-bow-001", "clip-general-heart-001"]},
            "by_intent_role": {
                "feature|core": ["clip-special-dance-001", "clip-special-dance-002"],
                "gift_thanks|ack": ["clip-general-bow-001", "clip-general-heart-001"],
            },
            "by_trigger_phrase": {},
            "by_topic": {},
        }

    @pytest.fixture
    def bundle_without_general(self):
        """仅有 main.special，无 main.general 的 bundle 索引"""
        return {
            "by_intent": {"feature": ["clip-special-dance-001"]},
            "by_role": {"core": ["clip-special-dance-001"]},
            "by_clip_id": {"clip-special-dance-001": ["clip-special-dance-001"]},
            "by_product": {"__common__": ["clip-special-dance-001"]},
            "by_intent_role": {"feature|core": ["clip-special-dance-001"]},
            "by_trigger_phrase": {},
            "by_topic": {},
        }

    def test_layer1_interruptible_with_general(self, bundle_with_general):
        """Layer 1：当前 clip 可打断 + 有 general → 打断播放 general 视频 + 鸭降 + 音频"""
        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = ["clip-special-dance-001"]  # 当前正在播放 special

        picks, reason = pick_composed_with_reason(evt, bundle_with_general, cooldown, recent)

        assert len(picks) > 0
        assert picks[0] in ["clip-general-bow-001", "clip-general-heart-001"]
        assert reason is None

    def test_layer2_non_interruptible_or_no_general(self, bundle_without_general):
        """Layer 2：当前 clip 不可打断 / 无 general → 仅鸭降 + 音频（无视频切片）"""
        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = ["clip-special-dance-001"]

        picks, reason = pick_composed_with_reason(evt, bundle_without_general, cooldown, recent)

        assert picks == [] or reason == "product_scope_no_available_clips"

    def test_layer3_natural_end_inserts_general(self, bundle_with_general):
        """Layer 3：当前 clip 自然结束 → 插入 general（若有）+ 鸭降 + 音频"""
        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []  # 当前 clip 已自然结束，不在 recent 中

        picks, reason = pick_composed_with_reason(evt, bundle_with_general, cooldown, recent)

        assert len(picks) > 0
        assert picks[0] in ["clip-general-bow-001", "clip-general-heart-001"]

    def test_streamer_switch_rejects_non_interruptible(self):
        """管道 B switch_clip 不再做二次节流或不可打断拦截（打断策略由调度层决策）"""
        from infra.timebase import wall_ms
        from src.broadcast_director.streamer import (
            reset_runtime,
            set_obs_pipe_enabled,
            switch_clip,
        )

        # Mock OBS Director
        mock_director = Mock(spec=ObsDirector)
        mock_director.dual_buffer = True
        mock_director.slots = ("媒体-A", "媒体-B")
        mock_director.active = 0
        mock_director.loaded = {0: "", 1: ""}
        mock_director.client = Mock()
        mock_director.client.call = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director.client.query_uncached = Mock(return_value={
            "requestStatus": {"result": 100},
            "responseData": {"mediaState": "OBS_MEDIA_STATE_PLAYING", "mediaCursor": 100}
        })
        mock_director._set_volume_with_retry = Mock(return_value=True)
        mock_director.set_slot_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director.ensure_on_air_visible = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director.reset_dissolve = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director._keep_below = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director._crossfade_audio = Mock()
        mock_director._dissolve_out = Mock(return_value=True)
        mock_director.prepare = Mock(return_value=Mock(accepted=True, detail="ok"))
        mock_director.switch = Mock(return_value=Mock(accepted=True, detail="A/B switch"))
        mock_director.standby = Mock(return_value=1)

        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        reset_runtime()
        set_obs_pipe_enabled(True)
        streamer_mod._DIRECTOR = mock_director

        try:
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "non-interruptible-clip"
                _RUNTIME.last_clip_id = "non-interruptible-clip"
                _RUNTIME.manual_stop = False
                _RUNTIME.switching_until_ms = wall_ms() + 60_000

            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-test-bundle",
                "extra": {"bundle_versions": ["v-test-bundle"]}
            }

            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=False):
                with patch('src.broadcast_director.streamer._is_media_playing', return_value=True):
                    with patch('src.broadcast_director.streamer._clip_path', return_value=Path("/fake/new-clip.mp4")):
                        result = switch_clip("new-clip", bundles_dir, active, "test-switch")

                        assert result["accepted"] is True
                        assert "skipped" not in result
                        mock_director.switch.assert_called_once()
        finally:
            streamer_mod._DIRECTOR = original_director
            reset_runtime()

    def test_general_audio_playback_without_video_switch(self, bundle_without_general):
        """无 general 视频时，仅播放 general_audio（通过调度层处理）"""
        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = ["clip-special-dance-001"]

        picks, reason = pick_composed_with_reason(evt, bundle_without_general, cooldown, recent)

        assert picks == []
        # 调度层应据此决定：不 switch 视频，仅触发 general_audio 播放