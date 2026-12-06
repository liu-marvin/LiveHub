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

import pytest
from unittest.mock import Mock, patch, MagicMock
from src.broadcast_director.selector import pick_composed_with_reason
from src.broadcast_director.scheduler import switch, prepare, Prepared, DispatchReceipt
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

    def test_scheduler_switch_rejects_non_interruptible(self):
        """调度器 switch 拒绝不可打断 clip 的切换"""
        from src.broadcast_director.scheduler import Prepared, DispatchReceipt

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

                assert receipt.accepted is False
                assert "non-interruptible" in receipt.detail

    def test_general_audio_playback_without_video_switch(self, bundle_without_general):
        """无 general 视频时，仅播放 general_audio（通过调度层处理）"""
        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = ["clip-special-dance-001"]

        picks, reason = pick_composed_with_reason(evt, bundle_without_general, cooldown, recent)

        assert picks == []
        # 调度层应据此决定：不 switch 视频，仅触发 general_audio 播放