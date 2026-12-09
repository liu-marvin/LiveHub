"""PlayoutExecutor + PlayoutClock + ObsPipeWorker 单元测试。"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from broadcast_director.bundle_playback_state import BundlePhase, ScheduleAction
from broadcast_director.bundle_state_machine import SceneController
from broadcast_director.playout_executor import (
    AudioTrackState,
    ObsPipeWorker,
    PlayoutClock,
    PlayoutExecutor,
    _ObsPipeTask,
)


class FakeWsHub:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        self.events.append((kind, data))


class FakeObsAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.gate = threading.Event()
        self.gate.set()

    def switch_clip(self, clip_id, bundles_dir, active, request_id, *, muted=False, is_music=False):
        self.gate.wait(timeout=2.0)
        self.calls.append(("switch_clip", clip_id))
        return {"accepted": True}

    def play_music_clip(self, clip_id, bundles_dir, active, request_id=None, *, loop=False, fade_in=False):
        self.gate.wait(timeout=2.0)
        self.calls.append(("play_music_clip", clip_id))
        return {"accepted": True}

    def play_general_audio(self, event_type, bundles_dir=None, active=None, request_id=None):
        self.calls.append(("play_general_audio", event_type))
        return {"accepted": True}

    def duck_music(self, duration_ms=120):
        self.calls.append(("duck_music", duration_ms))
        return True

    def restore_music(self, duration_ms=120):
        self.calls.append(("restore_music", duration_ms))
        return True

    def snapshot(self):
        return {"streaming": False, "mode": "unconfigured", "restart_count": 0}


def _write_test_bundle(
    bundles_dir: Path,
    version: str,
    *,
    video_dur_ms: int = 1000,
    music_dur_ms: int = 5000,
    with_ending: bool = True,
) -> None:
    b_dir = bundles_dir / version
    media_dir = b_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    clips: list[dict[str, Any]] = []

    specs = [
        ("opening", "opening", "opening"),
        ("main-1", "main", "main"),
        ("main-2", "main", "main"),
        ("music", "music", "music"),
    ]
    if with_ending:
        specs.append(("ending", "ending", "ending"))

    for suffix, clip_type, phase in specs:
        cid = f"{version}-{suffix}"
        ext = "mp3" if clip_type == "music" else "mp4"
        rel = f"media/{cid}.{ext}"
        (b_dir / rel).write_bytes(b"FAKEBYTES")
        dur = music_dur_ms if clip_type == "music" else video_dur_ms
        clips.append({
            "clip_id": cid,
            "clip_type": clip_type,
            "clip_phase": phase,
            "media_path": rel,
            "duration_ms": dur,
            "sha256": hashlib.sha256(b"FAKEBYTES").hexdigest(),
            "intent": "smalltalk",
            "role": "single",
            "topic": "default",
            "interruptible": True,
        })

    manifest = {
        "bundle_version": version,
        "bundle_group": "test",
        "bundle_group_code": "test",
        "keywords": ["hello"],
        "interruptible": True,
        "playback_order": "sequential",
        "clips": clips,
    }
    (b_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_clock_advances_full_bundle_lifecycle_without_obs(tmp_path: Path) -> None:
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-b1", video_dur_ms=1000, music_dur_ms=60000)
    _write_test_bundle(bundles_dir, "v-b2", video_dur_ms=1000, music_dur_ms=60000)

    now_box = [100_000]
    hub = FakeWsHub()
    active_ptr = {"bundle_version": "v-b1"}

    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        active_getter=lambda: active_ptr,
        clock_fn=lambda: now_box[0],
    )

    def _on_action(action: ScheduleAction) -> None:
        if not executor.is_action_callback_suppressed():
            executor.execute_action(action)

    controller = SceneController(
        scene_key="test",
        bundles_dir=bundles_dir,
        bundle_groups=[
            {"name": "g1", "bundle_version": "v-b1"},
            {"name": "g2", "bundle_version": "v-b2"},
        ],
        active_getter=lambda: active_ptr,
        on_action=_on_action,
        on_bundle_activated=lambda v: active_ptr.__setitem__("bundle_version", v),
        require_all_roles=True,
    )
    executor.bind_scheduler(controller)

    # 1. 进入 v-b1 -> OPENING
    controller.enter_initial_bundle()
    snap = executor.snapshot()
    assert snap.video is not None and snap.video.clip_id == "v-b1-opening"
    assert snap.audio.bgm_clip_id == "v-b1-music"
    assert controller.get_current_machine().phase == BundlePhase.OPENING

    # 2. 推进 1000ms -> OPENING 结束 -> MAIN_LOOP (main-1 / main-2)
    now_box[0] += 1000
    executor.tick()
    assert controller.get_current_machine().phase == BundlePhase.MAIN_LOOP
    first_main = executor.snapshot().video.clip_id
    assert first_main in ("v-b1-main-1", "v-b1-main-2")

    # 3. 推进 1000ms -> 切换到另一条 main 切片
    now_box[0] += 1000
    executor.tick()
    second_main = executor.snapshot().video.clip_id
    assert second_main in ("v-b1-main-1", "v-b1-main-2")
    assert second_main != first_main

    # 4. 发起切 bundle -> queue_ending
    with executor.suppress_action_callback():
        actions = controller.current_machine.request_switch(
            "v-b2", reason="event", transition="crossfade"
        )
    executor.execute_actions(actions)
    assert controller.get_current_machine().phase == BundlePhase.ENDING
    assert executor.snapshot().video.clip_id == "v-b1-ending"

    # 5. 推进 1000ms -> ending 结束 -> switch_bundle -> v-b2 OPENING
    now_box[0] += 1000
    executor.tick()
    assert controller.get_current_bundle_version() == "v-b2"
    assert controller.get_current_machine().phase == BundlePhase.OPENING
    assert executor.snapshot().video.clip_id == "v-b2-opening"


def test_duration_fallback_and_bgm_capped(tmp_path: Path) -> None:
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-zero", video_dur_ms=0, music_dur_ms=500)
    now_box = [10_000]
    hub = FakeWsHub()
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        active_getter=lambda: {"bundle_version": "v-zero"},
        clock_fn=lambda: now_box[0],
    )
    res_v = executor.execute_action(
        ScheduleAction(type="play_clip", clip_id="v-zero-main-1", muted=True)
    )
    assert res_v["accepted"] is True
    assert res_v["duration_ms"] == 8000

    res_m = executor.execute_action(
        ScheduleAction(type="play_music", clip_id="v-zero-music")
    )
    assert res_m["accepted"] is True
    assert res_m["duration_ms"] == 500

    now_box[0] += 1200
    executor.tick()
    snap = executor.snapshot()
    assert snap.audio.bgm_ended is True
    assert snap.audio.audio_cursor_ms == 500


def test_general_audio_missing_never_ducks_and_overlap_resets_end(tmp_path: Path) -> None:
    bundles_dir = tmp_path / "bundles"
    gen_dir = tmp_path / "general_audio"
    gen_dir.mkdir(parents=True)
    (gen_dir / "user_enter.mp3").write_bytes(b"FAKEAUDIO")
    (gen_dir / "user_gift.mp3").write_bytes(b"FAKEAUDIO")

    now_box = [20_000]
    hub = FakeWsHub()
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        general_audio_dir=gen_dir,
        clock_fn=lambda: now_box[0],
    )

    # 1. 缺失资产：accepted=False 且 duck_db 必须保持 0.0
    missing = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="not_exist")
    )
    assert missing["accepted"] is False
    assert executor.snapshot().audio.duck_db == 0.0

    # 2. 有效资产：设 duck_db=-12.0，ends_at = 20_000 + 4000 = 24_000
    ok1 = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_enter")
    )
    assert ok1["accepted"] is True
    assert executor.snapshot().audio.duck_db == -12.0
    assert executor.snapshot().audio.general_audio_ends_at_ms == 24_000

    # 3. 2000ms 后重叠触发：正在播放中的互动音频不能被打断，ends_at 保持 24_000
    now_box[0] += 2000
    ok2 = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_gift")
    )
    assert ok2["accepted"] is False
    assert ok2["skipped"] == "general_audio_playing"
    assert executor.snapshot().audio.general_audio_event == "user_enter"
    assert executor.snapshot().audio.general_audio_ends_at_ms == 24_000

    # 4. 23_500 时仍在播报，不恢复；24_100 后自动发 audio_restore
    now_box[0] = 23_500
    executor.tick()
    assert executor.snapshot().audio.duck_db == -12.0

    now_box[0] = 24_100
    executor.tick()
    assert executor.snapshot().audio.duck_db == 0.0
    assert executor.snapshot().audio.general_audio_event is None
    assert any(kind == "audio_restore" for kind, _ in hub.events)


def test_safe_freeze_and_recover_shifts_timestamps(tmp_path: Path) -> None:
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-safe", video_dur_ms=5000, music_dur_ms=10000)
    now_box = [100_000]
    hub = FakeWsHub()
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        active_getter=lambda: {"bundle_version": "v-zero"},
        clock_fn=lambda: now_box[0],
    )
    controller = SceneController(
        scene_key="test",
        bundles_dir=bundles_dir,
        bundle_groups=[{"name": "g1", "bundle_version": "v-safe"}],
        active_getter=lambda: {"bundle_version": "v-safe"},
        on_action=lambda a: executor.execute_action(a) if not executor.is_action_callback_suppressed() else None,
        require_all_roles=True,
    )
    executor.bind_scheduler(controller)
    controller.enter_initial_bundle()
    controller.last_cold_switch_ms = 90_000
    machine = controller.get_current_machine()
    machine.music_started_at = 100_000.0

    # 暂停 3000ms
    now_box[0] = 101_000
    executor.on_paused(compliance_state="SAFE")
    assert executor.snapshot().video.paused is True

    now_box[0] = 104_000
    executor.tick()  # SAFE 期间不推进
    assert executor.snapshot().video.cursor_ms == 0

    delta = executor.on_recovered(scheduler=controller)
    assert delta == 3000
    snap = executor.snapshot()
    assert snap.compliance_state == "AI_LIVE"
    assert snap.video.paused is False
    assert snap.video.started_at_ms == 103_000
    assert snap.audio.started_at_ms == 103_000
    assert controller.last_cold_switch_ms == 93_000
    assert machine.music_started_at == 103_000.0


def test_obs_pipe_gates_and_bounded_worker_queue(tmp_path: Path) -> None:
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-gate")
    executor = PlayoutExecutor(bundles_dir=bundles_dir)

    ok, reason = executor.try_begin_obs_sync()
    assert ok is False and reason == "no_active_video"

    executor.execute_action(ScheduleAction(type="play_clip", clip_id="v-gate-main-1", muted=True))
    ok, reason = executor.try_begin_obs_sync()
    assert ok is True and reason == "ok"
    assert executor.snapshot().obs_pipe_state == "OBS_SYNCING"
    assert executor.snapshot().obs_pipe_enabled is False

    # 并发重入拦截
    ok2, _ = executor.try_begin_obs_sync()
    assert ok2 is False

    executor.commit_obs_streaming()
    assert executor.snapshot().obs_pipe_state == "OBS_STREAMING"
    assert executor.snapshot().obs_pipe_enabled is True

    executor.disable_obs_pipe()
    assert executor.snapshot().obs_pipe_state == "OBS_OFF"
    assert executor.snapshot().obs_pipe_enabled is False

    # 有界队列：maxsize=2，视频溢出保留最新、音频保留
    executed: list[str] = []
    worker = ObsPipeWorker(is_pipe_streaming=lambda: True, maxsize=2)
    worker.enqueue(_ObsPipeTask(kind="video", fn=lambda: executed.append("v1")))
    worker.enqueue(_ObsPipeTask(kind="audio", fn=lambda: executed.append("a1")))
    worker.enqueue(_ObsPipeTask(kind="video", fn=lambda: executed.append("v2")))
    worker.start()
    time.sleep(0.15)
    worker.stop()
    worker.join(timeout=1.0)
    assert "a1" in executed
    assert "v2" in executed
    assert "v1" not in executed


def test_playout_clock_starts_and_stops_cleanly(tmp_path: Path) -> None:
    executor = PlayoutExecutor(bundles_dir=tmp_path / "bundles")
    clock = PlayoutClock(executor, tick_interval_s=0.02)
    clock.start()
    time.sleep(0.05)
    clock.stop()
    clock.join(timeout=1.0)
    assert clock._thread is not None and not clock._thread.is_alive()


def test_obs_pipe_worker_emits_alert_on_rejected_dict_and_ignores_skipped(
    tmp_path: Path, caplog: Any
) -> None:
    import logging

    errors: list[tuple[str, str]] = []
    done = threading.Event()

    def _on_err(req_id: str, err: str) -> None:
        errors.append((req_id, err))
        done.set()

    worker = ObsPipeWorker(is_pipe_streaming=lambda: True, on_error=_on_err, maxsize=4)
    worker.start()
    try:
        with caplog.at_level(logging.WARNING, logger="broadcast_director.playout_executor"):
            worker.enqueue(
                _ObsPipeTask(
                    kind="video",
                    request_id="req-skip",
                    fn=lambda: {"accepted": True, "skipped": "obs_pipe_off"},
                )
            )
            time.sleep(0.05)
            assert errors == []

            worker.enqueue(
                _ObsPipeTask(
                    kind="video",
                    request_id="req-fail",
                    fn=lambda: {"accepted": False, "error": "obs rejected"},
                )
            )
            assert done.wait(timeout=1.0)
            assert errors == [("req-fail", "obs rejected")]
            assert any("rejected: obs rejected" in rec.message for rec in caplog.records)
    finally:
        worker.stop()
        worker.join(timeout=1.0)

    # 通过 PlayoutExecutor 集成验证：ObsPipeWorker 拒绝时发布 alert 帧
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-err")
    hub = FakeWsHub()

    class RejectingObsAdapter(FakeObsAdapter):
        def switch_clip(self, clip_id, bundles_dir, active, request_id, *, muted=False, is_music=False):
            return {"accepted": False, "error": "slot switch failed"}

    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        obs_adapter=RejectingObsAdapter(),
        active_getter=lambda: {"bundle_version": "v-err"},
    )
    executor.start_worker()
    try:
        executor.execute_action(ScheduleAction(type="play_clip", clip_id="v-err-main-1", muted=True))
        time.sleep(0.05)  # OBS_OFF 时 worker 跳过不触发 alert
        assert [d for k, d in hub.events if k == "alert"] == []

        ok, reason = executor.try_begin_obs_sync()
        assert ok is True, reason
        executor.commit_obs_streaming()
        executor.execute_action(
            ScheduleAction(type="play_clip", clip_id="v-err-main-2", muted=True),
            request_id="req-alert-1",
        )
        deadline = time.monotonic() + 1.0
        alerts = []
        while time.monotonic() < deadline:
            alerts = [d for k, d in hub.events if k == "alert"]
            if alerts:
                break
            time.sleep(0.02)
        assert len(alerts) == 1
        assert alerts[0] == {
            "kind": "obs_worker_error",
            "request_id": "req-alert-1",
            "error": "slot switch failed",
        }
    finally:
        executor.stop_worker()


def test_obs_transition_fade_out_emits_duck_and_play_music_resets_duck_db(
    tmp_path: Path,
) -> None:
    bundles_dir = tmp_path / "bundles"
    _write_test_bundle(bundles_dir, "v-t1")
    _write_test_bundle(bundles_dir, "v-t2")
    gen_dir = tmp_path / "general_audio"
    gen_dir.mkdir(parents=True)
    (gen_dir / "user_enter.mp3").write_bytes(b"FAKEAUDIO")

    hub = FakeWsHub()

    class TransitionObsAdapter(FakeObsAdapter):
        def apply_transition(self, transition="crossfade", duration_ms=500, fade_out=False):
            self.calls.append(("apply_transition", (transition, duration_ms, fade_out)))
            return {"accepted": True}

    adapter = TransitionObsAdapter()
    now_box = [50_000]
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        obs_adapter=adapter,
        general_audio_dir=gen_dir,
        active_getter=lambda: {"bundle_version": "v-t1"},
        clock_fn=lambda: now_box[0],
    )
    executor.execute_action(ScheduleAction(type="play_clip", clip_id="v-t1-main-1", muted=True))
    ok, reason = executor.try_begin_obs_sync()
    assert ok is True, reason
    executor.commit_obs_streaming()
    executor.start_worker()
    try:
        res_tr = executor.execute_action(
            ScheduleAction(type="obs_transition", transition="fade", fade_out=True),
            request_id="tr-1",
        )
        assert res_tr["accepted"] is True
        assert res_tr["transition"] == "fade"
        assert res_tr["fade_out"] is True
        assert res_tr["duration_ms"] == 500
        assert executor.snapshot().audio.duck_db == -60.0

        duck_frames = [d for k, d in hub.events if k == "audio_duck"]
        assert len(duck_frames) == 1
        assert duck_frames[0]["target"] == "bgm"
        assert duck_frames[0]["duck_db"] == -60.0
        assert duck_frames[0]["fade_ms"] == 500

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if any(c[0] == "apply_transition" for c in adapter.calls):
                break
            time.sleep(0.02)
        assert ("apply_transition", ("fade", 500, True)) in adapter.calls

        # 下一轮 play_music 在无互动音频播报时必须把 duck_db 从 -60.0 复位为 0.0
        hub.events.clear()
        res_bgm = executor.execute_action(
            ScheduleAction(type="play_music", clip_id="v-t2-music"),
            request_id="bgm-next",
        )
        assert res_bgm["accepted"] is True
        assert executor.snapshot().audio.duck_db == 0.0
        audio_play_frames = [d for k, d in hub.events if k == "audio_play"]
        assert len(audio_play_frames) == 1
        assert audio_play_frames[0]["duck_db"] == 0.0

        # 若互动音频正在播报中，play_music 应保持 _DUCK_DB (-12.0) 而非复位 0.0
        executor.execute_action(
            ScheduleAction(type="play_general_audio", event_type="user_enter")
        )
        assert executor.snapshot().audio.duck_db == -12.0
        hub.events.clear()
        executor.execute_action(
            ScheduleAction(type="play_music", clip_id="v-t2-music"),
            request_id="bgm-during-ga",
        )
        assert executor.snapshot().audio.duck_db == -12.0
        assert [d for k, d in hub.events if k == "audio_play"][0]["duck_db"] == -12.0
    finally:
        executor.stop_worker()


def test_audio_track_state_to_ws_dict_includes_general_audio_when_only_general_active(
    tmp_path: Path,
) -> None:
    empty = AudioTrackState()
    assert empty.to_ws_dict() is None

    only_general = AudioTrackState(
        duck_db=-12.0,
        general_audio_event="user_gift",
        general_audio_url="/api/preview/general/user_gift",
    )
    ws = only_general.to_ws_dict()
    assert ws is not None
    assert ws["general_audio_event"] == "user_gift"
    assert ws["general_audio_url"] == "/api/preview/general/user_gift"
    assert ws["bgm_clip_id"] is None

    bundles_dir = tmp_path / "bundles"
    gen_dir = tmp_path / "general_audio"
    gen_dir.mkdir(parents=True)
    (gen_dir / "user_gift.mp3").write_bytes(b"FAKEAUDIO")
    hub = FakeWsHub()
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        general_audio_dir=gen_dir,
        clock_fn=lambda: 30_000,
    )
    res = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_gift")
    )
    assert res["accepted"] is True
    status_payload = executor.build_ws_status_payload()
    assert status_payload["audio"] is not None
    assert status_payload["audio"]["general_audio_event"] == "user_gift"
    assert status_payload["audio"]["general_audio_url"] == "/api/preview/general/user_gift"


def test_general_audio_manifest_cooldown_accumulation_no_interrupt_and_variants(tmp_path: Path) -> None:
    """严格按 manifest.json 配置执行冷却、累计数、播中防打断及多话术防连播。"""
    bundles_dir = tmp_path / "bundles"
    vgen = bundles_dir / "v-general-test"
    clips_dir = vgen / "clips"
    clips_dir.mkdir(parents=True)

    clips = []
    for i in range(1, 6):
        fname = f"user_enter_{i}.mp3"
        (clips_dir / fname).write_bytes(b"FAKEENTER")
        clips.append({
            "clip_id": f"general-user_enter-{i}",
            "trigger_type": "user_enter",
            "cooldown": 30,
            "media": f"clips/{fname}",
            "duration_ms": 5000,
        })
    (clips_dir / "user_gift.mp3").write_bytes(b"FAKEGIFT")
    clips.append({
        "clip_id": "general-user_gift-1",
        "trigger_type": "user_gift",
        "cooldown": 10,
        "accumulated_gifts": 3,
        "media": "clips/user_gift.mp3",
        "duration_ms": 4000,
    })
    (clips_dir / "user_like.mp3").write_bytes(b"FAKELIKE")
    clips.append({
        "clip_id": "general-user_like-1",
        "trigger_type": "user_like",
        "cooldown": 0,
        "accumulated_likes": 10,
        "media": "clips/user_like.mp3",
        "duration_ms": 3000,
    })
    (vgen / "manifest.json").write_text(
        json.dumps({"bundle_version": "v-general-test", "scene": "general", "clips": clips}),
        encoding="utf-8",
    )

    clock = [100_000]
    hub = FakeWsHub()
    played_paths: list[str] = []

    class _RecordingObs(FakeObsAdapter):
        def play_general_audio(
            self,
            event_type: str,
            bundles_dir: Path | None = None,
            active: dict[str, Any] | None = None,
            request_id: str | None = None,
            *,
            audio_path: Path | None = None,
        ) -> dict[str, Any]:
            if audio_path is not None:
                played_paths.append(str(audio_path))
            return super().play_general_audio(event_type, bundles_dir, active, request_id)

    obs = _RecordingObs()
    executor = PlayoutExecutor(
        bundles_dir=bundles_dir,
        ws_hub=hub,
        obs_adapter=obs,
        clock_fn=lambda: clock[0],
    )
    _write_test_bundle(bundles_dir, "v-live")
    executor.execute_action(ScheduleAction(type="play_clip", clip_id="v-live-main-1", muted=True))
    assert executor.try_begin_obs_sync() == (True, "ok")
    executor.commit_obs_streaming()
    executor._worker.start()

    # 1. user_enter 首次触发成功（持续 5000ms -> 到 105_000）
    r1 = executor.execute_action(ScheduleAction(type="play_general_audio", event_type="user_enter"))
    assert r1["accepted"] is True
    first_cid = r1["clip_id"]
    assert first_cid.startswith("general-user_enter-")
    assert executor.snapshot().audio.general_audio_url == f"/api/preview/v-general-test/{first_cid}"

    # 2. 播中防打断：102_000 时来 user_gift(count=3) 已达阈值，但 user_enter 仍在播 -> 不能打断！
    clock[0] = 102_000
    r_interrupt = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_gift", count=3)
    )
    assert r_interrupt["accepted"] is False
    assert r_interrupt["skipped"] == "general_audio_playing"
    assert executor.snapshot().audio.general_audio_event == "user_enter"

    # 3. 106_000 时 user_enter 已播完，tick 恢复；但 user_enter 仍在 30s 冷却期内（100_000 + 30_000）
    clock[0] = 106_000
    executor.tick(now_ms=106_000)
    r_cool = executor.execute_action(ScheduleAction(type="play_general_audio", event_type="user_enter"))
    assert r_cool["accepted"] is False
    assert r_cool["skipped"] == "cooldown_active"

    # 4. 此时 user_gift 之前累计的 3 个礼物保留未丢，再来 1 个直接触发成功并清零
    r_gift = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_gift", count=1)
    )
    assert r_gift["accepted"] is True

    # 5. user_like 累计阈值 10：4 + 5 = 9 未达标 -> 跳过；再 +2 = 11 达标触发
    clock[0] = 115_000
    executor.tick(now_ms=115_000)
    assert executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_like", count=4)
    )["skipped"] == "accumulation_not_reached"
    assert executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_like", count=5)
    )["skipped"] == "accumulation_not_reached"
    r_like = executor.execute_action(
        ScheduleAction(type="play_general_audio", event_type="user_like", count=2)
    )
    assert r_like["accepted"] is True

    # 6. 超过 user_enter 30s 冷却期后再次连续触发，绝不连播同一条话术
    prev_cid = first_cid
    for step in range(1, 5):
        clock[0] = 135_000 + step * 35_000
        executor.tick(now_ms=clock[0])
        res = executor.execute_action(ScheduleAction(type="play_general_audio", event_type="user_enter"))
        assert res["accepted"] is True
        assert res["clip_id"] != prev_cid
        prev_cid = res["clip_id"]

    deadline = time.monotonic() + 2.0
    while len(played_paths) < 5 and time.monotonic() < deadline:
        time.sleep(0.01)
    executor._worker.stop()
    assert len(played_paths) >= 5
