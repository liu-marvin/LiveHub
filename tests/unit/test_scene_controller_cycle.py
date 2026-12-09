"""Wave 1 / T1 单一调度器状态机闭环单元测试"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from broadcast_director.bundle_playback_state import (
    BundleManifest,
    BundlePhase,
    BundlePlaybackState,
    ScheduleAction,
)
from broadcast_director.bundle_state_machine import SceneController
from broadcast_director.scene_registry import SceneConfig, load_catalog
from broadcast_director.selector import pick_next_bundle_cold


def _write_bundle(
    bundles_dir: Path,
    version: str,
    *,
    group: str,
    keywords: list[str] | None = None,
    has_opening: bool = True,
    has_ending: bool = True,
    has_music: bool = True,
    main_ids: list[str] | None = None,
) -> None:
    clips: list[dict] = []
    if has_opening:
        clips.append({"clip_id": f"{version}-op", "clip_type": "opening", "duration_ms": 3000})
    for cid in (main_ids or [f"{version}-main-1", f"{version}-main-2"]):
        clips.append({"clip_id": cid, "clip_type": "main", "duration_ms": 5000})
    if has_ending:
        clips.append({"clip_id": f"{version}-end", "clip_type": "ending", "duration_ms": 2000})
    if has_music:
        clips.append({"clip_id": f"{version}-bgm", "clip_type": "music", "duration_ms": 60000})

    bundle_dir = bundles_dir / version
    bundle_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "bundle_version": version,
        "bundle_group": group,
        "bundle_group_code": group,
        "keywords": keywords or [],
        "interruptible": True,
        "cold_scene_strategy": "round_robin",
        "cold_scene_trigger_ms": 5000,
        "clips": clips,
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )


class TestBundlePlaybackStateClosedLoop:
    def test_require_all_roles_false_allows_main_only(self):
        manifest = BundleManifest(
            bundle_version="v-main-only",
            bundle_group="g",
            bundle_group_code="g",
            clips=[{"clip_id": "main-1", "clip_type": "main", "duration_ms": 5000}],
        )
        actions: list[ScheduleAction] = []
        state = BundlePlaybackState(
            bundles_dir=Path("/fake"),
            manifest=manifest,
            active_getter=lambda: None,
            on_action=actions.append,
            require_all_roles=False,
        )
        entered = state.on_enter_bundle()
        # 无 opening 时直接流转到 MAIN_LOOP 并起播首个 main
        assert state.phase == BundlePhase.MAIN_LOOP
        assert len(entered) == 1
        assert entered[0].type == "play_clip"
        assert entered[0].clip_id == "main-1"
        assert len(actions) == 1

    def test_require_all_roles_false_still_rejects_empty_bundle(self):
        manifest = BundleManifest(
            bundle_version="v-empty",
            bundle_group="g",
            bundle_group_code="g",
            clips=[{"clip_id": "music-1", "clip_type": "music", "duration_ms": 1000}],
        )
        with pytest.raises(ValueError, match="missing main or opening clips"):
            BundlePlaybackState(
                bundles_dir=Path("/fake"),
                manifest=manifest,
                active_getter=lambda: None,
                on_action=lambda _: None,
                require_all_roles=False,
            )

    def test_random_mode_avoids_consecutive_repeat(self):
        manifest = BundleManifest(
            bundle_version="v-rand",
            bundle_group="g",
            bundle_group_code="g",
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main"},
                {"clip_id": "main-2", "clip_type": "main"},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "bgm-1", "clip_type": "music", "duration_ms": 60000},
            ],
        )
        state = BundlePlaybackState(
            bundles_dir=Path("/fake"),
            manifest=manifest,
            active_getter=lambda: None,
            on_action=lambda _: None,
        )
        state.main_playback_mode = "random"
        state.on_enter_bundle()
        state.on_opening_ended()
        prev = state.current_clip_id
        for _ in range(15):
            acts = state.on_main_clip_ended()
            assert len(acts) == 1
            assert acts[0].clip_id != prev
            prev = acts[0].clip_id

    def test_same_bundle_intent_selection_and_non_interruptible_clip(self):
        manifest = BundleManifest(
            bundle_version="v-intent",
            bundle_group="g",
            bundle_group_code="g",
            clips=[
                {"clip_id": "op-1", "clip_type": "opening"},
                {"clip_id": "main-1", "clip_type": "main", "interruptible": True},
                {"clip_id": "main-2", "clip_type": "main", "interruptible": False},
                {"clip_id": "end-1", "clip_type": "ending"},
                {"clip_id": "bgm-1", "clip_type": "music", "duration_ms": 60000},
            ],
        )
        actions: list[ScheduleAction] = []
        state = BundlePlaybackState(
            bundles_dir=Path("/fake"),
            manifest=manifest,
            active_getter=lambda: None,
            on_action=actions.append,
        )
        state.main_playback_mode = "sequential"
        state.on_enter_bundle()
        state.on_opening_ended()
        assert state.current_clip_id == "main-1"

        indexes = {
            "by_intent": {"greet": ["main-2"]},
            "by_role": {},
            "by_topic": {},
            "by_intent_role": {("greet", "single"): ["main-2"]},
            "by_clip_id": {"main-1": {}, "main-2": {}},
        }
        acts = state.on_user_event({"intent": "greet"}, [state], indexes=indexes)
        assert len(acts) == 1
        assert acts[0].type == "play_clip"
        assert acts[0].clip_id == "main-2"

        # 当前切片 main-2 为 interruptible=False 时不打断
        blocked = state.on_user_event({"intent": "greet"}, [state], indexes=indexes)
        assert blocked == []


class TestSceneControllerFullCycle:
    def test_full_lifecycle_and_reentry_no_deadlock(self, tmp_path):
        bundles_dir = tmp_path / "bundles"
        _write_bundle(bundles_dir, "v-a", group="A", keywords=["看A"])
        _write_bundle(bundles_dir, "v-b", group="B", keywords=["看B"])

        emitted: list[ScheduleAction] = []
        ctrl = SceneController(
            scene_key="talent",
            bundles_dir=bundles_dir,
            bundle_groups=[
                {"name": "A", "bundle_version": "v-a"},
                {"name": "B", "bundle_version": "v-b"},
            ],
            active_getter=lambda: None,
            on_action=emitted.append,
        )

        # IDLE -> OPENING
        assert ctrl.enter_initial_bundle() == "v-a"
        assert ctrl.get_current_machine().phase == BundlePhase.OPENING
        assert [a.type for a in emitted] == ["play_clip", "play_music"]

        # OPENING -> MAIN_LOOP
        emitted.clear()
        acts = ctrl.on_clip_finished("v-a-op", "opening")
        assert ctrl.get_current_machine().phase == BundlePhase.MAIN_LOOP
        assert [a.type for a in acts] == ["play_clip"]
        assert acts[0].clip_id in {"v-a-main-1", "v-a-main-2"}

        # MAIN_LOOP -> ENDING (事件切到 v-b)
        acts = ctrl.handle_user_event({"text": "我想看B"})
        assert ctrl.get_current_machine().phase == BundlePhase.ENDING
        assert [a.type for a in acts] == ["queue_ending"]

        # ENDING -> TRANSITIONING
        acts = ctrl.on_clip_finished("v-a-end", "ending")
        assert ctrl.get_current_machine().phase == BundlePhase.TRANSITIONING
        assert [a.type for a in acts] == ["obs_transition", "switch_bundle"]
        assert acts[1].target_bundle == "v-b"

        # 激活 v-b，旧机 v-a 应已复位为 IDLE
        assert ctrl.switch_to_bundle("v-b", skip_ending=True) is True
        assert ctrl.machines["v-a"].phase == BundlePhase.IDLE
        assert ctrl.get_current_bundle_version() == "v-b"
        assert ctrl.get_current_machine().phase == BundlePhase.OPENING

        # v-b 进入 MAIN_LOOP 并再次切回 v-a（验证重入不死锁）
        ctrl.on_clip_finished("v-b-op", "opening")
        ctrl.handle_user_event({"text": "看A"})
        ctrl.on_clip_finished("v-b-end", "ending")
        assert ctrl.switch_to_bundle("v-a", skip_ending=True) is True
        assert ctrl.machines["v-b"].phase == BundlePhase.IDLE
        assert ctrl.get_current_bundle_version() == "v-a"
        assert ctrl.get_current_machine().phase == BundlePhase.OPENING

    def test_disabled_strategy_never_triggers_cold_switch(self, tmp_path):
        bundles_dir = tmp_path / "bundles"
        _write_bundle(bundles_dir, "v-a", group="A")
        _write_bundle(bundles_dir, "v-b", group="B")

        groups = [
            {"name": "A", "bundle_version": "v-a"},
            {"name": "B", "bundle_version": "v-b"},
        ]
        assert pick_next_bundle_cold("v-a", groups, strategy="disabled") == (None, None)

        policy = SceneConfig(
            key="talent",
            label="才艺",
            bundle_groups=(),
            event_library=None,
            cold_scene_strategy="disabled",
            cold_scene_trigger_ms=30000,
            cold_scene_min_interval_ms=60000,
        )
        ctrl = SceneController(
            scene_key="talent",
            bundles_dir=bundles_dir,
            bundle_groups=groups,
            active_getter=lambda: None,
            on_action=lambda _: None,
            scene_config=policy,
        )
        ctrl.enter_initial_bundle()
        ctrl.on_clip_finished("v-a-op", "opening")
        ctrl.get_current_machine().music_started_at = 100000 - 59000

        assert ctrl.check_cold_scene(now_ms=100000) == []
        assert ctrl.get_current_machine().cold_scene_triggered is False

    def test_cold_scene_min_interval_debounce(self, tmp_path):
        bundles_dir = tmp_path / "bundles"
        _write_bundle(bundles_dir, "v-a", group="A")
        _write_bundle(bundles_dir, "v-b", group="B")

        policy = SceneConfig(
            key="talent",
            label="才艺",
            bundle_groups=(),
            event_library=None,
            cold_scene_strategy="round_robin",
            cold_scene_trigger_ms=30000,
            cold_scene_min_interval_ms=60000,
        )
        ctrl = SceneController(
            scene_key="talent",
            bundles_dir=bundles_dir,
            bundle_groups=[
                {"name": "A", "bundle_version": "v-a"},
                {"name": "B", "bundle_version": "v-b"},
            ],
            active_getter=lambda: None,
            on_action=lambda _: None,
            scene_config=policy,
        )
        ctrl.enter_initial_bundle()
        ctrl.on_clip_finished("v-a-op", "opening")
        ctrl.get_current_machine().music_started_at = 100000 - 50000

        # 首次冷场触发成功，记录 last_cold_switch_ms
        acts1 = ctrl.check_cold_scene(now_ms=100000)
        assert len(acts1) == 1
        assert acts1[0].type == "queue_ending"
        assert ctrl.last_cold_switch_ms == 100000

        # 切换到 v-b
        ctrl.on_clip_finished("v-a-end", "ending")
        ctrl.switch_to_bundle("v-b", skip_ending=True)
        ctrl.on_clip_finished("v-b-op", "opening")
        ctrl.get_current_machine().music_started_at = 120000 - 50000

        # 间隔不足 60000ms：防抖不触发，且不锁死 cold_scene_triggered
        acts2 = ctrl.check_cold_scene(now_ms=120000)
        assert acts2 == []
        assert ctrl.get_current_machine().cold_scene_triggered is False

        # 超过最小间隔：正常触发
        acts3 = ctrl.check_cold_scene(now_ms=165000)
        assert len(acts3) == 1
        assert acts3[0].type == "queue_ending"
        assert ctrl.last_cold_switch_ms == 165000

    def test_scene_registry_parses_idle_enter_and_transition(self, tmp_path):
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "scenes.json").write_text(
            json.dumps(
                {
                    "default_scene": "talent",
                    "scenes": [
                        {
                            "key": "talent",
                            "label": "才艺",
                            "bundle_groups": [
                                {
                                    "name": "A",
                                    "bundle_version": "v-a",
                                    "idle_enter": "slide",
                                    "transition": {"type": "camera_switch", "duration_ms": 300},
                                },
                                {
                                    "name": "B",
                                    "bundle_version": "v-b",
                                },
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        catalog = load_catalog(config_dir)
        scene = catalog.get("talent")
        assert scene.bundle_groups[0].idle_enter == "slide"
        assert scene.bundle_groups[0].transition == {"type": "camera_switch", "duration_ms": 300}
        assert scene.bundle_groups[1].idle_enter == "fade"
        assert scene.bundle_groups[1].transition is None
