"""DyHub Webhook 回调桥接与事件调度闭环测试。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import infra.db as db
from broadcast_director import dyhub_bridge
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from shared_core.policy_config import load_policy
from tests import ab_support as S

SECRET = "test-dyhub-secret"
ROOM = "243662118740"


def _sign(body: bytes) -> dict[str, str]:
    return {"X-DyHub-Signature": "sha256=" + hmac.new(
        SECRET.encode("utf-8"), body, hashlib.sha256,
    ).hexdigest()}


def _state(tmp_path: Path) -> BState:
    policy = load_policy()
    policy.update({
        "db_path_b": str(tmp_path / "b.db"),
        "bundles_dir": str(tmp_path / "bundles"),
    })
    indexes = {
        "by_intent": {"price": ["c1"], "welcome": ["c2"]},
        "by_role": {"ack": ["c1", "c2"]},
        "by_topic": {"topic": ["c1", "c2"]},
        "by_intent_role": {
            ("price", "ack"): ["c1"], ("welcome", "ack"): ["c2"],
        },
        "by_clip_id": {"c1": {"clip_id": "c1"}, "c2": {"clip_id": "c2"}},
    }
    return BState(
        conn=db.setup("B", db_path=str(tmp_path / "b.db")),
        policy=policy,
        bundles_dir=tmp_path / "bundles",
        gate=ComplianceGate(),
        indexes=indexes,
        active={"bundle_version": "v-test"},
    )


def _chat(event_id: str = "dyhub-chat-1") -> dict[str, Any]:
    return {
        "id": event_id, "roomId": ROOM, "platform": "douyin", "type": "chat",
        "ts": 1764567890123, "receivedAt": 1764567890200,
        "user": {"id": "u1", "nickname": "测试用户", "payLevel": 21},
        "rawMethod": "WebcastChatMessage",
        "data": {"content": "这个多少钱", "parts": []},
    }


def test_signature_and_payload_guards() -> None:
    body = json.dumps(_chat()).encode("utf-8")
    assert dyhub_bridge.verify_signature(body, _sign(body)["X-DyHub-Signature"], SECRET)
    assert not dyhub_bridge.verify_signature(body, "sha256=bad", SECRET)
    assert not dyhub_bridge.verify_signature(body, _sign(body)["X-DyHub-Signature"], "")
    assert dyhub_bridge.parse_payload(b"not-json") is None
    assert dyhub_bridge.parse_payload(b"[]") is None


def test_event_field_mapping_and_mirror_detection() -> None:
    fields = dyhub_bridge.to_event_fields(_chat())
    assert fields is not None
    assert fields["source"] == "dyhub"
    assert fields["upstream_event_id"] == "dyhub-chat-1"
    assert fields["kind"] == "chat" and fields["text"] == "这个多少钱"
    assert fields["room_id"] == ROOM and fields["occurred_at_ms"] == 1764567890123

    gift = _chat("dyhub-gift-1")
    gift.update({
        "type": "gift",
        "data": {"giftName": "火箭", "repeatCount": 2, "diamondCount": 1000},
    })
    gift_fields = dyhub_bridge.to_event_fields(gift)
    assert gift_fields is not None and gift_fields["text"] == "火箭x2"
    assert dyhub_bridge.to_event_fields({**gift, "type": "roomStatus"}) is None
    assert dyhub_bridge.to_event_fields({**gift, "id": ""}) is None
    assert dyhub_bridge.is_mirror({**gift, "platform": "livehub"}) is True
    assert dyhub_bridge.is_mirror({**gift, "rawMethod": "livehub.mirror"}) is True
    assert dyhub_bridge.is_mirror(gift) is False


def test_callback_drives_dispatch_and_is_idempotent(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    state = _state(tmp_path)
    body = json.dumps(_chat()).encode("utf-8")
    with S.open_b_client(state) as (_app, client):
        with client.websocket_connect("/ws") as ws:
            assert json.loads(ws.receive_text())["kind"] == "status"
            first = S.assert_ok(client.post(
                "/api/dyhub/callback", content=body,
                headers={**_sign(body), "Content-Type": "application/json"},
            ))["data"]
            assert first["decision"]["played"] == 1
            assert json.loads(ws.receive_text())["data"]["event_id"] == "dyhub-chat-1"

            replay = S.assert_ok(client.post(
                "/api/dyhub/callback", content=body,
                headers={**_sign(body), "Content-Type": "application/json"},
            ))["data"]
            assert replay["replay"] is True

            bad = client.post(
                "/api/dyhub/callback", content=body,
                headers={"X-DyHub-Signature": "sha256=bad", "Content-Type": "application/json"},
            )
            assert bad.json()["code"] == 422

            mirror = json.dumps({
                **_chat("dyhub-mirror-1"),
                "platform": "livehub", "rawMethod": "livehub.mirror",
            }).encode("utf-8")
            skipped = S.assert_ok(client.post(
                "/api/dyhub/callback", content=mirror,
                headers={**_sign(mirror), "Content-Type": "application/json"},
            ))["data"]
            assert skipped["accepted"] is False and skipped["mirror"] is True
    assert S.count(state.conn, "play_event") == 1


def test_register_stream_callback_is_idempotent(monkeypatch: Any) -> None:
    callback = "http://127.0.0.1:8766/api/dyhub/callback"
    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    monkeypatch.setenv("DYHUB_CALLBACK_URL", callback)
    calls: list[tuple[str, str, dict[str, object] | None]] = []

    def fake(method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        calls.append((method, path, body))
        if method == "GET":
            return 200, {"webhooks": [{"url": callback, "roomId": ROOM}]}
        return 200, {"ok": True}

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake)
    ok, reason = dyhub_bridge.register_stream_callback(ROOM)
    assert ok is True and reason == "already registered"
    assert [call[0] for call in calls] == ["GET"]

    calls.clear()

    def fake_missing(method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        calls.append((method, path, body))
        return (200, {"webhooks": []}) if method == "GET" else (200, {"ok": True})

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake_missing)
    ok, reason = dyhub_bridge.register_stream_callback(ROOM)
    assert ok is True and reason == "registered"
    assert [call[0] for call in calls] == ["GET", "POST"]
    assert calls[1][2] is not None and calls[1][2]["roomId"] == ROOM


def test_stream_play_links_roomid_to_dyhub(tmp_path: Path, monkeypatch: Any) -> None:
    rooms: list[str] = []
    monkeypatch.setattr(
        "broadcast_director.dyhub_bridge.register_stream_callback",
        lambda room: (rooms.append(room), (True, "registered"))[1],
    )
    monkeypatch.setattr(
        "broadcast_director.api.streamer.play",
        lambda *args, **kwargs: {"accepted": True, "clip_id": "c1"},
    )
    state = _state(tmp_path)
    with S.open_b_client(state) as (_app, client):
        out = S.assert_ok(client.post("/api/stream/play", json={
            "clip_id": "c1", "room_id": ROOM, "request_id": "stream-dyhub-1",
        }))["data"]
    assert rooms == [ROOM]
    assert out["dyhub"] == {"registered": True, "reason": "registered"}


def test_startup_registration_retries_until_dyhub_ready(monkeypatch: Any) -> None:
    from broadcast_director import api as b_api

    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    monkeypatch.setenv("DYHUB_ROOM_ID", ROOM)
    results = [(False, "dyhub unreachable"), (True, "registered")]
    calls: list[str] = []

    def fake_register(room: str) -> tuple[bool, str]:
        calls.append(room)
        return results.pop(0)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(dyhub_bridge, "register_stream_callback", fake_register)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    asyncio.run(b_api._ensure_dyhub_webhook())
    assert calls == ["", ""]


def test_callback_disabled_by_default(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("DYHUB_INTEGRATION_ENABLED", raising=False)
    state = _state(tmp_path)
    body = json.dumps(_chat()).encode("utf-8")
    with S.open_b_client(state) as (_app, client):
        res = client.post(
            "/api/dyhub/callback", content=body,
            headers={**_sign(body), "Content-Type": "application/json"},
        )
        assert res.json()["code"] == 503
