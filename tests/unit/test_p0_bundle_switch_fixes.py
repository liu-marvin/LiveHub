"""P0 Bundle 切换止血修复回归测试（V2 架构：ending 闭环 + 静音/解码器/场景名止血）。

覆盖真实代码路径：
- (a) POST /api/scene/switch 同场景切 bundle 保留 SceneController 并播放 ending，结束后再切指针与索引
- (b) ENDING 期间新切换请求（事件/API）更新 _pending_switch_target，不打断 ending，播完衔接最新目标
- (c) _get_clip_interruptible 顶层优先回退 semantic；_next_clip_id 仅本 bundle main 池轮播；
      旧类 BundleStateMachine._on_ending_complete 复位 IDLE 且独立追踪 video/music
- (d) ObsDirector._switch_dual_buffer 旧槽隐藏后立刻下发 MEDIA_PAUSE 释放旧解码器
- (e) ObsDirector._ensure_validated 记录实际场景名 self._scene_name，替代硬编码 SCENE_AI_LIVE
- (f) ObsDirector.switch() 透传 target_volume_db/old_volume_db：静音跳过 _crossfade_audio 且 EOF 不覆写 0.0 dB
"""
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import infra.db as db
from broadcast_director import bundle_importer, obs_client, streamer
from broadcast_director.bundle_playback_state import (
    BundleManifest,
    BundlePhase,
    BundlePlaybackState,
)
from broadcast_director.bundle_state_machine import (
    BundlePhase as LegacyBundlePhase,
)
from broadcast_director.bundle_state_machine import (
    BundleStateMachine,
    SceneController,
)
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from infra.timebase import FakeClock
from shared_core.policy_config import load_policy, runtime_env
from tests import ab_support as S


def _write_v2_bundle(
    bundles_dir: Path,
    version: str,
    *,
    group: str,
    keywords: list[str] | None = None,
    has_ending: bool = True,
    ending_duration_ms: int = 2000,
    main_interruptible: bool = True,
) -> None:
    bdir = bundles_dir / version
    clips_dir = bdir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clips: list[dict[str, Any]] = [
        {
            "clip_id": f"{version}-opening",
            "clip_type": "opening",
            "duration_ms": 1000,
            "media": "clips/opening.mp4",
            "interruptible": False,
            "semantic": {"intent": "opening", "role": "single", "topic": group},
        },
        {
            "clip_id": f"{version}-main-1",
            "clip_type": "main",
            "duration_ms": 5000,
            "media": "clips/main1.mp4",
            "interruptible": main_interruptible,
            "semantic": {"intent": "feature", "role": "single", "topic": group},
        },
        {
            "clip_id": f"{version}-main-2",
            "clip_type": "main",
            "duration_ms": 5000,
            "media": "clips/main2.mp4",
            "interruptible": main_interruptible,
            "semantic": {"intent": "feature", "role": "single", "topic": group},
        },
        {
            "clip_id": f"{version}-music",
            "clip_type": "music",
            "duration_ms": 60000,
            "media": "clips/bgm.mp3",
            "semantic": {"intent": "bgm", "role": "single", "topic": group},
        },
    ]
    if has_ending:
        clips.append({
            "clip_id": f"{version}-ending",
            "clip_type": "ending",
            "duration_ms": ending_duration_ms,
            "media": "clips/ending.mp4",
            "interruptible": False,
            "semantic": {"intent": "ending", "role": "single", "topic": group},
        })
    for c in clips:
        (bdir / c["media"]).write_bytes(b"fake-media")
    manifest = {
        "schema_version": "2.0.0",
        "bundle_version": version,
        "bundle_group": group,
        "bundle_group_code": group,
        "keywords": keywords or [],
        "interruptible": True,
        "cold_scene_strategy": "round_robin",
        "cold_scene_trigger_ms": 5000,
        "clips": clips,
    }
    (bdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# (a) POST /api/scene/switch 同场景切 bundle 走 ending 闭环
# ---------------------------------------------------------------------------


def test_same_scene_switch_plays_ending_before_activating_target_bundle() -> None:
    root = Path(tempfile.mkdtemp(prefix="p0-same-scene-switch-"))
    try:
        bundles = root / "bundles"
        _write_v2_bundle(bundles, "v-talent-a", group="dance_a", keywords=["跳A"], ending_duration_ms=2000)
        _write_v2_bundle(bundles, "v-talent-b", group="dance_b", keywords=["跳B"], ending_duration_ms=2000)
        bundle_importer.switch_scene_pointer(
            bundles,
            "v-talent-a",
            extra={"scene": "talent", "bundle_versions": ["v-talent-a", "v-talent-b"]},
        )

        config = root / "config"
        (config / "scene_events").mkdir(parents=True)
        (config / "scene_events" / "talent.json").write_text(
            json.dumps({"scene": "talent", "presets": []}, ensure_ascii=False), encoding="utf-8"
        )
        (config / "scenes.json").write_text(
            json.dumps({
                "schema_version": "1",
                "default_scene": "talent",
                "scenes": [
                    {
                        "key": "talent",
                        "label": "才艺直播",
                        "bundle_groups": [
                            {"name": "dance_a", "bundle_version": "v-talent-a"},
                            {"name": "dance_b", "bundle_version": "v-talent-b"},
                        ],
                        "event_library": "scene_events/talent.json",
                    }
                ],
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        db_path = root / "broadcast_b.db"
        conn = db.setup("B", db_path=db_path)
        policy = load_policy()
        policy.update({
            "db_path_b": str(db_path),
            "bundles_dir": str(bundles),
            "config_dir": str(config),
        })
        state = BState(
            conn=conn,
            policy=policy,
            bundles_dir=bundles,
            clock=FakeClock(),
            gate=ComplianceGate(),
            indexes={},
            active=bundle_importer.read_active(bundles),
            schema_version=db.current_version(conn) or db.EXPECTED_SCHEMA_VERSION,
            env=runtime_env(),
        )
        try:
            with S.open_b_client(state) as (_app, client):
                ctrl = state.scene_controller
                executor = state.playout_executor
                assert ctrl is not None and executor is not None
                assert ctrl.get_current_bundle_version() == "v-talent-a"

                # 先让 v-talent-a 的 opening 播完进入 MAIN_LOOP
                ctrl.on_clip_finished("v-talent-a-opening", "opening")
                assert ctrl.get_current_machine().phase == BundlePhase.MAIN_LOOP

                # 同场景切换到 dance_b：必须保留原 SceneController 并进入 ENDING 播放退场片
                resp = client.post("/api/scene/switch", json={"scene": "talent", "bundle_group": "dance_b"})
                assert resp.status_code == 200, resp.text
                assert state.scene_controller is ctrl
                cur_m = ctrl.get_current_machine()
                assert cur_m is not None
                assert cur_m.manifest.bundle_version == "v-talent-a"
                assert cur_m.phase == BundlePhase.ENDING

                snap_during_ending = executor.snapshot()
                assert snap_during_ending.video is not None
                assert snap_during_ending.video.clip_id == "v-talent-a-ending"
                assert snap_during_ending.video.clip_type == "ending"
                # ending 未播完前，active_bundle.json 指针仍指向旧 bundle，不被提前覆盖
                assert bundle_importer.read_active(bundles)["bundle_version"] == "v-talent-a"

                # 推进内部时钟超过 ending 时长（2000ms）触发自然结束 → 激活 v-talent-b
                ending_end_ms = snap_during_ending.video.started_at_ms + snap_during_ending.video.duration_ms + 50
                executor.tick(now_ms=ending_end_ms)

                assert ctrl.get_current_bundle_version() == "v-talent-b"
                assert ctrl.machines["v-talent-a"].phase == BundlePhase.IDLE
                assert ctrl.get_current_machine().phase == BundlePhase.OPENING
                assert state.current_bundle_version == "v-talent-b"
                assert bundle_importer.read_active(bundles)["bundle_version"] == "v-talent-b"
                assert "v-talent-b-main-1" in state.indexes["by_clip_id"]

                snap_after = executor.snapshot()
                assert snap_after.video is not None
                assert snap_after.video.clip_id == "v-talent-b-opening"
                assert snap_after.audio.bgm_clip_id == "v-talent-b-music"
        finally:
            conn.close()
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# (b) ENDING 期间暂存最新目标，不打断正在播放的 ending
# ---------------------------------------------------------------------------


def test_pending_target_updated_during_ending_without_interrupting_ending(tmp_path: Path) -> None:
    bundles = tmp_path / "bundles"
    _write_v2_bundle(bundles, "v-a", group="a", keywords=["看A"])
    _write_v2_bundle(bundles, "v-b", group="b", keywords=["看B"])
    _write_v2_bundle(bundles, "v-c", group="c", keywords=["看C"])

    emitted = []
    ctrl = SceneController(
        scene_key="talent",
        bundles_dir=bundles,
        bundle_groups=[
            {"name": "a", "bundle_version": "v-a"},
            {"name": "b", "bundle_version": "v-b"},
            {"name": "c", "bundle_version": "v-c"},
        ],
        active_getter=lambda: None,
        on_action=emitted.append,
    )
    assert ctrl.enter_initial_bundle() == "v-a"
    ctrl.on_clip_finished("v-a-opening", "opening")
    assert ctrl.get_current_machine().phase == BundlePhase.MAIN_LOOP

    # 1. 触发切往 v-b，进入 ENDING
    emitted.clear()
    acts1 = ctrl.handle_user_event({"text": "想看B"})
    assert [a.type for a in acts1] == ["queue_ending"]
    assert ctrl.get_current_machine().phase == BundlePhase.ENDING

    # 2. ENDING 期间用户又发关键词想看 C：不重播 ending，更新待切目标为 v-c
    acts2 = ctrl.handle_user_event({"text": "改看C"})
    assert acts2 == []
    assert ctrl.get_current_machine().phase == BundlePhase.ENDING
    assert ctrl.get_current_machine()._pending_switch_target == "v-c"

    # 3. ENDING 期间再调用 switch_to_bundle("v-a", skip_ending=False) 也不强行打断 ending
    assert ctrl.switch_to_bundle("v-a", skip_ending=False) is True
    assert ctrl.get_current_machine().phase == BundlePhase.ENDING
    assert ctrl.get_current_machine()._pending_switch_target == "v-a"

    # 切回目标为 v-c 后结束 ending，应产出 switch_bundle(target_bundle="v-c")
    assert ctrl.switch_to_bundle("v-c", skip_ending=False) is True
    end_acts = ctrl.on_clip_finished("v-a-ending", "ending")
    assert [a.type for a in end_acts] == ["obs_transition", "switch_bundle"]
    assert end_acts[1].target_bundle == "v-c"


# ---------------------------------------------------------------------------
# (c) 字段错位修复 + _next_clip_id main 池隔离 + 旧类 BundleStateMachine 可重入
# ---------------------------------------------------------------------------


def test_clip_interruptible_reads_top_level_first_and_falls_back_to_semantic(tmp_path: Path) -> None:
    bundles = tmp_path / "bundles"
    bdir = bundles / "v-int"
    bdir.mkdir(parents=True)
    manifest = {
        "bundle_version": "v-int",
        "clips": [
            {"clip_id": "top-true", "clip_type": "main", "interruptible": True, "semantic": {}},
            {"clip_id": "top-false", "clip_type": "main", "interruptible": False, "semantic": {"interruptible": True}},
            {"clip_id": "sem-true", "clip_type": "main", "semantic": {"interruptible": True}},
            {"clip_id": "default-none", "clip_type": "main", "semantic": {}},
        ],
    }
    (bdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    active = {"bundle_version": "v-int", "extra": {"bundle_versions": ["v-int"]}}

    assert streamer._get_clip_interruptible(bundles, active, "top-true") is True
    assert streamer._get_clip_interruptible(bundles, active, "top-false") is False
    assert streamer._get_clip_interruptible(bundles, active, "sem-true") is True
    assert streamer._get_clip_interruptible(bundles, active, "default-none") is False

    # BundlePlaybackState._is_current_clip_interruptible 同样支持回退 semantic
    bps = BundlePlaybackState(
        bundles_dir=bundles,
        manifest=BundleManifest(
            bundle_version="v-int",
            bundle_group="g",
            bundle_group_code="g",
            clips=[
                {"clip_id": "c-sem-false", "clip_type": "main", "semantic": {"interruptible": False}},
                {
                    "clip_id": "c-top-true",
                    "clip_type": "main",
                    "interruptible": True,
                    "semantic": {"interruptible": False},
                },
            ],
        ),
        active_getter=lambda: None,
        on_action=lambda _: None,
        require_all_roles=False,
    )
    bps.current_clip_id = "c-sem-false"
    assert bps._is_current_clip_interruptible() is False
    bps.current_clip_id = "c-top-true"
    assert bps._is_current_clip_interruptible() is True


def test_next_clip_id_only_cycles_current_bundle_main_pool(tmp_path: Path) -> None:
    bundles = tmp_path / "bundles"
    _write_v2_bundle(bundles, "v-a", group="a")
    _write_v2_bundle(bundles, "v-b", group="b")
    active = {"bundle_version": "v-a", "extra": {"bundle_versions": ["v-a", "v-b"]}}

    assert streamer._next_clip_id(bundles, active, "v-a-main-1") == "v-a-main-2"
    # 末尾应回到本 bundle 的 main-1，绝不跳到 ending / music / v-b-opening
    assert streamer._next_clip_id(bundles, active, "v-a-main-2") == "v-a-main-1"
    # opening / ending / music 不在 main 池内，应返回空串
    assert streamer._next_clip_id(bundles, active, "v-a-opening") == ""
    assert streamer._next_clip_id(bundles, active, "v-a-ending") == ""
    assert streamer._next_clip_id(bundles, active, "v-a-music") == ""


def test_legacy_bundle_state_machine_resets_idle_and_tracks_video_music_independently(tmp_path: Path) -> None:
    bundles = tmp_path / "bundles"
    _write_v2_bundle(bundles, "v-legacy", group="legacy")

    played = Mock()
    music_ended = Mock()
    switched = Mock()
    machine = BundleStateMachine(
        bundles_dir=bundles,
        bundle_version="v-legacy",
        active_getter=lambda: {"bundle_version": "v-legacy"},
        on_play_clip=played,
        on_music_end=music_ended,
        on_switch_complete=switched,
    )
    machine.enter()
    assert machine.context.current_video_clip_id == "v-legacy-opening"
    assert machine.context.current_music_clip_id == "v-legacy-music"

    # 独立追踪 music：即使当前视频是 opening，music 结束仍触发 on_music_end
    machine.on_clip_ended("v-legacy-music")
    music_ended.assert_called_once_with("v-legacy")
    assert machine.context.current_music_clip_id is None
    assert machine.context.current_video_clip_id == "v-legacy-opening"

    # 退出并播完 ending 后必须复位回 IDLE，支持再次 enter() 重入
    machine.request_switch()
    assert machine.get_current_phase() == LegacyBundlePhase.EXITING
    machine.on_clip_ended("v-legacy-ending")
    switched.assert_called_once_with("v-legacy")
    assert machine.get_current_phase() == LegacyBundlePhase.IDLE

    played.reset_mock()
    machine.enter()
    assert machine.get_current_phase() == LegacyBundlePhase.MAIN
    assert played.call_count == 2


# ---------------------------------------------------------------------------
# (d), (e), (f) ObsDirector: MEDIA_PAUSE、动态 _scene_name、静音不覆写 0 dB
# ---------------------------------------------------------------------------


@dataclass
class _FakeObsForP0:
    actual_scene: str = "AI_Live"
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    queries: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    media_states: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    volumes: dict[str, float] = field(default_factory=dict)
    scene_items_by_scene: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.scene_items_by_scene:
            self.scene_items_by_scene = {
                self.actual_scene: [
                    {
                        "sourceName": obs_client.MEDIA_SOURCE_A,
                        "sceneItemId": 1,
                        "sceneItemIndex": 1,
                        "sceneItemEnabled": True,
                    },
                    {
                        "sourceName": obs_client.MEDIA_SOURCE_B,
                        "sceneItemId": 2,
                        "sceneItemIndex": 0,
                        "sceneItemEnabled": False,
                    },
                ]
            }

    def call(self, op: str, payload: dict[str, Any] | None = None) -> obs_client.ObsReceipt:
        data = dict(payload or {})
        self.calls.append((op, data))
        if op == "SetInputVolume" and "inputName" in data and "inputVolumeDb" in data:
            self.volumes[data["inputName"]] = float(data["inputVolumeDb"])
        if op == "SetSceneItemEnabled":
            scene = data.get("sceneName", "")
            for item in self.scene_items_by_scene.get(scene, []):
                if item.get("sceneItemId") == data.get("sceneItemId"):
                    item["sceneItemEnabled"] = data.get("sceneItemEnabled")
        return obs_client.ObsReceipt(True, f"ok:{op}")

    def query(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        self.queries.append((op, data))
        if op == "GetCurrentProgramScene":
            return {"currentProgramSceneName": self.actual_scene}
        if op == "GetSceneItemList":
            return {"sceneItems": list(self.scene_items_by_scene.get(data.get("sceneName", ""), []))}
        if op == "GetSourceFilterList":
            return {"filters": []}
        if op == "GetSceneList":
            return {"scenes": [{"sceneName": s} for s in self.scene_items_by_scene]}
        if op == "GetVideoSettings":
            return {"baseWidth": 1080, "baseHeight": 1920}
        return {}

    def query_uncached(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        if op == "GetMediaInputStatus":
            name = data.get("inputName", "")
            queue = self.media_states.get(name)
            if queue:
                return queue.pop(0) if len(queue) > 1 else dict(queue[0])
            return {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 100}
        if op == "GetInputVolume":
            return {"inputVolumeDb": self.volumes.get(data.get("inputName", ""), -60.0)}
        return {}


def test_obs_director_records_actual_scene_name_and_pauses_hidden_old_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeObsForP0(actual_scene="AI_Live")
    monkeypatch.setattr(obs_client, "_READ", fake)
    monkeypatch.setattr(obs_client, "_PREWARM_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(obs_client, "_SWITCH_PLAY_TIMEOUT", 0.05)

    director = obs_client.ObsDirector(client=fake)  # type: ignore[arg-type]
    assert director._scene_name == "AI_Live"

    fake.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 40},
    ]
    monkeypatch.setattr(director, "_dissolve_out", lambda _src: True)

    receipt = director.switch("/tmp/ending.mp4", target_volume_db=-60.0, old_volume_db=-60.0)
    assert receipt.accepted is True

    # (e) 所有场景操作均使用验证到的实际场景名 "AI_Live"，而非硬编码 SCENE_AI_LIVE
    scene_ops = [
        p["sceneName"]
        for op, p in fake.calls
        if op in ("SetSceneItemEnabled", "SetSceneItemTransform", "SetSceneItemIndex")
    ]
    assert scene_ops
    assert all(name == "AI_Live" for name in scene_ops)

    # (d) 旧槽隐藏后立刻下发 MEDIA_PAUSE 释放解码器
    hide_idx = next(
        i for i, (op, p) in enumerate(fake.calls)
        if op == "SetSceneItemEnabled" and p["sceneItemId"] == 1 and p["sceneItemEnabled"] is False
    )
    pause_indices = [
        i for i, (op, p) in enumerate(fake.calls)
        if op == "TriggerMediaInputAction"
        and p["inputName"] == obs_client.MEDIA_SOURCE_A
        and p["mediaAction"] == obs_client.MEDIA_PAUSE
    ]
    assert pause_indices and pause_indices[0] > hide_idx


def test_obs_director_muted_switch_skips_crossfade_and_eof_respects_target_volume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeObsForP0(actual_scene="AI_LIVE")
    monkeypatch.setattr(obs_client, "_READ", fake)
    monkeypatch.setattr(obs_client, "_PREWARM_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(obs_client, "_SWITCH_PLAY_TIMEOUT", 0.05)

    # 即使 video_muted=False（兼容路径），显式传入 -60dB 也必须跳过 _crossfade_audio 且绝不拉回 0.0 dB
    director = obs_client.ObsDirector(client=fake, video_muted=False)  # type: ignore[arg-type]
    fake.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 500},
    ]
    fake.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]
    monkeypatch.setattr(
        director,
        "_crossfade_audio",
        lambda *_a, **_kw: pytest.fail("_crossfade_audio must be skipped when both slots are muted"),
    )
    monkeypatch.setattr(director, "_dissolve_out", lambda _src: True)

    res1 = director.switch("/tmp/muted_ending.mp4", target_volume_db=-60.0, old_volume_db=-60.0)
    assert res1.accepted is True
    vol_calls_1 = [p["inputVolumeDb"] for op, p in fake.calls if op == "SetInputVolume"]
    assert vol_calls_1 and all(db == -60.0 for db in vol_calls_1)

    # EOF 分支（旧槽 MEDIA_ENDED）传入 target_volume_db=-60.0，绝不硬编码 0.0 dB
    fake.calls.clear()
    fake.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_ENDED, "mediaCursor": 5000},
    ]
    fake.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]
    res2 = director.switch("/tmp/eof_muted.mp4", target_volume_db=-60.0, old_volume_db=0.0)
    assert res2.accepted is True
    vol_calls_2 = [p["inputVolumeDb"] for op, p in fake.calls if op == "SetInputVolume"]
    assert vol_calls_2 and all(db == -60.0 for db in vol_calls_2)

    # EOF 分支传入有声目标 -6.0 dB 时按 target_volume_db 设定，而非硬编码 0.0 dB
    fake.calls.clear()
    fake.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_ENDED, "mediaCursor": 5000},
    ]
    fake.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]
    res3 = director.switch("/tmp/eof_voiced.mp4", target_volume_db=-6.0, old_volume_db=0.0)
    assert res3.accepted is True
    new_vol_calls = [
        p["inputVolumeDb"]
        for op, p in fake.calls
        if op == "SetInputVolume" and p["inputName"] == obs_client.MEDIA_SOURCE_B
    ]
    assert new_vol_calls[-1] == -6.0
    assert 0.0 not in new_vol_calls
