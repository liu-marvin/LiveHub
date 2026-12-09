"""B-core WS /ws: real play/status/alert push (DyHub 8757 untouched)."""
from __future__ import annotations

import json

from tests import ab_support as S


def test_ws_endpoint_is_on_b_core_only(b_client) -> None:
    _app, client = b_client
    paths = {getattr(r, "path", "") for r in _app.routes}
    assert "/ws" in paths
    # B-core never serves the DyHub 8757 namespace.
    assert not any(str(p).startswith("/8757") for p in paths)


def test_ws_receives_status_on_connect(b_client) -> None:
    _app, client = b_client
    with client.websocket_connect("/ws") as ws:
        msg = json.loads(ws.receive_text())
    assert msg["kind"] == "status"
    assert "ready" in msg["data"] and isinstance(msg["ts"], int)


def test_ws_receives_play_after_event(b_client) -> None:
    _app, client = b_client
    with client.websocket_connect("/ws") as ws:
        first = json.loads(ws.receive_text())  # connect status
        assert first["kind"] == "status"
        body = S.assert_ok(client.post("/api/event", json={
            "source": "console", "upstream_event_id": "ws-play-1",
            "kind": "chat", "text": "测试", "user": "alice",
        }))
        assert body["code"] == 0
        assert body["data"]["decision"]["played"] > 0  # real selection; no OBS receipt involved
        msg = json.loads(ws.receive_text())
        while msg["kind"] == "status":
            msg = json.loads(ws.receive_text())
        assert msg["kind"] == "video_play" and msg["data"]["clip_id"]
