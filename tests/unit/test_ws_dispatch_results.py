"""调度结果回传链路的回归测试。

覆盖此前「所有事件停在待调度」的两个静默断点：
裸 uvicorn 缺 WS 协议库时 /ready 仍报 200，以及 12 次/分切换预算
拒绝后既不发 play 帧也不写审计。
"""
from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, WebSocket

import infra.db as db
from broadcast_director import api as b_api
from broadcast_director import scheduler
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from shared_core.policy_config import load_policy
from tests import ab_support as S


def _state(tmp_path: Path) -> BState:
    """与 test_b_playback_dispatch 相同的轻量 B 状态：不依赖真实 A 侧后端。"""
    policy = load_policy()
    db_path = tmp_path / "b.db"
    policy.update({"db_path_b": str(db_path), "bundles_dir": str(tmp_path / "bundles")})
    indexes: dict[str, Any] = {
        "by_intent": {"price": ["c1"], "welcome": ["c2"]},
        "by_role": {"ack": ["c1", "c2"]},
        "by_topic": {"topic": ["c1", "c2"]},
        "by_intent_role": {("price", "ack"): ["c1"], ("welcome", "ack"): ["c2"]},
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


def test_ready_rejects_missing_ws_protocol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _state(tmp_path)
    with S.open_b_client(state) as (_app, client):
        S.assert_ok(client.get("/ready"))
        monkeypatch.setattr(b_api, "ws_protocol_available", lambda: False)
        err = S.assert_err(client.get("/ready"), 503, 503)
    assert "websocket protocol library" in err["message"]


def test_throttled_switch_writes_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _state(tmp_path)
    monkeypatch.setattr(
        scheduler, "switch",
        lambda prepared, mode: scheduler.DispatchReceipt(
            accepted=False,
            detail="switch rate cap (12/min) reached; switch dropped"),
    )
    with S.open_b_client(state) as (_app, client):
        body = S.assert_ok(client.post("/api/event", json={
            "source": "dyhub", "upstream_event_id": "throttle-1",
            "kind": "chat", "text": "测试", "user": "alice",
        }))["data"]
        assert body["decision"]["played"] == 0
    row = state.conn.execute(
        "SELECT event_id, action, reason FROM audit_event WHERE action='clip_throttled'",
    ).fetchone()
    assert row is not None
    assert row["event_id"] == "throttled-dyhub-throttle-1"
    assert "12/min" in str(row["reason"])


def test_uvicorn_ws_upgrade_really_works() -> None:
    """TestClient 走 ASGI 内存传输，绕过了真实协议升级；这里必须真握手。"""
    sync_client = pytest.importorskip("websockets.sync.client")
    app = FastAPI()

    @app.websocket("/ws")
    async def probe(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text('{"kind":"status"}')

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", ws="auto"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "uvicorn did not start"
        with sync_client.connect(
            f"ws://127.0.0.1:{port}/ws", open_timeout=3,
        ) as ws:
            assert json.loads(ws.recv(timeout=3))["kind"] == "status"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
