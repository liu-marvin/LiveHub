"""四类业务探针（健康 / 业务 / 合规 / 切换失败）。

探针是只读事实。:func:`emit_probe_alerts` 通过 :mod:`infra.alerter`
把失败分组转成真实外发告警；env 在运行时从运营方配置的 GRAY/LIVE 读取。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from shared_core.policy_config import get as policy_get

from .timebase import wall_ms

_ROOT = Path(__file__).resolve().parents[2]


def _ai_label_contract_intact() -> bool:
    """标识契约的真实就绪探针（D-21）。

    硬编码 True 是假绿：护栏 G6 只检查源码文本，
    并不证明 UNIFIED_SPEC 真的声明了附录 E 的七个字段。
    """
    try:
        body = json.loads((_ROOT / "config" / "unified_spec.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    fields = body.get("gb45438_appendix_e_fields", [])
    return (body.get("schema_version") == "2.0.0"
            and len(fields) == 7 and "Label" in fields
            and "implicit_label_fields" in body)


# 在本地镜像 registry 的快速失败规则。分层护栏禁止
# infra -> content_factory，所以这里校验有效策略，
# 而不导入 registry.bind()。不一致就是绝不能放出的假绿。
_PORT_NAMES = ("tts", "render", "normalizer", "label_writer", "label_reader", "gate")
_VALID_MODES = frozenset({"real"})
_SWITCH_FAILURE_WINDOW_MS = 60_000


def _provider_bound() -> bool:
    mode = str(policy_get("provider_mode", "real"))
    if mode not in _VALID_MODES:
        return False
    overrides = policy_get("provider_overrides", {}, None) or {}
    if not isinstance(overrides, dict):
        return False
    return all(name in _PORT_NAMES and value in _VALID_MODES
               for name, value in overrides.items())


def _switch_failure(conn: sqlite3.Connection | None) -> bool:
    """最近窗口内是否发生过 bundle 导入/切换被阻断。"""
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_event"
            " WHERE result='block' AND occurred_at >= ?",
            (wall_ms() - _SWITCH_FAILURE_WINDOW_MS,),
        ).fetchone()
        return bool(row and row["n"] > 0)
    except sqlite3.Error:
        return False


def probe(conn: sqlite3.Connection | None = None) -> dict:
    """健康 / 业务 / 合规 / 切换失败探针。"""
    bundling = Path(str(policy_get("bundles_dir", "bundles")))
    if not bundling.is_absolute():
        bundling = _ROOT / bundling
    active = bundling / "active_bundle.json"
    checks = {
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "db": conn is not None,
        "active_bundle": active.exists(),
        "provider_bound": _provider_bound(),
        "schema_version": False,
        "ai_label": _ai_label_contract_intact(),
        "switch_failure": _switch_failure(conn),
    }
    if conn is not None:
        try:
            row = conn.execute("SELECT COUNT(*) AS n FROM schema_version WHERE result='success'").fetchone()
            checks["schema_version"] = bool(row and row["n"] >= 1)
        except sqlite3.Error:
            checks["schema_version"] = False
    # D-21：active_bundle 是观测项，不是就绪硬条件。冷启动没有 ACTIVE
    # bundle；把它设为硬条件会让第一批生产任务死锁。
    # ai_label 占第六位，因为 P-8 / 标识合规是能力而非输出。见 decisions.md。
    checks["ready"] = all(checks[k] for k in
                          ("ffmpeg", "ffprobe", "db", "provider_bound", "schema_version", "ai_label"))
    checks["env"] = _runtime_env()
    return checks


def _runtime_env() -> str:
    """有效 env：优先 LIVEHUB_ENV，其次服务端写入的配置。"""
    from shared_core.policy_config import runtime_env

    return runtime_env()


def probe_groups(conn: sqlite3.Connection | None = None) -> dict[str, dict[str, Any]]:
    """四组业务探针，每组是若干命名检查项 + ``ok`` 的字典。"""
    flat = probe(conn)
    health = {k: flat[k] for k in ("ffmpeg", "ffprobe", "db", "active_bundle")}
    business = {
        "provider_bound": flat["provider_bound"],
        "active_bundle": flat["active_bundle"],
        "queue_depth": _queue_depth(conn),
    }
    compliance = {
        "ai_label": flat["ai_label"],
        "schema_version": flat["schema_version"],
        "brake_timely": _brake_timely(conn),
    }
    switch_failure = {"recent_block": flat["switch_failure"]}
    groups = {
        "health": health,
        "business": business,
        "compliance": compliance,
        "switch_failure": switch_failure,
    }
    for group in groups.values():
        group["ok"] = all(bool(v) for k, v in group.items()
                          if k not in ("queue_depth", "brake_timely"))
    return groups


def _queue_depth(conn: sqlite3.Connection | None) -> int:
    if conn is None:
        return 0
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM content_job WHERE state IN('DRAFT','QUEUED')"
        ).fetchone()
        return int(row["n"]) if row else 0
    except sqlite3.Error:
        return 0


def _brake_timely(conn: sqlite3.Connection | None) -> bool:
    """最近所有制动是否都在 200ms 硬上限内。"""
    if conn is None:
        return True
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_event"
            " WHERE action_kind='emergency_stop' AND latency_ms > 200"
            " AND occurred_at >= ?",
            (wall_ms() - _SWITCH_FAILURE_WINDOW_MS,),
        ).fetchone()
        return bool(row and row["n"] == 0)
    except sqlite3.Error:
        return True


def emit_probe_alerts(conn: sqlite3.Connection | None) -> dict[str, int]:
    """把失败的探针组转成真实外发告警。

    返回 ``{"groups": n, "alerts": m}``。外发是尽力而为，
    绝不能破坏调用方；审计先行 / delivered=0 重试契约见 ``infra.alerter``。
    """
    from .alerter import emit

    groups = probe_groups(conn)
    if conn is None:
        # 没有监控库 -> 无法写审计先行的告警行。
        return {"groups": len(groups), "alerts": 0}
    emitted = 0
    for name, facts in groups.items():
        if facts.get("ok") is True:
            continue
        try:
            emit(conn, event_type="probe", action=name,
                 reason=f"probe group {name} failed: {json.dumps(facts, sort_keys=True)}",
                 result="degrade", subject_id=name)
            emitted += 1
        except sqlite3.Error:
            continue
    return {"groups": len(groups), "alerts": emitted}


def main() -> None:
    """守护进程入口：每分钟扫描一次四类探针组。"""
    import time

    from . import db

    conn = db.connect("M", policy_get("db_path_m", "data/monitor_m.db"))
    db.assert_schema(conn)
    try:
        while True:
            emit_probe_alerts(conn)
            time.sleep(60)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
