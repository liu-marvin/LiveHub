"""告警器：先写审计行，再做真实外发。

外发目标从环境变量读取（绝不硬编码）：
  ALERT_WEBHOOK_URL   通用 JSON webhook（单对象载荷）
  ALERTMANAGER_URL    Alertmanager v2 ``/api/v2/alerts`` 接收端点
  HEALTHCHECKS_URL    healthchecks.io 的 dead-man's-switch ping URL

append-only 审计行最先写入，且永不受外发失败影响。每次外发尝试追加一条
``alert_event`` 行：失败为 ``delivered=0``（可通过 :func:`retry_pending` 重试），
成功为 ``1``。未配置目标时告警显式标记为 ``unconfigured``（delivered=0）；
生产必须配置真实目标。
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from typing import Any

import httpx

from shared_core.policy_config import server_snapshot

from .timebase import wall_ms

_TIMEOUT_S = 3.0
_CHANNELS = ("webhook", "deadman")
_AUDIT_EVENT_TYPES = frozenset({
    "bundle_import", "takeover", "ai_label_change", "spot_check",
    "license_change", "policy_change", "rollback", "output_guard_block",
})


def _audit_event_type(event_type: str) -> str:
    """把告警 event_type 映射到 DDL CHECK 允许的值集合。"""
    if event_type in _AUDIT_EVENT_TYPES:
        return event_type
    return "spot_check" if event_type == "probe" else "policy_change"


def runtime_env() -> str:
    """有效 env：优先环境变量，其次服务端写入的配置。

    结果为空说明两者都未配置；调用方必须把它当作显式的
    'unconfigured' 状态并快速失败。
    """
    value = os.environ.get("LIVEHUB_ENV", "").strip()
    if value:
        return value.upper()
    try:
        return str(server_snapshot().get("env", "") or "").upper()
    except (OSError, ValueError):
        return ""


def _targets() -> list[tuple[str, str, str]]:
    """返回已配置目标的 (channel, kind, url) 元组。"""
    out: list[tuple[str, str, str]] = []
    webhook = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    am = os.environ.get("ALERTMANAGER_URL", "").strip()
    deadman = os.environ.get("HEALTHCHECKS_URL", "").strip()
    if webhook:
        out.append(("webhook", "webhook", webhook))
    if am:
        out.append(("webhook", "alertmanager", am))
    if deadman:
        out.append(("deadman", "deadman", deadman))
    return out


def _post(url: str, payload: Any) -> bool:
    try:
        resp = httpx.post(url, json=payload, timeout=_TIMEOUT_S)
        return 200 <= resp.status_code < 300
    except (httpx.HTTPError, ValueError):
        return False


def _log_alert(conn: sqlite3.Connection, *, event_type: str, severity: str,
               channel: str, detail: dict[str, Any], delivered: bool,
               trace_id: str, now: int) -> None:
    try:
        conn.execute(
            "INSERT INTO alert_event"
            "(event_type,severity,channel,room_id,trace_id,detail_json,delivered,"
            " occurred_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (event_type, severity, channel, "default", trace_id or None,
             json.dumps(detail, ensure_ascii=False, sort_keys=True),
             1 if delivered else 0, now, now),
        )
    except sqlite3.Error:
        # 仅有 A/B 库的场景可能没有 M 库告警表；
        # 绝不让外发记账破坏主审计写。
        pass


def _dispatch(conn: sqlite3.Connection, *, event_type: str, action: str,
              reason: str, result: str, subject_id: str, trace_id: str,
              env: str, now: int) -> None:
    targets = _targets()
    if not targets:
        _log_alert(conn, event_type=event_type,
                   severity="critical" if result == "error" else "warn",
                   channel="webhook",
                   detail={"unconfigured": True, "action": action,
                           "reason": reason, "env": env},
                   delivered=False, trace_id=trace_id, now=now)
        return
    for channel, kind, url in targets:
        if kind == "alertmanager":
            from datetime import datetime, timezone

            payload: Any = [{
                "labels": {
                    "alertname": f"livehub_{event_type}",
                    "severity": "critical" if result == "error" else "warning",
                    "service": "livehub", "action": action,
                    "env": env or "UNCONFIGURED",
                },
                "annotations": {"summary": reason, "subject_id": subject_id},
                "startsAt": datetime.fromtimestamp(
                    now / 1000, tz=timezone.utc).isoformat(),
            }]
        elif kind == "deadman":
            payload = {"action": action, "result": result, "env": env}
        else:
            payload = {
                "event_id": trace_id, "event_type": event_type, "action": action,
                "reason": reason, "result": result, "subject_id": subject_id,
                "env": env, "occurred_at_ms": now,
            }
        ok = _post(url, payload)
        _log_alert(conn, event_type=event_type,
                   severity="critical" if result == "error" else "warn",
                   channel=channel,
                   detail={"delivered": ok, "target_kind": kind,
                           "action": action, "reason": reason, "env": env},
                   delivered=ok, trace_id=trace_id, now=now)


def emit(conn: sqlite3.Connection, event_type: str, action: str, reason: str,
         result: str = "degrade", subject_id: str = "", trace_id: str = "") -> str:
    """先写审计行，再尽力外发。返回 event_id。"""
    now = wall_ms()
    event_id = f"aud-{uuid.uuid4().hex}"
    env = runtime_env()
    conn.execute(
        "INSERT INTO audit_event"
        "(event_id,event_type,action,actor,actor_role,actor_source,subject_type,subject_id,"
        " result,reason,trace_id,room_id,occurred_at,created_at,env,action_kind) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (event_id, _audit_event_type(event_type), action, "scheduler", "gate", "gate",
         "batch", subject_id, result, reason, trace_id or event_id, "default",
         now, now, env, "other"),
    )
    try:
        _dispatch(conn, event_type=event_type, action=action, reason=reason,
                  result=result, subject_id=subject_id, trace_id=trace_id or event_id,
                  env=env, now=now)
    except Exception:
        # 外发是尽力而为；上面的审计行才是事实源。
        pass
    return event_id


def emit_payload(conn: sqlite3.Connection, payload: dict) -> str:
    return emit(conn, str(payload.get("event_type", "policy_change")),
                str(payload.get("action", "alert")),
                json.dumps(payload, ensure_ascii=False, sort_keys=True))


def retry_pending(conn: sqlite3.Connection, limit: int = 50) -> dict[str, int]:
    """重发未送达的告警行。append-only：每次重试追加新行。

    返回 ``{"retried": n, "delivered": m}``。已有行永不 UPDATE
    （M 库 alert_event 有禁 UPDATE 的 TRIGGER）。
    """
    targets = _targets()
    if not targets:
        return {"retried": 0, "delivered": 0}
    channel, _kind, url = targets[0]
    rows = conn.execute(
        "SELECT alert_id,event_type,trace_id,detail_json FROM alert_event "
        "WHERE delivered=0 ORDER BY alert_id ASC LIMIT ?", (limit,),
    ).fetchall()
    delivered = 0
    for row in rows:
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except (ValueError, TypeError):
            detail = {}
        ok = _post(url, {"retry_of": row["alert_id"],
                         "event_type": row["event_type"],
                         "detail": detail})
        if ok:
            delivered += 1
        _log_alert(conn, event_type=str(row["event_type"]), severity="warn",
                   channel=channel,
                   detail={"retry_of": row["alert_id"], "delivered": ok},
                   delivered=ok, trace_id=str(row["trace_id"] or ""), now=wall_ms())
    return {"retried": len(rows), "delivered": delivered}
