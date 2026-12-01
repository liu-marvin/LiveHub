"""库存周转：日产率、退役、bundle 轮转（本轮 P2）。

新增只读投影函数只接调用方注入的 A 库 conn，零写入、绝不读写 B 库 clip_policy；
stale_after_ms / max_age_ms / qc_fail_limit 均为工程占位默认值，待产品裁决，
不得固化进硬断言，且全部可由调用方注入覆盖。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from infra.timebase import wall_ms


def daily_rate(conn: sqlite3.Connection, day_start_ms: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM content_contract WHERE created_at_ms >= ?", (day_start_ms,)
    ).fetchone()
    return int(row["n"])


def retire(conn: sqlite3.Connection, clip_id: str) -> None:
    """旧版 A 库辅助函数：退役归档行（clip_hash_archive @LIB ALL）。

    ``clip_policy`` 属于 @LIB B，在 A 连接上不存在；需要
    B 侧标记的调用方必须将 ``conn_b`` 传给 :func:`retire_clips`。
    """
    conn.execute(
        "UPDATE clip_hash_archive SET retired_at_ms=? "
        "WHERE clip_id=? AND retired_at_ms IS NULL", (wall_ms(), clip_id))


def retire_clips(
    conn_a: sqlite3.Connection,
    clip_ids: tuple[str, ...] | list[str],
    *,
    conn_b: sqlite3.Connection | None = None,
    now_ms: int | None = None,
) -> dict[str, int]:
    """真正退役片段：在 A 归档和 B policy 中都写入 retired_at_ms。

    幂等：已退役的行会被跳过。返回真实的行数，
    绝不伪造成功。缺少 ``conn_b`` 意味着 B 侧标记不会
    写入，并报告为 ``policy_updated=0``（显式，而非静默）。
    """
    ts = int(now_ms) if now_ms is not None else wall_ms()
    archive_updated = 0
    policy_updated = 0
    for clip_id in clip_ids:
        cur = conn_a.execute(
            "UPDATE clip_hash_archive SET retired_at_ms=? "
            "WHERE clip_id=? AND retired_at_ms IS NULL", (ts, str(clip_id)))
        archive_updated += int(cur.rowcount)
        if conn_b is not None:
            cur_b = conn_b.execute(
                "UPDATE clip_policy SET retired_at_ms=?, updated_at_ms=? "
                "WHERE clip_id=? AND retired_at_ms IS NULL", (ts, ts, str(clip_id)))
            policy_updated += int(cur_b.rowcount)
    return {
        "requested": len(clip_ids),
        "archive_updated": archive_updated,
        "policy_updated": policy_updated,
        "retired_at_ms": ts,
    }


def active_bundle_versions(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT bundle_version FROM bundle_version WHERE state='active' ORDER BY activated_at_ms DESC"
    ).fetchall()
    return [r["bundle_version"] for r in rows]


@dataclass(frozen=True)
class InventorySnapshot:
    total_clips: int
    retired_clips: int
    active_clips: int
    daily_new_clips: int
    active_bundle_version: str
    bundle_count: int
    snapshot_at_ms: int


@dataclass(frozen=True)
class RotationStatus:
    active_version: str
    active_activated_at_ms: int
    newest_version: str
    newest_created_at_ms: int
    only_old_bundle: bool
    reason: str


REASON_NO_ACTIVE = "no_active"
REASON_OLD = "active_points_to_old_bundle"
REASON_LATEST = "active_points_to_latest_bundle"


def inventory_snapshot(
    conn: sqlite3.Connection, *, day_start_ms: int = 0, now_ms: int | None = None
) -> InventorySnapshot:
    """只读 A 库投影，零写入；退役动作仅返回候选，不落库、不切 ACTIVE。

    汇总库存周转投影快照；day_start_ms / now_ms 均可由调用方注入，
    day_start_ms=0 为工程占位默认值，待产品裁决，不得固化进硬断言；
    now_ms 缺省取墙钟毫秒。
    """
    total_clips = int(conn.execute("SELECT COUNT(*) FROM content_contract").fetchone()[0])
    retired_clips = int(
        conn.execute("SELECT COUNT(*) FROM clip_hash_archive WHERE retired_at_ms IS NOT NULL").fetchone()[0]
    )
    active_row = conn.execute(
        "SELECT bundle_version, clip_count FROM bundle_version WHERE state='active' LIMIT 1"
    ).fetchone()
    daily_new_clips = int(
        conn.execute(
            "SELECT COUNT(*) FROM content_contract WHERE created_at_ms >= ?", (day_start_ms,)
        ).fetchone()[0]
    )
    bundle_count = int(conn.execute("SELECT COUNT(*) FROM bundle_version").fetchone()[0])
    return InventorySnapshot(
        total_clips=total_clips,
        retired_clips=retired_clips,
        active_clips=int(active_row[1] or 0) if active_row is not None else 0,
        daily_new_clips=daily_new_clips,
        active_bundle_version=str(active_row[0]) if active_row is not None else "",
        bundle_count=bundle_count,
        snapshot_at_ms=int(now_ms) if now_ms is not None else wall_ms(),
    )


def rotation_status(
    conn: sqlite3.Connection, *, stale_after_ms: int = 86_400_000, now_ms: int | None = None
) -> RotationStatus:
    """只读 A 库投影，零写入；退役动作仅返回候选，不落库、不切 ACTIVE。

    三态「只播旧包」判定（AC-4 冻结）：
      ① 无 ACTIVE（含空库 / 全 inactive）→ only_old_bundle=False, REASON_NO_ACTIVE，
        active_* 全为 0/""，结构化空结果、不抛错、不伪造 ACTIVE；
      ② 有 ACTIVE 且指向旧包（版本不等，且最新包创建晚于激活 或 创建与激活时间差超过
        stale_after_ms；两种情形统一 REASON_OLD）→ True, REASON_OLD；
      ③ 有 ACTIVE 且指向最新 → False, REASON_LATEST。
    stale_after_ms 默认 86_400_000 为工程占位值，待产品裁决，不得固化进硬断言；
    保持参数化入参、可由调用方注入，禁止在模块内固化为判据常量。
    now_ms 为可注入时钟接口，判定依据全部来自库内时间戳，不读取墙钟。
    """
    # now_ms 保留为可注入时钟接口：判定严格依据库内时间戳，保持可重放、可审计。
    active_row = conn.execute(
        "SELECT bundle_version, activated_at_ms FROM bundle_version WHERE state='active' LIMIT 1"
    ).fetchone()
    newest_row = conn.execute(
        "SELECT bundle_version, created_at_ms FROM bundle_version "
        "ORDER BY created_at_ms DESC, bundle_version DESC LIMIT 1"
    ).fetchone()

    active_version = str(active_row[0]) if active_row is not None else ""
    active_activated_at_ms = int(active_row[1] or 0) if active_row is not None else 0
    newest_version = str(newest_row[0]) if newest_row is not None else ""
    newest_created_at_ms = int(newest_row[1] or 0) if newest_row is not None else 0

    if active_row is None:
        only_old_bundle, reason = False, REASON_NO_ACTIVE
    elif newest_version != active_version and (
        newest_created_at_ms > active_activated_at_ms
        or newest_created_at_ms - active_activated_at_ms > stale_after_ms
    ):
        only_old_bundle, reason = True, REASON_OLD
    else:
        only_old_bundle, reason = False, REASON_LATEST

    return RotationStatus(
        active_version=active_version,
        active_activated_at_ms=active_activated_at_ms,
        newest_version=newest_version,
        newest_created_at_ms=newest_created_at_ms,
        only_old_bundle=only_old_bundle,
        reason=reason,
    )


def retirement_candidates(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
    max_age_ms: int = 2_592_000_000,
    qc_fail_limit: int = 1,
) -> tuple[str, ...]:
    """只读 A 库投影，零写入；退役动作仅返回候选，不落库、不切 ACTIVE。

    候选 = content_contract.created_at_ms 老化的 clip 与 qc_review.result='fail'
    计数达阈值的 clip 的并集，排除 clip_hash_archive 中 retired_at_ms 非空者
    （已 retired 不重复入列）；返回按 clip_id 升序的确定性 tuple，三库零变化。
    真实退档动作（写 retired_at_ms / 从 ACTIVE bundle 移除 / hash 归档）整体 Out of Scope，
    本轮不执行；既有 retire() 原样保留、不调用。
    max_age_ms / qc_fail_limit 均为工程占位默认值，待产品裁决，不得固化进硬断言；
    now_ms / max_age_ms / qc_fail_limit 均可由调用方注入，now_ms 缺省取墙钟毫秒。
    """
    cutoff_ms = (int(now_ms) if now_ms is not None else wall_ms()) - max_age_ms
    aged = {
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT clip_id FROM content_contract WHERE created_at_ms < ?", (cutoff_ms,)
        ).fetchall()
    }
    failed = {
        str(row[0])
        for row in conn.execute(
            "SELECT clip_id FROM qc_review WHERE result='fail' "
            "GROUP BY clip_id HAVING COUNT(*) >= ?",
            (qc_fail_limit,),
        ).fetchall()
    }
    already_retired = {
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT clip_id FROM clip_hash_archive WHERE retired_at_ms IS NOT NULL"
        ).fetchall()
    }
    return tuple(sorted((aged | failed) - already_retired))
