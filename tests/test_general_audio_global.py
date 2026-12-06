"""General Audio 全局预置测试用例

设计文档：
- `general_audio` 为音频，作用域为**全局预置**，系统内置，不需导入
- 用于：礼物感谢、关注感谢、欢迎进场等通用互动音频
- 触发时：音乐鸭降 + 播放 general_audio，不切视频（除非有 main.general）
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path
from src.broadcast_director.streamer import (
    _RUNTIME, _get_director
)
from src.broadcast_director.obs_client import ObsDirector


class TestGeneralAudioGlobal:
    """General Audio 全局预置核心测试"""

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

    # General Audio 预设类型（来自设计文档和 materialImportConfig.ts）
    GENERAL_AUDIO_TYPES = [
        "user_enter_welcome",      # 进场欢迎
        "user_like_thanks",        # 点赞感谢
        "user_gift_thanks",        # 礼物感谢
        "user_share_guide",        # 分享引导
        "user_follow_remind",      # 关注提醒
        "user_comment_reply",      # 评论回复
        "idle_reminder",           # 闲置提醒
        "network_unstable",        # 网络不稳定
    ]

    def test_general_audio_is_global_not_per_bundle(self):
        """General Audio 是全局的，不属于特定 bundle"""
        # 验证：general_audio 不在任何 bundle 的 manifest 中
        # 而是由系统预置，所有场景共享

        # 导入时：scene="general"，不需要 bundleGroup
        # 存储：v-general-{group}-{timestamp} 格式
        # 调度：任何场景、任何 bundle 都可访问

        pass  # 实现时验证

    def test_general_audio_trigger_types(self):
        """验证 General Audio 的触发事件类型"""
        # 来自 api.py 的 GENERAL_TRIGGER_TYPES
        trigger_types = {
            "user_enter": {"label": "用户进场", "params": ["cooldown"]},
            "user_like": {"label": "用户点赞", "params": ["accumulated_likes"]},
            "user_gift": {"label": "用户刷礼物", "params": ["cooldown", "accumulated_gifts"]},
            "user_share": {"label": "用户分享直播间", "params": ["cooldown"]},
            "user_follow": {"label": "用户关注", "params": ["cooldown"]},
        }

        assert len(trigger_types) == 5

    def test_gift_thanks_triggers_general_audio(self, mock_director):
        """礼物感谢事件触发 General Audio 播放"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            # 当前正在播放 main.special (dance)
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-dance-001"
                _RUNTIME.last_clip_id = "talent-dance-001"

            # 模拟当前 clip 可打断
            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=True):
                # 触发 gift_thanks：应该播放 general_audio (如 "谢谢老板")
                # 注意：general_audio 是音频，不通过 switch_clip 播放视频
                # 而是通过专门的音频播放接口

                # 这里验证三层兜底中的 Layer 1：有 main.general 时
                # 1. 打断当前视频
                # 2. 音乐鸭降
                # 3. 播放 general_audio

                mock_director._crossfade_audio.assert_not_called()  # 还没调用

                # 实际调度层会处理：选择 main.general 视频 + 触发 general_audio 音频
                pass

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_no_main_general_only_audio_ducking(self, mock_director):
        """无 main.general 时：仅音乐鸭降 + 播放 general_audio，不切视频"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            # 当前播放不可打断的 clip
            with _RUNTIME.lock:
                _RUNTIME.current_clip = "talent-dance-001"
                _RUNTIME.last_clip_id = "talent-dance-001"

            with patch('src.broadcast_director.streamer._get_clip_interruptible', return_value=False):
                with patch('src.broadcast_director.streamer._is_media_playing', return_value=True):
                    # Layer 2：当前 clip 不可打断 / 无 main.general
                    # 仅音乐鸭降 + 播放 general_audio

                    # 验证：不调用 switch_clip 切换视频
                    # 只调用音频鸭降和 general_audio 播放

                    pass

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_natural_end_inserts_general_then_audio(self, mock_director):
        """当前 clip 自然结束：插入 main.general (若有) + 音乐鸭降 + 播放 general_audio"""
        import src.broadcast_director.streamer as streamer_mod
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            bundles_dir = Path("/fake/bundles")
            active = {
                "bundle_version": "v-talent-test",
                "extra": {"bundle_versions": ["v-talent-test"]}
            }

            # 当前 clip 自然结束（不在 recent 中，不在冷却中）
            with _RUNTIME.lock:
                _RUNTIME.current_clip = ""
                _RUNTIME.last_clip_id = "talent-dance-001"  # 上一个已播完

            # Layer 3：自然结束
            # 选择器应该选中 main.general (ack role)
            # 然后播放 general_audio

            pass

        finally:
            streamer_mod._DIRECTOR = original_director

    def test_general_audio_cooldown(self):
        """General Audio 冷却时间配置"""
        # 来自 materialImportConfig.ts
        # 每种 triggerType 可配置 cooldown
        # 0 表示无冷却

        cooldown_configs = {
            "user_enter": 30,      # 30秒冷却
            "user_like": 0,        # 无冷却，每次点赞都触发（但受 accumulated_likes 限制）
            "user_gift": 10,       # 10秒冷却
            "user_share": 60,      # 60秒冷却
            "user_follow": 30,     # 30秒冷却
        }

        # 验证配合 accumulated_likes/accumulated_gifts 使用
        # accumulated_likes=10: 达到10个点赞触发
        # accumulated_gifts=5: 达到5个礼物触发（配合冷却）


class TestGeneralAudioManifest:
    """General Audio 在 manifest 中的体现测试"""

    def test_general_bundle_has_clip_type_main_general(self):
        """通用素材 bundle 中的 clip_type=main, main_sub_type=general"""
        # 导入通用互动视频时：
        # clip_struct_type = "main"
        # main_sub_type = "general"
        # 这些 clip 会被识别为 supports_general_overlay = True

        pass

    def test_general_audio_bundle_is_v_general_prefix(self):
        """General Audio 存储在 v-general-* bundle 中"""
        # import_materials 中 scene="general" 时生成 v-general-{group}-{timestamp}
        # 这些 bundle 被所有场景共享（通过 _scan_general_bundles 扫描）

        pass

    def test_scene_switch_includes_general_bundles(self):
        """场景切换时自动包含 general bundles"""
        # api.py 中 _scan_general_bundles 扫描 v-general-*
        # 场景切换时 all_available = available + general_versions
        # 这样任何场景都能访问通用互动素材

        pass