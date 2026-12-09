"""Console single-shell contract: longest-prefix routing, VERBATIM upstream
passthrough (never swallow an error), 503 on unreachable, retry policy,
local audit/alerts face, debug LIVE 404, shell-local mp4 preview (Range 206,
zero upstream calls), and a shell -> fake transport -> B app bridge (all
in-process, no socket).
"""
from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlsplit

from fastapi.testclient import TestClient

from console import local_api, proxy
from console.routes import RouteTable, resolve_route
from tests import ab_support as S

CONSOLE_EVENT = {"kind": "comment", "source": "console",
                 "text": "qa event", "event_id": "qa-shell-event"}
CONSOLE_ESTOP = {"reason": "console top-bar emergency stop", "source": "console",
                 "operator": "operator", "request_id": "qa-shell-estop"}
CONSOLE_RECOVER = {"request_id": "qa-shell-recover"}
LEGACY_IDENTITY = {"request_id": "qa-shell-legacy", "actor": "alice",
                   "actor_role": "operator", "actor_source": "console",
                   "reason": "qa shell bridge"}


class FakeTransport:
    """Injected transport: records every call, never opens a socket."""

    def __init__(self, responses: list | None = None, error: BaseException | None = None):
        self.calls: list[dict] = []
        self._responses = list(responses or [])
        self._error = error

    def __call__(self, method, url, *, params, data, headers, connect_s, read_s):
        self.calls.append({"method": method, "url": url,
                           "params": dict(params or {}), "data": data})
        if self._error is not None:
            raise self._error
        if self._responses:
            item = self._responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return proxy.RawResponse(
            200,
            b'{"code":0,"message":"ok","data":{"ok":true},"trace_id":"t","ts":"2026-01-01T00:00:00Z"}',
            {"content-type": "application/json"},
        )


class BridgeTransport:
    """Wire the shell to the B TestClient in-process (no uvicorn, no network)."""

    def __init__(self, b_client: TestClient):
        self.b_client = b_client
        self.calls: list[tuple] = []

    def __call__(self, method, url, *, params, data, headers, connect_s, read_s):
        self.calls.append((method, url, data))
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.update(params or {})
        resp = self.b_client.request(
            method, parts.path, params=query or None, content=data,
            headers={k: v for k, v in (headers or {}).items() if k.lower() != "host"})
        return proxy.RawResponse(
            resp.status_code, resp.content,
            {"content-type": resp.headers.get("content-type", "application/json")})


def _shell(ab_env: S.AbEnv, tx) -> TestClient:
    return TestClient(S.make_console_app(ab_env, transport=tx))


# --------------------------------------------------------------------------
# 1) resolve_route: longest prefix wins, never registration order
# --------------------------------------------------------------------------

def test_resolve_route_longest_prefix_key_cases() -> None:
    cases = [
        ("/api/bundle/import", {}, "B"),
        ("/api/bundle/rollback", {}, "B"),
        ("/api/bundle", {}, "A"),
        ("/api/status", {"profile": "B"}, "B"),
        ("/api/status", {"profile": "A"}, "A"),
        ("/api/status", {}, "A"),
        ("/api/audit", {}, "local"),
        ("/api/alerts", {}, "local"),
        ("/api/batch", {}, "A"),
        ("/api/emergency_stop", {}, "B"),
        ("/api/recover", {}, "B"),
        ("/api/event", {}, "B"),
        ("/api/dyhub/register", {}, "B"),
        ("/api/dyhub/callback", {}, "local"),
        ("/api/no-such-endpoint", {}, "local"),
    ]
    for path, query, target in cases:
        route = resolve_route(path, query)
        assert route.target == target, (path, query, route)
        assert route.upstream_path == path
    # import/rollback must NOT be swallowed by the shorter /api/bundle rule.
    assert len("/api/bundle/import") > len("/api/bundle")
    assert len(resolve_route("/api/bundle/import", {}).upstream_path) == len("/api/bundle/import")
    # Pure function: same input -> same output; rules sorted by -len(prefix).
    assert resolve_route("/api/bundle/import", {}) == resolve_route("/api/bundle/import", {})
    lengths = [len(r.prefix) for r in RouteTable().rules]
    assert lengths == sorted(lengths, reverse=True)
    # Unknown path falls back to local with a zero timeout (shell -> 404).
    assert resolve_route("/api/no-such-endpoint", {}).timeout_s == 0.0


# --------------------------------------------------------------------------
# 2) Verbatim passthrough / 503 / retry policy
# --------------------------------------------------------------------------

def test_upstream_200_with_code_422_is_passed_through_verbatim(ab_env: S.AbEnv) -> None:
    """HTTP 200 + code=422 must stay code=422 through the shell (no swallow)."""
    upstream = json.dumps(
        {"code": 422, "message": "upstream business failure", "data": None,
         "trace_id": "upstream-trace", "ts": "2026-01-01T00:00:00Z"},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tx = FakeTransport(responses=[proxy.RawResponse(
        200, upstream, {"content-type": "application/json"})])
    resp = _shell(ab_env, tx).post("/api/event", json={
        "source": "console", "event_id": "e-1"})
    assert resp.status_code == 200
    assert resp.content == upstream, "shell must not re-serialise the upstream body"
    body = S.assert_envelope(resp.json())
    assert body["code"] == 422 and body["trace_id"] == "upstream-trace"
    assert body["message"] == "upstream business failure"
    assert len(tx.calls) == 1


def test_upstream_unreachable_returns_503_envelope(ab_env: S.AbEnv) -> None:
    tx = FakeTransport(error=OSError("injected connection refused"))
    resp = _shell(ab_env, tx).post("/api/event", json={
        "source": "console", "event_id": "e-2"})
    body = S.assert_err(resp, 503, 503)
    assert "unreachable" in body["message"] or "timeout" in body["message"]


def test_writes_never_retry_readonly_get_retries_once(ab_env: S.AbEnv) -> None:
    # POST is a write: allow_retry is False on /api/event -> exactly ONE call.
    tx = FakeTransport(error=OSError("down"))
    S.assert_err(_shell(ab_env, tx).post("/api/event", json={
        "source": "console", "event_id": "e-3"}), 503, 503)
    assert len(tx.calls) == 1, "a POST retry would inflate B-side REQ/BND hit_count"

    # GET /api/status is read-only + allow_retry=True -> 1 + 1 attempts.
    tx2 = FakeTransport(error=OSError("down"))
    S.assert_err(_shell(ab_env, tx2).get("/api/status?profile=A"), 503, 503)
    assert len(tx2.calls) == 2

    # First attempt fails, the single retry succeeds -> upstream body is returned.
    good = proxy.RawResponse(
        200, b'{"code":0,"message":"ok","data":{"p":1},"trace_id":"t","ts":"x"}',
        {"content-type": "application/json"})
    tx3 = FakeTransport(responses=[OSError("transient"), good])
    resp = _shell(ab_env, tx3).get("/api/status?profile=B")
    assert resp.status_code == 200 and resp.json()["code"] == 0
    assert resp.json()["data"] == {"p": 1}
    assert len(tx3.calls) == 2


# --------------------------------------------------------------------------
# 3) Local read-only face: audit (audit_id time truth) / alerts (M library)
# --------------------------------------------------------------------------

def test_audit_orders_by_audit_id_not_occurred_at_and_env_filter(ab_env: S.AbEnv) -> None:
    # occurred_at deliberately runs COUNTER to audit_id: it must NOT be a sort key.
    for eid, occurred in (("a", 3000), ("b", 1000), ("c", 2000)):
        S.write_audit_row(ab_env.conn_b, event_id=f"qa-audit-{eid}", occurred=occurred)
    client = TestClient(S.make_console_app(ab_env))
    body = S.assert_ok(client.get("/api/audit"))["data"]
    assert body["order_by"] == "audit_id ASC"
    assert [r["audit_id"] for r in body["items"]] == sorted(
        r["audit_id"] for r in body["items"])
    assert [r["occurred_at"] for r in body["items"]] == [3000, 1000, 2000]
    assert body["total"] == 3
    assert "audit_id is the time truth" in body["note"]

    # /api/audit?env= is a READ-ONLY filter, the single path-aware exemption.
    all_dry = S.assert_ok(client.get("/api/audit?env=DRY_RUN"))["data"]
    assert all_dry["total"] == 3
    live = S.assert_ok(client.get("/api/audit?env=LIVE"))["data"]
    assert live["total"] == 0 and live["items"] == []
    # The exemption covers ONLY env on the audit path.
    S.assert_err(client.get("/api/audit?env=LIVE&provider_mode=real"), 422, 422)
    # Any other endpoint with env/provider_mode in query or body is a 422.
    S.assert_err(client.get("/api/status?profile=B&env=LIVE"), 422, 422)
    S.assert_err(client.post("/api/event", json={
        "source": "console", "event_id": "e", "env": "LIVE"}), 422, 422)
    S.assert_err(client.get("/api/audit?cursor=abc"), 422, 422)

    page = S.assert_ok(client.get("/api/audit?limit=1"))["data"]
    assert len(page["items"]) == 1 and page["next_cursor"] is not None
    assert "detail_json" not in page["items"][0]


def test_alerts_reads_m_library_only_and_is_redacted(ab_env: S.AbEnv) -> None:
    assert S.count(ab_env.conn_b, "sqlite_master",
                   "WHERE type='table' AND name='alert_event'") == 0
    assert S.count(ab_env.conn_m, "sqlite_master",
                   "WHERE type='table' AND name='alert_event'") == 1
    ab_env.conn_m.execute(
        "INSERT INTO alert_event"
        "(event_type,severity,channel,room_id,trace_id,detail_json,delivered,"
        " occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        ("no_signal", "critical", "webhook", "default", "tr-1",
         json.dumps({"secret": "MUST-NOT-LEAK"}), 0, 1000, 1000))
    client = TestClient(S.make_console_app(ab_env))
    body = S.assert_ok(client.get("/api/alerts"))["data"]
    assert body["total"] == 1 and len(body["items"]) == 1
    item = body["items"][0]
    assert "detail_json" not in item, "detail_json must be withheld"
    assert "MUST-NOT-LEAK" not in json.dumps(item)
    assert "silent" in body["delivery"] or "never delivered" in body["delivery"]
    assert item["delivered"] == 0
    assert S.assert_ok(client.get("/api/alerts?severity=critical"))["data"]["total"] == 1
    assert S.assert_ok(client.get("/api/alerts?severity=info"))["data"]["total"] == 0

    # Point db_path_m at the B library: no alert_event table -> 503, never a
    # code=0 "degraded ok" and never a silent fallback to another library.
    from console.shell import create_app
    bad = create_app(
        policy={**ab_env.policy, "db_path_m": str(ab_env.db_path_b)},
        transport=FakeTransport(),
        bases={"A": "http://a.invalid", "B": "http://b.invalid"})
    S.assert_err(TestClient(bad).get("/api/alerts"), 503, 503)


def test_debug_endpoints_disabled_in_live(ab_env: S.AbEnv, monkeypatch) -> None:
    monkeypatch.setattr(local_api, "_server_env", lambda: "LIVE")
    client = TestClient(S.make_console_app(ab_env))
    for path in ("/api/debug/active-bundle", "/api/debug/ratelimit"):
        err = S.assert_err(client.get(path), 404, 404)
        assert "disabled in LIVE" in err["message"]


def test_preview_lists_real_clips_and_streams_range_with_zero_upstream_calls(
    ab_env: S.AbEnv,
) -> None:
    """D-B6 superseded: /api/preview is now a shell-LOCAL media face.

    It lists the ACTIVE bundle's real mp4 clips and streams them with HTTP
    Range 206, yet NEVER calls A/B (zero-upstream invariant preserved).
    """
    tx = FakeTransport()
    client = _shell(ab_env, tx)

    listing = S.assert_ok(client.get("/api/preview/clips"))["data"]
    assert listing["carrier"] == "local_mp4"
    assert listing["live_stream"] is False
    assert listing["range_supported"] is True
    assert listing["clip_count"] == len(listing["clips"]) >= 1
    playable = [c for c in listing["clips"] if c["available"] and c["url"]]
    assert playable, "ACTIVE bundle must expose at least one real playable mp4"
    cid = playable[0]["clip_id"]
    assert playable[0]["bytes"] > 0
    assert playable[0]["url"].startswith("/api/preview/")

    # Full GET of the real mp4: 200, correct media type, byte length matches.
    full = client.get(f"/api/preview/{cid}")
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("video/mp4")
    assert full.headers["accept-ranges"] == "bytes"
    assert int(full.headers["content-length"]) == playable[0]["bytes"]
    assert len(full.content) == playable[0]["bytes"]

    # Range 206 for <video> seeking.
    partial = client.get(f"/api/preview/{cid}", headers={"Range": "bytes=0-99"})
    assert partial.status_code == 206
    assert partial.headers["content-range"].startswith("bytes 0-99/")
    assert len(partial.content) == 100
    assert partial.content == full.content[:100]

    # Unsatisfiable / malformed Range -> 416 with Content-Range: bytes */size.
    bad = client.get(f"/api/preview/{cid}", headers={"Range": "bytes=99999999-"})
    assert bad.status_code == 416
    assert bad.headers["content-range"] == f"bytes */{playable[0]['bytes']}"
    S.assert_err(bad, 416, 416)

    # HEAD carries no body but reports the full entity length.
    head = client.head(f"/api/preview/{cid}")
    assert head.status_code == 200 and head.content == b""
    assert int(head.headers["content-length"]) == playable[0]["bytes"]

    # Unknown clip / traversal / nested path -> 404; POST -> 405.
    S.assert_err(client.get("/api/preview/no-such-clip"), 404, 404)
    S.assert_err(client.get("/api/preview/a/b"), 404, 404)
    S.assert_err(client.get("/api/preview/..%2fetc%2fpasswd"), 404, 404)
    S.assert_err(client.post(f"/api/preview/{cid}", json={"x": 1}), 405, 405)

    assert tx.calls == [], "preview must never touch an upstream"


def test_requests_not_installed_uses_urllib_fallback(monkeypatch) -> None:
    # Environment-independent: force find_spec to report requests as absent
    # rather than assuming it is not installed in the current venv.
    import importlib.util
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name: str, *args: object, **kwargs: object) -> object:
        if name == "requests":
            return None
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setattr(proxy, "_DEFAULT_TRANSPORT", None)
    assert isinstance(proxy.default_transport(), proxy.UrllibTransport)


# --------------------------------------------------------------------------
# 4) Shell -> fake transport -> B app bridge
# --------------------------------------------------------------------------

def test_shell_forwards_console_payload_byte_for_byte(ab_env: S.AbEnv) -> None:
    """The shell must not invent, drop or rewrite console's real payload."""
    tx = FakeTransport()
    client = _shell(ab_env, tx)
    for path, payload in (("/api/event", CONSOLE_EVENT),
                          ("/api/emergency_stop", CONSOLE_ESTOP),
                          ("/api/recover", CONSOLE_RECOVER)):
        client.post(path, json=payload)
    assert len(tx.calls) == 3
    for call, (_path, payload) in zip(
            tx.calls, (("/api/event", CONSOLE_EVENT),
                       ("/api/emergency_stop", CONSOLE_ESTOP),
                       ("/api/recover", CONSOLE_RECOVER)), strict=True):
        assert json.loads(call["data"]) == payload
        assert "env" not in json.loads(call["data"])
        assert "provider_mode" not in json.loads(call["data"])


def test_shell_to_b_app_bridge_is_verbatim(b_client, ab_env: S.AbEnv) -> None:
    """In-process shell -> BridgeTransport -> real B app. A read-only endpoint
    is compared field-for-field; write intents are really accepted by B; an
    upstream error envelope is never swallowed by the shell.
    """
    _b_app, b = b_client
    bridge = BridgeTransport(b)
    shell = TestClient(S.make_console_app(ab_env, transport=bridge))
    S.assert_ok(shell.get("/health"))   # liveness is shell-local, zero upstream

    direct = b.get("/api/status?profile=B")
    via_shell = shell.get("/api/status?profile=B")
    assert via_shell.status_code == direct.status_code == 200
    assert via_shell.json()["code"] == direct.json()["code"] == 0
    assert via_shell.json()["message"] == direct.json()["message"]
    assert via_shell.json()["data"] == direct.json()["data"]

    # Distinct idem ids for each write: no replay side effects mask the bridge.
    ev = S.assert_ok(shell.post("/api/event", json={
        "source": "console", "event_id": "bridge-e1"}))
    assert ev["data"]["decision"]["played"] == 1
    es = S.assert_ok(shell.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    assert es["data"]["state"] == "SAFE"
    rc = S.assert_ok(shell.post("/api/recover", json={
        **LEGACY_IDENTITY, "request_id": "qa-shell-legacy-rec"}))
    assert rc["data"]["state"] == "AI_LIVE"

    # An upstream error envelope (HTTP 400 + code=400) is NOT swallowed.
    err = shell.post("/api/event", json={"event_id": "no-source"})
    S.assert_err(err, 400, 400)
    assert len(bridge.calls) >= 4
