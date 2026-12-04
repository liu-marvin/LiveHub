"""上游事件适配器：去重身份、归一化、EVT 幂等。

重放绝不重新运行选择，绝不写 play_event，也绝不写
第二行 broadcast_event（100 次重放 -> 恰好一行 play_event）。
当两个 id 字段都缺失时，服务端不捏造 id。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from infra.idem import check_and_register, make_key
from infra.timebase import wall_ms


def dedup_id(source: str, upstream_event_id: str | None,
             event_id: str | None) -> str:
    """dedup_id = upstream_event_id 或 event_id。服务端不捏造任何东西。

    source 刻意不折进该 token：真正的去重键是
    idem_key = make_key("EVT", source, dedup_id)，它已经限定了范围。
    不依赖 UNIQUE(source, upstream_event_id)：在 SQLite 中多个
    NULL 的 upstream id 永不冲突，因此仅携带 event_id 的事件
    否则会在每次投递时重复。
    """
    return (upstream_event_id or event_id or "").strip()


@dataclass(frozen=True)
class NormalizedEvent:
    source: str
    upstream_event_id: str | None
    event_id: str | None
    dedup_id: str
    user_hash: str | None
    text_redacted: str | None
    occurred_at_ms: int
    created_at_ms: int
    room_id: str
    intent: str | None = None
    product_id: str | None = None
    trigger_phrase: str | None = None
    value: int = 0
    """礼物钻石数。来自调用方显式提供的 value；缺省 0，服务端不推测。"""


def _hash_optional(value: str | None) -> str | None:
    if not value:
        return None
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:32]


def _redact(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip()
    if len(s) <= 4:
        return "*" * len(s)
    return f"{s[:2]}{'*' * (len(s) - 4)}{s[-2:]}"


def normalize(req: Any, room_id: str, occurred_at_ms: int) -> NormalizedEvent:
    source = str(getattr(req, "source", "") or "").strip()
    up = str(getattr(req, "upstream_event_id", "") or "").strip() or None
    eid = str(getattr(req, "event_id", "") or "").strip() or None
    raw_value = getattr(req, "value", 0) or 0
    if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value < 0:
        raise ValueError("value must be a non-negative integer")
    return NormalizedEvent(
        source=source,
        upstream_event_id=up,
        event_id=eid,
        dedup_id=dedup_id(source, up, eid),
        user_hash=_hash_optional(getattr(req, "user", None)),
        text_redacted=_redact(getattr(req, "text", None)),
        occurred_at_ms=int(occurred_at_ms),
        created_at_ms=wall_ms(),
        room_id=room_id,
        intent=(str(getattr(req, "intent", "") or "").strip() or None),
        product_id=(str(getattr(req, "product_id", "") or "").strip() or None),
        trigger_phrase=(str(getattr(req, "trigger_phrase", "") or "").strip() or None),
        value=int(raw_value),
    )


def ingest(
    conn: sqlite3.Connection,
    evt: NormalizedEvent,
    decision_fn: Callable[[NormalizedEvent], dict[str, Any]],
) -> tuple[bool, dict[str, Any]]:
    """返回 (is_first, decision)。重放在 decision_fn 之前短路。

    EVT 幂等键 = make_key("EVT", source, dedup_id)。
    仅首次：插入 broadcast_event，运行 decision_fn（选择 +
    有界队列 + play_event），再回写 event_idem.decision_json。
    """
    key = make_key("EVT", evt.source, evt.dedup_id)
    verdict, first = check_and_register(
        conn, key, "EVT",
        {"route": "event", "dedup_id": evt.dedup_id, "status": "pending"},
    )
    if verdict == "replay":
        return False, first or {}
    conn.execute(
        "INSERT INTO broadcast_event"
        "(idem_key,source,upstream_event_id,event_id,user_hash,text_redacted,"
        " occurred_at_ms,created_at_ms) VALUES(?,?,?,?,?,?,?,?)",
        (key, evt.source, evt.upstream_event_id, evt.event_id,
         evt.user_hash, evt.text_redacted, evt.occurred_at_ms, evt.created_at_ms),
    )
    detail = decision_fn(evt) or {}
    decision = {"route": "event", "dedup_id": evt.dedup_id,
                "source": evt.source, **detail}
    conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                 (json.dumps(decision, ensure_ascii=False, sort_keys=True, default=str), key))
    return True, decision
