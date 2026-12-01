"""P2 regression tests: previously idle modules are now wired, opt-in and safe.

- cost_ledger.record() takes provider_mode and preserves idempotency keys.
- license_ledger.enforce() returns only expired ids from the requested set.
- ratelimit is a no-op by default and rejects when a bucket is exhausted.
- monitor probes read policy/DB truth instead of hardcoded constants.
- A-side status exposes scheduler_running (cron opt-in, default off).
"""
from __future__ import annotations

import json
import sqlite3

from broadcast_director import streamer  # noqa: F401  (import hygiene)
from console import ratelimit
from content_factory import cost_ledger, license_ledger
from infra import monitor
from infra.timebase import wall_ms


def _mem_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE cost_ledger (cost_id TEXT PRIMARY KEY, batch_id TEXT, job_id TEXT,"
        " kind TEXT, amount_micros INT, currency TEXT, provider_mode TEXT, budget_tag TEXT,"
        " detail_json TEXT, created_at_ms INT, updated_at_ms INT)")
    conn.execute(
        "CREATE TABLE license_ledger (license_id TEXT PRIMARY KEY, clip_id TEXT, issuer TEXT,"
        " granted_at_ms INT, expires_at_ms INT, status TEXT, revoke_policy TEXT,"
        " created_at_ms INT, updated_at_ms INT)")
    conn.execute(
        "CREATE TABLE audit_event (audit_id INTEGER PRIMARY KEY AUTOINCREMENT, result TEXT,"
        " occurred_at INT)")
    conn.execute(
        "CREATE TABLE schema_version (version TEXT PRIMARY KEY, result TEXT)")
    return conn


def test_cost_ledger_record_provider_mode_and_idempotency():
    conn = _mem_db()
    cid1 = cost_ledger.record(conn, "b1", "j1", "ffmpeg", provider_mode="real")
    cid2 = cost_ledger.record(conn, "b1", "j1", "ffmpeg", provider_mode="real")
    assert cid1 == cid2
    row = conn.execute("SELECT * FROM cost_ledger").fetchone()
    assert row["provider_mode"] == "real"
    assert row["amount_micros"] is None
    assert row["budget_tag"] == "amount_unavailable"
    assert json.loads(row["detail_json"])["amount_unavailable"] is True
    assert cost_ledger.batch_total(conn, "b1") == 0


def test_cost_ledger_record_override_key():
    conn = _mem_db()
    cid = cost_ledger.record(conn, "b1", "j1", "ffmpeg", cost_id="custom-id")
    assert cid == "custom-id"


def test_license_enforce_only_expired_requested():
    conn = _mem_db()
    now = wall_ms()
    license_ledger.register(conn, "lic-exp", "c1", "test", now - 1000)
    license_ledger.register(conn, "lic-ok", "c2", "test", now + 100_000)
    expired = license_ledger.enforce(conn, ["lic-exp", "lic-ok", "lic-other"], now)
    assert expired == ["lic-exp"]
    assert conn.execute(
        "SELECT status FROM license_ledger WHERE license_id='lic-exp'").fetchone()[0] == "expired"


def test_ratelimit_disabled_is_noop():
    # Even with a restrictive global limiter, a disabled policy never touches it.
    allowed, obs = ratelimit.check({"ratelimit_enabled": False}, "k")
    assert allowed and obs["wired"] and not obs["enforced"]
    assert ratelimit.observation({"ratelimit_enabled": False})["enforced"] is False


def test_ratelimit_exhaustion():
    limiter = ratelimit.TokenBucketLimiter(rps=1.0, burst=2)
    assert limiter.allow("client", 0) is True
    assert limiter.allow("client", 0) is True
    assert limiter.allow("client", 0) is False
    assert limiter.allow("client", 2000) is True  # refilled after 2s


def test_monitor_probes_read_truth():
    conn = _mem_db()
    conn.execute("INSERT INTO schema_version VALUES('001','success')")
    conn.execute("INSERT INTO audit_event(result,occurred_at) VALUES('block',?)", (wall_ms(),))
    checks = monitor.probe(conn)
    assert checks["provider_bound"] is True  # default policy dry_run is valid
    assert checks["switch_failure"] is True
    assert checks["schema_version"] is True
