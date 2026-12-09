"""事件到切片的本地派发链路：未配置 OBS 也不得吞掉播放决策。"""
from __future__ import annotations

import json
from pathlib import Path

import infra.db as db
from broadcast_director import obs_client
from broadcast_director.api import WsHub
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.obs_client import ObsReceipt
from broadcast_director.state import BState
from shared_core.policy_config import load_policy, runtime_env
from tests import ab_support as S


def test_event_dispatch_and_ws_play_without_obs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    captured: list[dict] = []

    def _capture(_hub: WsHub, kind: str, data: dict) -> None:
        captured.append({"kind": kind, "data": data})

    monkeypatch.setattr(WsHub, "publish", _capture)
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        with state.playout_executor.suppress_action_callback():
            actions = state.scene_controller.on_clip_finished(f"{versions[0]}-opening", "opening")
        state.playout_executor.execute_actions(actions)
        captured.clear()
        body = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "dispatch-1",
            "kind": "chat", "intent": "price", "text": "price",
        }))["data"]
        assert body["decision"]["status"] == "accepted", body["decision"]
        frames = [f["data"] for f in captured if f["kind"] == "video_play"]
        assert len(frames) == 1, frames
        assert frames[0]["clip_id"] == f"{versions[0]}-ending"
        assert frames[0]["clip_type"] == "ending"
        assert frames[0]["event_id"] == "dispatch-1"
    assert S.count(state.conn, "play_event") == 1


def test_recover_without_obs_restores_state_and_records_issue(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, _versions, client):
        stopped = S.assert_ok(client.post("/api/emergency_stop", json={
            "request_id": "stop-no-obs", "source": "console", "operator": "operator",
        }))["data"]
        assert stopped["state"] == "SAFE"
        recovered = S.assert_ok(client.post("/api/recover", json={
            "request_id": "recover-no-obs",
        }))["data"]
        assert recovered["state"] == "AI_LIVE"
        assert recovered["scene_switched"] is False
        status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
        assert status["compliance_state"] == "AI_LIVE"

    row = state.conn.execute(
        "SELECT result, after_json FROM audit_event WHERE action='recover' "
        "ORDER BY audit_id DESC LIMIT 1",
    ).fetchone()
    assert row is not None
    assert row["result"] == "error"
    after = json.loads(row["after_json"])
    assert after["scene_switched"] is False
    assert after["issues"] and "ObsUnavailable" in after["issues"][0]


def test_empty_event_fallback_in_main_loop(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    captured: list[dict] = []

    def _capture(_hub: WsHub, kind: str, data: dict) -> None:
        captured.append({"kind": kind, "data": data})

    monkeypatch.setattr(WsHub, "publish", _capture)
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        state.indexes["by_intent"][""] = [f"{versions[0]}-main"]
        state.indexes["by_intent_role"]["|single"] = [f"{versions[0]}-main"]
        with state.playout_executor.suppress_action_callback():
            actions = state.scene_controller.on_clip_finished(
                f"{versions[0]}-opening", "opening"
            )
        state.playout_executor.execute_actions(actions)
        captured.clear()

        # 1) MAIN_LOOP 阶段空事件兜底：正确解包 picked_clips[0] 并播放 1 条 main 切片
        body_main = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "empty-main-1",
            "kind": "chat", "text": "   ",
        }))["data"]
        assert body_main["decision"]["status"] == "accepted", body_main["decision"]
        assert body_main["decision"]["clips"] == [f"{versions[0]}-main"]
        frames = [f["data"] for f in captured if f["kind"] == "video_play"]
        assert len(frames) == 1, frames
        assert frames[0]["clip_id"] == f"{versions[0]}-main"
        assert frames[0]["clip_type"] == "main"


def test_empty_event_fallback_when_no_scene_controller(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    captured: list[dict] = []

    def _capture(_hub: WsHub, kind: str, data: dict) -> None:
        captured.append({"kind": kind, "data": data})

    monkeypatch.setattr(WsHub, "publish", _capture)
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        state.indexes["by_intent"][""] = [f"{versions[0]}-main"]
        state.indexes["by_intent_role"]["|single"] = [f"{versions[0]}-main"]
        state.scene_controller = None
        state.active = None
        captured.clear()

        body_none = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "empty-none-1",
            "kind": "chat", "text": "",
        }))["data"]
        assert body_none["decision"]["status"] == "accepted", body_none["decision"]
        assert body_none["decision"]["clips"] == [f"{versions[0]}-main"]
        frames_none = [f["data"] for f in captured if f["kind"] == "video_play"]
        assert len(frames_none) == 1, frames_none
        assert frames_none[0]["clip_id"] == f"{versions[0]}-main"
        assert frames_none[0]["clip_type"] == "main"


def test_empty_event_does_not_interrupt_opening_or_ending(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    captured: list[dict] = []

    def _capture(_hub: WsHub, kind: str, data: dict) -> None:
        captured.append({"kind": kind, "data": data})

    monkeypatch.setattr(WsHub, "publish", _capture)
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, versions, client):
        state.indexes["by_intent"][""] = [f"{versions[0]}-main"]
        state.indexes["by_intent_role"]["|single"] = [f"{versions[0]}-main"]
        # 1) OPENING 阶段空事件不得打断开场片
        captured.clear()
        body_open = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "empty-opening-1",
            "kind": "chat", "text": "",
        }))["data"]
        assert body_open["decision"]["status"] == "unmatched", body_open["decision"]
        assert body_open["decision"]["clips"] == []
        assert [f for f in captured if f["kind"] == "video_play"] == []

        # 2) ENDING 阶段空事件同样不得打断退场片
        with state.playout_executor.suppress_action_callback():
            state.scene_controller.on_clip_finished(f"{versions[0]}-opening", "opening")
            state.scene_controller.get_current_machine().request_switch(
                versions[1], reason="cold", transition="crossfade"
            )
        captured.clear()
        body_end = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "empty-ending-1",
            "kind": "chat", "text": "",
        }))["data"]
        assert body_end["decision"]["status"] == "unmatched", body_end["decision"]
        assert body_end["decision"]["clips"] == []
        assert [f for f in captured if f["kind"] == "video_play"] == []


def test_overlay_product_gated_by_obs_pipe_streaming(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    overlay_calls: list[str] = []

    def _fake_set_product_info_text(text: str) -> ObsReceipt:
        overlay_calls.append(text)
        return ObsReceipt(accepted=True, detail="ok")

    monkeypatch.setattr(
        "broadcast_director.api.set_product_info_text", _fake_set_product_info_text
    )
    with S.open_configured_bundle_client(tmp_path, monkeypatch) as (state, _versions, client):
        # 1) obs_pipe_state != OBS_STREAMING（默认 OBS_OFF）：阻断直连 OBS，返回 obs_pipe_off
        assert state.playout_executor.is_obs_streaming() is False
        body_off = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "overlay-off-1",
            "kind": "chat", "intent": "price", "text": "price",
            "product_id": "p001",
        }))["data"]
        assert body_off["decision"]["overlay"] == {
            "attempted": False, "accepted": False, "reason": "obs_pipe_off",
        }
        assert overlay_calls == []

        # 2) 进入 OBS_STREAMING 后放行并调用 set_product_info_text
        ok, _ = state.playout_executor.try_begin_obs_sync()
        assert ok is True
        state.playout_executor.commit_obs_streaming()
        assert state.playout_executor.is_obs_streaming() is True

        body_on = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "overlay-on-1",
            "kind": "chat", "intent": "price", "text": "price",
            "product_id": "p001",
        }))["data"]
        assert body_on["decision"]["overlay"]["attempted"] is True
        assert body_on["decision"]["overlay"]["accepted"] is True
        assert len(overlay_calls) == 1


def test_cold_start_auto_initializes_scene_controller_from_default_scene(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()

    for case_name, active_payload in [
        ("missing_active", None),
        ("stale_active", {"bundle_version": "v-stale-not-on-disk"}),
    ]:
        case_dir = tmp_path / case_name
        config_dir = case_dir / "config"
        bundles_dir = case_dir / "bundles"
        config_dir.mkdir(parents=True)
        bundles_dir.mkdir(parents=True)

        version = "v-cold-init-1"
        bundle_dir = bundles_dir / version
        clips_dir = bundle_dir / "clips"
        clips_dir.mkdir(parents=True)
        for fname in ("opening.mp4", "main.mp4", "ending.mp4", "music.mp4"):
            (clips_dir / fname).write_bytes(b"fake-media-bytes")

        manifest = {
            "schema_version": "2.0.0",
            "bundle_version": version,
            "bundle_group": "默认节目",
            "bundle_group_code": "default_prog",
            "keywords": ["默认"],
            "interruptible": True,
            "clips": [
                {"clip_id": f"{version}-opening", "clip_type": "opening",
                 "duration_ms": 1000, "media": "clips/opening.mp4"},
                {"clip_id": f"{version}-main", "clip_type": "main",
                 "duration_ms": 5000, "media": "clips/main.mp4"},
                {"clip_id": f"{version}-ending", "clip_type": "ending",
                 "duration_ms": 1000, "media": "clips/ending.mp4"},
                {"clip_id": f"{version}-music", "clip_type": "music",
                 "duration_ms": 60000, "media": "clips/music.mp4"},
            ],
        }
        (bundle_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        (config_dir / "scenes.json").write_text(
            json.dumps({
                "default_scene": "talent",
                "scenes": [
                    {
                        "key": "talent",
                        "label": "才艺",
                        "bundle_groups": [
                            {"name": "默认节目", "bundle_version": version},
                        ],
                    }
                ],
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        policy = load_policy()
        policy.update({
            "db_path_b": str(case_dir / "b.db"),
            "bundles_dir": str(bundles_dir),
            "config_dir": str(config_dir),
        })
        state = BState(
            conn=db.setup("B", db_path=str(case_dir / "b.db")),
            policy=policy,
            bundles_dir=bundles_dir,
            gate=ComplianceGate(),
            indexes={},
            active=active_payload,
            env=runtime_env(),
        )
        with S.open_b_client(state) as (_app, _client):
            assert state.scene_controller is not None, case_name
            assert state.scene == "talent", case_name
            assert state.current_bundle_version == version, case_name
            assert state.scene_controller.get_current_bundle_version() == version
            snap = state.playout_executor.snapshot()
            assert snap.video is not None
            assert snap.video.clip_id == f"{version}-opening"
        state.conn.close()
