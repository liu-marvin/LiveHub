"""许可证账本 + hard_offline 过期扫描。"""
from __future__ import annotations

import sqlite3

from infra.timebase import wall_ms


def register(conn: sqlite3.Connection, license_id: str, clip_id: str,
             issuer: str, expires_at_ms: int) -> None:
    now = wall_ms()
    conn.execute(
        "INSERT OR IGNORE INTO license_ledger"
        "(license_id,clip_id,issuer,granted_at_ms,expires_at_ms,status,revoke_policy,"
        " created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?)",
        (license_id, clip_id, issuer, now, expires_at_ms, "active", "hard_offline", now, now),
    )


def scan(conn: sqlite3.Connection, now_ms: int | None = None) -> list[str]:
    """过期/吊销的许可证必须 hard_offline，绝不软性告警。"""
    now = now_ms if now_ms is not None else wall_ms()
    rows = conn.execute(
        "SELECT license_id FROM license_ledger WHERE status='active' AND expires_at_ms < ?",
        (now,),
    ).fetchall()
    expired = [r["license_id"] for r in rows]
    for lid in expired:
        conn.execute("UPDATE license_ledger SET status='expired', updated_at_ms=? WHERE license_id=?",
                     (now, lid))
    return expired


def enforce(conn: sqlite3.Connection, license_ids: list[str],
            now_ms: int | None = None) -> list[str]:
    """P2：生产闸门。扫描账本，然后返回其中刚刚
    hard_offline（过期）的 ``license_ids`` 子集。非空时调用方拒绝
    整个批次；账本为空时不执行任何操作。
    """
    expired = set(scan(conn, now_ms))
    return [lid for lid in license_ids if lid in expired]
