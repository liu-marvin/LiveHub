"""WS 镜像协议与全链路门禁测试。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from broadcast_director import streamer
from broadcast_director.api import WsHub
from tests import ab_support as S


def test_ws_initial_status_contains_full_playout_snapshot(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (_state, versions, client):
        with client.websocket_connect("/ws") as ws:
            msg = json.loads(ws.receive_text())
        assert msg["kind"] == "status"
        assert isinstance(msg["ts"], int)
        data = msg["data"]
        assert data["ready"] is True
        assert data["obs_pipe_enabled"] is False
        assert data["obs_pipe_state"] == "OBS_OFF"
        assert data["compliance_state"] == "AI_LIVE"
        assert data["bundle_version"] == versions[0]
        assert data["video"] is not None
        assert data["video"]["clip_id"] == f"{versions[0]}-opening"
        assert data["video"]["url"].startswith(f"/api/preview/{versions[0]}/")
        assert data["audio"] is not None
        assert data["audio"]["bgm_clip_id"] == f"{versions[0]}-music"


def test_stop_stream_keeps_ws_mirror_and_event_dispatch_running(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        streamer, "stop_streaming",
        lambda req_id: {"streaming": False, "stopped": True},
    )
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        # 推进 opening 到期进入 MAIN_LOOP（不触发冷场）
        with state.playout_executor.suppress_action_callback():
            actions = state.scene_controller.on_clip_finished(f"{versions[0]}-opening", "opening")
        state.playout_executor.execute_actions(actions)
        stop_resp = S.assert_ok(client.post("/api/stream/stop", json={"request_id": "stop-1"}))
        assert stop_resp["data"]["stopped"] is True
        assert state.obs_pipe_enabled is False

        with client.websocket_connect("/ws") as ws:
            first = json.loads(ws.receive_text())
            assert first["kind"] == "status"
            assert first["data"]["obs_pipe_enabled"] is False

            ev = S.assert_ok(client.post("/api/event", json={
                "source": "console", "event_id": "after-stop-1",
                "kind": "chat", "text": "price",
            }))["data"]
            assert ev["decision"]["status"] == "accepted"

            frame = json.loads(ws.receive_text())
            while frame["kind"] == "status":
                frame = json.loads(ws.receive_text())
            assert frame["kind"] == "video_play"
            assert frame["data"]["clip_id"] == f"{versions[0]}-ending"


def test_safe_blocks_event_start_force_next_and_recover_restores(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        S.assert_ok(client.post("/api/emergency_stop", json={
            "request_id": "estop-1", "source": "console", "operator": "alice",
        }))
        S.assert_err(client.post("/api/event", json={
            "source": "console", "event_id": "blocked-1", "kind": "chat", "text": "hi",
        }), 409, 409)
        S.assert_err(client.post("/api/stream/start", json={
            "request_id": "start-blocked",
        }), 409, 409)
        S.assert_err(client.post("/api/stream/force_next", json={
            "request_id": "fn-blocked", "clip_id": f"{versions[0]}-main",
        }), 409, 409)

        S.assert_ok(client.post("/api/recover", json={"request_id": "rec-1"}))
        # OPENING 阶段禁止 force_next (409)
        S.assert_err(client.post("/api/stream/force_next", json={
            "request_id": "fn-opening", "clip_id": f"{versions[0]}-main",
        }), 409, 409)

        # 推进到 MAIN_LOOP 后允许 force_next main 切片，拒绝非 main 切片
        with state.playout_executor.suppress_action_callback():
            actions = state.scene_controller.on_clip_finished(f"{versions[0]}-opening", "opening")
        state.playout_executor.execute_actions(actions)
        S.assert_err(client.post("/api/stream/force_next", json={
            "request_id": "fn-bad-clip", "clip_id": f"{versions[0]}-opening",
        }), 422, 422)
        ok = S.assert_ok(client.post("/api/stream/force_next", json={
            "request_id": "fn-ok", "clip_id": f"{versions[0]}-main",
        }))["data"]
        assert ok["accepted"] is True


def test_post_stream_start_resync_only_on_seq_drift_in_ai_live(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, _versions, client):
        resync_calls: list[str | None] = []
        monkeypatch.setattr(
            state.playout_executor,
            "_enqueue_obs_resync",
            lambda request_id=None: resync_calls.append(request_id),
        )

        # 1) 正常路径：start_streaming 期间无并发动作，latest.seq == snap.seq + 1，不触发 resync
        monkeypatch.setattr(
            streamer,
            "start_streaming",
            lambda *_args, **_kwargs: {"accepted": True, "streaming": True},
        )
        S.assert_ok(client.post("/api/stream/start", json={"request_id": "start-normal"}))
        assert resync_calls == []

        # 复位回 OBS_OFF
        state.playout_executor.disable_obs_pipe()

        # 2) 漂移路径：start_streaming 期间发生状态切换导致 seq 额外前进，且处于 AI_LIVE -> 触发 resync
        def _start_with_seq_drift(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            with state.playout_executor._lock:
                state.playout_executor._snapshot.seq += 1
            return {"accepted": True, "streaming": True}

        monkeypatch.setattr(streamer, "start_streaming", _start_with_seq_drift)
        S.assert_ok(client.post("/api/stream/start", json={"request_id": "start-drift"}))
        assert resync_calls == ["sync-drift-start-drift"]

        # 复位回 OBS_OFF，清空计数
        resync_calls.clear()
        state.playout_executor.disable_obs_pipe()

        # 3) 并发 SAFE 路径：start_streaming 期间切入 SAFE（seq 变化但 compliance_state != AI_LIVE）-> 不触发 resync
        def _start_with_concurrent_safe(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            state.playout_executor.on_paused("SAFE")
            return {"accepted": True, "streaming": True}

        monkeypatch.setattr(streamer, "start_streaming", _start_with_concurrent_safe)
        S.assert_ok(client.post("/api/stream/start", json={"request_id": "start-safe"}))
        assert resync_calls == []


def test_post_stream_stop_emits_single_status_frame(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    captured: list[dict[str, Any]] = []

    def _capture(_hub: WsHub, kind: str, data: dict[str, Any]) -> None:
        captured.append({"kind": kind, "data": data})

    monkeypatch.setattr(WsHub, "publish", _capture)
    monkeypatch.setattr(
        streamer,
        "stop_streaming",
        lambda _req_id: {"streaming": False, "stopped": True},
    )
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, _versions, client):
        ok, _ = state.playout_executor.try_begin_obs_sync()
        assert ok is True
        state.playout_executor.commit_obs_streaming()
        captured.clear()

        resp = S.assert_ok(client.post("/api/stream/stop", json={"request_id": "stop-dedup"}))
        assert resp["data"]["stopped"] is True

        status_frames = [f["data"] for f in captured if f["kind"] == "status"]
        assert len(status_frames) == 1, status_frames
        assert status_frames[0]["obs_pipe_enabled"] is False
        assert status_frames[0]["obs_pipe_state"] == "OBS_OFF"
