"""有界播放调度器：prepare / switch / fallback / record_play。

switch() 受理的是本地播放队列；restricted OBS 适配器仅做只读探测并写入
回执详情，绝不把只读探测伪造成 OBS 场景切换，也绝不让未配置 OBS 阻断
事件到切片的派发。
fallback() 是唯一的无信号入口，按冻结的顺序：
last-frame freeze -> transition clip -> baseline loop -> safety state。
有界队列 <= 20 个待处理项；切换速率 <= 每分钟 12 次。
play_event 没有 append-only 触发器，因此逻辑上禁止 DELETE：
删除一行会让 play_seq 被复用，破坏对账。
"""
from __future__ import annotations

import sqlite3
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from infra.idem import make_key
from infra.timebase import wall_ms

from .obs_client import ObsUnavailable, RestrictedObsClient
from .safe_scene import check_ai_label

MAX_QUEUE = 20
MAX_SWITCH_PER_MIN = 12
FALLBACK_ORDER = ("last_frame_freeze", "transition_clip", "baseline_loop", "safe_state")


@dataclass(frozen=True)
class Prepared:
    clip_id: str
    ai_label_state: str
    prepared_at_ms: int
    index_verified: bool


@dataclass(frozen=True)
class DispatchReceipt:
    """本地播放队列回执；不代表任何 OBS 场景切换成功。"""

    accepted: bool
    detail: str


@dataclass
class _Runtime:
    lock: threading.RLock = field(default_factory=threading.RLock)
    pending: deque = field(default_factory=lambda: deque(maxlen=MAX_QUEUE))
    switch_ts: deque = field(default_factory=deque)


_RUNTIME = _Runtime()


def reset_runtime() -> None:
    with _RUNTIME.lock:
        _RUNTIME.pending.clear()
        _RUNTIME.switch_ts.clear()


def ensure_runtime(state: Any) -> None:
    """将有限队列句柄挂到应用状态上，而不导入该状态模块。"""
    if not hasattr(state, "play_queue"):
        state.play_queue = _RUNTIME.pending
    if not hasattr(state, "switch_log"):
        state.switch_log = _RUNTIME.switch_ts


def prepare(clip_id: str, indexes: dict) -> Prepared:
    by_clip = (indexes or {}).get("by_clip_id") or {}
    if clip_id not in by_clip:
        raise ValueError(f"clip {clip_id} not present in by_clip_id index")
    return Prepared(clip_id=clip_id, ai_label_state="present",
                    prepared_at_ms=wall_ms(), index_verified=True)


def _within_switch_budget(now_ms: int) -> bool:
    log = _RUNTIME.switch_ts
    while log and now_ms - log[0] > 60_000:
        log.popleft()
    return len(log) < MAX_SWITCH_PER_MIN


def switch(prepared: Prepared, mode: str) -> DispatchReceipt:
    """有界受理本地播放队列（<= 12 次/分）。

    OBS 侧只做只读探测并记录到 detail：未配置或探测失败都不改变本地派发
    结果，也不会被伪装成一次成功的 OBS 场景切换。
    """
    with _RUNTIME.lock:
        now = wall_ms()
        if not _within_switch_budget(now):
            return DispatchReceipt(
                accepted=False,
                detail="switch rate cap (12/min) reached; switch dropped")
        _RUNTIME.switch_ts.append(now)
        _RUNTIME.pending.append({"clip_id": prepared.clip_id, "mode": mode,
                                 "prepared_at_ms": prepared.prepared_at_ms})
    detail = "local playback dispatch accepted; no OBS scene change claimed"
    try:
        probe = RestrictedObsClient().call("GetCurrentProgramScene")
        detail += f"; OBS read-only probe accepted={probe.accepted}"
    except ObsUnavailable as exc:
        detail += f"; OBS read-only probe skipped ({type(exc).__name__})"
    return DispatchReceipt(accepted=True, detail=detail)


def fallback(reason: str, state: Any) -> dict[str, Any]:
    """唯一的无信号回退入口：freeze -> transition -> baseline -> SAFE。"""
    conn = getattr(state, "conn", None)
    env = getattr(state, "env", "GRAY")
    attempted: list[str] = []
    for stage in FALLBACK_ORDER:
        attempted.append(stage)
        if stage != "safe_state":
            # 本地没有可用的真实帧源：将该阶段记为意图，
            # 并沿冻结的链条继续执行。
            continue
        # 稳定派生的 id：event_id 绝不是随机的，且 trace_id 不得
        # 退化为 event_id。
        eid = make_key("REQ", "fallback_label", reason)
        eff_trace = make_key("REQ", "trace_fallback", reason)
        status = check_ai_label(conn=conn, env=env,
                                trace_id=eff_trace, event_id=eid)
        return {
            "applied_stage": stage,
            "reason": reason,
            "stages_tried": attempted,
            "ai_label_visible": status.visible,
            "frame_rejected": status.reject_frame,
            "restore_audit_id": status.audit_id,
            "detail": "safety frame reached with explicit AI label guard",
        }
    return {"applied_stage": "safe_state", "reason": reason,
            "stages_tried": attempted, "ai_label_visible": False,
            "frame_rejected": True, "restore_audit_id": None}


def record_play(conn: sqlite3.Connection, room_id: str, clip_id: str,
                ai_label_state: str, emergency_stop: int,
                occurred_at_ms: int) -> int:
    """事务范围内的 MAX(play_seq)+1；返回新的 play_seq。

    MAX() 读取与 INSERT 必须共享同一个 BEGIN IMMEDIATE：在 WAL 下
    两个写入者否则可能读到相同的 MAX，并在
    UNIQUE(room_id, play_seq) 上冲突。调用方拥有的事务会被加入
    而非嵌套，因此无论如何这对操作都保持原子性。
    """
    owns_tx = not conn.in_transaction
    if owns_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(play_seq), -1) + 1 AS n FROM play_event WHERE room_id=?",
            (room_id,),
        ).fetchone()
        seq = int(row["n"])
        now = wall_ms()
        conn.execute(
            "INSERT INTO play_event"
            "(play_id,room_id,play_seq,clip_id,ai_label_state,emergency_stop,"
            " user_hash,text_redacted,occurred_at_ms,created_at_ms) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"play-{room_id}-{seq}", room_id, seq, clip_id, ai_label_state,
             int(emergency_stop), None, None, int(occurred_at_ms), now),
        )
        if owns_tx:
            conn.execute("COMMIT")
        return seq
    except Exception:
        if owns_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
