"""仅追加（append-only）的审计写入器：填充 audit_event 的每一个业务列。

紧急刹车 / 回滚审计绝不能复用 16 列的 infra
告警辅助函数：这条捷径携带的 actor 语义并不适合
本表。身份来自真实调用方数据 / 挂钟时间；本模块中
不存在任何诸如 'system' 或 'unknown' 的占位符。

严格遵循 DDL 的约定：
  * 26 个显式列；audit_id 省略，留给 AUTOINCREMENT。
  * occurred_at / created_at 不带 '_ms' 后缀（仍是毫秒整数）。
  * INSERT OR IGNORE 是两个 append-only 触发器下
    唯一可用的幂等插入；重放计入 event_idem，绝不在这里计数。
  * elapsed_ms 镜像 latency_ms；env 没有 DEFAULT，由调用方提供。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from infra.timebase import mono_ns, wall_ms

# 26 个显式列，严格按 migrations/001_init.sql:48 的顺序排列。
# audit_id（INTEGER PRIMARY KEY AUTOINCREMENT）有意省略。
_AUDIT_COLUMNS = (
    "event_id", "event_type", "action", "actor", "actor_role",
    "actor_source", "subject_type", "subject_id", "target_clip_id",
    "bundle_version", "result", "reason", "matched_rule", "request_ts_ms",
    "effective_ts_ms", "latency_ms", "elapsed_ms", "policy_version",
    "trace_id", "room_id", "before_json", "after_json", "occurred_at",
    "created_at", "env", "action_kind",
)
_AUDIT_SQL = (
    "INSERT OR IGNORE INTO audit_event (" + ",".join(_AUDIT_COLUMNS) + ") "
    "VALUES (" + ",".join("?" for _ in _AUDIT_COLUMNS) + ")"
)


def stamp_mono() -> int:
    """用于 CP-09 延迟测量的单调起始标记。"""
    return mono_ns()


def write_audit(
    conn: sqlite3.Connection,
    *,
    event_id: str,
    event_type: str,
    action: str,
    actor: str,
    actor_role: str,
    actor_source: str,
    result: str,
    reason: str | None,
    request_ts_ms: int | None,
    effective_ts_ms: int | None,
    latency_ms: int | None,
    trace_id: str,
    room_id: str,
    target_clip_id: str | None,
    bundle_version: str | None,
    before_json: str | None,
    after_json: str | None,
    action_kind: str | None,
    policy_version: str | None,
    env: str,
) -> int:
    """插入一条填满所有列的审计行；返回新的 audit_id。

    D-B3：request_ts_ms / effective_ts_ms 是由调用方提供的挂钟值；
    latency_ms 来自 mono_delta_ms；elapsed_ms 仅为面板镜像
    latency_ms。不引入任何新列。
    """
    occurred = int(effective_ts_ms) if effective_ts_ms is not None else wall_ms()
    values: tuple[Any, ...] = (
        event_id, event_type, action, actor, actor_role, actor_source,
        "session",            # subject_type：服务端分类
        room_id,              # subject_id：真实的房间范围
        target_clip_id, bundle_version, result, reason,
        None,                 # matched_rule：B 侧没有规则引擎
        request_ts_ms, effective_ts_ms, latency_ms,
        latency_ms,           # elapsed_ms == latency_ms（D-B3）
        policy_version, trace_id, room_id, before_json, after_json,
        occurred, occurred, env, action_kind,
    )
    cur = conn.execute(_AUDIT_SQL, values)
    if cur.rowcount == 1:
        return int(cur.lastrowid)
    # 重放（相同的稳定 event_id）：回读原始行，而不是尝试
    # UPDATE——append-only 触发器会拒绝 UPDATE。
    row = conn.execute(
        "SELECT audit_id FROM audit_event WHERE event_id=?", (event_id,),
    ).fetchone()
    if row is None:
        raise sqlite3.IntegrityError(
            f"audit insert refused by table constraints: {event_id}")
    return int(row["audit_id"])
