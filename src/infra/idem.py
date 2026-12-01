"""五类幂等键，登记在 event_idem（JOB/EVT/BND/REQ 前缀）。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .timebase import wall_ms

_KINDS = frozenset({"JOB", "EVT", "BND", "REQ"})


def make_key(kind: str, *parts: str) -> str:
    if kind not in _KINDS:
        raise ValueError(f"unknown idem kind: {kind}")
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:32]
    return f"{kind}-{digest}"


def stage_key(job_id: str, stage: str, attempt: int, event_type: str) -> str:
    return make_key("JOB", job_id, stage, str(attempt), event_type)


def stage_idem_key(job_id: str, stage: str, attempt: int) -> str:
    return make_key("JOB", job_id, stage, str(attempt))


def check_and_register(conn: sqlite3.Connection, key: str, kind: str,
                       decision: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """返回 ('first', None) 或 ('replay', first_decision)。V2：100 次重放 = 0 重复。

    如果调用方已持有事务（run_stage），则加入该事务，
    而不另开嵌套的 BEGIN。
    """
    if kind not in _KINDS or not key.startswith(kind + "-"):
        raise ValueError(f"idem key/kind mismatch: {key} / {kind}")
    now = wall_ms()
    payload = json.dumps(decision, ensure_ascii=False, sort_keys=True)
    owns_tx = not conn.in_transaction
    if owns_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO event_idem"
            "(idem_key,kind,decision_json,hit_count,created_at_ms,last_hit_at_ms) "
            "VALUES(?,?,?,?,?,?)", (key, kind, payload, 0, now, now),
        )
        if cur.rowcount == 1:
            if owns_tx:
                conn.execute("COMMIT")
            return "first", None
        conn.execute(
            "UPDATE event_idem SET hit_count=hit_count+1, last_hit_at_ms=? WHERE idem_key=?",
            (now, key),
        )
        row = conn.execute(
            "SELECT decision_json FROM event_idem WHERE idem_key=?", (key,)
        ).fetchone()
        if owns_tx:
            conn.execute("COMMIT")
        return "replay", json.loads(row["decision_json"])
    except Exception:
        if owns_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
