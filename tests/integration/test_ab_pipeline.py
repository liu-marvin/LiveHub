"""A->B closed loop, whole-bundle rejection, ACTIVE invariant, EVT/REQ
idempotency, three-state machine and 27-column audit.

Everything is OFFLINE: tempfile workspaces + fastapi TestClient, no uvicorn,
no socket, no repo-root data/ or bundles/ pollution. A-side bundles are real
job_orchestrator output (see tests/ab_support.py).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from broadcast_director import bundle_importer
from tests import ab_support as S

pytestmark = pytest.mark.integration

LEGACY_IDENTITY = {
    "request_id": "qa-req-closed-loop",
    "actor": "alice",
    "actor_role": "operator",
    "actor_source": "console",
    "reason": "qa acceptance brake",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'").fetchall()
    }


def test_three_libraries_are_isolated(ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    """D-B2: explicit B/M paths only; the connect() default points at A."""
    a, b, m = _tables(ab_template.conn_a), _tables(ab_env.conn_b), _tables(ab_env.conn_m)
    assert (len(a), len(b), len(m)) == (14, 11, 6), (len(a), len(b), len(m))
    assert "content_job" in a and "content_job" not in b and "content_job" not in m
    assert "alert_event" in m and "alert_event" not in b and "alert_event" not in a
    assert "audit_event" in a and "audit_event" in b and "audit_event" in m
    paths = {
        ab_template.root / "a_prod.db",
        ab_env.db_path_b,
        ab_env.db_path_m,
    }
    assert len(paths) == 3
    assert all(p.exists() and p.is_absolute() for p in paths), paths
    for conn, expected in ((ab_template.conn_a, ab_template.root / "a_prod.db"),
                           (ab_env.conn_b, ab_env.db_path_b),
                           (ab_env.conn_m, ab_env.db_path_m)):
        listed = conn.execute("PRAGMA database_list").fetchall()
        # macOS resolves /var -> /private/var, so compare canonical paths.
        assert any(r["file"] and Path(r["file"]).resolve() == expected.resolve()
                   for r in listed), (expected, list(listed))
    # The default db_path is the A library; it must NEVER be used for B/M.
    assert ab_env.policy["db_path"] != ab_env.policy["db_path_b"]
    assert ab_env.policy["db_path_b"] != ab_env.policy["db_path_m"]


def test_audit_event_ddl_27_columns_12_not_null(ab_env: S.AbEnv) -> None:
    cols = ab_env.conn_b.execute("PRAGMA table_info(audit_event)").fetchall()
    names = [c["name"] for c in cols]
    assert len(names) == 27, names
    notnull = {c["name"] for c in cols if c["notnull"]}
    assert len(notnull) == 12, notnull
    assert notnull == {
        "event_id", "event_type", "action", "actor", "actor_role", "actor_source",
        "result", "trace_id", "room_id", "occurred_at", "created_at", "env",
    }
    # Wall-clock column names carry NO '_ms' suffix; elapsed_ms mirrors latency.
    assert "occurred_at" in names and "created_at" in names
    assert "occurred_at_ms" not in names and "created_at_ms" not in names
    assert {"request_ts_ms", "effective_ts_ms", "latency_ms", "elapsed_ms"} <= set(names)
    env_col = next(c for c in cols if c["name"] == "env")
    assert env_col["notnull"] == 1 and env_col["dflt_value"] is None
    ddl = ab_env.conn_b.execute(
        "SELECT sql FROM sqlite_master WHERE name='audit_event'").fetchone()["sql"]
    assert "action_kind IN('emergency_stop','legacy_takeover','other')" in ddl
    assert "env IN('DRY_RUN','GRAY','LIVE')" in ddl


def test_a_to_b_closed_loop(b_client, ab_env: S.AbEnv,
                            ab_template: S.AbTemplate) -> None:
    """The ONE end-to-end proof: real A bundle -> B import -> event -> brake
    -> recover -> rollback. Each step asserts real DB/FS state, not file existence.
    """
    _app, client = b_client
    health = S.assert_ok(client.get("/health"))
    assert health["data"]["profile"] == "B" and "dry_run" not in health["data"]
    assert health["data"]["env"] == "GRAY"
    S.assert_ok(client.get("/ready"))
    status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    assert status["profile"] == "B" and status["env"] == "GRAY"
    assert status["provider_mode"] == "real"
    assert status["review_checked"] == 0 and status["implicit_label_checked"] == 0

    before = S.active_bytes(ab_env)
    imported = S.assert_ok(client.post("/api/bundle/import", json={}))["data"]
    assert imported["active_pointer_written"] is False
    assert imported["bundle_version"] == ab_template.active["bundle_version"]
    assert imported["clip_count"] >= 2
    assert imported["review_checked"] >= 1          # REAL validate_v2 read-back
    assert imported["implicit_label_checked"] >= 1  # REAL sidecar read-back
    assert S.active_bytes(ab_env) == before, "D-B13: import must not write the FS pointer"
    after_status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    assert after_status["review_checked"] == imported["review_checked"]
    assert after_status["implicit_label_checked"] == imported["implicit_label_checked"]

    first = S.assert_ok(client.post("/api/event", json={
        "source": "console", "event_id": "qa-event-1"}))["data"]
    assert first["accepted"] is True and first["replay"] is False
    assert first["dedup_id"] == "qa-event-1"
    assert first["decision"]["played"] == 1
    assert S.count(ab_env.conn_b, "play_event") == 1

    # 100 same-key replays: no re-selection, no second play_event row.
    first_decision = first["decision"]
    for _ in range(100):
        dup = S.assert_ok(client.post("/api/event", json={
            "source": "console", "event_id": "qa-event-1"}))["data"]
        assert dup["replay"] is True and dup["duplicate"] is True
        assert dup["decision"] == first_decision
    assert S.count(ab_env.conn_b, "play_event") == 1
    assert S.count(ab_env.conn_b, "broadcast_event") == 1
    idem = ab_env.conn_b.execute(
        "SELECT hit_count FROM event_idem WHERE kind='EVT'").fetchone()
    assert idem["hit_count"] == 100

    estop = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    assert estop["data"]["state"] == "SAFE"
    assert "dry_run" not in estop["data"]
    assert S.assert_ok(client.get("/api/status?profile=B"))["data"]["compliance_state"] == "SAFE"

    replay = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    assert replay["data"]["replay"] is True

    recovered = S.assert_ok(client.post("/api/recover", json=LEGACY_IDENTITY))
    assert recovered["data"]["state"] == "AI_LIVE"
    assert S.assert_ok(client.get("/api/status?profile=B"))["data"]["compliance_state"] == "AI_LIVE"

    rb = S.assert_ok(client.post("/api/bundle/rollback", json=LEGACY_IDENTITY))
    assert rb["data"]["active_pointer_written"] is True
    assert rb["data"]["bundle_version"] == ab_template.active["prev_version"]
    assert S.active_payload(ab_env)["bundle_version"] == ab_template.active["prev_version"]


def test_bundle_import_is_read_only_and_idempotent(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    before = S.active_bytes(ab_env)
    first = S.assert_ok(client.post("/api/bundle/import", json={}))["data"]
    assert first["replay"] is False and first["active_pointer_written"] is False
    assert first["projection_state"] == "built"
    second = S.assert_ok(client.post("/api/bundle/import", json={}))["data"]
    assert second["replay"] is True and second["active_pointer_written"] is False
    assert S.active_bytes(ab_env) == before
    # A replay writes neither a second projection nor a second audit row.
    assert S.count(ab_env.conn_b, "bundle_version") == 1
    assert S.count(ab_env.conn_b, "audit_event", "WHERE event_type='bundle_import'") == 1
    # B never sets state='active' on its read-only projection (D-B13).
    assert S.count(ab_env.conn_b, "bundle_version", "WHERE state='active'") == 0


def test_event_replay_red_lines(b_client, ab_env: S.AbEnv) -> None:
    """Same H(source|dedup_id) replay short-circuits BEFORE decide()."""
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    for i in range(100):
        body = S.assert_ok(client.post("/api/event", json={
            "source": "console", "upstream_event_id": "up-42", "text": f"v{i}"}))
        assert body["data"]["replay"] is (i > 0)
        assert body["data"]["duplicate"] is (i > 0)
        assert body["data"]["dedup_id"] == "up-42"
    assert S.count(ab_env.conn_b, "play_event") == 1
    assert S.count(ab_env.conn_b, "broadcast_event") == 1
    assert S.count(ab_env.conn_b, "event_idem", "WHERE kind='EVT'") == 1
    assert ab_env.conn_b.execute(
        "SELECT hit_count FROM event_idem WHERE kind='EVT'").fetchone()["hit_count"] == 99
    # NULL upstream_event_id is not de-duplicated by UNIQUE(source,upstream_event_id);
    # idem_key is the real idempotency key, and it stays unique.
    row = ab_env.conn_b.execute("SELECT event_id FROM broadcast_event").fetchone()
    assert row["event_id"] is None


def test_tampered_bundles_rejected_wholesale(ab_env: S.AbEnv,
                                             ab_template: S.AbTemplate) -> None:
    """Every tamper variant is rejected by verify_bundle_dir_b and the OLD
    ACTIVE pointer stays byte-for-byte unchanged.
    """
    before = S.active_bytes(ab_env)
    variants = S.tamper_variants(ab_env)
    assert len(variants) >= 5
    for name, variant_dir, fragment in variants:
        verdict = bundle_importer.verify_bundle_dir_b(variant_dir, ab_template.taxonomy)
        assert verdict.ok is False, (name, verdict)
        assert fragment in verdict.reason, (name, verdict.reason)
        assert S.active_bytes(ab_env) == before, name
    # A clean copy still verifies, proving the rejection is content-driven.
    clean = S._variant(ab_env, "clean-control")
    assert bundle_importer.verify_bundle_dir_b(clean, ab_template.taxonomy).ok is True


def test_rollback_targets_fs_prev_version_not_db_column(
        b_client, ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    """FS prev_version vs DB bundle_version.prev_version are same-named but
    OPPOSITE (the DB column points at the SUCCESSOR). Poison the DB column and
    prove rollback still reads the FS pointer only.
    """
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    ab_env.conn_b.execute(
        "UPDATE bundle_version SET prev_version=? WHERE bundle_version=?",
        ("WRONG-DB-SUCCESSOR", ab_template.active["bundle_version"]))
    rb = S.assert_ok(client.post("/api/bundle/rollback", json=LEGACY_IDENTITY))
    assert rb["data"]["bundle_version"] == ab_template.active["prev_version"]
    assert rb["data"]["prev_version"] == ab_template.active["bundle_version"]
    assert S.active_payload(ab_env)["bundle_version"] == ab_template.active["prev_version"]
    assert S.active_payload(ab_env)["prev_version"] == ab_template.active["bundle_version"]


def test_state_machine_and_audit_identity(b_client, ab_env: S.AbEnv) -> None:
    """SAFE brake writes a full-width audit row: 27 cols, four identity cols
    non-empty, env DRY_RUN, elapsed_ms == latency_ms >= 0 (D-B3).
    """
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    before_audits = S.count(ab_env.conn_b, "audit_event")
    S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    row = ab_env.conn_b.execute(
        "SELECT * FROM audit_event WHERE action='emergency_stop' ORDER BY audit_id DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    assert len(row.keys()) == 27
    for col in ("actor", "actor_role", "actor_source", "trace_id"):
        assert row[col] and str(row[col]).strip(), col
    assert row["actor"] == LEGACY_IDENTITY["actor"]
    assert row["actor_role"] == LEGACY_IDENTITY["actor_role"]
    assert row["actor_source"] == LEGACY_IDENTITY["actor_source"]
    assert row["env"] == "GRAY"
    assert row["action_kind"] == "emergency_stop"
    assert row["request_ts_ms"] is not None and row["effective_ts_ms"] is not None
    assert row["latency_ms"] is not None and row["latency_ms"] >= 0
    assert row["elapsed_ms"] == row["latency_ms"]
    assert row["occurred_at"] and row["created_at"]
    assert json.loads(row["after_json"])["target_state"] == "SAFE"

    audit_count = S.count(ab_env.conn_b, "audit_event")
    again = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    assert again["data"]["replay"] is True
    assert S.count(ab_env.conn_b, "audit_event") == audit_count, "replay must not append audit"
    assert audit_count > before_audits

    recovered = S.assert_ok(client.post("/api/recover", json=LEGACY_IDENTITY))
    assert recovered["data"]["state"] == "AI_LIVE"
    # recover from a non-SAFE state is a 409 (explicit transition table).
    S.assert_err(client.post("/api/recover", json={
        **LEGACY_IDENTITY, "request_id": "qa-req-after-recover"}), 409, 409)


def test_d_b3_latency_is_telemetry_only_not_sla_claim(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
    status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    assert status["latency_ms"] >= 0
    assert status["latency_probe_present"] is True
    assert status["latency_samples"] >= 1
    assert "no SLA" in status["latency_note"]       # explicitly NOT a 1s SLA pass
    assert "telemetry" in status["latency_note"]
    # env='LIVE' denominator is EMPTY in DRY-RUN; never fabricate a LIVE row.
    assert S.count(ab_env.conn_b, "audit_event", "WHERE env='LIVE'") == 0
    assert S.count(ab_env.conn_b, "audit_event", "WHERE env='GRAY'") == S.count(
        ab_env.conn_b, "audit_event")
    rows = ab_env.conn_b.execute(
        "SELECT latency_ms, elapsed_ms, request_ts_ms, effective_ts_ms "
        "FROM audit_event WHERE latency_ms IS NOT NULL").fetchall()
    assert rows
    for r in rows:
        assert r["latency_ms"] >= 0 and r["elapsed_ms"] == r["latency_ms"]
        assert r["request_ts_ms"] is not None and r["effective_ts_ms"] is not None


def test_status_counts_are_real_sql_queries(b_client, ab_env: S.AbEnv) -> None:
    _app, client = b_client
    S.assert_ok(client.post("/api/bundle/import", json={}))
    S.assert_ok(client.post("/api/event", json={"source": "console", "event_id": "e-x"}))
    data = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    expected = {
        "broadcast_events": "broadcast_event", "play_events": "play_event",
        "audit_events": "audit_event", "bundle_versions": "bundle_version",
        "event_idem": "event_idem", "session_states": "session_state",
        "cooldown_states": "cooldown_state", "clip_policies": "clip_policy",
    }
    for key, table in expected.items():
        assert data[key] == S.count(ab_env.conn_b, table), (key, data[key])
    assert data["projection_dirty"] == S.count(
        ab_env.conn_b, "bundle_version", "WHERE projection_dirty=1")
    assert data["env"] == "GRAY" and data["provider_mode"] == "real"
    assert "dry_run" not in data
    S.assert_err(client.get("/api/status?profile=A"), 400, 400)
    # profile defaults to "B"; omitting it is a valid B status request.
    assert S.assert_ok(client.get("/api/status"))["data"]["profile"] == "B"


# ---------------------------------------------------------------------------
# 【待真机验证】 B/console rows. These MUST genuinely skip: OPEN != pass, and
# a skip is EXCLUDED from the completion-rate denominator (never padded to pass).
# ---------------------------------------------------------------------------

@pytest.mark.real_verify
def test_rv_b10_real_obs_and_frame_timing() -> None:
    pytest.skip(
        "RV-B10：需真连 OBS / obs-websocket v5 与真实 DyHub/LiveTap 主备，"
        "测量首帧<50ms 与场景切换 120ms；本机仅 DRY-RUN 意图记录，无真 OBS，不做通过声明"
    )


@pytest.mark.real_verify
def test_rv_b11_cp09_live_p99() -> None:
    pytest.skip(
        "RV-B11：CP-09 需 env='LIVE' 的真实样本求 P99 与 1s SLA；"
        "当前 audit_event.env 为 GRAY，WHERE env='LIVE' 分母为空属预期，不得伪造 LIVE 行"
    )


@pytest.mark.real_verify
def test_rv_b12_frontend_metrics_and_concurrent_pointer_read() -> None:
    pytest.skip(
        "RV-B12：LCP/INP/CLS/0 黑帧/WCAG 与 os.replace 真并发读一致性"
        "需真浏览器与真机并发压测；本轮仅单进程原子替换，OPEN"
    )


@pytest.mark.real_verify
def test_rv_b13_gray_72h_and_go_condition_zero() -> None:
    pytest.skip(
        "RV-B13：灰度 72h 观测与 Go 条件第 0 条签核（R-1 知情接受、AI 双层标识范围、"
        "平台侧主动声明归属）尚未完成，整体状态仍为 No-Go；OPEN，不计入完成度分母"
    )
