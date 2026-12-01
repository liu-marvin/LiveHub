"""事件到切片的本地派发链路：未配置 OBS 也不得吞掉播放决策。"""
from __future__ import annotations

import json
from pathlib import Path

import infra.db as db
from broadcast_director import obs_client
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from shared_core.policy_config import load_policy
from tests import ab_support as S


def _state(tmp_path: Path) -> BState:
    policy = load_policy()
    db_path = tmp_path / "b.db"
    policy.update({
        "db_path_b": str(db_path),
        "bundles_dir": str(tmp_path / "bundles"),
    })
    indexes = {
        "by_intent": {"price": ["c1"], "welcome": ["c2"]},
        "by_role": {"ack": ["c1", "c2"]},
        "by_topic": {"topic": ["c1", "c2"]},
        "by_intent_role": {
            ("price", "ack"): ["c1"],
            ("welcome", "ack"): ["c2"],
        },
        "by_clip_id": {"c1": {"clip_id": "c1"}, "c2": {"clip_id": "c2"}},
    }
    return BState(
        conn=db.setup("B", db_path=str(db_path)),
        policy=policy,
        bundles_dir=tmp_path / "bundles",
        gate=ComplianceGate(),
        indexes=indexes,
        active={"bundle_version": "v-test"},
    )


def test_event_dispatch_and_ws_play_without_obs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    state = _state(tmp_path)
    with S.open_b_client(state) as (_app, client):
        with client.websocket_connect("/ws") as ws:
            assert json.loads(ws.receive_text())["kind"] == "status"
            for index, intent in enumerate(("price", "welcome"), start=1):
                body = S.assert_ok(client.post("/api/event", json={
                    "source": "console", "event_id": f"dispatch-{index}",
                    "kind": "chat", "intent": intent, "text": intent,
                }))["data"]
                assert body["decision"]["status"] == "accepted"
                assert body["decision"]["played"] == 1
                message = json.loads(ws.receive_text())
                assert message["kind"] == "play"
                assert message["data"]["clip_id"] == f"c{index}"
    assert S.count(state.conn, "play_event") == 2


def test_recover_without_obs_restores_state_and_records_issue(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    obs_client.reset_v5()
    state = _state(tmp_path)
    with S.open_b_client(state) as (_app, client):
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
