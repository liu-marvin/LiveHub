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


def test_register_stream_callback_replace_stale_cleans_old_room_webhooks(
    monkeypatch: Any,
) -> None:
    callback = "http://127.0.0.1:8766/api/dyhub/callback"
    other_url = "http://127.0.0.1:9999/other/hook"
    new_room = "899241918838"
    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    monkeypatch.setenv("DYHUB_CALLBACK_URL", callback)
    calls: list[tuple[str, str, dict[str, object] | None]] = []

    def fake(
        method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        calls.append((method, path, body))
        if method == "GET":
            return 200, {
                "webhooks": [
                    {"id": "wh_old_1", "url": callback, "roomId": ROOM},
                    {"id": "wh_third_party", "url": other_url, "roomId": ROOM},
                ],
            }
        return 200, {"ok": True}

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake)
    ok, reason = dyhub_bridge.register_stream_callback(new_room, replace_stale=True)
    assert ok is True and reason == "registered"
    # 先 POST 注册新房间，再 DELETE 同 callback URL 下旧房间的 webhook，不碰第三方 URL。
    assert [(m, p) for m, p, _ in calls] == [
        ("GET", "/api/webhooks"),
        ("POST", "/api/webhooks"),
        ("DELETE", "/api/webhooks/wh_old_1"),
    ]
    assert calls[1][2] is not None and calls[1][2]["roomId"] == new_room


def test_register_stream_callback_replace_stale_idempotent_and_failure_safe(
    monkeypatch: Any,
) -> None:
    callback = "http://127.0.0.1:8766/api/dyhub/callback"
    new_room = "899241918838"
    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    monkeypatch.setenv("DYHUB_CALLBACK_URL", callback)
    calls: list[tuple[str, str]] = []

    def fake_already(
        method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        calls.append((method, path))
        if method == "GET":
            return 200, {
                "webhooks": [
                    {"id": "wh_old", "url": callback, "roomId": ROOM},
                    {"id": "wh_new", "url": callback, "roomId": new_room},
                ],
            }
        return 200, {"ok": True}

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake_already)
    ok, reason = dyhub_bridge.register_stream_callback(new_room, replace_stale=True)
    assert ok is True and reason == "already registered"
    assert calls == [("GET", "/api/webhooks"), ("DELETE", "/api/webhooks/wh_old")]

    calls.clear()

    def fake_post_rejected(
        method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        calls.append((method, path))
        if method == "GET":
            return 200, {"webhooks": [{"id": "wh_old", "url": callback, "roomId": ROOM}]}
        return 200, {"ok": False, "error": "upstream rejected"}

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake_post_rejected)
    ok, reason = dyhub_bridge.register_stream_callback(new_room, replace_stale=True)
    assert ok is False and reason == "upstream rejected"
    # 新房间注册失败时绝不能删除旧 webhook。
    assert calls == [("GET", "/api/webhooks"), ("POST", "/api/webhooks")]


def test_request_json_omits_content_type_without_body(monkeypatch: Any) -> None:
    seen_headers: list[dict[str, str]] = []

    class _Resp:
        status = 200

        def read(self) -> bytes:
            return b'{"ok":true}'

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 3) -> _Resp:
        seen_headers.append({k.lower(): v for k, v in req.header_items()})
        return _Resp()

    monkeypatch.setattr(dyhub_bridge.urllib.request, "urlopen", fake_urlopen)
    dyhub_bridge._request_json("DELETE", "/api/webhooks/wh_1")
    dyhub_bridge._request_json("POST", "/api/webhooks", {"roomId": ROOM})
    assert "content-type" not in seen_headers[0]
    assert seen_headers[1].get("content-type") == "application/json"


def test_dyhub_register_endpoint_switches_room_and_validates_input(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_register(room: str, *, replace_stale: bool = False) -> tuple[bool, str]:
        calls.append((room, replace_stale))
        return True, "registered"

    monkeypatch.setattr(dyhub_bridge, "register_stream_callback", fake_register)
    state = _state(tmp_path)
    with S.open_b_client(state) as (_app, client):
        ok_res = S.assert_ok(client.post(
            "/api/dyhub/register", json={"room_id": "899241918838"},
        ))["data"]
        assert ok_res == {
            "registered": True,
            "reason": "registered",
            "room_id": "899241918838",
        }
        assert calls == [("899241918838", True)]

        for bad_room in ("", "abc", "123456789012345678901234567890123"):
            bad = client.post("/api/dyhub/register", json={"room_id": bad_room})
            assert bad.json()["code"] == 422


def test_console_shell_forwards_dyhub_register_to_b_and_replaces_stale(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """端到端：Console shell -> B-core /api/dyhub/register -> DyHub webhook 切换并清理旧房间。"""
    from urllib.parse import parse_qsl, urlsplit

    from fastapi.testclient import TestClient

    from console import proxy
    from console.shell import create_app as create_console_app

    callback = "http://127.0.0.1:8766/api/dyhub/callback"
    new_room = "899241918838"
    monkeypatch.setenv("DYHUB_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("DYHUB_CALLBACK_SECRET", SECRET)
    monkeypatch.setenv("DYHUB_CALLBACK_URL", callback)

    dyhub_calls: list[tuple[str, str, dict[str, object] | None]] = []

    def fake_dyhub(
        method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        dyhub_calls.append((method, path, body))
        if method == "GET":
            return 200, {"webhooks": [{"id": "wh_env_default", "url": callback, "roomId": ROOM}]}
        return 200, {"ok": True}

    monkeypatch.setattr(dyhub_bridge, "_request_json", fake_dyhub)
    state = _state(tmp_path)
    with S.open_b_client(state) as (_b_app, b_client):
        def bridge(method: str, url: str, *, params: Any, data: Any, headers: Any,
                   connect_s: float, read_s: float) -> proxy.RawResponse:
            parts = urlsplit(url)
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            query.update(params or {})
            resp = b_client.request(
                method, parts.path, params=query or None, content=data,
                headers={k: v for k, v in (headers or {}).items() if k.lower() != "host"},
            )
            return proxy.RawResponse(
                resp.status_code, resp.content,
                {"content-type": resp.headers.get("content-type", "application/json")},
            )

        shell = TestClient(create_console_app(
            policy=state.policy,
            transport=bridge,
            bases={"A": "http://a.invalid", "B": "http://b.invalid"},
        ))
        data = S.assert_ok(shell.post(
            "/api/dyhub/register", json={"room_id": new_room},
        ))["data"]
        assert data == {
            "registered": True,
            "reason": "registered",
            "room_id": new_room,
        }
    assert [(m, p) for m, p, _ in dyhub_calls] == [
        ("GET", "/api/webhooks"),
        ("POST", "/api/webhooks"),
        ("DELETE", "/api/webhooks/wh_env_default"),
    ]
    assert dyhub_calls[1][2] is not None and dyhub_calls[1][2]["roomId"] == new_room
