"""Console scene config routing, response header whitelist passthrough, and /ws proxy."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import websockets
from fastapi.testclient import TestClient

from console import proxy
from console.routes import resolve_route
from console.shell import create_app


def test_scene_config_route_resolution_and_patch_passthrough() -> None:
    cfg_route = resolve_route("/api/scene/talent/config", {})
    assert cfg_route.target == "B"
    assert cfg_route.allow_retry is False
    assert cfg_route.upstream_path == "/api/scene/talent/config"

    sw_route = resolve_route("/api/scene/switch", {})
    assert sw_route.target == "B"
    assert sw_route.allow_retry is False

    list_route = resolve_route("/api/scenes", {})
    assert list_route.target == "B"
    assert list_route.allow_retry is True

    captured: list[tuple[str, str, bytes | None]] = []

    def fake_tx(
        method: str,
        url: str,
        *,
        params: dict[str, str],
        data: bytes | None,
        headers: dict[str, str],
        connect_s: float,
        read_s: float,
    ) -> proxy.RawResponse:
        captured.append((method, url, data))
        return proxy.RawResponse(
            status_code=200,
            content=json.dumps({"code": 0, "data": {"ok": True}}).encode("utf-8"),
            headers={
                "content-type": "application/json",
                "x-request-id": "req-scene-1",
                "cache-control": "no-store",
            },
        )

    app = create_app(
        policy={},
        transport=fake_tx,
        bases={"A": "http://127.0.0.1:8767", "B": "http://127.0.0.1:8766"},
    )
    client = TestClient(app)
    resp = client.patch(
        "/api/scene/talent/config",
        json={"cold_scene_trigger_ms": 25000},
    )
    assert resp.status_code == 200
    assert resp.headers["x-request-id"] == "req-scene-1"
    assert resp.headers["cache-control"] == "no-store"
    assert captured == [
        (
            "PATCH",
            "http://127.0.0.1:8766/api/scene/talent/config",
            b'{"cold_scene_trigger_ms":25000}',
        )
    ]


def test_transports_passthrough_whitelisted_response_headers() -> None:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ok":
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("X-Request-Id", "rid-200")
                self.send_header("Cache-Control", "max-age=60")
                self.send_header("Content-Range", "bytes 0-1/2")
                self.send_header("X-Secret-Internal", "drop-me")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            else:
                self.send_response(422)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Request-Id", "rid-422")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Secret-Internal", "drop-me")
                self.end_headers()
                self.wfile.write(b'{"code":422,"message":"bad"}')

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for tx in (proxy.RequestsTransport(), proxy.UrllibTransport()):
            ok_resp = tx(
                "GET",
                f"http://127.0.0.1:{port}/ok",
                params={},
                data=None,
                headers={},
                connect_s=2.0,
                read_s=2.0,
            )
            assert ok_resp.status_code == 200
            assert ok_resp.headers["x-request-id"] == "rid-200"
            assert ok_resp.headers["cache-control"] == "max-age=60"
            assert ok_resp.headers["content-range"] == "bytes 0-1/2"
            assert "x-secret-internal" not in ok_resp.headers

            err_resp = tx(
                "GET",
                f"http://127.0.0.1:{port}/err",
                params={},
                data=None,
                headers={},
                connect_s=2.0,
                read_s=2.0,
            )
            assert err_resp.status_code == 422
            assert err_resp.headers["x-request-id"] == "rid-422"
            assert err_resp.headers["cache-control"] == "no-store"
            assert "x-secret-internal" not in err_resp.headers
    finally:
        server.shutdown()
        server.server_close()


def test_ws_bidirectional_proxy_with_fake_upstream() -> None:
    ready = threading.Event()
    port_box: list[int] = []
    stop_box: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
    received_on_upstream: list[str] = []

    async def _handler(ws) -> None:
        await ws.send(json.dumps({"kind": "status", "ready": True}))
        async for msg in ws:
            received_on_upstream.append(str(msg))
            await ws.send(f"echo:{msg}")

    def _run_upstream() -> None:
        async def _main() -> None:
            stop_ev = asyncio.Event()
            loop = asyncio.get_running_loop()
            stop_box.append((loop, stop_ev))
            async with websockets.serve(_handler, "127.0.0.1", 0) as srv:
                port = srv.sockets[0].getsockname()[1]
                port_box.append(port)
                ready.set()
                await stop_ev.wait()

        asyncio.run(_main())

    thread = threading.Thread(target=_run_upstream, daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    try:
        app = create_app(
            policy={},
            bases={"A": "http://127.0.0.1:8767", "B": f"http://127.0.0.1:{port_box[0]}"},
        )
        client = TestClient(app)
        with client.websocket_connect("/ws") as ws:
            first = json.loads(ws.receive_text())
            assert first == {"kind": "status", "ready": True}
            ws.send_text("ping-from-client")
            echo = ws.receive_text()
            assert echo == "echo:ping-from-client"
        assert received_on_upstream == ["ping-from-client"]
    finally:
        if stop_box:
            loop, stop_ev = stop_box[0]
            loop.call_soon_threadsafe(stop_ev.set)
        thread.join(timeout=3.0)
