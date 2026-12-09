"""P0 调度核心测试用例：选择器过滤、Bundle 状态机、推流过渡、场景切换集成

执行计划对应：
- P0.1: 选择器过滤 - 仅从 clip_type=main 池选片
- P0.2: Bundle 状态机 - on_enter_bundle, on_event, on_music_end, request_switch
- P0.3: 推流层 switch_bundle + 音乐单次播放
- P0.4: 场景切换集成 - /api/scene/switch 自动进入默认 bundle
"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.broadcast_director.api import (
    _build_bundle_indexes as api_build_bundle_indexes,
)
from src.broadcast_director.api import (
    _scan_general_bundles,
)
from src.broadcast_director.bundle_importer import switch_scene_pointer
from src.broadcast_director.bundle_state_machine import BundlePhase, BundleStateMachine, SceneController
from src.broadcast_director.obs_client import BGM_AUDIO_SOURCE, ObsDirector
from src.broadcast_director.selector import pick_composed_with_reason
from src.broadcast_director.streamer import (
    _RUNTIME,
    _get_clip_audio_config,
    duck_music,
    restore_music,
    set_obs_pipe_enabled,
)
from src.broadcast_director.streamer import (
    reset_runtime as streamer_reset_runtime,
)

# =====================================================================
# Test Fixtures
# =====================================================================

@pytest.fixture
def mock_director():
    """模拟 OBS Director"""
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
    director.load_video_and_seek = Mock(return_value=Mock(accepted=True, detail="ok"))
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
def reset_runtime():
    """每个测试前后重置 streamer runtime"""
    with _RUNTIME.lock:
        _RUNTIME.current_clip = ""
        _RUNTIME.last_clip_id = ""
        _RUNTIME.switching_until_ms = 0
        _RUNTIME.last_error = ""
        _RUNTIME.manual_stop = False
        _RUNTIME.streaming = False
    yield
    with _RUNTIME.lock:
        _RUNTIME.current_clip = ""
        _RUNTIME.last_clip_id = ""
        _RUNTIME.manual_stop = False


@pytest.fixture
def sample_manifest_with_all_types():
    """包含所有 clip_type 的 manifest"""
    return {
        "schema_version": "2.0.0",
        "bundle_version": "v-test-bundle-20261206",
        "bundle_group": "测试节目",
        "bundle_group_code": "test_group",
        "supports_general_overlay": True,
        "interruptible": True,
        "clips": [
            # opening - 视频，静音
            {"clip_id": "test-opening-001", "clip_type": "opening", "media": "clips/test-opening-001.mp4",
             "semantic": {"intent": "greeting", "role": "ack", "topic": "opening"}},
            # main.special - 视频，静音，参与调度
            {
                "clip_id": "test-dance-001", "clip_type": "main", "main_sub_type": "special",
                "media": "clips/test-dance-001.mp4",
                "semantic": {"intent": "feature", "role": "core", "topic": "dance"},
            },
            {
                "clip_id": "test-dance-002", "clip_type": "main", "main_sub_type": "special",
                "media": "clips/test-dance-002.mp4",
                "semantic": {"intent": "feature", "role": "core", "topic": "dance"},
            },
            # main.general - 视频，静音，参与调度
            {
                "clip_id": "test-bow-001", "clip_type": "main", "main_sub_type": "general",
                "media": "clips/test-bow-001.mp4",
                "semantic": {"intent": "gift_thanks", "role": "ack", "topic": "general"},
            },
            {
                "clip_id": "test-heart-001", "clip_type": "main", "main_sub_type": "general",
                "media": "clips/test-heart-001.mp4",
                "semantic": {"intent": "gift_thanks", "role": "ack", "topic": "general"},
            },
            # ending - 视频，静音
            {"clip_id": "test-ending-001", "clip_type": "ending", "media": "clips/test-ending-001.mp4",
             "semantic": {"intent": "thanks", "role": "tail", "topic": "ending"}},
            # music - 音频，有声，一次性
            {"clip_id": "test-music-001", "clip_type": "music", "media": "clips/test-music-001.mp3",
             "semantic": {"intent": "bgm", "role": "single", "topic": "music"}},
            # general_audio - 音频，全局预置
            {
                "clip_id": "general-user_enter_welcome-001",
                "clip_type": "general_audio",
                "global": True,
                "media": "clips/general-user_enter_welcome-001.mp3",
                "semantic": {"intent": "user_enter", "role": "single", "topic": "general_audio"},
            },
        ]
    }


@pytest.fixture
def bundle_indexes_main_only(sample_manifest_with_all_types):
    """构建仅包含 main clip 的索引（模拟过滤后的结果）"""
    from shared_core.dispatch_index import build_five_indexes
    # 过滤出 main 类型的 clips
    main_clips = [c for c in sample_manifest_with_all_types["clips"] if c.get("clip_type") == "main"]
    filtered_manifest = {**sample_manifest_with_all_types, "clips": main_clips}
    return build_five_indexes(filtered_manifest, None)


# =====================================================================
# P0.1: 选择器过滤 - 仅从 clip_type=main 池选片
# =====================================================================

class TestSelectorFilterMainOnly:
    """选择器应仅从 clip_type=main 的 clips 中选片，忽略 opening/ending/music/general_audio"""

    def test_pick_composed_excludes_opening_clips(self, sample_manifest_with_all_types):
        """选择器不应选中 opening 类型的 clip"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "greeting", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        # greeting intent 应该匹配 opening clip，但选择器应过滤掉
        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        # 应该选中 main clips，而不是 opening
        for clip_id in picks:
            assert not clip_id.startswith("test-opening-"), f"Should not pick opening clip: {clip_id}"
            assert clip_id.startswith("test-")  # main clips 以 test- 开头

    def test_pick_composed_excludes_ending_clips(self, sample_manifest_with_all_types):
        """选择器不应选中 ending 类型的 clip"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        for clip_id in picks:
            assert not clip_id.startswith("test-ending-"), f"Should not pick ending clip: {clip_id}"

    def test_pick_composed_excludes_music_clips(self, sample_manifest_with_all_types):
        """选择器不应选中 music 类型的 clip"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "bgm", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        # music clip 不应被选中
        for clip_id in picks:
            assert not clip_id.startswith("test-music-"), f"Should not pick music clip: {clip_id}"

    def test_pick_composed_excludes_general_audio_clips(self, sample_manifest_with_all_types):
        """选择器不应选中 general_audio 类型的 clip（全局预置音频）"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "user_enter", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        for clip_id in picks:
            assert not clip_id.startswith("general-"), f"Should not pick general_audio clip: {clip_id}"

    def test_pick_composed_includes_main_special_and_general(self, sample_manifest_with_all_types):
        """选择器应选中 main.special 和 main.general clips"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "feature", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        assert len(picks) > 0
        # 应该选中 dance clips (main.special)
        for clip_id in picks:
            assert (
                clip_id.startswith("test-dance-")
                or clip_id.startswith("test-bow-")
                or clip_id.startswith("test-heart-")
            )

    def test_pick_composed_gift_thanks_picks_main_general(self, sample_manifest_with_all_types):
        """gift_thanks intent 应优先选中 main.general clips（ack role）"""
        from shared_core.dispatch_index import build_five_indexes
        indexes = build_five_indexes(sample_manifest_with_all_types, None)

        evt = {"intent": "gift_thanks", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        assert len(picks) > 0
        # gift_thanks 应该匹配 main.general (bow, heart)
        for clip_id in picks:
            assert clip_id.startswith("test-bow-") or clip_id.startswith("test-heart-"), \
                f"gift_thanks should pick main.general clips, got: {clip_id}"


# =====================================================================
# P0.2: Bundle 状态机
# =====================================================================

class TestBundleStateMachine:
    """Bundle 状态机完整流程测试"""

    @pytest.fixture
    def mock_callbacks(self):
        """模拟状态机回调"""
        return {
            "on_play_clip": Mock(),
            "on_music_end": Mock(),
            "on_switch_complete": Mock(),
        }

    @pytest.fixture
    def active_getter(self):
        """模拟 active getter"""
        return Mock(return_value={
            "bundle_version": "v-test-bundle-20261206",
            "extra": {"bundle_versions": ["v-test-bundle-20261206"]}
        })

    def test_on_enter_bundle_plays_opening_then_music(
        self, mock_callbacks, active_getter, sample_manifest_with_all_types, tmp_path
    ):
        """进入 bundle：播放开场 clip(静音) + 启动音乐 clip(有声，一次性)"""
        # 创建临时 bundle 目录和 manifest
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        manifest_path = bundle_dir / "manifest.json"
        manifest_path.write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        machine = BundleStateMachine(
            bundles_dir=tmp_path,
            bundle_version="v-test-bundle-20261206",
            active_getter=active_getter,
            on_play_clip=mock_callbacks["on_play_clip"],
            on_music_end=mock_callbacks["on_music_end"],
            on_switch_complete=mock_callbacks["on_switch_complete"],
        )

        # 执行 enter
        machine.enter()

        # 验证：应该调用两次 on_play_clip
        assert mock_callbacks["on_play_clip"].call_count == 2

        # 第一次调用：opening clip (muted=True)
        call1 = mock_callbacks["on_play_clip"].call_args_list[0]
        assert call1[0][0] == "test-opening-001"  # clip_id
        # 验证 muted 参数（通过 switch_clip 传递）

        # 第二次调用：music clip (muted=False, is_music=True)
        call2 = mock_callbacks["on_play_clip"].call_args_list[1]
        assert call2[0][0] == "test-music-001"  # clip_id

        # 验证状态变为 MAIN
        assert machine.get_current_phase() == BundlePhase.MAIN

    def test_main_phase_event_handling(self, mock_callbacks, active_getter, sample_manifest_with_all_types, tmp_path):
        """MAIN 阶段：事件触发 → 选择器从 main.special + main.general 池选片"""
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        manifest_path = bundle_dir / "manifest.json"
        manifest_path.write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        machine = BundleStateMachine(
            bundles_dir=tmp_path,
            bundle_version="v-test-bundle-20261206",
            active_getter=active_getter,
            on_play_clip=mock_callbacks["on_play_clip"],
            on_music_end=mock_callbacks["on_music_end"],
            on_switch_complete=mock_callbacks["on_switch_complete"],
        )
        machine.enter()

        # 处理 feature 事件
        machine.handle_event("feature")
        # handle_event 返回选中的 clip_id（由上层 decide 处理实际播放）
        # 这里验证机器状态正确
        assert machine.get_current_phase() == BundlePhase.MAIN

        # 验证有 main.special 和 main.general clips
        assert machine.has_main_general() is True
        assert len(machine.get_main_general_clips()) == 2
        assert len(machine.get_main_special_clips()) == 2

    def test_request_switch_plays_ending_then_transition(
        self, mock_callbacks, active_getter, sample_manifest_with_all_types, tmp_path
    ):
        """切离 bundle：播放退场 clip(静音) → 等待结束 → 触发场景切换回调"""
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        manifest_path = bundle_dir / "manifest.json"
        manifest_path.write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        machine = BundleStateMachine(
            bundles_dir=tmp_path,
            bundle_version="v-test-bundle-20261206",
            active_getter=active_getter,
            on_play_clip=mock_callbacks["on_play_clip"],
            on_music_end=mock_callbacks["on_music_end"],
            on_switch_complete=mock_callbacks["on_switch_complete"],
        )
        machine.enter()

        # 请求切换
        machine.request_switch()

        # 验证：应该播放 ending clip
        mock_callbacks["on_play_clip"].assert_called()
        # 最后一次调用应该是 ending clip
        last_call = mock_callbacks["on_play_clip"].call_args_list[-1]
        assert last_call[0][0] == "test-ending-001"

        # 验证状态变为 EXITING
        assert machine.get_current_phase() == BundlePhase.EXITING

    def test_on_music_end_triggers_cold_detection(
        self, mock_callbacks, active_getter, sample_manifest_with_all_types, tmp_path
    ):
        """音乐播完 (on_music_end) → 触发冷场检测"""
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        manifest_path = bundle_dir / "manifest.json"
        manifest_path.write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        machine = BundleStateMachine(
            bundles_dir=tmp_path,
            bundle_version="v-test-bundle-20261206",
            active_getter=active_getter,
            on_play_clip=mock_callbacks["on_play_clip"],
            on_music_end=mock_callbacks["on_music_end"],
            on_switch_complete=mock_callbacks["on_switch_complete"],
        )
        machine.enter()

        # 模拟 music clip 结束
        machine.on_clip_ended("test-music-001")

        # 验证 on_music_end 回调被调用
        mock_callbacks["on_music_end"].assert_called_once_with("v-test-bundle-20261206")

    def test_interruptible_flag_from_manifest(self, mock_callbacks, active_getter, tmp_path):
        """bundle 级 interruptible 标志从 manifest 读取"""
        manifest = {
            "bundle_version": "v-test-interruptible",
            "bundle_group": "测试",
            "bundle_group_code": "test",
            "interruptible": False,  # 显式设为不可打断
            "clips": [
                {"clip_id": "test-main-001", "clip_type": "main", "main_sub_type": "special",
                 "semantic": {"intent": "feature", "role": "core"}},
            ]
        }
        bundle_dir = tmp_path / "v-test-interruptible"
        bundle_dir.mkdir(parents=True)
        (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        machine = BundleStateMachine(
            bundles_dir=tmp_path,
            bundle_version="v-test-interruptible",
            active_getter=active_getter,
            on_play_clip=mock_callbacks["on_play_clip"],
            on_music_end=mock_callbacks["on_music_end"],
            on_switch_complete=mock_callbacks["on_switch_complete"],
        )

        assert machine.is_bundle_interruptible() is False


# =====================================================================
# P0.3: 推流层 switch_bundle + 音乐单次播放
# =====================================================================

class TestStreamerSwitchBundle:
    """推流层 bundle 切换与音乐单次播放测试"""

    def test_duck_music_lowers_volume(self, mock_director):
        """duck_music 将 BGM_AUDIO_SOURCE 音量降低到 -12.0 dB"""
        import src.broadcast_director.streamer as streamer_mod

        streamer_reset_runtime()
        set_obs_pipe_enabled(True)
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            result = duck_music(120)
            assert result is True
            mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, -12.0, fade_ms=120)
        finally:
            streamer_mod._DIRECTOR = original_director
            streamer_reset_runtime()

    def test_restore_music_raises_volume(self, mock_director):
        """restore_music 将 BGM_AUDIO_SOURCE 音量恢复到 0.0 dB"""
        import src.broadcast_director.streamer as streamer_mod

        streamer_reset_runtime()
        set_obs_pipe_enabled(True)
        original_director = streamer_mod._DIRECTOR
        streamer_mod._DIRECTOR = mock_director

        try:
            result = restore_music(120)
            assert result is True
            mock_director.set_audio_volume.assert_called_with(BGM_AUDIO_SOURCE, 0.0, fade_ms=120)
        finally:
            streamer_mod._DIRECTOR = original_director
            streamer_reset_runtime()

    def test_get_clip_audio_config_opening_main_ending_muted(
        self, mock_director, sample_manifest_with_all_types, tmp_path
    ):
        """opening/main/ending 视频类型应静音播放"""
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        (bundle_dir / "manifest.json").write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        active = {"bundle_version": "v-test-bundle-20261206"}

        # 测试 opening
        config = _get_clip_audio_config(tmp_path, active, "test-opening-001")
        assert config["muted"] is True
        assert config["volume_db"] == -60.0
        assert config["clip_type"] == "opening"

        # 测试 main
        config = _get_clip_audio_config(tmp_path, active, "test-dance-001")
        assert config["muted"] is True
        assert config["clip_type"] == "main"

        # 测试 ending
        config = _get_clip_audio_config(tmp_path, active, "test-ending-001")
        assert config["muted"] is True
        assert config["clip_type"] == "ending"

    def test_get_clip_audio_config_music_unmuted(self, mock_director, sample_manifest_with_all_types, tmp_path):
        """music 音频类型应有声播放"""
        bundle_dir = tmp_path / "v-test-bundle-20261206"
        bundle_dir.mkdir(parents=True)
        (bundle_dir / "manifest.json").write_text(json.dumps(sample_manifest_with_all_types), encoding="utf-8")

        active = {"bundle_version": "v-test-bundle-20261206"}

        config = _get_clip_audio_config(tmp_path, active, "test-music-001")
        assert config["muted"] is False
        assert config["volume_db"] == 0.0
        assert config["clip_type"] == "music"
        assert config["is_music"] is True


# =====================================================================
# P0.4: 场景切换集成
# =====================================================================

class TestSceneSwitchIntegration:
    """场景切换集成测试：/api/scene/switch 自动进入默认 bundle"""

    def test_build_bundle_indexes_separates_by_version(self, sample_manifest_with_all_types, tmp_path):
        """_build_bundle_indexes 为每个 bundle_version 单独构建索引"""
        # 创建两个 bundle 目录
        for _i, version in enumerate(["v-bundle-a-001", "v-bundle-b-002"]):
            bundle_dir = tmp_path / version
            bundle_dir.mkdir(parents=True)
            manifest = {**sample_manifest_with_all_types, "bundle_version": version}
            (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        indexes = api_build_bundle_indexes(tmp_path, ["v-bundle-a-001", "v-bundle-b-002"], None)

        assert "v-bundle-a-001" in indexes
        assert "v-bundle-b-002" in indexes
        # 索引应该是独立的，不合并 cross-bundle clips
        for _version, idx in indexes.items():
            # 验证每个索引只包含该 bundle 的 clips
            for _intent, clip_ids in (idx.get("by_intent") or {}).items():
                for cid in clip_ids:
                    assert cid.startswith("test-") or cid.startswith("general-")

    def test_scan_general_bundles_finds_v_general_prefix(self, tmp_path):
        """_scan_general_bundles 扫描 v-general-* 前缀的 bundle"""
        # 创建 general bundle
        general_bundle = tmp_path / "v-general-test-20261206"
        general_bundle.mkdir(parents=True)
        manifest = {
            "bundle_version": "v-general-test-20261206",
            "clips": [{"clip_id": "general-test-001", "clip_type": "general_audio"}]
        }
        (general_bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        # 创建普通 bundle（不应被扫描）
        normal_bundle = tmp_path / "v-normal-20261206"
        normal_bundle.mkdir(parents=True)
        (normal_bundle / "manifest.json").write_text(json.dumps({"bundle_version": "v-normal"}), encoding="utf-8")

        versions = _scan_general_bundles(tmp_path)
        assert "v-general-test-20261206" in versions
        assert "v-normal-20261206" not in versions

    def test_switch_scene_pointer_atomic_write(self, tmp_path):
        """switch_scene_pointer 原子写入 ACTIVE 指针"""
        # 创建 bundle 目录
        for version in ["v-old-001", "v-new-002"]:
            bundle_dir = tmp_path / version
            bundle_dir.mkdir(parents=True)
            (bundle_dir / "manifest.json").write_text(json.dumps({"bundle_version": version}), encoding="utf-8")

        # 先写入 old
        switch_scene_pointer(tmp_path, "v-old-001")
        active = json.loads((tmp_path / "active_bundle.json").read_text())
        assert active["bundle_version"] == "v-old-001"

        # 切换到 new
        result = switch_scene_pointer(tmp_path, "v-new-002", extra={"scene": "test", "bundle_versions": ["v-new-002"]})
        assert result["bundle_version"] == "v-new-002"
        assert result["prev_version"] == "v-old-001"

        # 验证 active 文件更新
        active = json.loads((tmp_path / "active_bundle.json").read_text())
        assert active["bundle_version"] == "v-new-002"
        assert active["prev_version"] == "v-old-001"
        assert active["extra"]["scene"] == "test"


# =====================================================================
# 集成测试：完整流程
# =====================================================================

class TestFullBundleLifecycle:
    """完整 Bundle 生命周期集成测试"""

    def test_enter_bundle_then_event_then_music_end_then_switch(
        self, mock_director, sample_manifest_with_all_types, tmp_path
    ):
        """完整流程：进入 bundle → 事件处理 → 音乐结束触发冷场 → 切换到下一 bundle"""
        import src.broadcast_director.streamer as streamer_mod
        streamer_mod._DIRECTOR = mock_director

        from src.broadcast_director import scene_registry

        # 创建两个 bundle；B 绑定事件关键词
        for version, keywords in (
            ("v-bundle-a-001", []),
            ("v-bundle-b-002", ["促销"]),
        ):
            bundle_dir = tmp_path / version
            bundle_dir.mkdir(parents=True)
            manifest = {
                **sample_manifest_with_all_types,
                "bundle_version": version,
                "keywords": keywords,
            }
            (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        result = switch_scene_pointer(tmp_path, "v-bundle-a-001")
        assert result["bundle_version"] == "v-bundle-a-001"

        catalog = scene_registry.load_catalog(str(Path(__file__).resolve().parents[1] / "config"))
        scene_config = catalog.get(catalog.default_scene)
        assert scene_config.configured is True

        actions: list = []
        controller = None

        def on_action(action) -> None:
            actions.append(action)
            if action.type == "switch_bundle" and controller is not None:
                controller.switch_to_bundle(action.target_bundle, skip_ending=True)

        controller = SceneController(
            scene_key=scene_config.key,
            bundles_dir=tmp_path,
            bundle_groups=[
                {"name": "节目A", "bundle_version": "v-bundle-a-001"},
                {"name": "节目B", "bundle_version": "v-bundle-b-002"},
            ],
            active_getter=Mock(return_value=result),
            on_action=on_action,
            scene_config=scene_config,
        )

        current = controller.enter_initial_bundle()
        assert current == "v-bundle-a-001"
        assert controller.get_current_bundle_version() == "v-bundle-a-001"
        # 从 OPENING 推进到 MAIN_LOOP
        controller.on_clip_finished("test-opening-001", "opening")

        actions.clear()
        controller.handle_user_event({"text": "促销"}, controller.get_all_machines())
        assert any(action.type == "queue_ending" for action in actions)
        controller.on_clip_finished("test-ending-001", "ending")
        assert any(action.type == "switch_bundle" for action in actions)
        assert controller.get_current_bundle_version() == "v-bundle-b-002"

        machine = controller.get_current_machine()
        assert machine is not None
        assert machine.on_music_ended() is True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])