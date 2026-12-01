"""B-side fault injection. Every test here INJECTS a failure and asserts the
fail-safe behaviour: whole-bundle rejection instead of silent degradation,
OBS whitelist isolation, dry-run receipts never becoming a QC pass, FS
pointer invariants on DB projection failure, and append-only triggers.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import fields
from types import SimpleNamespace

import pytest

from broadcast_director import bundle_importer, compliance_gate, scheduler
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.obs_client import FullObsClient, ObsReceipt, RestrictedObsClient
from broadcast_director.selector import PRIMARY_INDEXES, load_indexes, pick_composed
from infra.timebase import wall_ms
from shared_core.dispatch_index import IndexError_
from tests import ab_support as S


class _FailOn:
    """Connection wrapper that raises on a chosen SQL fragment."""

    def __init__(self, real: sqlite3.Connection, fragment: str, times: int = 1):
        self._real = real
        self._fragment = fragment
        self._times = times
        self.failures = 0

    def execute(self, sql, *args, **kwargs):
        if self._fragment in sql and self.failures < self._times:
            self.failures += 1
            raise sqlite3.OperationalError("injected DB projection failure")
        return self._real.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _real_indexes(ab_env: S.AbEnv, ab_template: S.AbTemplate) -> dict:
    version_dir = ab_env.bundles_dir / str(ab_template.active["bundle_version"])
    return load_indexes(version_dir, ab_template.taxonomy)


# --------------------------------------------------------------------------
# selector: a broken index set must REJECT THE WHOLE BUNDLE, never degrade
# silently to a hard-coded 'single' clip.
# --------------------------------------------------------------------------

def test_missing_primary_index_rejects_whole_bundle(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    indexes = _real_indexes(ab_env, ab_template)
    assert all(indexes.get(k) for k in PRIMARY_INDEXES)
    broken = {k: v for k, v in indexes.items() if k != "by_intent"}
    with pytest.raises(IndexError_, match="primary index missing") as exc:
        pick_composed(SimpleNamespace(intent=None), broken, {}, [])
    assert "reject bundle" in str(exc.value), "must reject whole bundle, not degrade to 'single'"
    assert "_fallback" not in broken


def test_all_role_pools_empty_rejects_whole_bundle(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    indexes = _real_indexes(ab_env, ab_template)
    indexes["by_role"] = {role: [] for role in
                          ("ack", "core", "tail", "repeat", "single")}
    with pytest.raises(IndexError_, match="all role pools empty"):
        pick_composed(SimpleNamespace(intent=None), indexes, {}, [])


def test_all_candidates_cooling_or_recent_rejects_whole_bundle(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    indexes = _real_indexes(ab_env, ab_template)
    all_cids = {str(c) for pool in indexes["by_role"].values() for c in pool}
    assert all_cids
    cooldown = {cid: wall_ms() + 10 ** 9 for cid in all_cids}
    with pytest.raises(IndexError_, match="cooled down or excluded"):
        pick_composed(SimpleNamespace(intent=None), indexes, cooldown, [])
    # The recent-play window is the other exclusion path.
    with pytest.raises(IndexError_, match="cooled down or excluded"):
        pick_composed(SimpleNamespace(intent=None), indexes, {}, list(all_cids))


def test_missing_role_is_materialised_to_single_with_visible_warning(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    version_dir = ab_env.bundles_dir / str(ab_template.active["bundle_version"])
    manifest = json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    clip_id = manifest["clips"][0]["clip_id"]
    manifest["clips"][0]["semantic"].pop("role", None)
    root = ab_env.root / "materialised-index"
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8")
    indexes = load_indexes(root, ab_template.taxonomy)
    assert clip_id in indexes["_warnings"]["materialised_single"]
    assert clip_id in indexes["by_role"]["single"]
    assert all(indexes.get(k) for k in PRIMARY_INDEXES), "no silent degradation"


def test_index_failure_rejects_whole_bundle_via_api(
        b_client, ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    """End-to-end: a broken index snapshot must reject the whole bundle and
    write ZERO play_event rows (no silent single-clip fallback).
    """
    _app, client = b_client
    indexes = _real_indexes(ab_env, ab_template)
    ab_env.state.indexes = {k: v for k, v in indexes.items() if k != "by_intent"}
    body = S.assert_ok(client.post("/api/event", json={
        "source": "console", "event_id": "qa-fi-event"}))["data"]
    assert body["decision"]["status"] == "rejected"
    assert body["decision"]["selection"] == "whole_bundle_rejected"
    assert body["decision"]["played"] == 0 and body["decision"]["clips"] == []
    assert S.count(ab_env.conn_b, "play_event") == 0


# --------------------------------------------------------------------------
# fallback / OBS adapters
# --------------------------------------------------------------------------

def test_fallback_four_stage_frozen_order() -> None:
    result = scheduler.fallback(
        "no signal", SimpleNamespace(conn=None, env="GRAY"))
    assert result["stages_tried"] == list(scheduler.FALLBACK_ORDER)
    assert result["applied_stage"] == "safe_state"
    assert "dry_run" not in result
    assert result["ai_label_visible"] is True and result["frame_rejected"] is False
    assert len(result["stages_tried"]) == 4


def test_obs_client_whitelist_isolation(monkeypatch) -> None:
    sent: list[str] = []

    def _spy_send(op: str, payload: dict | None, intent: str) -> ObsReceipt:
        sent.append(op)
        return ObsReceipt(False, "test transport spy")

    monkeypatch.setattr("broadcast_director.obs_client._send", _spy_send)
    restricted = RestrictedObsClient()
    full = FullObsClient()
    read_op = "GetCurrentProgramScene"
    assert restricted.call(read_op).accepted is False
    assert full.call(read_op).accepted is False

    for op in ("SetCurrentProgramScene", "SetSceneItemEnabled", "SetInputSettings",
               "SetAiLabelVisible", "WriteAiLabelMark"):
        with pytest.raises(PermissionError):
            restricted.call(op)
        assert full.call(op).accepted is False
    with pytest.raises(PermissionError):
        full.call("NoSuchOp")
    with pytest.raises(PermissionError):
        restricted.call("NoSuchOp")
    extra = full.allowed_ops - restricted.allowed_ops
    assert "SetCurrentProgramScene" in extra and "WriteAiLabelMark" in extra
    assert not (restricted.allowed_ops & extra), "restricted whitelist must stay read-only"
    assert sent == [read_op, read_op, *[
        "SetCurrentProgramScene", "SetSceneItemEnabled", "SetInputSettings",
        "SetAiLabelVisible", "WriteAiLabelMark",
    ]]


def test_real_receipt_never_maps_to_passed(ab_env: S.AbEnv, monkeypatch) -> None:
    """An ObsReceipt is a transport result, never a QC 'pass' verdict."""
    assert {f.name for f in fields(ObsReceipt)} == {"accepted", "detail"}

    monkeypatch.setattr(
        compliance_gate.FullObsClient, "call",
        lambda self, op, payload=None: ObsReceipt(False, "injected refused"))
    gate = ComplianceGate()
    gate.reset()
    gate.bind(ab_env.conn_b, ab_env.policy, "GRAY")
    stopped = gate.emergency_stop(
        ab_env.conn_b, request_id="qa-fi-receipt-1", actor="alice",
        actor_role="operator", actor_source="console", env="GRAY")
    row = ab_env.conn_b.execute(
        "SELECT result, reason FROM audit_event WHERE audit_id=?",
        (stopped.audit_id,)).fetchone()
    assert row["result"] == "error"
    assert "SAFE scene switch refused" in row["reason"]

    monkeypatch.setattr(
        compliance_gate.FullObsClient, "call",
        lambda self, op, payload=None: ObsReceipt(True, "injected real ok"))
    gate2 = ComplianceGate()
    gate2.reset()
    gate2.bind(ab_env.conn_b, ab_env.policy, "GRAY")
    stopped2 = gate2.emergency_stop(
        ab_env.conn_b, request_id="qa-fi-receipt-2", actor="alice",
        actor_role="operator", actor_source="console", env="GRAY")
    row2 = ab_env.conn_b.execute(
        "SELECT result, after_json FROM audit_event WHERE audit_id=?",
        (stopped2.audit_id,)).fetchone()
    assert row2["result"] == "restore"
    assert "dry_run" not in json.loads(row2["after_json"])


# --------------------------------------------------------------------------
# DB projection failure: FS pointer invariant + projection_dirty=1
# --------------------------------------------------------------------------

def test_import_projection_failure_keeps_fs_pointer_and_marks_dirty(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    before = S.active_bytes(ab_env)
    wrapper = _FailOn(ab_env.conn_b, "INSERT INTO session_state")
    result = bundle_importer.import_bundle(
        wrapper, ab_env.bundles_dir, taxonomy=ab_template.taxonomy,
        policy=ab_env.policy, trace_id="qa-fi-import")
    assert wrapper.failures == 1
    assert result["projection_dirty"] == 1
    assert result["active_pointer_written"] is False
    assert S.active_bytes(ab_env) == before, "DB failure must never touch the FS pointer"
    dirty = ab_env.conn_b.execute(
        "SELECT bundle_version,projection_dirty,state FROM bundle_version").fetchall()
    assert len(dirty) == 1
    assert dirty[0]["projection_dirty"] == 1
    assert dirty[0]["state"] != "active", "B never activates a DB projection"


def test_rollback_projection_failure_never_rolls_back_fs_pointer(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    # Fail ONLY the first projection upsert; the compensation upsert must still
    # succeed so the dirty bit is really persisted, not merely returned.
    wrapper = _FailOn(ab_env.conn_b, "INSERT INTO bundle_version", times=1)
    result = bundle_importer.rollback_bundle(
        wrapper, ab_env.bundles_dir,
        request_id="qa-fi-rollback", actor="alice", actor_role="operator",
        actor_source="console", reason="qa injected projection failure",
        trace_id="qa-fi-rollback", env="DRY_RUN",
        taxonomy=ab_template.taxonomy, policy=ab_env.policy)
    assert wrapper.failures == 1
    assert result["projection_dirty"] == 1
    assert result["active_pointer_written"] is True
    assert S.active_payload(ab_env)["bundle_version"] == ab_template.active["prev_version"], (
        "a DB projection failure must NOT roll the FS pointer back")
    row = ab_env.conn_b.execute(
        "SELECT projection_dirty,state FROM bundle_version WHERE bundle_version=?",
        (str(ab_template.active["prev_version"]),)).fetchone()
    assert row is not None and row["projection_dirty"] == 1
    assert row["state"] == "retained"


# --------------------------------------------------------------------------
# FS pointer cold start / NULL prev_version: rollback must be BLOCKED (D-B13)
# --------------------------------------------------------------------------

def test_rollback_without_active_pointer_is_blocked_and_never_writes_fs(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    """D-B13 red line: with NO FS ACTIVE pointer, B-side rollback is refused
    with a `result='block'` audit row and must NEVER create/rewrite the pointer.

    Injected failure = the A-owned pointer is temporarily moved away (cold
    start / pointer loss). The workspace is the real A-produced bundle set,
    never a hand-written stub bundle.
    """
    active = ab_env.bundles_dir / S.ACTIVE_FILE
    hidden = ab_env.root / f"{S.ACTIVE_FILE}.qa-hidden"
    assert active.is_file(), "fixture must provide a real FS ACTIVE pointer"
    original = active.read_bytes()
    active.rename(hidden)

    before = S.count(ab_env.conn_b, "audit_event",
                     "WHERE event_type='rollback' AND result='block'")
    assert before == 0, "fresh B library must have no prior block row"
    try:
        with pytest.raises(ValueError, match="no ACTIVE pointer to roll back"):
            bundle_importer.rollback_bundle(
                ab_env.conn_b, ab_env.bundles_dir,
                request_id="qa-fi-no-active", actor="alice",
                actor_role="operator", actor_source="console",
                reason="qa injected cold start: no ACTIVE pointer",
                trace_id="qa-fi-no-active", env="DRY_RUN",
                taxonomy=ab_template.taxonomy, policy=ab_env.policy)
        # D-B13: a blocked rollback must NOT create an ACTIVE pointer, nor
        # leave behind the .tmp that _atomic_pointer would have written.
        assert not active.exists(), "blocked rollback must NOT create ACTIVE"
        assert not (ab_env.bundles_dir / f".{S.ACTIVE_FILE}.tmp").exists()
        assert hidden.read_bytes() == original, "moved pointer left untouched"
    finally:
        if hidden.exists() and not active.exists():
            hidden.rename(active)

    assert active.read_bytes() == original, "rejected rollback rewrote FS pointer"
    rows = ab_env.conn_b.execute(
        "SELECT result, action, event_type, before_json, after_json, env "
        "FROM audit_event WHERE event_type='rollback' AND result='block' "
        "ORDER BY audit_id").fetchall()
    assert len(rows) == before + 1, "exactly one block-audit row is appended"
    row = rows[-1]
    assert row["event_type"] == "rollback"
    assert row["action"] == "rollback_bundle"
    assert row["result"] == "block"
    assert row["env"] == "DRY_RUN"
    assert json.loads(row["before_json"])["active_pointer_read"] is False
    after = json.loads(row["after_json"])
    assert after["result"] == "block"
    assert after["active_pointer_written"] is False
    assert "no ACTIVE pointer" in after["reason"]
    assert S.count(ab_env.conn_b, "audit_event",
                   "WHERE event_type='rollback' AND result='restore'") == 0


def test_rollback_with_null_prev_version_is_blocked_and_keeps_active_bytes(
        ab_env: S.AbEnv, ab_template: S.AbTemplate) -> None:
    """D-B13 variant: ACTIVE exists but carries NULL prev_version (cold v1).
    Nothing to roll back -> ValueError + result='block', FS bytes unchanged.
    """
    active = ab_env.bundles_dir / S.ACTIVE_FILE
    payload = json.loads(active.read_bytes())
    payload["prev_version"] = None
    active.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                                 sort_keys=True), encoding="utf-8")
    poisoned = active.read_bytes()
    assert json.loads(poisoned)["prev_version"] is None

    with pytest.raises(ValueError, match="ACTIVE pointer has no prev_version"):
        bundle_importer.rollback_bundle(
            ab_env.conn_b, ab_env.bundles_dir,
            request_id="qa-fi-null-prev", actor="alice",
            actor_role="operator", actor_source="console",
            reason="qa injected NULL prev_version",
            trace_id="qa-fi-null-prev", env="DRY_RUN",
            taxonomy=ab_template.taxonomy, policy=ab_env.policy)
    assert active.read_bytes() == poisoned, "blocked rollback must NOT rewrite ACTIVE"

    assert S.count(ab_env.conn_b, "audit_event",
                   "WHERE event_type='rollback' AND result='block'") == 1
    row = ab_env.conn_b.execute(
        "SELECT result, action, before_json, after_json, env FROM audit_event "
        "WHERE event_type='rollback' AND result='block' "
        "ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert row is not None
    assert row["result"] == "block"
    assert row["action"] == "rollback_bundle" and row["env"] == "DRY_RUN"
    assert json.loads(row["before_json"])["active_pointer_read"] is True
    after = json.loads(row["after_json"])
    assert after["result"] == "block"
    assert after["active_pointer_written"] is False
    assert "no prev_version" in after["reason"]
    assert S.count(ab_env.conn_b, "audit_event",
                   "WHERE event_type='rollback' AND result='restore'") == 0


# --------------------------------------------------------------------------
# append-only triggers
# --------------------------------------------------------------------------

def test_append_only_triggers_reject_update_and_delete(ab_env: S.AbEnv) -> None:
    audit_id = S.write_audit_row(
        ab_env.conn_b, event_id="qa-fi-append-only", occurred=1234)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ab_env.conn_b.execute(
            "UPDATE audit_event SET reason='tampered' WHERE audit_id=?", (audit_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ab_env.conn_b.execute(
            "DELETE FROM audit_event WHERE audit_id=?", (audit_id,))
    row = ab_env.conn_b.execute(
        "SELECT reason FROM audit_event WHERE audit_id=?", (audit_id,)).fetchone()
    assert row is not None and row["reason"] == "qa offline fixture"

    ab_env.conn_m.execute(
        "INSERT INTO alert_event(event_type,severity,channel,occurred_at,created_at) "
        "VALUES('no_signal','warn','webhook',1,1)")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ab_env.conn_m.execute("UPDATE alert_event SET severity='critical'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ab_env.conn_m.execute("DELETE FROM alert_event")
    # event_idem is deliberately NOT append-only: replays must bump hit_count.
    from infra.idem import make_key
    key = make_key("BND", "qa", "append-only")
    ab_env.conn_b.execute(
        "INSERT INTO event_idem"
        "(idem_key,kind,decision_json,hit_count,created_at_ms,last_hit_at_ms) "
        "VALUES(?,?,?,?,?,?)", (key, "BND", "{}", 0, 1, 1))
    ab_env.conn_b.execute(
        "UPDATE event_idem SET hit_count=hit_count+1 WHERE idem_key=?", (key,))
    assert ab_env.conn_b.execute(
        "SELECT hit_count FROM event_idem WHERE idem_key=?", (key,)).fetchone()["hit_count"] == 1


# --------------------------------------------------------------------------
# watchdog timeout (INJECTED callback): forced SAFE + degrade audit
# --------------------------------------------------------------------------

def test_watchdog_timeout_forces_safe_with_degrade_audit(ab_env: S.AbEnv) -> None:
    """Fault injection for the watchdog trip: we call the timeout callback
    `_watchdog_fire` DIRECTLY, i.e. "the timeout has already happened".

    This asserts ONLY the fail-safe contract (state / audit / persistence).
    It does NOT verify the real 180ms timing SLA: no sleep, no threading.Timer,
    no wall-clock measurement. `latency_ms == 180` is the RECORDED constant
    field, NOT a measured elapsed time. Real timing stays OPEN under RV-11 /
    待真机验证 (tests/REAL_VERIFY.md). DRY-RUN evidence only.
    """
    gate = ComplianceGate()
    gate.reset()
    assert gate.state == "AI_LIVE", "watchdog is inert once SAFE; start at AI_LIVE"
    before = S.count(ab_env.conn_b, "audit_event",
                     "WHERE action='watchdog_force_safe'")
    assert before == 0, "fresh B library must have no watchdog row"

    # Injected timeout: equivalent to the 180ms Timer having already fired.
    # `emergency_stop` is deliberately NOT called, so no real Timer is created.
    gate._watchdog_fire(
        ab_env.conn_b, request_id="qa-fi-watchdog-1",
        trace_id="qa-fi-watchdog-trace", env="DRY_RUN")

    assert gate.state == "SAFE"
    assert S.count(ab_env.conn_b, "audit_event",
                   "WHERE action='watchdog_force_safe'") == before + 1
    row = ab_env.conn_b.execute(
        "SELECT event_type, action, actor, actor_role, actor_source, result, "
        "latency_ms, action_kind, env, reason, after_json "
        "FROM audit_event WHERE action='watchdog_force_safe' "
        "ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert row is not None
    # The watchdog audit fields, exactly as compliance_gate._watchdog_fire
    # writes them. A swallowed sqlite3.Error would leave this row missing.
    assert row["event_type"] == "takeover"
    assert row["result"] == "degrade"
    assert row["action"] == "watchdog_force_safe"
    assert row["actor"] == "watchdog"
    assert row["actor_role"] == "gate"
    assert row["actor_source"] == "watchdog"
    assert row["action_kind"] == "emergency_stop"
    assert row["latency_ms"] == compliance_gate.WATCHDOG_MS == 180
    assert row["env"] == "DRY_RUN"
    assert "180ms watchdog" in row["reason"]
    assert json.loads(row["after_json"])["watchdog"] is True

    persisted = ab_env.conn_b.execute(
        "SELECT state_json FROM session_state "
        "WHERE room_id=? AND session_id=? AND session_key=?",
        ("default", "broadcast_director", "compliance_state")).fetchone()
    assert persisted is not None
    state = json.loads(persisted["state_json"])
    assert state["state"] == "SAFE"
    assert state["watchdog"] is True
    assert state["request_id"] == "qa-fi-watchdog-1"

    # A second (different-id) timeout callback is inert once SAFE: no duplicate
    # degrade audit. Proves the injected trip converged the state machine.
    gate._watchdog_fire(
        ab_env.conn_b, request_id="qa-fi-watchdog-2",
        trace_id="qa-fi-watchdog-trace-2", env="DRY_RUN")
    assert S.count(ab_env.conn_b, "audit_event",
                   "WHERE action='watchdog_force_safe'") == before + 1

