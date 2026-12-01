"""B-side API contract: unified envelope + error DOUBLE judgement, the six
/api/event red lines, request_id, server-written env/provider_mode, D-B15
BOTH identity shapes, /ready 503 semantics, /api/status?profile=B real counts.

All assertions describe the FROZEN final contract. Where the current api.py
has not yet landed D-B15 (console's real payload), the assertion deliberately
FAILS loudly instead of being weakened, skipped or marked xfail.
"""
from __future__ import annotations

import json

import pytest

from broadcast_director.envelope import envelope_err, envelope_ok
from tests import ab_support as S

LEGACY_IDENTITY = {
    "request_id": "qa-req-contract-1",
    "actor": "alice",
    "actor_role": "operator",
    "actor_source": "console",
    "reason": "qa contract brake",
}
# Byte-for-byte the payload console/pages/app.js actually submits (D-B15).
CONSOLE_EVENT = {"kind": "comment", "source": "console",
                 "text": "qa event", "event_id": "qa-event-contract"}
CONSOLE_ESTOP = {"reason": "console top-bar emergency stop", "source": "console",
                 "operator": "operator", "request_id": "qa-req-console-2"}
CONSOLE_RECOVER = {"request_id": "qa-req-console-3"}


def test_envelope_shape_and_error_double_judgement(b_client) -> None:
    """Success = HTTP 2xx AND code==0; the envelope has exactly 5 named fields."""
    _app, client = b_client
    ok = S.assert_ok(client.get("/health"))
    assert set(ok) == set(S.ENVELOPE_FIELDS), ok
    assert ok["message"] == "ok" and ok["data"]["status"] == "ok"

    err = S.assert_err(client.post("/api/event", json={"event_id": "x"}), 400, 400)
    assert err["data"] is None and "source" in err["message"]

    # Envelope helpers themselves agree with the HTTP mapping.
    assert envelope_ok({"a": 1}, "t")["code"] == 0
    wrap = envelope_err(422, "bad", "t")
    assert wrap.status_code == 422
    assert S.assert_envelope(json.loads(wrap.body))["code"] == 422

    # Unit-level proof that HTTP 2xx alone is NOT success (baseline 9.2):
    # an upstream 200 + code=422 must FAIL assert_ok, not be swallowed.
    class _FakeResp:
        status_code = 200
        text = '{"code":422}'

        def json(self):
            return {"code": 422, "message": "business failure", "data": None,
                    "trace_id": "t", "ts": "2026-01-01T00:00:00Z"}

    with pytest.raises(AssertionError):
        S.assert_ok(_FakeResp())


def test_event_red_line_1_client_env_provider_mode_is_422(b_client) -> None:
    _app, client = b_client
    for extra in ({"env": "LIVE"}, {"provider_mode": "real"},
                  {"env": "GRAY", "provider_mode": "real"}):
        S.assert_err(client.post("/api/event", json={
            "source": "console", "event_id": "e-1", **extra}), 422, 422)
        S.assert_err(client.post("/api/bundle/import", json=extra), 422, 422)
        S.assert_err(client.post("/api/emergency_stop", json={
            **LEGACY_IDENTITY, **extra}), 422, 422)


def test_event_red_line_2_source_required(b_client) -> None:
    _app, client = b_client
    for payload in ({"event_id": "e"}, {"source": "", "event_id": "e"},
                    {"source": "   ", "event_id": "e"}):
        body = S.assert_err(client.post("/api/event", json=payload), 400, 400)
        assert "source is required" in body["message"]


def test_event_red_line_3_dedup_id_required(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    for payload in ({"source": "console"},
                    {"source": "console", "event_id": "  ",
                     "upstream_event_id": "   "}):
        body = S.assert_err(client.post("/api/event", json=payload), 400, 400)
        assert "required" in body["message"]
    assert S.count(ab_env.conn_b, "broadcast_event") == 0
    assert S.count(ab_env.conn_b, "event_idem", "WHERE kind='EVT'") == 0


def test_event_red_line_4_ids_disagree_is_409(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    S.assert_err(client.post("/api/event", json={
        "source": "console", "event_id": "a", "upstream_event_id": "b"}), 409, 409)
    assert S.count(ab_env.conn_b, "broadcast_event") == 0
    # Equal ids are legal (both supplied, no disagreement).
    equal = S.assert_ok(client.post("/api/event", json={
        "source": "console", "event_id": "same", "upstream_event_id": "same"}))["data"]
    assert equal["dedup_id"] == "same"
    assert S.count(ab_env.conn_b, "broadcast_event") == 1


def test_event_red_line_5_no_server_side_uuid_fallback(b_client, ab_env: S.AbEnv) -> None:
    """Both ids empty -> 400 and ZERO rows. No invented uuid anywhere."""
    _app, client = b_client
    before = S.count(ab_env.conn_b, "broadcast_event")
    S.assert_err(client.post("/api/event", json={"source": "console"}), 400, 400)
    S.assert_err(client.post("/api/event", json={"source": "console", "text": "hello"}),
                 400, 400)
    assert S.count(ab_env.conn_b, "broadcast_event") == before == 0
    assert S.count(ab_env.conn_b, "event_idem", "WHERE kind='EVT'") == 0
    assert S.count(ab_env.conn_b, "play_event") == 0


def test_event_red_line_6_hundred_replays_one_decision(b_client, ab_env: S.AbEnv) -> None:
    """Same H(source|dedup_id): replay=True/duplicate=True, first decision is
    returned verbatim, no re-selection and no second play_event row.
    """
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    first = S.assert_ok(client.post("/api/event", json={
        "source": "console", "upstream_event_id": "up-99"}))["data"]
    assert first["replay"] is False and first["duplicate"] is False
    for i in range(100):
        again = S.assert_ok(client.post("/api/event", json={
            "source": "console", "upstream_event_id": "up-99",
            "text": f"variant-{i}"}))["data"]
        assert again["replay"] is True and again["duplicate"] is True
        assert again["decision"] == first["decision"], i
        assert again["dedup_id"] == first["dedup_id"]
    assert S.count(ab_env.conn_b, "play_event") == 1
    assert S.count(ab_env.conn_b, "broadcast_event") == 1
    # Different source + same dedup_id is a DIFFERENT idem key (source is scoped).
    other = S.assert_ok(client.post("/api/event", json={
        "source": "http", "upstream_event_id": "up-99"}))["data"]
    assert other["replay"] is False
    assert S.count(ab_env.conn_b, "broadcast_event") == 2


def test_request_id_and_identity_required_on_all_writes(b_client) -> None:
    _app, client = b_client
    for path in ("/api/emergency_stop", "/api/recover", "/api/bundle/rollback",
                 "/api/takeover"):
        S.assert_err(client.post(path, json={"reason": "no id"}), 400, 400)
        S.assert_err(client.post(path, json={"request_id": "   ", "reason": "blank"}),
                     400, 400)
        S.assert_err(client.post(path, json={"request_id": "r"}), 400, 400)
        S.assert_err(client.post(path, json={"request_id": "r", "actor": "alice"}),
                     400, 400)
        S.assert_err(client.post(path, json={
            "request_id": "r", "actor": "alice", "actor_role": "operator"}), 400, 400)
        # 'system' / 'unknown' identity placeholders must never be accepted.
        placeholder = S.assert_envelope(client.post(path, json={
            "request_id": "r", "actor": "alice", "actor_role": "operator",
            "actor_source": "system"}).json())
        assert placeholder["code"] != 0, "system/unknown 身份占位必须被拒绝"


def test_server_writes_env_and_provider_mode(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    imported = S.assert_ok(client.post("/api/bundle/import", json={}))["data"]
    assert imported["env"] == "GRAY"
    status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    assert status["env"] == "GRAY" and status["provider_mode"] == "real"
    assert "dry_run" not in status
    assert S.count(ab_env.conn_b, "audit_event", "WHERE env<>'GRAY'") == 0
    assert S.count(ab_env.conn_b, "audit_event", "WHERE env='LIVE'") == 0


def test_ready_503_semantics(ab_env: S.AbEnv) -> None:
    with S.open_b_client(ab_env.state) as (_app, client):
        ready = S.assert_ok(client.get("/ready"))
        assert ready["data"]["ready"] is True
        assert "upstream_probe" not in ready["data"]
        ab_env.state.ready = False
        err = S.assert_err(client.get("/ready"), 503, 503)
        assert "not ready" in err["message"]


def test_status_profile_b_counts_are_real_queries(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    S.assert_ok(client.post("/api/event", json={"source": "console", "event_id": "e-z"}))
    data = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    for key, table in (("broadcast_events", "broadcast_event"),
                       ("play_events", "play_event"),
                       ("audit_events", "audit_event"),
                       ("bundle_versions", "bundle_version"),
                       ("event_idem", "event_idem"),
                       ("session_states", "session_state")):
        assert data[key] == S.count(ab_env.conn_b, table), key
    assert data["latency_samples"] == S.count(
        ab_env.conn_b, "audit_event", "WHERE latency_ms IS NOT NULL")
    S.assert_err(client.get("/api/status?profile=A"), 400, 400)
    # profile defaults to "B"; omitting it is a valid B status request.
    assert S.assert_ok(client.get("/api/status"))["data"]["profile"] == "B"


# --------------------------------------------------------------------------
# D-B15: BOTH identity shapes must be accepted. NO placeholder identities.
# --------------------------------------------------------------------------

def test_d_b15_legacy_identity_columns(b_client, ab_env: S.AbEnv) -> None:
    """Old shape: actor / actor_role / actor_source + request_id."""
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    estop = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    assert estop["data"]["state"] == "SAFE"
    row = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source,trace_id,env FROM audit_event "
        "WHERE action='emergency_stop'").fetchone()
    assert (row["actor"], row["actor_role"], row["actor_source"]) == (
        "alice", "operator", "console")
    assert row["trace_id"] and row["env"] == "GRAY"
    rec = S.assert_ok(client.post("/api/recover", json={
        **LEGACY_IDENTITY, "request_id": "qa-req-contract-recover"}))
    assert rec["data"]["state"] == "AI_LIVE"


def test_d_b15_console_real_payload_is_accepted(b_client, ab_env: S.AbEnv) -> None:
    """FINAL contract (D-B15): console/pages/app.js submits kind/operator/source
    and recover carries ONLY request_id. This MUST be accepted by B.
    """
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))

    ev = client.post("/api/event", json=CONSOLE_EVENT)
    ev_body = S.assert_envelope(ev.json())
    assert ev.status_code == 200 and ev_body["code"] == 0, (
        "D-B15 未落地：console 前端 /api/event 真实 payload "
        f"{CONSOLE_EVENT} 必须被 B 侧受理；实际 HTTP {ev.status_code} "
        f"code={ev_body['code']} message={ev_body['message']}")
    assert ev_body["data"]["dedup_id"] == CONSOLE_EVENT["event_id"]

    es = client.post("/api/emergency_stop", json=CONSOLE_ESTOP)
    es_body = S.assert_envelope(es.json())
    assert es.status_code == 200 and es_body["code"] == 0, (
        "D-B15 未落地：console 前端 /api/emergency_stop 真实 payload "
        f"{CONSOLE_ESTOP} 必须被 B 侧受理；实际 HTTP {es.status_code} "
        f"code={es_body['code']} message={es_body['message']}")
    assert es_body["data"]["state"] == "SAFE"
    row = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action='emergency_stop' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert row is not None
    for col in ("actor", "actor_role", "actor_source"):
        assert row[col] and str(row[col]).strip(), col
        assert str(row[col]).lower() not in ("system", "unknown", "none", ""), col

    rc = client.post("/api/recover", json=CONSOLE_RECOVER)
    rc_body = S.assert_envelope(rc.json())
    assert rc.status_code == 200 and rc_body["code"] == 0, (
        "D-B15 未落地：console 前端 /api/recover 仅传 request_id 必须被 B 侧受理"
        f"（身份从上次制动恢复）；实际 HTTP {rc.status_code} "
        f"code={rc_body['code']} message={rc_body['message']}")
    assert rc_body["data"]["state"] == "AI_LIVE"


def test_recover_restores_real_brake_identity_no_placeholder(
        b_client, ab_env: S.AbEnv) -> None:
    """D-B15: recover({request_id}) must restore the PREVIOUS brake's real
    identity from session_state. Never 'system' / 'unknown' placeholders.
    """
    _app, client = b_client
    es = client.post("/api/emergency_stop", json=CONSOLE_ESTOP)
    assert es.json()["code"] == 0, (
        f"D-B15 前置条件未满足：制动 payload 未被受理；{es.json()['message']}")
    rc = client.post("/api/recover", json=CONSOLE_RECOVER)
    assert rc.json()["code"] == 0, (
        f"D-B15 未落地：仅 request_id 的 recover 未被受理；{rc.json()['message']}")
    row = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source,env FROM audit_event "
        "WHERE action='recover' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert row is not None
    assert row["env"] == "GRAY"
    for col in ("actor", "actor_role", "actor_source"):
        assert row[col] and str(row[col]).strip(), col
        assert str(row[col]).lower() not in ("system", "unknown", "none"), col
    assert row["actor"] == CONSOLE_ESTOP["operator"], (
        "recover 必须恢复上一次制动的真实身份，而不是另造占位身份")
