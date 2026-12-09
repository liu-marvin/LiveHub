"""Streaming pipe E2E（《5 个核心执行阶段》+ SAFE/recover 全链路端到端验证）。

仅在 OBS v5 传输层（obs_client._V5_CLIENT）注入 FakeObsV5，
API / lifespan / SceneController / PlayoutExecutor / ObsPipeWorker / streamer / ObsDirector / WsHub 均为真实实现。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra.db as db
from broadcast_director import dyhub_bridge, obs_client, streamer
from broadcast_director.api import create_app
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from shared_core.dispatch_index import build_five_indexes
from shared_core.policy_config import load_policy, runtime_env
from tests import ab_support as S

ROOT = Path(__file__).resolve().parents[2]
VERSION_A = "v-e2e-scene-A"
VERSION_B = "v-e2e-scene-B"


@dataclass
class FakeObsV5:
    """仅替换 OBS v5 传输层的 Fake 客户端。"""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    streaming: bool = False
    current_scene: str = obs_client.SCENE_AI_LIVE
    volumes: dict[str, float] = field(default_factory=dict)
    muted: dict[str, bool] = field(default_factory=dict)
    cursors: dict[str, int] = field(default_factory=dict)
    inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    scene_items: list[dict[str, Any]] = field(default_factory=lambda: [
        {"sourceName": obs_client.MEDIA_SOURCE_A, "sceneItemId": 1, "sceneItemIndex": 2, "sceneItemEnabled": True},
        {"sourceName": obs_client.MEDIA_SOURCE_B, "sceneItemId": 2, "sceneItemIndex": 1, "sceneItemEnabled": False},
        {"sourceName": obs_client.BGM_AUDIO_SOURCE, "sceneItemId": 3, "sceneItemIndex": 0, "sceneItemEnabled": True},
        {"sourceName": obs_client.GENERAL_AUDIO_SOURCE, "sceneItemId": 4,
         "sceneItemIndex": 0, "sceneItemEnabled": True},
    ])

    def enabled(self) -> bool:
        return True

    def invalidate_cache(self, _op: str | None = None) -> None:
        return None

    def uncached_call(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call(op, payload)

    def close(self) -> None:
        return None

    def call(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        self.calls.append((op, data))
        if op == "GetStreamServiceSettings":
            return {
                "requestStatus": {"result": 100},
                "responseData": {
                    "streamServiceType": "rtmp_common",
                    "streamServiceSettings": {"server": "rtmp://live.invalid/app", "key": "secret"},
                },
            }
        if op == "GetStreamStatus":
            return {"requestStatus": {"result": 100}, "responseData": {"outputActive": self.streaming}}
        if op == "StartStream":
            self.streaming = True
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "StopStream":
            self.streaming = False
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "GetSceneList":
            return {
                "requestStatus": {"result": 100},
                "responseData": {"scenes": [
                    {"sceneName": obs_client.SCENE_AI_LIVE},
                    {"sceneName": obs_client.SCENE_SAFE},
                ]},
            }
        if op == "GetCurrentProgramScene":
            return {"requestStatus": {"result": 100}, "responseData": {"currentProgramSceneName": self.current_scene}}
        if op == "SetCurrentProgramScene":
            self.current_scene = str(data.get("sceneName", self.current_scene))
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "GetSceneItemList":
            return {"requestStatus": {"result": 100}, "responseData": {"sceneItems": list(self.scene_items)}}
        if op == "GetSourceFilterList":
            return {"requestStatus": {"result": 100}, "responseData": {"filters": []}}
        if op == "SetSceneItemEnabled":
            for item in self.scene_items:
                if item.get("sceneItemId") == data.get("sceneItemId"):
                    item["sceneItemEnabled"] = bool(data.get("sceneItemEnabled"))
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "SetInputSettings":
            name = str(data.get("inputName", ""))
            self.inputs[name] = dict(data.get("inputSettings") or {})
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "SetMediaInputCursor":
            name = str(data.get("inputName", ""))
            self.cursors[name] = int(data.get("mediaCursor", 0))
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "GetMediaInputStatus":
            return {
                "requestStatus": {"result": 100},
                "responseData": {
                    "mediaState": obs_client.MEDIA_PLAYING,
                    "mediaCursor": self.cursors.get(str(data.get("inputName", "")), 100),
                },
            }
        if op == "SetInputMute":
            name = str(data.get("inputName", ""))
            self.muted[name] = bool(data.get("inputMuted", False))
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "GetInputMute":
            name = str(data.get("inputName", ""))
            return {"requestStatus": {"result": 100}, "responseData": {"inputMuted": self.muted.get(name, False)}}
        if op == "SetInputVolume":
            name = str(data.get("inputName", ""))
            if "inputVolumeDb" not in data and "inputVolumeMul" not in data:
                return {
                    "requestStatus": {
                        "result": 0,
                        "comment": "OBSSDKRequestError: Request SetInputVolume returned code 300. "
                                   "With message: You must specify one volume field.",
                    },
                    "responseData": {},
                }
            self.volumes[name] = float(data["inputVolumeDb"])
            return {"requestStatus": {"result": 100}, "responseData": {}}
        if op == "GetInputVolume":
            name = str(data.get("inputName", ""))
            return {"requestStatus": {"result": 100}, "responseData": {"inputVolumeDb": self.volumes.get(name, -60.0)}}
        return {"requestStatus": {"result": 100}, "responseData": {}}


def _write_bundle(root: Path, version: str, *, keywords: list[str]) -> dict[str, dict[str, Any]]:
    bundle = root / version
    clips_dir = bundle / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("opening.mp4", "music.mp3", "main1.mp4", "main2.mp4", "ending.mp4"):
        (clips_dir / fname).write_bytes(b"fake-media-bytes")

    clips = [
        {
            "clip_id": f"{version}-opening",
            "clip_type": "opening",
            "duration_ms": 5000,
            "media": "clips/opening.mp4",
            "semantic": {"intent": "opening", "role": "single", "topic": "opening"},
        },
        {
            "clip_id": f"{version}-music",
            "clip_type": "music",
            "duration_ms": 20000,
            "media": "clips/music.mp3",
            "semantic": {"intent": "background_music", "role": "single", "topic": "rhythm"},
        },
        {
            "clip_id": f"{version}-main-1",
            "clip_type": "main",
            "duration_ms": 5000,
            "media": "clips/main1.mp4",
            "semantic": {"intent": "chat_interaction", "role": "single", "topic": "main"},
        },
        {
            "clip_id": f"{version}-main-2",
            "clip_type": "main",
            "duration_ms": 5000,
            "media": "clips/main2.mp4",
            "semantic": {"intent": "gift_thanks", "role": "single", "topic": "main"},
        },
        {
            "clip_id": f"{version}-ending",
            "clip_type": "ending",
            "duration_ms": 3000,
            "media": "clips/ending.mp4",
            "semantic": {"intent": "ending", "role": "single", "topic": "fallback"},
        },
    ]
    manifest = {
        "schema_version": "2.0.0",
        "bundle_version": version,
        "bundle_group": "group",
        "bundle_group_code": "grp",
        "keywords": keywords,
        "interruptible": True,
        "cold_scene_trigger_ms": 5000,
        "clips": clips,
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return build_five_indexes(manifest)


@pytest.fixture
def pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OBS_WS_HOST", "127.0.0.1")
    fake_v5 = FakeObsV5()
    monkeypatch.setattr(obs_client, "_V5_CLIENT", fake_v5)
    monkeypatch.setattr(obs_client, "_v5", lambda: fake_v5)
    monkeypatch.setattr(obs_client, "_PREWARM_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(obs_client, "_SWITCH_PLAY_TIMEOUT", 0.05)
    monkeypatch.setattr(streamer, "_DIRECTOR", None)
    streamer.reset_runtime()

    bundles = tmp_path / "bundles"
    idx_a = _write_bundle(bundles, VERSION_A, keywords=["清仓"])
    idx_b = _write_bundle(bundles, VERSION_B, keywords=["促销"])

    general_dir = tmp_path / "general_audio"
    general_dir.mkdir(parents=True, exist_ok=True)
    (general_dir / "user_gift.mp3").write_bytes(b"fake-gift-audio")

    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    scenes_cfg = {
        "schema_version": "2",
        "default_scene": "e2e_scene",
        "scenes": [
            {
                "key": "e2e_scene",
                "label": "E2E测试场景",
                "cold_scene_strategy": "round_robin",
                "cold_scene_config": {},
                "cold_scene_trigger_ms": 5000,
                "cold_scene_min_interval_ms": 60000,
                "bundle_groups": [
                    {"name": "A", "bundle_version": VERSION_A, "idle_enter": "fade"},
                    {"name": "B", "bundle_version": VERSION_B, "idle_enter": "slide"},
                ],
            }
        ],
    }
    (config_dir / "scenes.json").write_text(json.dumps(scenes_cfg), encoding="utf-8")

    # 拷贝 taxonomy 等参考配置，确保 lifespan 正常加载
    for ref_name in ("taxonomy.json", "policy.json", "rank.json"):
        src_ref = ROOT / "config" / ref_name
        if src_ref.exists():
            (config_dir / ref_name).write_bytes(src_ref.read_bytes())

    active_payload = {
        "bundle_version": VERSION_A,
        "env": "LIVE",
        "extra": {"scene": "e2e_scene", "bundle_versions": [VERSION_A, VERSION_B]},
        "state": "active",
    }
    (bundles / "active_bundle.json").write_text(json.dumps(active_payload), encoding="utf-8")

    policy = load_policy()
    policy.update({
        "db_path_b": str(tmp_path / "b.db"),
        "bundles_dir": str(bundles),
        "config_dir": str(config_dir),
        "general_audio_dir": str(general_dir),
    })
    state = BState(
        conn=db.setup("B", db_path=str(tmp_path / "b.db")),
        policy=policy,
        bundles_dir=bundles,
        gate=ComplianceGate(),
        indexes=idx_a,
        bundle_indexes={VERSION_A: idx_a, VERSION_B: idx_b},
        active=active_payload,
        general_audio_dir=general_dir,
        env=runtime_env(),
    )

    app = create_app(state)
    with TestClient(app) as client:
        yield state, client, fake_v5

    streamer.reset_runtime()
    monkeypatch.setattr(streamer, "_DIRECTOR", None)


def _recv_until(ws, predicate, limit: int = 40) -> list[dict]:
    frames: list[dict] = []
    for _ in range(limit):
        frame = json.loads(ws.receive_text())
        frames.append(frame)
        if predicate(frames):
            return frames
    raise AssertionError(f"condition not met within {limit} frames: {frames}")


def _wait_obs_calls(fake_v5: FakeObsV5, predicate, timeout_s: float = 1.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate(fake_v5.calls):
            return
        time.sleep(0.01)
    raise AssertionError(f"OBS calls condition not met: {fake_v5.calls}")


@pytest.mark.integration
def test_phase1_cold_start_mirror_without_obs(pipe) -> None:
    """①冷启动即自调度 + Web 常开镜像（status 首帧）+ OBS 闸门 OFF。"""
    state, client, fake_v5 = pipe
    assert state.obs_pipe_enabled is False
    assert state.playout_executor.snapshot().obs_pipe_state == "OBS_OFF"

    with client.websocket_connect("/ws") as ws:
        first = json.loads(ws.receive_text())
        assert first["kind"] == "status"
        data = first["data"]
        assert data["ready"] is True
        assert data["obs_pipe_enabled"] is False
        assert data["obs_pipe_state"] == "OBS_OFF"
        assert data["phase"] == "opening"
        assert data["video"]["clip_id"] == f"{VERSION_A}-opening"
        assert data["audio"]["bgm_clip_id"] == f"{VERSION_A}-music"

        # OBS 闸门 OFF 时不得触发 StartStream 或媒体切源写操作
        write_ops = [op for op, _ in fake_v5.calls if op in ("StartStream", "SetInputSettings")]
        assert write_ops == []

        # 推进内部时钟使 opening 到期 -> 自动进入 main_loop 并向 Web 推 video_play
        snap = state.playout_executor.snapshot()
        state.playout_executor.tick(now_ms=snap.video.started_at_ms + 5100)
        frames = _recv_until(ws, lambda fs: any(f["kind"] == "video_play" for f in fs))
        video_frames = [f for f in frames if f["kind"] == "video_play"]
        assert video_frames[-1]["data"]["clip_id"] in {f"{VERSION_A}-main-1", f"{VERSION_A}-main-2"}
        assert state.scene_controller.get_current_machine().phase.value == "main_loop"
        assert fake_v5.streaming is False


@pytest.mark.integration
def test_phase2_stream_start_syncs_three_channels_and_cursors(pipe) -> None:
    """②POST /api/stream/start 同步三通道游标（静音视频槽 + 独立 BGM 音频轨）开推。"""
    state, client, fake_v5 = pipe
    snap0 = state.playout_executor.snapshot()
    # 推进至 main_loop 并模拟已播放 1200ms 视频 / 5000ms BGM 游标
    state.playout_executor.tick(now_ms=snap0.video.started_at_ms + 5100)
    now_real = int(time.time() * 1000)
    with state.playout_executor._lock:
        state.playout_executor._snapshot.video.started_at_ms = now_real - 1200
        state.playout_executor._snapshot.audio.started_at_ms = now_real - 5000
    state.playout_executor.tick(now_ms=now_real)
    snap1 = state.playout_executor.snapshot()
    assert snap1.video.clip_type == "main"
    assert snap1.video.cursor_ms >= 1200
    assert snap1.audio.audio_cursor_ms >= 5000

    fake_v5.calls.clear()
    resp = S.assert_ok(client.post("/api/stream/start", json={"request_id": "e2e-start"}))
    assert resp["data"]["obs_pipe_enabled"] is True
    assert resp["data"]["obs_pipe_state"] == "OBS_STREAMING"
    assert fake_v5.streaming is True
    assert fake_v5.current_scene == obs_client.SCENE_AI_LIVE

    ops = [op for op, _ in fake_v5.calls]
    assert "StartStream" in ops
    assert "SetMediaInputCursor" in ops
    # 视频槽必须全程静音且 BGM 独立音频源已加载
    assert fake_v5.muted.get(obs_client.MEDIA_SOURCE_A) is True or fake_v5.muted.get(obs_client.MEDIA_SOURCE_B) is True
    assert obs_client.BGM_AUDIO_SOURCE in fake_v5.inputs
    assert fake_v5.cursors.get(obs_client.BGM_AUDIO_SOURCE, 0) > 0


@pytest.mark.integration
def test_phase3_events_general_audio_ducking_and_bundle_switch(pipe, monkeypatch: pytest.MonkeyPatch) -> None:
    """③外部事件（/api/event 与 /api/dyhub/callback）：全局互动鸭降与到期恢复 + 切 bundle。"""
    state, client, fake_v5 = pipe
    snap0 = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap0.video.started_at_ms + 5100)
    S.assert_ok(client.post("/api/stream/start", json={"request_id": "e2e-event-start"}))

    with client.websocket_connect("/ws") as ws:
        ws.receive_text()

        # 1. 全局互动礼物事件（不命中切 bundle）：播报互动音频并鸭降 BGM 至 -12.0 dB
        fake_v5.calls.clear()
        body = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "e2e-gift-1",
            "kind": "gift", "intent": "user_gift", "text": "送出礼物",
        }))["data"]
        assert body["decision"]["status"] == "accepted"

        frames = _recv_until(ws, lambda fs: any(f["kind"] == "general_audio" for f in fs))
        gen = [f for f in frames if f["kind"] == "general_audio"][-1]["data"]
        assert gen["event_type"] == "user_gift"
        assert gen["duck_db"] == -12.0

        _wait_obs_calls(
            fake_v5,
            lambda cs: any(
                op == "SetInputVolume" and p.get("inputName") == obs_client.BGM_AUDIO_SOURCE
                and float(p.get("inputVolumeDb", 0.0)) == -12.0
                for op, p in cs
            ),
        )
        assert obs_client.GENERAL_AUDIO_SOURCE in fake_v5.inputs

        # 推进时钟过互动音频结束时间 -> 自动双路恢复 0.0 dB
        snap_duck = state.playout_executor.snapshot()
        state.playout_executor.tick(now_ms=snap_duck.audio.general_audio_ends_at_ms + 100)
        _recv_until(ws, lambda fs: any(f["kind"] == "audio_restore" for f in fs))
        _wait_obs_calls(
            fake_v5,
            lambda cs: any(
                op == "SetInputVolume" and p.get("inputName") == obs_client.BGM_AUDIO_SOURCE
                and float(p.get("inputVolumeDb", -1.0)) == 0.0
                for op, p in cs
            ),
        )

        # 2. 命中 VERSION_B 关键词切 bundle：先发 ending，ending 到期后切入 VERSION_B opening + music
        switch_body = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "e2e-switch-b",
            "kind": "chat", "intent": "price", "text": "促销",
        }))["data"]
        assert switch_body["decision"]["status"] == "accepted"

        ending_frames = _recv_until(
            ws,
            lambda fs: any(
                f["kind"] == "video_play" and f["data"]["clip_id"] == f"{VERSION_A}-ending"
                for f in fs
            ),
        )
        assert ending_frames[-1]["data"]["clip_type"] == "ending"

        snap_end = state.playout_executor.snapshot()
        state.playout_executor.tick(now_ms=snap_end.video.started_at_ms + 3100)
        b_frames = _recv_until(
            ws,
            lambda fs: (
                any(f["kind"] == "video_play" and f["data"]["clip_id"] == f"{VERSION_B}-opening" for f in fs)
                and any(f["kind"] == "audio_play" and f["data"]["clip_id"] == f"{VERSION_B}-music" for f in fs)
            ),
        )
        assert any(f["kind"] == "video_play" and f["data"]["clip_id"] == f"{VERSION_B}-opening" for f in b_frames)

        # 3. /api/dyhub/callback 共用同一调度与执行链（切回 VERSION_A）
        snap_b_open = state.playout_executor.snapshot()
        state.playout_executor.tick(now_ms=snap_b_open.video.started_at_ms + 5100)
        monkeypatch.setattr(dyhub_bridge, "enabled", lambda: True)
        monkeypatch.setattr(dyhub_bridge, "secret", lambda: "e2e-secret")
        monkeypatch.setattr(dyhub_bridge, "verify_signature", lambda *_a: True)
        monkeypatch.setattr(dyhub_bridge, "parse_payload", lambda _raw: {"type": "chat"})
        monkeypatch.setattr(dyhub_bridge, "is_mirror", lambda _payload: False)
        monkeypatch.setattr(dyhub_bridge, "infer_intent_enabled", lambda: False)
        monkeypatch.setattr(dyhub_bridge, "to_event_fields", lambda _payload, **_kw: {
            "source": "dyhub", "event_id": "e2e-dyhub", "kind": "chat",
            "intent": "price", "text": "清仓",
        })
        dyhub_body = S.assert_ok(client.post(
            "/api/dyhub/callback", json={"type": "chat"},
            headers={"X-DyHub-Signature": "test"},
        ))["data"]
        assert dyhub_body["decision"]["status"] == "accepted"
        _recv_until(
            ws,
            lambda fs: any(
                f["kind"] == "video_play" and f["data"]["clip_id"] == f"{VERSION_B}-ending"
                for f in fs
            ),
        )


@pytest.mark.integration
def test_phase4_idle_loop_cold_debounce_and_reentry(pipe) -> None:
    """④无事件轮播 + 冷场防抖与重入不死锁。"""
    state, _client, _fake_v5 = pipe
    ctrl = state.scene_controller
    snap0 = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap0.video.started_at_ms + 5100)

    # 无事件轮播：当前 main 到期自动切换下一条 main
    snap_m1 = state.playout_executor.snapshot()
    first_main = snap_m1.video.clip_id
    state.playout_executor.tick(now_ms=snap_m1.video.started_at_ms + 5100)
    snap_m2 = state.playout_executor.snapshot()
    assert snap_m2.video.clip_type == "main"
    assert snap_m2.video.clip_id != first_main

    # 音乐剩余时间低于阈值 -> 冷场切换至 VERSION_B
    machine_a = ctrl.get_current_machine()
    machine_a.music_started_at = time.time() * 1000 - machine_a.music_duration_ms
    ctrl.check_cold_scene()
    assert machine_a.phase.value == "ending"

    snap_end = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap_end.video.started_at_ms + 3100)
    assert ctrl.get_current_bundle_version() == VERSION_B
    # 旧机 A 必须复位为 IDLE，二次重入不得死锁
    assert machine_a.phase.value == "idle"

    # 冷场防抖：在 cold_scene_min_interval_ms (60000ms) 内再次触发冷场必须被拦截
    machine_b = ctrl.get_current_machine()
    snap_b_open = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap_b_open.video.started_at_ms + 5100)
    machine_b.music_started_at = time.time() * 1000 - machine_b.music_duration_ms
    t_cold = ctrl.last_cold_switch_ms
    ctrl.check_cold_scene(now_ms=t_cold + 1000)
    assert machine_b.phase.value == "main_loop"

    # 解除防抖窗口后再次触发冷场 -> 顺利重入 VERSION_A
    ctrl.check_cold_scene(now_ms=t_cold + 65000)
    assert machine_b.phase.value == "ending"
    snap_b_end = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap_b_end.video.started_at_ms + 3100)
    assert ctrl.get_current_bundle_version() == VERSION_A
    assert ctrl.get_current_machine().phase.value == "opening"


@pytest.mark.integration
def test_phase5_stream_stop_keeps_web_mirror_and_blocks_obs(pipe) -> None:
    """⑤POST /api/stream/stop 关 OBS 不影响 Web 镜像，supervise 不重启推流。"""
    state, client, fake_v5 = pipe
    snap0 = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap0.video.started_at_ms + 5100)
    S.assert_ok(client.post("/api/stream/start", json={"request_id": "e2e-stop-start"}))

    with client.websocket_connect("/ws") as ws:
        ws.receive_text()
        stopped = S.assert_ok(client.post(
            "/api/stream/stop", json={"request_id": "e2e-stop"}))["data"]
        assert stopped["obs_pipe_enabled"] is False
        assert stopped["obs_pipe_state"] == "OBS_OFF"
        assert fake_v5.streaming is False

        fake_v5.calls.clear()
        target = f"{VERSION_A}-main-2"
        forced = S.assert_ok(client.post("/api/stream/force_next", json={
            "clip_id": target, "request_id": "e2e-force-after-stop",
        }))["data"]
        assert forced["accepted"] is True

        frames = _recv_until(
            ws,
            lambda fs: any(f["kind"] == "video_play" and f["data"]["clip_id"] == target for f in fs),
        )
        assert any(f["data"]["clip_id"] == target for f in frames if f["kind"] == "video_play")

        # 守护线程不得重启推流，OBS 闸门关闭期间不得下发切源或 StartStream
        restart_count = streamer._RUNTIME.restart_count
        streamer.supervise(state.bundles_dir, lambda: state.active)
        assert streamer._RUNTIME.restart_count == restart_count
        obs_write_ops = [op for op, _ in fake_v5.calls if op in ("StartStream", "SetInputSettings")]
        assert obs_write_ops == []


@pytest.mark.integration
def test_phase6_safe_freeze_and_recover_cursor_compensation(pipe) -> None:
    """⑥SAFE 紧急制动冻结 + recover 游标平移补偿。"""
    state, client, fake_v5 = pipe
    snap0 = state.playout_executor.snapshot()
    state.playout_executor.tick(now_ms=snap0.video.started_at_ms + 5100)
    S.assert_ok(client.post("/api/stream/start", json={"request_id": "e2e-safe-start"}))

    # 触发紧急制动进入 SAFE
    brake = S.assert_ok(client.post("/api/emergency_stop", json={
        "request_id": "e2e-brake-1", "operator": "qa-operator", "reason": "e2e_safe_test",
    }))["data"]
    assert brake["state"] == "SAFE"
    assert state.gate.state == "SAFE"

    # SAFE 期间业务事件与开推均被 409 拦截
    ev_resp = client.post("/api/event", json={
        "source": "console", "event_id": "e2e-during-safe", "kind": "chat", "text": "促销",
    })
    assert ev_resp.status_code == 409
    start_resp = client.post("/api/stream/start", json={"request_id": "e2e-start-during-safe"})
    assert start_resp.status_code == 409

    # 记录冻结时游标并模拟停机 30s 后恢复
    snap_paused = state.playout_executor.snapshot()
    assert snap_paused.video.paused is True
    assert snap_paused.compliance_state == "SAFE"
    paused_at_ms = snap_paused.paused_at_ms
    state.playout_executor.on_recovered(now_ms=paused_at_ms + 30000)
    rec = S.assert_ok(client.post("/api/recover", json={
        "request_id": "e2e-recover-1", "operator": "qa-operator", "reason": "e2e_recover_test",
    }))["data"]
    assert rec["state"] == "AI_LIVE"

    snap_resumed = state.playout_executor.snapshot()
    assert snap_resumed.video.paused is False
    # 停机 30s 后做平移补偿，started_at_ms 向后平移 >= 30000ms，因此不会瞬间误判切片超时
    assert snap_resumed.video.started_at_ms >= snap_paused.video.started_at_ms + 30000
    before_clip = snap_resumed.video.clip_id
    state.playout_executor.tick(now_ms=paused_at_ms + 30100)
    assert state.playout_executor.snapshot().video.clip_id == before_clip
