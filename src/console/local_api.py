"""Shell 本地的只读操作面（不导入任何 A/B 模块）。

* ``/api/audit``  -> B 库 ``audit_event``（@LIB ALL：B 中存在一份副本）。
  时间真相是 AUTOINCREMENT 的 ``audit_id``；``occurred_at`` /
  ``created_at`` 列（不带 ``_ms`` 后缀）仅用于显示 / 辅助过滤，
  绝不用于排序。
* ``/api/alerts`` -> 仅 M 库 ``alert_event``（@LIB M：B 既没有该表，
  也没有它的 append-only 触发器）。
* ``/api/debug/*``-> 仅 shell 的快照；已脱敏；仅 GRAY，LIVE 返回 404。

连接是真正的只读：``sqlite3.connect("file:<abs>?mode=ro", uri=True)``
加上 ``PRAGMA query_only=ON``。刻意不使用共享 DB 连接辅助函数：
它会无条件执行 ``PRAGMA journal_mode=WAL``（一次写入）、
mkdir 父目录并可能创建空 DB 文件——这些真实副作用
都是 console 只读面所不允许的。DB 文件缺失会让 ``mode=ro``
抛出 ``sqlite3.OperationalError``；每个处理器都将其转换为 503
信封，绝不是裸 500。不迁移、不 ``assert_schema``、不写表。

路径来自策略 ``db_path_b`` / ``db_path_m``，相对于仓库根解析
（与迁移脚本相同的仓库根基准），绝不取自任何 connect()
默认值（那总是指向 A 库）。所有 SQL 都是参数化的：
只拼接常量子句片段，用户值始终用 ``?`` 绑定。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shared_core.policy_config import get as policy_get
from shared_core.policy_config import server_snapshot

from .envelope import envelope_payload
from .routes import (
    ALERTS_PATH,
    AUDIT_PATH,
    DEBUG_ACTIVE_BUNDLE_PATH,
    DEBUG_RATELIMIT_PATH,
    METRICS_CLIPS_PATH,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_DB_PATH_B = "data/broadcast_director_b.db"
_DB_PATH_M = "data/monitor_m.db"

# 显式列清单 = 脱敏白名单。
# audit_event：occurred_at / created_at 不带 _ms 后缀（下面的 *_ms 列
# 是 001_init.sql 中定义的不同、独立的审计时间戳）。
# alert_event.detail_json 刻意不选（可能携带目标 URL）。
_AUDIT_COLUMNS = (
    "audit_id, event_id, event_type, action, actor, actor_role, actor_source, "
    "subject_type, subject_id, target_clip_id, bundle_version, result, reason, "
    "matched_rule, request_ts_ms, effective_ts_ms, latency_ms, elapsed_ms, "
    "policy_version, trace_id, room_id, before_json, after_json, occurred_at, "
    "created_at, env, action_kind"
)
_ALERT_COLUMNS = (
    "alert_id, event_type, severity, channel, room_id, trace_id, delivered, "
    "occurred_at, created_at"
)


@dataclass(frozen=True)
class LocalResult:
    status_code: int
    payload: dict


def _readonly_conn(path_value: str | Path, default: str) -> sqlite3.Connection:
    """真正的只读连接。文件缺失 -> sqlite3.OperationalError。

    无 WAL PRAGMA、无 mkdir、无文件创建、无迁移副作用。
    """
    root = Path(__file__).resolve().parents[2]
    p = Path(str(path_value or default))
    p = p if p.is_absolute() else root / p
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _server_env() -> str:
    """来自真实运行时的服务端写入 env；绝不信任客户端值。"""
    return str(server_snapshot()["env"])


def _parse_common(query: dict[str, str], trace_id: str) -> tuple[int, int | None] | LocalResult:
    try:
        limit = int(query.get("limit", str(DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return LocalResult(422, envelope_payload(422, "limit must be an integer", None, trace_id))
    limit = max(1, min(MAX_LIMIT, limit))
    cursor: int | None = None
    if query.get("cursor") not in (None, ""):
        try:
            cursor = int(query["cursor"])
        except (TypeError, ValueError):
            return LocalResult(422, envelope_payload(422, "cursor must be an integer", None, trace_id))
    return limit, cursor


def _rows(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...]) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, args).fetchall()]


def _audit(query: dict[str, str], policy: dict | None, trace_id: str) -> LocalResult:
    parsed = _parse_common(query, trace_id)
    if isinstance(parsed, LocalResult):
        return parsed
    limit, cursor = parsed

    raw_order = (query.get("order") or "asc").strip().lower()
    if raw_order == "asc":
        order_dir = "ASC"
        cursor_op = ">"
    elif raw_order == "desc":
        order_dir = "DESC"
        cursor_op = "<"
    else:
        return LocalResult(
            422,
            envelope_payload(422, "order must be 'asc' or 'desc'", None, trace_id),
        )

    # 只拼接常量子句片段；每个用户值都被绑定。
    clauses: list[str] = []
    args: list[Any] = []
    if cursor is not None:
        clauses.append(f"audit_id {cursor_op} ?")
        args.append(cursor)
    if query.get("env"):
        clauses.append("env = ?")
        args.append(query["env"])
    if query.get("event_type"):
        clauses.append("event_type = ?")
        args.append(query["event_type"])
    if query.get("since") not in (None, ""):
        try:
            since = int(query["since"])
        except (TypeError, ValueError):
            return LocalResult(422, envelope_payload(422, "since must be an integer", None, trace_id))
        # occurred_at 仅是辅助过滤条件；绝不作为排序键。
        clauses.append("occurred_at >= ?")
        args.append(since)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    path_b = policy_get("db_path_b", _DB_PATH_B, policy)
    try:
        conn = _readonly_conn(path_b, _DB_PATH_B)
    except (sqlite3.Error, OSError) as exc:
        return LocalResult(503, envelope_payload(503, f"audit DB unavailable: {exc}", None, trace_id))
    try:
        # ORDER BY audit_id：AUTOINCREMENT id 是唯一的时间真相。
        # occurred_at 仅用于显示 / 辅助过滤返回，绝不排序。
        rows = _rows(
            conn,
            f"SELECT {_AUDIT_COLUMNS} FROM audit_event{where} ORDER BY audit_id {order_dir} LIMIT ?",
            tuple(args) + (limit + 1,),
        )
        total_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM audit_event{where}", tuple(args)
        ).fetchone()
        total = int(total_row["n"]) if total_row else 0
    except sqlite3.Error as exc:
        return LocalResult(503, envelope_payload(503, f"audit query failed: {exc}", None, trace_id))
    finally:
        conn.close()

    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = items[-1]["audit_id"] if has_more and items else None
    data = {
        "items": items,
        "next_cursor": next_cursor,
        "total": total,
        "order_by": f"audit_id {order_dir}",
        "note": "occurred_at is display-only / auxiliary filter; audit_id is the time truth",
        "env": _server_env(),
    }
    return LocalResult(200, envelope_payload(0, "ok", data, trace_id))


def _alerts(query: dict[str, str], policy: dict | None, trace_id: str) -> LocalResult:
    parsed = _parse_common(query, trace_id)
    if isinstance(parsed, LocalResult):
        return parsed
    limit, cursor = parsed

    clauses: list[str] = []
    args: list[Any] = []
    if cursor is not None:
        clauses.append("alert_id > ?")
        args.append(cursor)
    if query.get("since") not in (None, ""):
        try:
            since = int(query["since"])
        except (TypeError, ValueError):
            return LocalResult(422, envelope_payload(422, "since must be an integer", None, trace_id))
        clauses.append("occurred_at >= ?")
        args.append(since)
    if query.get("severity"):
        clauses.append("severity = ?")
        args.append(query["severity"])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    # 仅 M 库：alert_event 在 B 中不存在（@LIB M）。
    path_m = policy_get("db_path_m", _DB_PATH_M, policy)
    try:
        conn = _readonly_conn(path_m, _DB_PATH_M)
    except (sqlite3.Error, OSError) as exc:
        return LocalResult(503, envelope_payload(503, f"alerts DB unavailable: {exc}", None, trace_id))
    try:
        rows = _rows(
            conn,
            f"SELECT {_ALERT_COLUMNS} FROM alert_event{where} ORDER BY alert_id ASC LIMIT ?",
            tuple(args) + (limit + 1,),
        )
        total_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM alert_event{where}", tuple(args)
        ).fetchone()
        total = int(total_row["n"]) if total_row else 0
    except sqlite3.Error as exc:
        return LocalResult(503, envelope_payload(503, f"alerts query failed: {exc}", None, trace_id))
    finally:
        conn.close()

    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = items[-1]["alert_id"] if has_more and items else None
    data = {
        "items": items,
        "next_cursor": next_cursor,
        "total": total,
        "delivery": "audit-first + delivered/retry; detail_json withheld (may carry target URLs)",
        "env": _server_env(),
    }
    return LocalResult(200, envelope_payload(0, "ok", data, trace_id))


def _debug_active_bundle(policy: dict | None, trace_id: str) -> LocalResult:
    """只读、已脱敏的快照：不暴露 sha256 / fs_path / 秘密。

    B 库不可用是失败（503），绝不是 code=0 的“降级正常”。
    """
    data: dict[str, Any] = {
        "env": _server_env(),
        "provider_mode": "<redacted>",
        "active_bundle": None,
        "projection_dirty": None,
        "source": "console-shell",
        "available": False,
    }
    path_b = policy_get("db_path_b", _DB_PATH_B, policy)
    try:
        conn = _readonly_conn(path_b, _DB_PATH_B)
    except (sqlite3.Error, OSError) as exc:
        data["note"] = f"B library not ready; no snapshot: {exc}"
        return LocalResult(
            503, envelope_payload(503, "B library not ready; no snapshot", data, trace_id)
        )
    try:
        row = conn.execute(
            "SELECT bundle_version, projection_dirty, state FROM bundle_version "
            "WHERE state='active' LIMIT 1"
        ).fetchone()
    except (sqlite3.Error, OSError) as exc:
        data["note"] = f"snapshot query failed: {exc}"
        return LocalResult(
            503, envelope_payload(503, "B library not ready; no snapshot", data, trace_id)
        )
    finally:
        conn.close()
    if row is not None:
        data["active_bundle"] = row["bundle_version"]
        data["projection_dirty"] = int(row["projection_dirty"])
    data["available"] = True
    return LocalResult(200, envelope_payload(0, "ok", data, trace_id))


def _debug_ratelimit(trace_id: str, policy: dict | None = None) -> LocalResult:
    """shell 侧令牌桶的仅观察快照（P2）。

    不依赖任何外部服务。报告 console ratelimit 模块中
    真实的接线状态；不暴露任何秘密。
    """
    # 在函数内导入，以让 local_api 可独立导入，
    # 并避免模块级的 shell <-> local_api 循环。
    from . import ratelimit
    obs = ratelimit.observation(policy)
    data = {
        "env": _server_env(),
        "provider_mode": "<redacted>",
        "upstream_urls": "<redacted>",
        "available": True,
        "ratelimit": obs,
    }
    return LocalResult(
        200, envelope_payload(0, "ok (observation only)", data, trace_id)
    )


def _metrics_clips(query: dict[str, str], policy: dict | None,
                   trace_id: str) -> LocalResult:
    """只读聚合：命中、播放、未命中 Top 问法与切片使用分布。"""
    parsed = _parse_common(query, trace_id)
    if isinstance(parsed, LocalResult):
        return parsed
    limit, _cursor = parsed
    path_b = policy_get("db_path_b", _DB_PATH_B, policy)
    try:
        conn = _readonly_conn(path_b, _DB_PATH_B)
    except (sqlite3.Error, OSError) as exc:
        return LocalResult(
            503, envelope_payload(503, f"metrics DB unavailable: {exc}", None, trace_id)
        )
    try:
        hit_count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM event_idem WHERE kind='EVT' "
            "AND json_extract(decision_json, '$.status')='accepted'"
        ).fetchone()["n"])
        unmatched_count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM audit_event WHERE action='clip_unmatched'"
        ).fetchone()["n"])
        play_count = int(conn.execute(
            "SELECT COUNT(*) AS n FROM play_event"
        ).fetchone()["n"])
        top_clips = _rows(conn, (
            "SELECT clip_id, COUNT(*) AS n FROM play_event GROUP BY clip_id "
            "ORDER BY n DESC, clip_id ASC LIMIT ?"
        ), (limit,))
        top_phrases = _rows(conn, (
            "SELECT json_extract(after_json, '$.trigger_phrase') AS trigger_phrase, "
            "COUNT(*) AS n FROM audit_event "
            "WHERE action='clip_unmatched' AND after_json IS NOT NULL "
            "AND json_extract(after_json, '$.trigger_phrase') IS NOT NULL "
            "GROUP BY trigger_phrase ORDER BY n DESC, trigger_phrase ASC LIMIT ?"
        ), (limit,))
    except sqlite3.Error as exc:
        return LocalResult(
            503, envelope_payload(503, f"metrics query failed: {exc}", None, trace_id)
        )
    finally:
        conn.close()
    data = {
        "hit_count": hit_count,
        "unmatched_count": unmatched_count,
        "play_count": play_count,
        "limit": limit,
        "top_clips": [{"clip_id": str(r["clip_id"]), "count": int(r["n"])} for r in top_clips],
        "top_unmatched_phrases": [
            {"trigger_phrase": str(r["trigger_phrase"]), "count": int(r["n"])}
            for r in top_phrases
        ],
        "source": "readonly B library: event_idem / play_event / audit_event",
    }
    return LocalResult(200, envelope_payload(0, "ok", data, trace_id))


def handle_local(
    path: str,
    query: dict[str, str],
    *,
    policy: dict | None,
    trace_id: str,
) -> LocalResult | None:
    """没有本地处理器时返回 None（shell 随后应答 404）。"""
    if path == AUDIT_PATH or path.startswith(AUDIT_PATH + "/"):
        return _audit(query, policy, trace_id)
    if path == ALERTS_PATH or path.startswith(ALERTS_PATH + "/"):
        return _alerts(query, policy, trace_id)
    if path == METRICS_CLIPS_PATH:
        return _metrics_clips(query, policy, trace_id)
    if path in (DEBUG_ACTIVE_BUNDLE_PATH, DEBUG_RATELIMIT_PATH):
        if _server_env() == "LIVE":
            return LocalResult(
                404, envelope_payload(404, "debug endpoints disabled in LIVE", None, trace_id)
            )
        if path == DEBUG_ACTIVE_BUNDLE_PATH:
            return _debug_active_bundle(policy, trace_id)
        return _debug_ratelimit(trace_id, policy)
    return None


def probe_local_db(policy: dict | None = None) -> dict[str, bool]:
    """就绪检查：仅使用真正的只读连接，绝不探测 A/B HTTP。

    DB 文件缺失会让 ``mode=ro`` 抛出 sqlite3.OperationalError，
    此处将其登记为 False，使 /ready 应答 503 信封（绝不是 500）。
    """
    out: dict[str, bool] = {}
    for label, key, default in (
        ("audit_db_b", "db_path_b", _DB_PATH_B),
        ("alert_db_m", "db_path_m", _DB_PATH_M),
    ):
        try:
            conn = _readonly_conn(policy_get(key, default, policy), default)
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
            out[label] = True
        except (sqlite3.Error, OSError):
            out[label] = False
    return out
