"""V4 增量：inventory_turnover 扩展函数的单元 / 契约测试（A 库只读，tmp_path 落库）。

覆盖 AC-1 确定性、AC-3 退役候选零写入、AC-4 轮换三态、AC-5 库存快照精确计数、
AC-10 不弱化既有（daily_rate / active_bundle_versions 仍可用）。

所有 DB 均落在 tmp_path；A 库（DDL `@LIB A` + `@LIB ALL`）**没有** clip_policy /
cooldown_state（二者标注 `@LIB B`），因此本文件不引用它们，也不调用既有 retire()。
真实退档动作 Out of Scope：本文件不断言任何写入，只断言三张业务表零变化。
"""
from __future__ import annotations

import hashlib
import inspect
import re
import sqlite3

import pytest

from content_factory import inventory_turnover as it
from infra import db
from infra.timebase import wall_ms

_TRACKED_TABLES = ("content_contract", "clip_hash_archive", "qc_review", "bundle_version")


def _hex64(seed: str) -> str:
    """确定性 64 位 hex，满足 media_sha256 / content_sha256 的 length=64 CHECK。"""
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


_CC_COLS = (
    "contract_id,clip_id,schema_version,spec_profile,semantic_intent,semantic_role,semantic_topic,"
    "bundle_version,ref_versions_json,media_sha256,media_fps,seam_ms,produced_by,transcript_speech,"
    "transcript_product,compliance_review,review_mark,implicit_label_json,ai_label_required,license_id,"
    "created_at_ms,updated_at_ms"
)
_CC_INSERT = f"INSERT INTO content_contract({_CC_COLS}) VALUES({','.join(['?'] * 22)})"

_BV_COLS = (
    "bundle_version,bundle_id,content_sha256,state,prev_version,ref_count,retained_until_ms,"
    "projection_dirty,checksums_sha256,clip_count,implicit_label_count,activated_at_ms,"
    "created_at_ms,updated_at_ms"
)
_BV_INSERT = f"INSERT INTO bundle_version({_BV_COLS}) VALUES({','.join(['?'] * 14)})"

_ARCHIVE_INSERT = (
    "INSERT INTO clip_hash_archive"
    "(clip_id,media_sha256,contract_id,bundle_version,retired_at_ms,created_at_ms) "
    "VALUES(?,?,?,?,?,?)"
)
_QC_INSERT = (
    "INSERT INTO qc_review"
    "(review_id,clip_id,spec_profile,checks_json,result,implicit_label_checked,reviewer,"
    "created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?)"
)


def _insert_contract(conn: sqlite3.Connection, clip_id: str, *, created_at_ms: int = 1_000,
                     bundle_version: str = "") -> None:
    """满足全部 NOT NULL + CHECK 的最小合法 content_contract 行。"""
    conn.execute(_CC_INSERT, (
        f"ct-{clip_id}", clip_id, "2.0.0", "bake", "greeting", "ack", "开场",
        bundle_version, "{}", _hex64(f"media-{clip_id}"), 25, 350, "rule_matrix",
        "欢迎来到直播间", "p001", "pass", "rv-ok", "{}", 1, "lic-001",
        created_at_ms, created_at_ms,
    ))


def _insert_bundle(conn: sqlite3.Connection, version: str, *, state: str = "built",
                   clip_count: int = 0, created_at_ms: int = 1_000,
                   activated_at_ms: int | None = None) -> None:
    """满足全部 NOT NULL + CHECK 的最小合法 bundle_version 行。"""
    conn.execute(_BV_INSERT, (
        version, f"bid-{version}", _hex64(f"bundle-{version}"), state,
        "", 0, None, 0, "{}", clip_count, 0, activated_at_ms,
        created_at_ms, created_at_ms,
    ))


def _insert_archive(conn: sqlite3.Connection, clip_id: str, *,
                    retired_at_ms: int | None = None) -> None:
    conn.execute(_ARCHIVE_INSERT, (
        clip_id, _hex64(f"archive-{clip_id}"), f"ct-{clip_id}", "",
        retired_at_ms, 1_000,
    ))


def _insert_qc(conn: sqlite3.Connection, review_id: str, clip_id: str, result: str) -> None:
    conn.execute(_QC_INSERT, (
        review_id, clip_id, "bake", "{}", result, 1, "auto", 1_000, 1_000,
    ))


def _table_state(conn: sqlite3.Connection) -> dict[str, tuple[int, tuple[tuple, ...]]]:
    state: dict[str, tuple[int, tuple[tuple, ...]]] = {}
    for table in _TRACKED_TABLES:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
        state[table] = (len(rows), tuple(tuple(r) for r in rows))
    return state


@pytest.fixture()
def a_conn(tmp_path):
    conn = db.setup(profile="A", db_path=str(tmp_path / "a.db"))
    assert conn.row_factory is sqlite3.Row, "A 库连接应为 sqlite3.Row"
    yield conn
    conn.close()


def _seed_retirement_data(conn: sqlite3.Connection) -> None:
    """now_ms=1_000_000 / max_age_ms=10_000 => cutoff=990_000。"""
    _insert_contract(conn, "c-old", created_at_ms=1_000)           # 超龄
    _insert_contract(conn, "c-new", created_at_ms=999_000)          # 未超龄
    _insert_contract(conn, "c-retired", created_at_ms=1_000)        # 超龄但已退役
    _insert_contract(conn, "c-archive-null", created_at_ms=1_000)   # 超龄，archive 行 retired=NULL
    _insert_contract(conn, "c-qc", created_at_ms=999_000)           # 未超龄，QC fail
    _insert_archive(conn, "c-retired", retired_at_ms=5_000)
    _insert_archive(conn, "c-archive-null", retired_at_ms=None)
    _insert_qc(conn, "rv-1", "c-qc", "fail")
    _insert_qc(conn, "rv-2", "c-new", "pass")
    _insert_qc(conn, "rv-3", "c-retired", "fail")


# ---------------------------------------------------------------------------
# 环境 / DDL 约束护栏
# ---------------------------------------------------------------------------

def test_a_profile_has_no_clip_policy_table(a_conn) -> None:
    tables = {r[0] for r in a_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "clip_policy" not in tables, "clip_policy 是 @LIB B，A 库连接上不存在"
    assert "cooldown_state" not in tables
    assert {"content_contract", "bundle_version", "clip_hash_archive", "qc_review"} <= tables


# ---------------------------------------------------------------------------
# AC-5：inventory_snapshot
# ---------------------------------------------------------------------------

def test_ac5_inventory_snapshot_empty_db_structured_zeros(a_conn) -> None:
    snap = it.inventory_snapshot(a_conn, day_start_ms=0, now_ms=777)
    assert snap == it.InventorySnapshot(
        total_clips=0, retired_clips=0, active_clips=0, daily_new_clips=0,
        active_bundle_version="", bundle_count=0, snapshot_at_ms=777,
    ), "空库全 0 / 空串，不抛错、不伪造 ACTIVE"


def test_ac5_inventory_snapshot_exact_counts_with_known_rows(a_conn) -> None:
    for i, clip in enumerate(("c1", "c2", "c3", "c4"), start=1):
        _insert_contract(a_conn, clip, created_at_ms=100 * i, bundle_version="bv-active")
    _insert_archive(a_conn, "c1", retired_at_ms=5_000)
    _insert_archive(a_conn, "c2", retired_at_ms=None)
    _insert_bundle(a_conn, "bv-old", state="superseded", created_at_ms=100, clip_count=3)
    _insert_bundle(a_conn, "bv-active", state="active", created_at_ms=200,
                   activated_at_ms=210, clip_count=7)
    _insert_bundle(a_conn, "bv-new", state="built", created_at_ms=300, clip_count=11)
    snap = it.inventory_snapshot(a_conn, day_start_ms=250, now_ms=999_999)
    assert snap.total_clips == 4
    assert snap.retired_clips == 1, "仅 retired_at_ms 非空的行计入"
    assert snap.active_clips == 7, "ACTIVE 行的 clip_count"
    assert snap.daily_new_clips == 2, "created_at_ms >= 250 的是 300 / 400 两行"
    assert snap.active_bundle_version == "bv-active"
    assert snap.bundle_count == 3
    assert snap.snapshot_at_ms == 999_999
    assert snap == it.inventory_snapshot(a_conn, day_start_ms=250, now_ms=999_999), "AC-1 确定性"


def test_ac5_inventory_snapshot_default_now_ms_uses_wall_clock(a_conn) -> None:
    before = wall_ms()
    snap = it.inventory_snapshot(a_conn)
    after = wall_ms()
    assert before <= snap.snapshot_at_ms <= after, "now_ms 缺省取墙钟毫秒"
    assert int(snap.snapshot_at_ms) == snap.snapshot_at_ms


def test_ac5_inventory_snapshot_is_read_only(a_conn) -> None:
    _insert_contract(a_conn, "c1", created_at_ms=100)
    before_changes = a_conn.total_changes
    before_state = _table_state(a_conn)
    for _ in range(3):
        it.inventory_snapshot(a_conn, now_ms=42)
    assert a_conn.total_changes == before_changes, "只读查询不得产生任何写入"
    assert _table_state(a_conn) == before_state


def test_existing_daily_rate_and_active_bundle_versions_still_work(a_conn) -> None:
    """AC-10：扩展不得破坏既有三函数中的两个只读函数（retire() 按 Won't 原样保留、不调用）。"""
    for i, clip in enumerate(("c1", "c2", "c3"), start=1):
        _insert_contract(a_conn, clip, created_at_ms=100 * i)
    _insert_bundle(a_conn, "bv-a", state="active", activated_at_ms=10, clip_count=2)
    _insert_bundle(a_conn, "bv-b", state="built", created_at_ms=20)
    assert it.daily_rate(a_conn, 200) == 2
    assert it.active_bundle_versions(a_conn) == ["bv-a"]


# ---------------------------------------------------------------------------
# AC-4：rotation_status 三态（PM 冻结 DDL / 基线原文，主理人裁决 A-1）
# ---------------------------------------------------------------------------

def test_ac4_rotation_status_constants_exact_values() -> None:
    assert it.REASON_NO_ACTIVE == "no_active"
    assert it.REASON_OLD == "active_points_to_old_bundle"
    assert it.REASON_LATEST == "active_points_to_latest_bundle"


def test_ac4_rotation_status_no_active_empty_db(a_conn) -> None:
    status = it.rotation_status(a_conn, now_ms=1_000)
    assert status.only_old_bundle is False, "无「播」不成立「只播旧包」判定（AC-4 / 裁决 A-1）"
    assert status.reason == it.REASON_NO_ACTIVE == "no_active"
    assert status.active_version == ""
    assert status.active_activated_at_ms == 0
    assert status == it.rotation_status(a_conn, now_ms=1_000), "结构化空结果必须确定性、不抛错"


def test_ac4_rotation_status_all_inactive_no_active(a_conn) -> None:
    _insert_bundle(a_conn, "bv-1", state="built", created_at_ms=100)
    _insert_bundle(a_conn, "bv-2", state="superseded", created_at_ms=200)
    _insert_bundle(a_conn, "bv-3", state="rejected", created_at_ms=300)
    status = it.rotation_status(a_conn)
    assert status.only_old_bundle is False
    assert status.reason == "no_active", "全 inactive：不抛错、不伪造 ACTIVE"
    assert status.active_version == ""
    assert status.active_activated_at_ms == 0


def test_ac4_rotation_status_active_points_to_latest(a_conn) -> None:
    _insert_bundle(a_conn, "bv-1", state="built", created_at_ms=100)
    _insert_bundle(a_conn, "bv-2", state="active", created_at_ms=200, activated_at_ms=210)
    status = it.rotation_status(a_conn, stale_after_ms=0, now_ms=999)
    assert status.only_old_bundle is False
    assert status.reason == it.REASON_LATEST == "active_points_to_latest_bundle"
    assert status.active_version == "bv-2"
    assert status.active_activated_at_ms == 210
    assert status.newest_version == "bv-2"
    assert status.newest_created_at_ms == 200


def test_ac4_rotation_status_active_points_to_old_bundle(a_conn) -> None:
    # 单一 active 部分唯一索引：两行 bundle 中只有 bv-old 是 active
    _insert_bundle(a_conn, "bv-old", state="active", created_at_ms=100, activated_at_ms=110)
    _insert_bundle(a_conn, "bv-new", state="built", created_at_ms=900)
    status = it.rotation_status(a_conn, stale_after_ms=10**12, now_ms=1_000)
    assert status.only_old_bundle is True
    assert status.reason == it.REASON_OLD == "active_points_to_old_bundle"
    assert status.active_version == "bv-old"
    assert status.newest_version == "bv-new"


def test_ac4_three_states_are_mutually_distinct_and_deterministic(tmp_path) -> None:
    conns = [
        db.setup(profile="A", db_path=str(tmp_path / f"{name}.db"))
        for name in ("empty", "latest", "old")
    ]
    try:
        _insert_bundle(conns[1], "bv-1", state="active", created_at_ms=200, activated_at_ms=210)
        _insert_bundle(conns[2], "bv-old", state="active", created_at_ms=100, activated_at_ms=110)
        _insert_bundle(conns[2], "bv-new", state="built", created_at_ms=900)
        statuses = [it.rotation_status(c, now_ms=1_000) for c in conns]
        assert [s.reason for s in statuses] == [
            "no_active", "active_points_to_latest_bundle", "active_points_to_old_bundle",
        ]
        assert [s.only_old_bundle for s in statuses] == [False, False, True]
        assert len({s.reason for s in statuses}) == 3, "三态 reason 必须互不相同"
        for idx, conn in enumerate(conns):
            assert it.rotation_status(conn, now_ms=1_000) == statuses[idx], "AC-1 逐字段确定性"
    finally:
        for conn in conns:
            conn.close()


def test_ac4_rotation_status_now_ms_injection_is_deterministic(a_conn) -> None:
    _insert_bundle(a_conn, "bv-old", state="active", created_at_ms=100, activated_at_ms=110)
    _insert_bundle(a_conn, "bv-new", state="built", created_at_ms=900)
    assert it.rotation_status(a_conn, now_ms=0) == it.rotation_status(a_conn, now_ms=10**15)


def test_ac4_rotation_status_is_read_only(a_conn) -> None:
    _insert_bundle(a_conn, "bv-old", state="active", created_at_ms=100, activated_at_ms=110)
    _insert_bundle(a_conn, "bv-new", state="built", created_at_ms=900)
    before_changes = a_conn.total_changes
    before_state = _table_state(a_conn)
    for _ in range(3):
        it.rotation_status(a_conn, now_ms=1)
    assert a_conn.total_changes == before_changes
    assert _table_state(a_conn) == before_state


# ---------------------------------------------------------------------------
# AC-3：retirement_candidates 确定性 / 排除已退役 / 只读零写入
# ---------------------------------------------------------------------------

def test_ac3_retirement_candidates_empty_db(a_conn) -> None:
    assert it.retirement_candidates(a_conn, now_ms=1_000_000) == ()


def test_ac3_retirement_candidates_defaults_are_callable_on_empty_db(a_conn) -> None:
    assert it.retirement_candidates(a_conn) == (), "空库 + 默认参数返回 ()，不抛错"


def test_ac3_retirement_candidates_union_minus_retired_exact(a_conn) -> None:
    _seed_retirement_data(a_conn)
    got = it.retirement_candidates(a_conn, now_ms=1_000_000, max_age_ms=10_000)
    assert got == ("c-archive-null", "c-old", "c-qc"), "超龄 ∪ QC fail，排除已退役，确定性升序"
    assert isinstance(got, tuple)
    assert got == it.retirement_candidates(a_conn, now_ms=1_000_000, max_age_ms=10_000), \
        "AC-3 重复调用结果相同"


def test_ac3_retirement_candidates_qc_fail_limit_boundary(a_conn) -> None:
    for clip in ("q1", "q2"):
        _insert_contract(a_conn, clip, created_at_ms=999_000)
    _insert_qc(a_conn, "rv-a", "q1", "fail")
    _insert_qc(a_conn, "rv-b", "q2", "fail")
    _insert_qc(a_conn, "rv-c", "q2", "fail")
    kwargs = {"now_ms": 1_000_000, "max_age_ms": 10_000}
    assert it.retirement_candidates(a_conn, qc_fail_limit=1, **kwargs) == ("q1", "q2")
    assert it.retirement_candidates(a_conn, qc_fail_limit=2, **kwargs) == ("q2",)
    assert it.retirement_candidates(a_conn, qc_fail_limit=3, **kwargs) == ()


def test_ac3_retirement_candidates_three_tables_zero_change(a_conn) -> None:
    _seed_retirement_data(a_conn)
    before_changes = a_conn.total_changes
    before_state = _table_state(a_conn)
    first = it.retirement_candidates(a_conn, now_ms=1_000_000, max_age_ms=10_000)
    second = it.retirement_candidates(a_conn, now_ms=1_000_000, max_age_ms=10_000)
    assert first == second, "AC-3 确定性"
    assert a_conn.total_changes == before_changes, "执行前后 total_changes 不变（零写入）"
    assert _table_state(a_conn) == before_state, "四张相关表行数与内容逐行一致"
    for table, (count, _rows) in before_state.items():
        now_count = a_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert now_count == count, f"{table} 行数不变"
    assert first == ("c-archive-null", "c-old", "c-qc")


def test_retirement_candidates_does_not_reference_clip_policy_or_write_sql(a_conn) -> None:
    write_sql = re.compile(r"\b(UPDATE|INSERT|DELETE|REPLACE|DROP|CREATE|ALTER)\b", re.IGNORECASE)
    for fn in (it.inventory_snapshot, it.rotation_status, it.retirement_candidates):
        src = inspect.getsource(fn)
        assert "clip_policy" not in src, "A 库无 clip_policy（DDL @LIB B），新增函数不得引用"
        assert write_sql.search(src) is None, f"{fn.__name__} 只能做只读查询"
    tables = {r[0] for r in a_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "clip_policy" not in tables, "测试环境确实没有 clip_policy 表"
