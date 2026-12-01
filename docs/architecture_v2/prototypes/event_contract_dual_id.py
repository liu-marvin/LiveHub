"""原型：/api/event 双标识红线（反向校准用，不是生产代码）。"""

from __future__ import annotations

STATUS_OK = 200
STATUS_BAD_REQUEST = 400
STATUS_CONFLICT = 409


def _blank(value: str | None) -> bool:
    return value is None or not value.strip()


def validate_event_ids(
    source: str,
    upstream_event_id: str | None,
    event_id: str | None,
) -> tuple[int, str]:
    """按源码顺序校验 source 与双标识，服务端绝不生成兜底 UUID。"""
    if _blank(source):
        return STATUS_BAD_REQUEST, "source is required"
    if _blank(upstream_event_id) and _blank(event_id):
        return STATUS_BAD_REQUEST, "one of upstream_event_id / event_id is required"
    if (
        not _blank(upstream_event_id)
        and not _blank(event_id)
        and upstream_event_id.strip() != event_id.strip()
    ):
        return STATUS_CONFLICT, "upstream_event_id and event_id disagree"
    return STATUS_OK, "ok"


def resolve_dedup_id(
    upstream_event_id: str | None,
    event_id: str | None,
) -> str | None:
    """仅从客户端提供的标识派生去重键；两者皆空时返回 None，不 fallback uuid。"""
    if not _blank(upstream_event_id):
        return upstream_event_id.strip() if upstream_event_id else None
    if not _blank(event_id):
        return event_id.strip() if event_id else None
    return None


def replay_decision(
    existing: dict[str, object] | None,
    decision: str,
) -> dict[str, object]:
    """重放命中时返回首次 decision，不重新调度、不写第二条 play_event。"""
    if existing is not None and "decision" in existing:
        return {**existing, "replay": True, "rescheduled": False}
    return {"decision": decision, "replay": False, "rescheduled": True}
