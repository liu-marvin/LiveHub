"""BundlePlaybackState 单元测试

覆盖设计文档中的完整状态流转：
1. 进入 bundle (on_enter_bundle) → 播放开场 clip + 启动音乐 clip → 进入 MAIN_LOOP 阶段
2. MAIN_LOOP 阶段：主片段轮播、冷场提前触发检测
3. 事件调度：关键词匹配 bundle.keywords，包含即切换
4. 全局事件：鸭降+播放音频，不改变 bundle 状态
5. 切离 bundle (request_switch) → 播放退场 clip + 过渡 → 进入下一 bundle
"""

import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.broadcast_director.bundle_playback_state import (
    BundleManifest,
    BundlePhase,
    BundlePlaybackState,
    load_bundle_manifest,
)


class TestBundlePlaybackState:
    """BundlePlaybackState 核心功能测试"""

    @pytest.fixture
    def mock_active_getter(self):
        """模拟 active_getter 回调"""
        return Mock(return_value={
            "bundle_version": "v-talent-test",
            "extra": {"bundle_versions": ["v-talent-test"]}
        })

    @pytest.fixture
    def mock_on_action(self):
        """模拟动作分发回调"""
        return Mock()

    @pytest.fixture
    def sample_manifest(self):
        """示例 bundle manifest"""
        return BundleManifest(
            bundle_version="v-talent-qiansi_xi-20261206000810",
            bundle_group="牵丝戏",
            bundle_group_code="qiansi_xi",
            keywords=["牵丝戏", "经典", "传统"],
            interruptible=True,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "opening-001", "clip_type": "opening", "clip_phase": "opening"},
                {"clip_id": "dance-001", "clip_type": "main", "clip_phase": "main", "clip_struct_type": "special"},
                {"clip_id": "dance-002", "clip_type": "main", "clip_phase": "main", "clip_struct_type": "special"},
                {"clip_id": "bow-001", "clip_type": "main", "clip_phase": "main", "clip_struct_type": "general"},
                {"clip_id": "ending-001", "clip_type": "ending", "clip_phase": "ending"},
                {"clip_id": "music-001", "clip_type": "music", "clip_phase": "music", "duration_ms": 180000},
            ]
        )

    @pytest.fixture
    def state(self, mock_active_getter, mock_on_action, sample_manifest):
        """创建状态机实例"""
        return BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=sample_manifest,
            active_getter=mock_active_getter,
            on_action=mock_on_action,
        )

    def test_initial_state_is_idle(self, state):
        """初始状态为 IDLE"""
        assert state.phase == BundlePhase.IDLE
        assert not state.cold_scene_triggered

    def test_on_enter_bundle_returns_opening_and_music_actions(self, state, mock_on_action):
        """on_enter_bundle：返回 opening clip(静音) + music clip(有声，一次性)"""
        actions = state.on_enter_bundle()

        assert len(actions) == 2
        assert state.phase == BundlePhase.OPENING

        # 第一个动作：opening clip，静音
        assert actions[0].type == "play_clip"
        assert actions[0].clip_id == "opening-001"
        assert actions[0].muted is True

        # 第二个动作：music clip，有声，不循环
        assert actions[1].type == "play_music"
        assert actions[1].clip_id == "music-001"
        assert actions[1].muted is False
        assert actions[1].loop is False

        # 验证回调被调用
        assert mock_on_action.call_count == 2

    def test_on_enter_bundle_idempotent(self, state):
        """重复调用 on_enter_bundle 不重复执行"""
        actions1 = state.on_enter_bundle()
        actions2 = state.on_enter_bundle()

        assert len(actions1) == 2
        assert len(actions2) == 0  # 第二次返回空

    def test_get_next_main_clip_random_mode(self, state):
        """get_next_main_clip：随机模式返回主片段池中的任意一个"""
        state.main_playback_mode = "random"
        clips = set()

        # 多次调用收集结果
        for _ in range(20):
            clip = state.get_next_main_clip()
            clips.add(clip)

        # 应该只从 main_clip_ids 中选择
        assert clips.issubset(set(state.main_clip_ids))
        assert len(clips) > 1  # 随机模式应该有变化

    def test_get_next_main_clip_sequential_mode(self, state):
        """get_next_main_clip：顺序模式按 manifest 顺序循环"""
        state.main_playback_mode = "sequential"
        state.main_playback_index = 0

        # 按顺序获取
        clip1 = state.get_next_main_clip()
        clip2 = state.get_next_main_clip()
        clip3 = state.get_next_main_clip()
        clip4 = state.get_next_main_clip()  # 应该循环回第一个

        assert clip1 == "dance-001"
        assert clip2 == "dance-002"
        assert clip3 == "bow-001"
        assert clip4 == "dance-001"  # 循环

    def test_check_cold_scene_trigger_before_threshold(self, state):
        """check_cold_scene_trigger：音乐剩余时间大于阈值时不触发"""
        state.on_enter_bundle()  # 启动音乐
        state.music_started_at = time.time() * 1000 - 100000  # 已播放 100 秒，剩余 80 秒

        triggered = state.check_cold_scene_trigger()
        assert triggered is False
        assert state.cold_scene_triggered is False

    def test_check_cold_scene_trigger_at_threshold(self, state):
        """check_cold_scene_trigger：音乐剩余时间 <= 阈值时返回 True（纯判断不改状态）"""
        state.on_enter_bundle()
        state.on_opening_ended()
        # 已播放 175 秒，剩余 5 秒 = 阈值
        state.music_started_at = time.time() * 1000 - 175000

        triggered = state.check_cold_scene_trigger()
        assert triggered is True
        assert state.cold_scene_triggered is False

    def test_check_cold_scene_trigger_idempotent(self, state):
        """on_cold_scene_trigger：真正发起切换后才置 cold_scene_triggered=True，之后不再重复触发"""
        state.on_enter_bundle()
        state.on_opening_ended()
        state.music_started_at = time.time() * 1000 - 175000

        # 目标为 None 时不锁死
        assert state.on_cold_scene_trigger(lambda: None) == []
        assert state.cold_scene_triggered is False
        assert state.check_cold_scene_trigger() is True

        # 拿到有效目标并发起切换后置 True
        actions = state.on_cold_scene_trigger(lambda: "v-next-bundle")
        assert len(actions) == 1
        assert actions[0].type == "queue_ending"
        assert state.cold_scene_triggered is True
        assert state.check_cold_scene_trigger() is False

    def test_check_cold_scene_trigger_wrong_phase(self, state):
        """check_cold_scene_trigger：非 MAIN_LOOP 阶段不触发"""
        state.phase = BundlePhase.OPENING
        state.music_started_at = time.time() * 1000 - 175000

        triggered = state.check_cold_scene_trigger()
        assert triggered is False

    def test_check_cold_scene_trigger_deterministic_now_ms(self, state):
        """check_cold_scene_trigger(now_ms=...)：使用确定性注入时钟判断冷场触发"""
        state.on_enter_bundle()
        state.on_opening_ended()
        # 音乐总长 180_000ms，阈值 5_000ms；设定从 100_000ms 开始播放
        state.music_started_at = 100_000.0

        # now_ms=274_999 -> 已播 174_999ms，剩余 5_001ms > 5_000ms -> False
        assert state.check_cold_scene_trigger(now_ms=274_999) is False
        # now_ms=275_000 -> 已播 175_000ms，剩余 5_000ms <= 5_000ms -> True
        assert state.check_cold_scene_trigger(now_ms=275_000) is True
        # now_ms=280_000 -> 剩余 0ms <= 5_000ms -> True
        assert state.check_cold_scene_trigger(now_ms=280_000.0) is True
        assert state.cold_scene_triggered is False

    def test_on_user_event_keyword_match_cuts_bundle(self, state):
        """on_user_event：关键词匹配包含即切换（需 interruptible）"""
        state.on_enter_bundle()
        state.on_opening_ended()

        # 创建另一个 bundle
        other_manifest = BundleManifest(
            bundle_version="v-talent-pipa_wu-20261206120000",
            bundle_group="琵琶舞",
            bundle_group_code="pipa_wu",
            keywords=["琵琶舞", "古典"],
            interruptible=True,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "opening-002", "clip_type": "opening"},
                {"clip_id": "dance-003", "clip_type": "main"},
                {"clip_id": "ending-002", "clip_type": "ending"},
                {"clip_id": "music-002", "clip_type": "music", "duration_ms": 180000},
            ]
        )
        other_state = BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=other_manifest,
            active_getter=state.active_getter,
            on_action=state.on_action,
        )

        # 事件文本包含目标 bundle 的关键词
        event = {"text": "我想看琵琶舞", "type": "danmaku"}

        actions = state.on_user_event(event, [state, other_state])

        # 应该先返回 queue_ending，ending 结束后才发 obs_transition + switch_bundle
        assert len(actions) == 1
        assert actions[0].type == "queue_ending"
        assert state.phase == BundlePhase.ENDING

        end_actions = state.on_ending_ended()
        switch_actions = [a for a in end_actions if a.type == "switch_bundle"]
        assert len(switch_actions) == 1
        assert switch_actions[0].target_bundle == "v-talent-pipa_wu-20261206120000"
        assert state.phase == BundlePhase.TRANSITIONING

    def test_on_user_event_non_interruptible_blocked(self, state):
        """on_user_event：目标 bundle 不可打断时被拦截"""
        state.on_enter_bundle()

        other_manifest = BundleManifest(
            bundle_version="v-talent-pipa_wu-20261206120000",
            bundle_group="琵琶舞",
            bundle_group_code="pipa_wu",
            keywords=["琵琶舞"],
            interruptible=False,  # 不可打断
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "opening-002", "clip_type": "opening"},
                {"clip_id": "dance-003", "clip_type": "main"},
                {"clip_id": "ending-002", "clip_type": "ending"},
                {"clip_id": "music-002", "clip_type": "music", "duration_ms": 180000},
            ]
        )
        other_state = BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=other_manifest,
            active_getter=state.active_getter,
            on_action=state.on_action,
        )

        event = {"text": "琵琶舞", "type": "danmaku"}
        actions = state.on_user_event(event, [state, other_state])

        # 应该被拦截，无切换动作
        assert len(actions) == 0

    def test_on_user_event_no_keyword_no_cut(self, state):
        """on_user_event：无关键词匹配不切换"""
        state.on_enter_bundle()

        other_manifest = BundleManifest(
            bundle_version="v-talent-pipa_wu-20261206120000",
            bundle_group="琵琶舞",
            bundle_group_code="pipa_wu",
            keywords=["琵琶舞"],
            interruptible=True,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "opening-002", "clip_type": "opening"},
                {"clip_id": "dance-003", "clip_type": "main"},
                {"clip_id": "ending-002", "clip_type": "ending"},
                {"clip_id": "music-002", "clip_type": "music", "duration_ms": 180000},
            ]
        )
        other_state = BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=other_manifest,
            active_getter=state.active_getter,
            on_action=state.on_action,
        )

        event = {"text": "完全不相关的内容", "type": "danmaku"}
        actions = state.on_user_event(event, [state, other_state])

        assert len(actions) == 0

    def test_on_global_event_returns_single_audio_action(self, state):
        """on_global_event：在活跃态只产出一个 play_general_audio action，不改变 phase"""
        state.on_enter_bundle()
        state.on_opening_ended()
        original_phase = state.phase
        assert original_phase == BundlePhase.MAIN_LOOP

        for event_type in ["user_enter", "user_follow", "user_like", "user_gift", "user_share"]:
            actions = state.on_global_event(event_type)

            assert len(actions) == 1
            assert actions[0].type == "play_general_audio"
            assert actions[0].event_type == event_type

        # phase 不变
        assert state.phase == original_phase

    def test_on_global_event_active_and_inactive_phases(self, state, mock_on_action):
        """on_global_event：仅在 OPENING 与 MAIN_LOOP 触发，IDLE/ENDING/TRANSITIONING 返回空"""
        # IDLE 态不触发
        assert state.phase == BundlePhase.IDLE
        assert state.on_global_event("user_enter") == []
        mock_on_action.assert_not_called()

        # OPENING 态正常触发
        state.on_enter_bundle()
        assert state.phase == BundlePhase.OPENING
        mock_on_action.reset_mock()
        opening_actions = state.on_global_event("user_like")
        assert len(opening_actions) == 1
        assert opening_actions[0].type == "play_general_audio"
        assert opening_actions[0].event_type == "user_like"
        assert state.phase == BundlePhase.OPENING
        mock_on_action.assert_called_once_with(opening_actions[0])

        # MAIN_LOOP 态正常触发
        state.on_opening_ended()
        assert state.phase == BundlePhase.MAIN_LOOP
        mock_on_action.reset_mock()
        main_actions = state.on_global_event("user_gift")
        assert len(main_actions) == 1
        assert main_actions[0].type == "play_general_audio"
        assert main_actions[0].event_type == "user_gift"
        assert state.phase == BundlePhase.MAIN_LOOP
        mock_on_action.assert_called_once_with(main_actions[0])

        # ENDING 态不触发
        state.request_switch("v-next-bundle", reason="event", transition="crossfade")
        assert state.phase == BundlePhase.ENDING
        mock_on_action.reset_mock()
        assert state.on_global_event("user_follow") == []
        assert state.phase == BundlePhase.ENDING
        mock_on_action.assert_not_called()

        # TRANSITIONING 态不触发
        state.on_ending_ended()
        assert state.phase == BundlePhase.TRANSITIONING
        mock_on_action.reset_mock()
        assert state.on_global_event("user_share") == []
        assert state.phase == BundlePhase.TRANSITIONING
        mock_on_action.assert_not_called()

    def test_request_switch_validates_interruptible(self, state):
        """request_switch：事件驱动切换校验 interruptible"""
        state.on_enter_bundle()
        state.manifest.interruptible = False

        # 事件驱动切换被拦截
        actions = state.request_switch("v-target", reason="event", transition="crossfade")
        assert len(actions) == 0

    def test_request_switch_cold_bypasses_interruptible(self, state):
        """request_switch：冷场切换绕过 interruptible 校验"""
        state.on_enter_bundle()
        state.on_opening_ended()
        state.manifest.interruptible = False

        # 冷场切换不被拦截：先发 queue_ending，ending 结束后发 obs_transition + switch_bundle
        actions = state.request_switch("v-target", reason="cold", transition="crossfade")
        assert len(actions) == 1
        assert actions[0].type == "queue_ending"

        end_actions = state.on_ending_ended()
        switch_actions = [a for a in end_actions if a.type == "switch_bundle"]
        assert len(switch_actions) == 1
        assert switch_actions[0].target_bundle == "v-target"

    def test_request_switch_returns_correct_sequence(self, state):
        """request_switch + on_ending_ended：分两阶段返回正确的动作序列"""
        state.on_enter_bundle()
        state.on_opening_ended()

        actions = state.request_switch("v-target", reason="event", transition="camera_switch")

        assert len(actions) == 1
        # 1. queue_ending
        assert actions[0].type == "queue_ending"
        assert actions[0].clip_id == "ending-001"
        assert actions[0].muted is True
        assert state.phase == BundlePhase.ENDING

        # ending 结束：2. obs_transition + 3. switch_bundle
        end_actions = state.on_ending_ended()
        assert len(end_actions) == 2
        assert end_actions[0].type == "obs_transition"
        assert end_actions[0].transition == "camera_switch"
        assert end_actions[0].fade_out is True
        assert end_actions[1].type == "switch_bundle"
        assert end_actions[1].target_bundle == "v-target"
        assert end_actions[1].transition == "camera_switch"
        assert state.phase == BundlePhase.TRANSITIONING

    def test_on_main_clip_ended_plays_next(self, state):
        """on_main_clip_ended：自动播放下一个主片段"""
        state.on_enter_bundle()
        state.on_opening_ended()
        state.main_playback_mode = "sequential"
        state.main_playback_index = 0

        actions = state.on_main_clip_ended()

        assert len(actions) == 1
        assert actions[0].type == "play_clip"
        assert actions[0].clip_id == "dance-001"
        assert actions[0].muted is True

    def test_on_music_ended_returns_cold_flag(self, state):
        """on_music_ended：返回是否需要冷场处理"""
        state.on_enter_bundle()

        # 未触发冷场检测时
        needs_cold = state.on_music_ended()
        assert needs_cold is True  # 需要冷场处理

        # 已触发冷场检测时
        state.cold_scene_triggered = True
        needs_cold = state.on_music_ended()
        assert needs_cold is False

    def test_get_music_remaining_ms(self, state):
        """get_music_remaining_ms：计算音乐剩余时间"""
        state.on_enter_bundle()
        state.music_duration_ms = 180000
        state.music_started_at = time.time() * 1000 - 60000  # 已播放 60 秒

        remaining = state.get_music_remaining_ms()
        assert 119000 <= remaining <= 121000  # 约 120 秒剩余

    def test_get_state_info(self, state):
        """get_state_info：返回状态信息供导演台显示"""
        state.on_enter_bundle()
        assert state.get_state_info()["phase"] == "opening"
        state.on_opening_ended()

        info = state.get_state_info()

        assert info["bundle_version"] == "v-talent-qiansi_xi-20261206000810"
        assert info["bundle_group"] == "牵丝戏"
        assert info["bundle_group_code"] == "qiansi_xi"
        assert info["phase"] == "main_loop"
        assert info["music_duration_ms"] == 180000
        assert info["is_interruptible"] is True
        assert info["cold_scene_strategy"] == "round_robin"
        assert "music_remaining_ms" in info


class TestBundleManifestLoading:
    """BundleManifest 加载测试"""

    def test_load_bundle_manifest_from_json(self, tmp_path):
        """从 JSON 文件加载 manifest"""
        manifest_data = {
            "bundle_version": "v-test-001",
            "bundle_group": "测试节目",
            "bundle_group_code": "test",
            "keywords": "测试,关键词,匹配",  # 字符串格式
            "interruptible": False,
            "cold_scene_strategy": "weighted",
            "cold_scene_trigger_ms": 3000,
            "clips": [
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 120000},
            ]
        }

        manifest_path = tmp_path / "v-test-001" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        import json
        manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False))

        manifest = load_bundle_manifest(tmp_path, "v-test-001")

        assert manifest.bundle_version == "v-test-001"
        assert manifest.bundle_group == "测试节目"
        assert manifest.keywords == ["测试", "关键词", "匹配"]
        assert manifest.interruptible is False
        assert manifest.cold_scene_strategy == "weighted"
        assert manifest.cold_scene_trigger_ms == 3000
        assert len(manifest.clips) == 4

    def test_load_bundle_manifest_keywords_list_format(self, tmp_path):
        """keywords 为列表格式时正确解析"""
        manifest_data = {
            "bundle_version": "v-test-002",
            "bundle_group": "测试节目2",
            "keywords": ["关键词1", "关键词2"],
            "clips": [
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 120000},
            ]
        }

        manifest_path = tmp_path / "v-test-002" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        import json
        manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False))

        manifest = load_bundle_manifest(tmp_path, "v-test-002")
        assert manifest.keywords == ["关键词1", "关键词2"]


# Module-level fixtures for edge cases
@pytest.fixture
def mock_active_getter_edge():
    return Mock(return_value={"bundle_version": "v-test", "extra": {"bundle_versions": ["v-test"]}})

@pytest.fixture
def mock_on_action_edge():
    return Mock()


class TestBundlePlaybackStateEdgeCases:
    """边界情况测试"""

    def test_bundle_without_music_raises_error(self, mock_active_getter_edge, mock_on_action_edge):
        """无音乐 clip 抛出错误"""
        manifest = BundleManifest(
            bundle_version="v-test",
            bundle_group="测试",
            bundle_group_code="test",
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
            ]
        )

        with pytest.raises(ValueError, match="missing music clip"):
            BundlePlaybackState(Path("/fake"), manifest, mock_active_getter_edge, mock_on_action_edge)

    def test_bundle_without_opening_raises_error(self, mock_active_getter_edge, mock_on_action_edge):
        """无开场 clip 抛出错误"""
        manifest = BundleManifest(
            bundle_version="v-test",
            bundle_group="测试",
            bundle_group_code="test",
            clips=[
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000},
            ]
        )

        with pytest.raises(ValueError, match="missing opening clip"):
            BundlePlaybackState(Path("/fake"), manifest, mock_active_getter_edge, mock_on_action_edge)

    def test_bundle_without_ending_raises_error(self, mock_active_getter_edge, mock_on_action_edge):
        """无退场 clip 抛出错误"""
        manifest = BundleManifest(
            bundle_version="v-test",
            bundle_group="测试",
            bundle_group_code="test",
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000},
            ]
        )

        with pytest.raises(ValueError, match="missing ending clip"):
            BundlePlaybackState(Path("/fake"), manifest, mock_active_getter_edge, mock_on_action_edge)

    def test_bundle_without_main_clips_raises_error(self, mock_active_getter_edge, mock_on_action_edge):
        """无主片段抛出错误"""
        manifest = BundleManifest(
            bundle_version="v-test",
            bundle_group="测试",
            bundle_group_code="test",
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000},
            ]
        )

        with pytest.raises(ValueError, match="missing main clips"):
            BundlePlaybackState(Path("/fake"), manifest, mock_active_getter_edge, mock_on_action_edge)

    def test_empty_keywords_no_match(self, mock_active_getter_edge, mock_on_action_edge):
        """空关键词列表不匹配"""
        manifest = BundleManifest(
            bundle_version="v-source",
            bundle_group="源",
            bundle_group_code="source",
            keywords=["源"],
            interruptible=True,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000},
            ]
        )
        state = BundlePlaybackState(Path("/fake/bundles"), manifest, mock_active_getter_edge, mock_on_action_edge)
        state.on_enter_bundle()

        other_manifest = BundleManifest(
            bundle_version="v-target",
            bundle_group="目标",
            bundle_group_code="target",
            keywords=[],  # 空
            interruptible=True,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=5000,
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000},
            ]
        )
        other_state = BundlePlaybackState(
            bundles_dir=Path("/fake/bundles"),
            manifest=other_manifest,
            active_getter=mock_active_getter_edge,
            on_action=mock_on_action_edge,
        )

        event = {"text": "任意文本", "type": "danmaku"}
        actions = state.on_user_event(event, [state, other_state])

        assert len(actions) == 0