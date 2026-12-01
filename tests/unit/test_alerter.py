"""Alerter / monitor real-delivery contract (audit-first, delivered=0 retry)."""
from __future__ import annotations

import json

from infra import alerter, monitor
from shared_core.policy_config import runtime_env
from tests import ab_support as S


def test_runtime_env_reads_env_first(monkeypatch):
    monkeypatch.setenv("LIVEHUB_ENV", "live")
    assert alerter.runtime_env() == "LIVE"
    monkeypatch.delenv("LIVEHUB_ENV", raising=False)
    assert alerter.runtime_env() == runtime_env()  # server-written config fallback


def test_emit_writes_audit_and_marks_delivered_zero_on_failure(
        ab_env: S.AbEnv, monkeypatch) -> None:
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "http://127.0.0.1:1/unreachable")
    monkeypatch.delenv("ALERTMANAGER_URL", raising=False)
    monkeypatch.delenv("HEALTHCHECKS_URL", raising=False)
    monkeypatch.delenv("LIVEHUB_ENV", raising=False)

    event_id = alerter.emit(ab_env.conn_m, "no_signal", "watchdog", "test failure")
    assert ab_env.conn_m.execute(
        "SELECT COUNT(*) AS n FROM audit_event WHERE event_id=?", (event_id,)
    ).fetchone()["n"] == 1
    row = ab_env.conn_m.execute(
        "SELECT delivered,detail_json FROM alert_event ORDER BY alert_id DESC LIMIT 1"
    ).fetchone()
    assert row is not None and row["delivered"] == 0
    assert json.loads(row["detail_json"])["delivered"] is False


def test_emit_without_target_marks_unconfigured(ab_env: S.AbEnv, monkeypatch) -> None:
    for name in ("ALERT_WEBHOOK_URL", "ALERTMANAGER_URL", "HEALTHCHECKS_URL"):
        monkeypatch.delenv(name, raising=False)
    alerter.emit(ab_env.conn_m, "no_signal", "watchdog", "no target")
    row = ab_env.conn_m.execute(
        "SELECT detail_json,delivered FROM alert_event ORDER BY alert_id DESC LIMIT 1"
    ).fetchone()
    assert row["delivered"] == 0
    assert json.loads(row["detail_json"])["unconfigured"] is True


def test_retry_pending_appends_new_row(ab_env: S.AbEnv, monkeypatch) -> None:
    for name in ("ALERT_WEBHOOK_URL", "ALERTMANAGER_URL", "HEALTHCHECKS_URL"):
        monkeypatch.delenv(name, raising=False)

    class _Resp:
        status_code = 200

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "http://example.invalid/hook")
    monkeypatch.setattr(alerter.httpx, "post", lambda *a, **k: _Resp())
    ab_env.conn_m.execute(
        "INSERT INTO alert_event(event_type,severity,channel,occurred_at,created_at,"
        "delivered,detail_json) VALUES('policy_change','warn','webhook',1,1,0,'{}')")
    before = S.count(ab_env.conn_m, "alert_event")
    result = alerter.retry_pending(ab_env.conn_m, limit=10)
    assert result["retried"] >= 1 and result["delivered"] >= 1
    assert S.count(ab_env.conn_m, "alert_event") > before  # append-only retry


def test_probe_groups_cover_four_categories(ab_env: S.AbEnv) -> None:
    groups = monitor.probe_groups(ab_env.conn_b)
    assert set(groups) == {"health", "business", "compliance", "switch_failure"}
    assert "ok" in groups["health"]
    assert "ai_label" in groups["compliance"]
    assert "recent_block" in groups["switch_failure"]
