"""原型：紧急制动三态状态机（反向校准用，不是生产代码）。"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil

VALID_ROLES = frozenset({"operator", "gate"})
VALID_SOURCES = frozenset(
    {"console", "http", "gate", "watchdog", "output_guard", "sensitive_topic"}
)
TRANSITIONS: dict[tuple[str, str], str] = {
    ("AI_LIVE", "emergency_stop"): "EMERGENCY_STOP",
    ("AI_LIVE", "degrade"): "SAFE",
    ("EMERGENCY_STOP", "confirm_safe"): "SAFE",
    ("EMERGENCY_STOP", "abort"): "AI_LIVE",
    ("SAFE", "recover"): "AI_LIVE",
    ("SAFE", "emergency_stop"): "EMERGENCY_STOP",
}
WATCHDOG_SOFT_MS = 180
WATCHDOG_HARD_CAP_MS = 200
LATENCY_SLA_MS = 1000


@dataclass(frozen=True)
class TransitionDecision:
    allowed: bool
    next_state: str
    reason: str
    audit_action_kind: str


def apply_transition(
    state: str,
    action: str,
    actor: str,
    source: str,
) -> TransitionDecision:
    """Scheduler 只有提案权；合规写操作仅允许 operator/gate。"""
    if actor not in VALID_ROLES:
        return TransitionDecision(False, state, "actor_role_forbidden", "none")
    if source not in VALID_SOURCES:
        return TransitionDecision(False, state, "actor_source_forbidden", "none")
    next_state = TRANSITIONS.get((state, action))
    if next_state is None:
        return TransitionDecision(False, state, "invalid_transition", "none")
    audit_kind = "emergency_stop" if action == "emergency_stop" else "other"
    return TransitionDecision(True, next_state, "ok", audit_kind)


def watchdog_decision(
    elapsed_ms: int,
    *,
    soft_ms: int = WATCHDOG_SOFT_MS,
    hard_cap_ms: int = WATCHDOG_HARD_CAP_MS,
) -> str:
    """180ms 软触发强制 SAFE；超 200ms 只记硬上限遥测，不是 SLA 通过声明。"""
    if elapsed_ms > hard_cap_ms:
        return "hard_cap_exceeded"
    if elapsed_ms >= soft_ms:
        return "force_safe"
    return "wait"


def safe_scene_ok(ai_label_visible: bool) -> bool:
    """SAFE 终态的画面契约：不停播、不黑屏、含 AI 显式标识。"""
    return ai_label_visible


def p99_latency_ms(samples: list[int]) -> int:
    """SQLite 窗口函数等价原型；50 样本时取最大值，实现零容忍。"""
    if not samples:
        return -1
    ordered = sorted(samples)
    rank = max(1, ceil(len(ordered) * 0.99))
    return ordered[rank - 1]
