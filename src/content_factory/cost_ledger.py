"""仅 A 侧成本账本（B 侧 GPU/LLM 成本账户已在 V2.0 中删除）。"""
from __future__ import annotations

import json
import sqlite3

from infra.timebase import wall_ms


def record(conn: sqlite3.Connection, batch_id: str, job_id: str, kind: str,
           amount_micros: int | None = None, detail: str = "{}", *,
           provider_mode: str = "real", cost_id: str | None = None,
           budget_tag: str | None = None) -> str:
    """cost_ledger 的唯一写入方（P2：编排器不再直接写原始 SQL）。

    ``amount_micros`` 必须是真实计量值。当没有真实测量值时
    （``None``），仍会为幂等性写入该行，金额为 NULL，
    budget_tag 和 detail 中标记 ``amount_unavailable`` —— 绝不把伪造的
    零值当作已测量的成本。
    """
    import hashlib
    if cost_id is None:
        cost_id = "cost-" + hashlib.sha256(
            f"{batch_id}|{job_id}|{kind}".encode()).hexdigest()[:32]
    if amount_micros is None:
        budget_tag = budget_tag or "amount_unavailable"
        try:
            d = json.loads(detail)
        except (ValueError, TypeError):
            d = {}
        d["amount_unavailable"] = True
        detail = json.dumps(d, ensure_ascii=False, sort_keys=True)
    elif budget_tag is None:
        budget_tag = "external_cost_accounted"
    now = wall_ms()
    conn.execute(
        "INSERT OR IGNORE INTO cost_ledger"
        "(cost_id,batch_id,job_id,kind,amount_micros,currency,provider_mode,budget_tag,"
        " detail_json,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (cost_id, batch_id, job_id, kind, amount_micros, "CNY", provider_mode,
         budget_tag, detail, now, now),
    )
    return cost_id


def batch_total(conn: sqlite3.Connection, batch_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_micros),0) AS n FROM cost_ledger WHERE batch_id=?",
        (batch_id,),
    ).fetchone()
    return int(row["n"])
