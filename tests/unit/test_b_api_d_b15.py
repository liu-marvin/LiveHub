"""D-B15 backend-side contract: the identity-resolution seam + console payloads.

Owned by backend-engineer. Complements QA's ``test_b_api_contract.py`` (the
frozen full-contract suite) without touching it: this file focuses on the
three REAL console/pages/app.js payloads, the four write handlers' switch to
``_resolve_identity``, and the ``last_brake_identity`` restore ladder
(session_state first, audit_event fallback, never a placeholder).
"""
from __future__ import annotations

import json

from broadcast_director.compliance_gate import last_brake_identity
from tests import ab_support as S

# Byte-for-byte what console/pages/app.js actually submits (D-B15).
CONSOLE_EVENT = {"kind": "comment", "source": "console",
                 "text": "d-b15 event", "event_id": "d-b15-evt-1"}
CONSOLE_ESTOP = {"reason": "console top-bar emergency stop",
                 "source": "console", "operator": "operator",
                 "request_id": "d-b15-stop-1"}
CONSOLE_RECOVER = {"request_id": "d-b15-rec-1"}
# Legacy shape: the explicit actor / actor_role / actor_source triple.
LEGACY = {"request_id": "d-b15-leg-1", "actor": "alice",
          "actor_role": "operator", "actor_source": "console",
          "reason": "legacy brake"}


def _put_compliance_state(conn, extra: dict) -> None:
    """Write session_state.compliance_state verbatim (schema has 7 NOT NULL cols)."""
    conn.execute(
        "INSERT INTO session_state"
        "(room_id,session_id,session_key,state_json,last_event_at_ms,"
        " created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(room_id,session_id,session_key) DO UPDATE SET "
        "state_json=excluded.state_json",
        ("default", "broadcast_director", "compliance_state",
         json.dumps(extra, ensure_ascii=False, sort_keys=True), 0, 0, 0),
    )


# ---------------------------------------------------------------------------
# 1. The three REAL console payloads -> all HTTP 2xx AND code == 0.
# ---------------------------------------------------------------------------

def test_console_three_payloads_all_2xx_code0(b_client) -> None:
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    ev = S.assert_ok(client.post("/api/event", json=CONSOLE_EVENT))
    assert ev["data"]["dedup_id"] == CONSOLE_EVENT["event_id"]
    es = S.assert_ok(client.post("/api/emergency_stop", json=CONSOLE_ESTOP))
    assert es["data"]["state"] == "SAFE"
    rc = S.assert_ok(client.post("/api/recover", json=CONSOLE_RECOVER))
    assert rc["data"]["state"] == "AI_LIVE"


# ---------------------------------------------------------------------------
# 2. A bare recover({request_id}) must reuse the PREVIOUS brake's operator.
# ---------------------------------------------------------------------------

def test_recover_restores_brake_operator_identity(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    estop = {**CONSOLE_ESTOP, "operator": "duty-operator-42",
             "request_id": "d-b15-stop-identity"}
    S.assert_ok(client.post("/api/emergency_stop", json=estop))
    S.assert_ok(client.post("/api/recover", json={"request_id": "d-b15-rec-identity"}))

    rec = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action='recover' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert rec is not None
    assert rec["actor"] == "duty-operator-42", "recover must reuse the brake operator"
    assert (rec["actor_role"], rec["actor_source"]) == ("operator", "console")
    for col in ("actor", "actor_role", "actor_source"):
        assert rec[col] and str(rec[col]).strip()
        assert str(rec[col]).lower() not in ("system", "unknown", "none"), col

    stop = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action='emergency_stop' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert stop["actor"] == "duty-operator-42"


# ---------------------------------------------------------------------------
# 3. Legacy three-column shape stays verbatim (no rewrite, no clamp).
# ---------------------------------------------------------------------------

def test_legacy_three_column_shape_compatible(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    S.assert_ok(client.post("/api/emergency_stop", json=LEGACY))
    row = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action='emergency_stop' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert (row["actor"], row["actor_role"], row["actor_source"]) == (
        "alice", "operator", "console")
    rec = S.assert_ok(client.post("/api/recover", json={
        **LEGACY, "request_id": "d-b15-leg-rec"}))
    assert rec["data"]["state"] == "AI_LIVE"


# ---------------------------------------------------------------------------
# 4. No identity AND no prior brake -> 400 (identity gate, not a 409 state clash).
# ---------------------------------------------------------------------------

def test_no_identity_and_no_prior_brake_is_400(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    assert last_brake_identity(ab_env.conn_b) is None, "cold DB has no brake identity"
    for path in ("/api/emergency_stop", "/api/recover",
                 "/api/bundle/rollback", "/api/takeover"):
        body = S.assert_err(client.post(path, json={"request_id": "d-b15-bare"}),
                            400, 400)
        assert "identity" in body["message"], (path, body["message"])


# ---------------------------------------------------------------------------
# 5. env / provider_mode are STILL server-written -> 422 on every write shape.
# ---------------------------------------------------------------------------

def test_env_provider_mode_still_422(b_client) -> None:
    _app, client = b_client
    for path, payload in (("/api/event", CONSOLE_EVENT),
                          ("/api/emergency_stop", CONSOLE_ESTOP),
                          ("/api/recover", CONSOLE_RECOVER)):
        for leaked in ({"env": "LIVE"}, {"provider_mode": "real"}):
            S.assert_err(client.post(path, json={**payload, **leaked}), 422, 422)


# ---------------------------------------------------------------------------
# 6. Privilege guard: under the console shape actor_role is server-defined.
# ---------------------------------------------------------------------------

def test_console_shape_actor_role_is_server_defined(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    forged = {**CONSOLE_ESTOP, "actor_role": "gate",
              "request_id": "d-b15-forged-role"}
    S.assert_ok(client.post("/api/emergency_stop", json=forged))
    row = ab_env.conn_b.execute(
        "SELECT actor,actor_role FROM audit_event WHERE action='emergency_stop' "
        "ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert row["actor"] == "operator"
    assert row["actor_role"] == "operator", "client-supplied 'gate' must be ignored"


# ---------------------------------------------------------------------------
# 7-9. last_brake_identity restore ladder, at the unit level.
# ---------------------------------------------------------------------------

def test_last_brake_identity_session_state_wins(ab_env: S.AbEnv) -> None:
    conn = ab_env.conn_b
    assert last_brake_identity(conn) is None
    _put_compliance_state(conn, {"state": "SAFE", "actor": "from-session",
                                 "actor_role": "gate", "actor_source": "watchdog"})
    # A restore audit row also exists, but session_state must take priority.
    S.write_audit_row(conn, event_id="d-b15-audit-loser", occurred=1,
                      actor="from-audit", actor_role="operator",
                      actor_source="http", result="restore",
                      action_kind="emergency_stop")
    assert last_brake_identity(conn) == ("from-session", "gate", "watchdog")


def test_last_brake_identity_audit_event_fallback(ab_env: S.AbEnv) -> None:
    conn = ab_env.conn_b
    # A successful brake (result='restore') and a watchdog trip ('degrade').
    # Only the restore row is eligible; a later degrade must never win.
    S.write_audit_row(conn, event_id="d-b15-audit-restore", occurred=1,
                      actor="from-audit", actor_role="operator",
                      actor_source="http", result="restore",
                      action_kind="emergency_stop")
    S.write_audit_row(conn, event_id="d-b15-audit-degrade", occurred=2,
                      actor="watchdog", actor_role="gate",
                      actor_source="watchdog", result="degrade",
                      action_kind="emergency_stop")
    assert last_brake_identity(conn) == ("from-audit", "operator", "http")


def test_last_brake_identity_rejects_illegal_and_incomplete(ab_env: S.AbEnv) -> None:
    conn = ab_env.conn_b
    # 'system' is not one of the DDL six values -> must NOT be reused.
    _put_compliance_state(conn, {"state": "SAFE", "actor": "x",
                                 "actor_role": "operator", "actor_source": "system"})
    assert last_brake_identity(conn) is None
    # Incomplete triple (actor_role missing) -> never fabricate a placeholder.
    _put_compliance_state(conn, {"state": "SAFE", "actor": "x",
                                 "actor_source": "console"})
    assert last_brake_identity(conn) is None
    # An error-brake audit row is not a successful brake either.
    S.write_audit_row(conn, event_id="d-b15-audit-error", occurred=1,
                      actor="from-error", actor_role="operator",
                      actor_source="console", result="error",
                      action_kind="emergency_stop")
    assert last_brake_identity(conn) is None


def test_takeover_alias_brake_recovers_via_audit_fallback_after_state_loss(
        b_client, ab_env: S.AbEnv) -> None:
    """D-B15 availability gap: /api/takeover is a compatibility alias whose
    brake is persisted with action_kind='legacy_takeover'. If the persisted
    session_state.compliance_state is cleared (process restart), a bare
    recover({request_id}) must STILL reuse the real brake identity from the
    audit_event fallback, instead of 400 leaving the gate stuck in SAFE.
    """
    _app, client = b_client
    operator = "takeover-duty-9"
    brake = {"reason": "console top-bar brake via takeover alias",
             "source": "console", "operator": operator,
             "request_id": "d-b15-takeover-1"}
    es = S.assert_ok(client.post("/api/takeover", json=brake))
    assert es["data"]["state"] == "SAFE"

    # Precondition: the alias brake really is persisted under 'legacy_takeover'.
    stop = ab_env.conn_b.execute(
        "SELECT action_kind,result,actor FROM audit_event "
        "WHERE action='legacy_takeover' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert stop is not None
    assert stop["action_kind"] == "legacy_takeover" and stop["result"] == "restore"
    assert stop["actor"] == operator

    # Simulate a process restart that cleared the persisted identity keys.
    ab_env.conn_b.execute(
        "UPDATE session_state SET state_json='{}' "
        "WHERE room_id='default' AND session_id='broadcast_director' "
        "AND session_key='compliance_state'")
    assert last_brake_identity(ab_env.conn_b) == (
        operator, "operator", "console"), "audit fallback must cover the alias"

    rc = client.post("/api/recover", json={"request_id": "d-b15-takeover-rec-1"})
    rc_body = S.assert_envelope(rc.json())
    assert rc.status_code == 200 and rc_body["code"] == 0, rc_body["message"]
    assert rc_body["data"]["state"] == "AI_LIVE"
    rec = ab_env.conn_b.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action='recover' ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert rec is not None
    assert rec["actor"] == operator, "recover must reuse the alias brake's real operator"
    for col in ("actor", "actor_role", "actor_source"):
        assert rec[col] and str(rec[col]).strip()
        assert str(rec[col]).lower() not in ("system", "unknown", "none"), col

    # 'other' must NEVER become a brake source: a later recover-shaped row
    # (action_kind='other' AND result='restore') with a DIFFERENT actor must
    # not shadow the real brake. Guards against widening the IN() list.
    S.write_audit_row(ab_env.conn_b, event_id="d-b15-audit-other-restore",
                      occurred=99, actor="should-not-be-used",
                      actor_role="operator", actor_source="console",
                      result="restore", action_kind="other")
    assert last_brake_identity(ab_env.conn_b) == (operator, "operator", "console")
