"""安全状态帧的源描述与显式 AI 标签强制校验。

安全帧必须携带可见的显式 AI 标签。回读时标签为 false / 缺失的帧
会被拒绝，并写入一行恢复审计记录。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from infra.idem import make_key
from infra.timebase import wall_ms

from .audit import write_audit


@dataclass(frozen=True)
class SafeSceneSource:
    source_id: str
    kind: str
    ai_explicit_label: bool
    label_text: str
    loop: bool
    description: str


SAFE_SCENE = SafeSceneSource(
    source_id="safe-state-baseline",
    kind="static_baseline_loop",
    ai_explicit_label=True,
    label_text="AI generated content - explicit label",
    loop=True,
    description="neutral safety frame carrying a visible explicit AI label",
)


@dataclass(frozen=True)
class AiLabelStatus:
    visible: bool
    explicit: bool
    reject_frame: bool
    restored: bool
    audit_id: int | None
    detail: str


def check_ai_label(
    source: SafeSceneSource | None = None,
    conn: sqlite3.Connection | None = None,
    *,
    trace_id: str = "",
    event_id: str = "",
    room_id: str = "default",
    env: str = "GRAY",
    actor: str = "safety_frame_guard",
    actor_role: str = "gate",
    actor_source: str = "output_guard",
) -> AiLabelStatus:
    """回读安全帧标签。false -> 恢复审计 + 拒绝该帧。"""
    src = source or SAFE_SCENE
    visible = bool(src.ai_explicit_label) and bool(src.label_text.strip())
    if visible:
        return AiLabelStatus(True, True, False, False, None,
                             "explicit AI label present on safety frame")
    if conn is None:
        return AiLabelStatus(False, False, True, False, None,
                             "AI label absent: frame rejected; restore audit pending (no conn)")
    now = wall_ms()
    # event_id 由 source id 稳定派生（绝不是随机 uuid），
    # 因此重复的恢复尝试在 INSERT OR IGNORE 下保持幂等。
    tag = event_id or make_key("REQ", "ai_label", src.source_id)
    # trace_id 必须是真实的非空字符串，且绝不能退化为
    # event_id；调用方未提供时使用稳定派生的 trace。
    eff_trace = (trace_id.strip() if trace_id and trace_id.strip()
                 else make_key("REQ", "trace", src.source_id))
    audit_id = write_audit(
        conn,
        event_id=tag,
        event_type="ai_label_change",
        action="restore_ai_label",
        actor=actor,
        actor_role=actor_role,
        actor_source=actor_source,
        result="restore",
        reason="safety frame read back without an explicit AI label",
        request_ts_ms=now,
        effective_ts_ms=now,
        latency_ms=0,
        trace_id=eff_trace,
        room_id=room_id,
        target_clip_id=None,
        bundle_version=None,
        before_json=json.dumps({"ai_explicit_label": False}, sort_keys=True),
        after_json=json.dumps({"ai_explicit_label": False,
                               "frame_rejected": True}, sort_keys=True),
        action_kind="other",
        policy_version=None,
        env=env,
    )
    return AiLabelStatus(False, False, True, True, audit_id,
                         "AI label absent: frame rejected, restore audit written")
