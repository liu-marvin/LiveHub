"""APScheduler 触发的自动生产。与手动输入共用 dispatch_batch。

暂停闸门在运行时是显式的内存标志（D-25）。其持久化
真相来源是只追加的 audit_event 流，在构造时读取一次，
因此重启绝不会变成隐式恢复。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from infra.alerter import emit
from infra.idem import make_key
from infra.timebase import FakeClock, wall_ms
from shared_core.policy_config import get as policy_get
from shared_core.provider_ports import Ports
from shared_core.unified_spec import Spec

from . import job_orchestrator as orch

_PAUSE_ACTION = "auto_publish_pause"
_RESUME_ACTION = "auto_publish_resume"


def make_batch_id(trigger_source: str, floor_ms: int, ref_version: str,
                  room_id: str = "default") -> str:
    """window_floor 取自 scheduled_run_time，绝不用 now()：可重放（V7）。"""
    return make_key("BND", trigger_source, str(floor_ms), ref_version, room_id)


def _consecutive_failures(conn: sqlite3.Connection) -> int:
    """对持久化批次状态的观察辅助函数。不是闸门（D-25）：
    cron_job() 在执行前会写入一条新的 RUNNING 行，因此从该表
    得出的计数会被这行本身截断。

    使用插入顺序（rowid）：在 FakeClock 下所有批次共享同一个
    created_at_ms，而 batch_id 是哈希而非按时间排序的值，
    因此按这两列排序会选错"最新"的行。
    """
    rows = conn.execute(
        "SELECT state FROM content_batch ORDER BY rowid DESC"
    ).fetchall()
    n = 0
    for r in rows:
        if r["state"] == "FAILED":
            n += 1
        else:
            break
    return n


@dataclass
class AutoPublishScheduler:
    conn: sqlite3.Connection
    registry: dict
    ports: Ports
    spec: Spec
    bundles_dir: Path
    clock: FakeClock = field(default_factory=FakeClock)
    policy: dict | None = None
    paused: bool = False
    _failure_streak: int = 0
    _aps: BackgroundScheduler | None = None

    def __post_init__(self) -> None:
        """从持久化状态恢复闸门，仅在构造时执行一次。

        运行时闸门保持在内存中（D-25）。在这里而非每次 cron 时读取，
        可避免被 cron_job() 自身的 RUNNING 批次行截断。
        因此重启后暂停状态会持续生效，直到显式调用
        resume_scheduler()；已恢复的状态在重启后仍保持恢复。
        """
        row = self.conn.execute(
            "SELECT action, subject_id FROM audit_event WHERE action IN (?,?) "
            "ORDER BY occurred_at DESC, audit_id DESC LIMIT 1",
            (_PAUSE_ACTION, _RESUME_ACTION),
        ).fetchone()
        self.paused = bool(row and row["action"] == _PAUSE_ACTION)
        self._failure_streak = 0
        if self.paused and row["subject_id"]:
            # subject_id 正是触发暂停的那个批次。按键读取
            # 可避免从非单调的时间戳/哈希猜测新旧。
            last = self.conn.execute(
                "SELECT consecutive_failures FROM content_batch WHERE batch_id=?",
                (row["subject_id"],),
            ).fetchone()
            if last is not None:
                self._failure_streak = int(last["consecutive_failures"] or 0)

    def threshold(self) -> int:
        return int(policy_get("auto_publish_pause_threshold", 3, self.policy))

    def is_paused(self) -> bool:
        """paused 标志是唯一的显式闸门（D-25）。从历史批次状态推导闸门
        会使 resume_scheduler() 成为空操作：3 次失败后这些行
        保持 FAILED，因此 is_paused() 永远为 True。
        """
        return self.paused

    def resume_scheduler(self) -> None:
        """只允许显式恢复；禁止自动恢复。同时清除闸门与连续失败计数，
        并持久化一条恢复事件，使后续重启不会
        静默撤销这次恢复。
        """
        self.paused = False
        self._failure_streak = 0
        emit(self.conn, "policy_change", _RESUME_ACTION,
             "explicit resume: gate and streak cleared",
             result="restore", trace_id="scheduler-resume")

    def cron_job(self, scheduled_floor_ms: int | None = None) -> dict[str, Any]:
        if self.is_paused():
            return {"skipped": "paused",
                    "consecutive_failures": self._failure_streak,
                    "db_consecutive_failures": _consecutive_failures(self.conn)}
        from . import license_ledger

        expired = license_ledger.scan(self.conn, wall_ms())
        if expired:
            emit(self.conn, "license_change", "license_expiry_scan",
                 f"hard_offline licenses: {', '.join(expired)}",
                 result="degrade", subject_id="license_ledger")
        hours = int(policy_get("production_window_hours", 6, self.policy))
        floor = scheduled_floor_ms or self.clock.window_floor_ms(hours)
        bid = make_batch_id("scheduler", floor,
                            self.registry["versions"]["ref_data_registry"])
        size = int(policy_get("batch_size", 20, self.policy))
        ctx = orch.dispatch_batch(
            self.conn, self.registry, self.ports, self.spec, str(self.bundles_dir),
            batch_id=bid, trigger_source="scheduler", count=size, clock=self.clock,
            policy=self.policy,
        )
        try:
            result = orch.run_batch(ctx)
            self._failure_streak = 0
            self.conn.execute(
                "UPDATE content_batch SET state='PUBLISHED', consecutive_failures=0, "
                "updated_at_ms=? WHERE batch_id=?", (wall_ms(), bid))
            # 自动发布成功后的真实退役：写入
            # clip_hash_archive.retired_at_ms（A 库）。B 侧的 policy
            # 标记通过 POST /api/inventory/retire 用 B 连接写入。
            from . import inventory_turnover as inv

            candidates = inv.retirement_candidates(self.conn, now_ms=wall_ms())
            if candidates:
                retired = inv.retire_clips(self.conn, candidates, now_ms=wall_ms())
                result = {**result, "retirement": retired}
            return result
        except Exception as exc:
            self._failure_streak += 1
            fails = self._failure_streak
            self.conn.execute(
                "UPDATE content_batch SET state='FAILED', consecutive_failures=?, "
                "updated_at_ms=? WHERE batch_id=?", (fails, wall_ms(), bid))
            if fails >= self.threshold():
                self.paused = True
                emit(self.conn, "policy_change", _PAUSE_ACTION,
                     f"consecutive failures={fails}; audit gate unchanged",
                     subject_id=bid, trace_id=bid)
            return {"batch_id": bid, "state": "FAILED", "error": str(exc),
                    "consecutive_failures": fails, "paused": self.paused}

    def start_scheduler(self) -> BackgroundScheduler:
        expr = str(policy_get("cron_expr", "0 2 * * *", self.policy))
        aps = BackgroundScheduler(timezone="UTC")
        aps.add_job(self.cron_job, CronTrigger.from_crontab(expr), id="auto_publish",
                    replace_existing=True)
        aps.start()
        self._aps = aps
        return aps

    def shutdown(self) -> None:
        if self._aps is not None:
            self._aps.shutdown(wait=False)
            self._aps = None
