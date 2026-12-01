"""V2/V4 举证：幂等键、DB 版本门禁、001_init.sql 库切分与不可变约束。

所有 DB 均落在 tmp_path，绝不污染仓库 data/ / bundles/ / .venv。
"""
from __future__ import annotations

import sqlite3

import pytest

from infra import db
from infra.idem import check_and_register, make_key, stage_idem_key, stage_key


@pytest.fixture()
def a_conn(tmp_path):
    conn = db.setup(profile="A", db_path=str(tmp_path / "a.db"))
    yield conn
    conn.close()


def test_check_and_register_first_then_replay(a_conn):
    key = make_key("JOB", "job-1", "TTS_DONE", "1")
    first = {"stage": "TTS_DONE", "ok": True, "cost": 7}
    assert check_and_register(a_conn, key, "JOB", first) == ("first", None)
    newer = {"stage": "TTS_DONE", "ok": False, "cost": 999, "injected": True}
    status, decision = check_and_register(a_conn, key, "JOB", newer)
    assert status == "replay"
    assert decision == first, "重放必须返回首次 decision，绝不覆盖"


def test_five_idem_keys_replay_100_times_without_duplicates(a_conn):
    """TC-V2-01 / D-14：五类幂等键各重放 100 次，命中 replay，表内零重复。"""
    keys = [
        ("batch_id", make_key("BND", "batch-2026-11-27"), "BND"),
        ("stage", stage_idem_key("job-1", "TTS_DONE", 1), "JOB"),
        ("source_dedup", make_key("EVT", "danmu", "dedup-9"), "EVT"),
        ("bundle_sha", make_key("BND", "bv1", "a" * 64), "BND"),
        ("request_id", make_key("REQ", "req-42"), "REQ"),
    ]
    for name, key, kind in keys:
        decision = {"key": name}
        assert check_and_register(a_conn, key, kind, decision) == ("first", None)
        for i in range(100):
            status, got = check_and_register(
                a_conn, key, kind, {"key": name, "attempt": i, "changed": True})
            assert status == "replay"
            assert got == decision
    rows = a_conn.execute("SELECT idem_key,kind,hit_count FROM event_idem").fetchall()
    assert len(rows) == 5, "5 个键应各占 1 行，0 重复"
    assert all(r["hit_count"] == 100 for r in rows)


def test_idem_key_helpers_are_deterministic_and_validated():
    assert stage_key("j", "TTS_DONE", 1, "success") == stage_key("j", "TTS_DONE", 1, "success")
    assert stage_idem_key("j", "TTS_DONE", 1) == stage_idem_key("j", "TTS_DONE", 1)
    assert stage_key("j", "TTS_DONE", 1, "success") != stage_idem_key("j", "TTS_DONE", 1)
    for k in (stage_key("j", "TTS_DONE", 1, "success"),
              stage_idem_key("j", "TTS_DONE", 1), make_key("REQ", "r")):
        prefix, digest = k.split("-", 1)
        assert prefix in {"JOB", "EVT", "BND", "REQ"}
        assert len(digest) == 32 and all(ch in "0123456789abcdef" for ch in digest)
    with pytest.raises(ValueError):
        make_key("XXX", "a")


def test_check_and_register_rejects_key_kind_mismatch(a_conn):
    with pytest.raises(ValueError):
        check_and_register(a_conn, make_key("REQ", "r"), "JOB", {})
    with pytest.raises(ValueError):
        check_and_register(a_conn, make_key("JOB", "j"), "FOO", {})


def test_event_idem_check_rejects_kind_prefix_mismatch(a_conn):
    with pytest.raises(sqlite3.IntegrityError):
        a_conn.execute(
            "INSERT INTO event_idem(idem_key,kind,decision_json,created_at_ms,last_hit_at_ms) "
            "VALUES('JOB-x','EVT','{}',1,1)")


def test_assert_schema_fail_fast_on_version_mismatch(a_conn):
    db.assert_schema(a_conn)  # 001 通过
    with pytest.raises(db.SchemaMismatch) as ei:
        db.assert_schema(a_conn, expected_version="002")
    assert "mismatch" in str(ei.value)


def test_assert_schema_does_not_implicitly_migrate(tmp_path):
    """未显式迁移的冷启动必须 fail-fast，且不得隐式建表。"""
    with pytest.raises(db.SchemaMismatch):
        db.setup(profile="A", db_path=str(tmp_path / "cold.db"), allow_migrate=False)
    conn = sqlite3.connect(str(tmp_path / "cold.db"))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "schema_version" not in tables


_ALL_TABLES = {"bundle_version", "event_idem", "clip_hash_archive", "audit_event", "schema_version"}


@pytest.mark.parametrize("profile,own,foreign", [
    ("A", {"content_job", "content_contract", "content_batch", "qc_review"},
     {"play_event", "alert_event", "session_state"}),
    ("B", {"play_event", "session_state", "broadcast_event", "policy_config"},
     {"content_job", "alert_event", "content_contract"}),
    ("M", {"alert_event"}, {"content_job", "play_event", "content_contract"}),
])
def test_init_sql_lib_split_executes(tmp_path, profile, own, foreign):
    """-- @LIB A|B|M|ALL 切分可执行：ALL 表三库各一份，专有表不串库。"""
    conn = db.setup(profile=profile, db_path=str(tmp_path / f"{profile}.db"))
    try:
        db.assert_schema(conn)
        assert db.current_version(conn) == "001"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert _ALL_TABLES <= tables
        assert own <= tables
        assert not (foreign & tables)
    finally:
        conn.close()


def test_init_sql_covers_all_21_tables(tmp_path):
    seen = set()
    for p in ("A", "B", "M"):
        conn = db.setup(profile=p, db_path=str(tmp_path / f"union_{p}.db"))
        try:
            seen |= {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    seen.discard("sqlite_sequence")
    assert len(seen) == 21


def test_single_active_unique_index(a_conn):
    ins = ("INSERT INTO bundle_version"
           "(bundle_version,bundle_id,content_sha256,state,created_at_ms,updated_at_ms) "
           "VALUES(?,?,?,?,?,?)")
    a_conn.execute(ins, ("b1", "id1", "a" * 64, "active", 1, 1))
    with pytest.raises(sqlite3.IntegrityError):
        a_conn.execute(ins, ("b2", "id2", "b" * 64, "active", 2, 2))
    # 约束只锁 active：非 active 状态可共存
    a_conn.execute(ins, ("b3", "id3", "c" * 64, "superseded", 3, 3))
    a_conn.execute(ins, ("b4", "id4", "d" * 64, "rejected", 4, 4))
    n = a_conn.execute("SELECT count(*) FROM bundle_version WHERE state='active'").fetchone()[0]
    assert n == 1


def test_append_only_triggers_block_update_and_delete(a_conn):
    a_conn.execute(
        "INSERT INTO audit_event(event_id,event_type,action,actor,actor_role,actor_source,result,"
        "trace_id,occurred_at,created_at,env) "
        "VALUES('evt-1','bundle_import','activate','console','operator','console','pass',"
        "'trace-1',1,1,'GRAY')")
    with pytest.raises(sqlite3.IntegrityError):
        a_conn.execute("UPDATE audit_event SET action='hacked' WHERE event_id='evt-1'")
    with pytest.raises(sqlite3.IntegrityError):
        a_conn.execute("DELETE FROM audit_event WHERE event_id='evt-1'")
    row = a_conn.execute("SELECT action FROM audit_event WHERE event_id='evt-1'").fetchone()
    assert row["action"] == "activate", "append-only 行不得被篡改"


_CC_COLS = (
    "contract_id,clip_id,schema_version,spec_profile,semantic_intent,semantic_role,semantic_topic,"
    "ref_versions_json,media_sha256,media_fps,seam_ms,produced_by,transcript_speech,transcript_product,"
    "compliance_review,review_mark,implicit_label_json,ai_label_required,created_at_ms,updated_at_ms"
)


def _cc_row(cid, label):
    return (cid, cid, "2.0.0", "bake", "greeting", "ack", "开场", "{}", "c" * 64, 25, 350,
            "rule_matrix", "hi", "p001", "pass", "rv", "{}", label, 1, 1)


def test_content_contract_check_rejects_ai_label_required_false(a_conn):
    sql = f"INSERT INTO content_contract({_CC_COLS}) VALUES({','.join('?' * 20)})"
    a_conn.execute(sql, _cc_row("c1", 1))  # 合法：=1
    for cid, label in (("c2", 0), ("c3", False)):
        with pytest.raises(sqlite3.IntegrityError) as ei:
            a_conn.execute(sql, _cc_row(cid, label))
        assert "ai_label_required" in str(ei.value)
