"""三态合规门禁（全局单例）+ 显式状态转换表。

AI_LIVE -> EMERGENCY_STOP -> SAFE 由刹车触发；只能从 SAFE 恢复。
Scheduler 仅拥有提案权：propose() 绝不改变状态。
Watchdog：180ms 软跳闸，200ms 硬上限，用 mono_delta_ms 测量。
状态持久化到 session_state（room_id='default'）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import asdict, dataclass
from typing import Any

from infra.idem import check_and_register, make_key
from infra.timebase import mono_delta_ms, wall_ms

from .audit import stamp_mono, write_audit
from .obs_client import SCENE_AI_LIVE, SCENE_SAFE, FullObsClient, RestrictedObsClient
from .safe_scene import check_ai_label

AI_LIVE = "AI_LIVE"
EMERGENCY_STOP = "EMERGENCY_STOP"
SAFE = "SAFE"
STATES = frozenset({AI_LIVE, EMERGENCY_STOP, SAFE})

WATCHDOG_MS = 180
HARD_CAP_MS = 200

# DDL：audit_event.actor_source 有六值 CHECK；被恢复的身份
# 必须先合法，才可能被写回该表。
_ACTOR_SOURCES = frozenset({
    "console", "http", "gate", "watchdog", "output_guard", "sensitive_topic",
})


def _trace(trace_id: str | None, *parts: str) -> str:
    """调用方提供的 trace，或稳定派生的 trace。绝不退化为 event_id。"""
    if trace_id and trace_id.strip():
        return trace_id.strip()
    return make_key("REQ", "trace", *parts)


# 显式转换表：{from_state: {action: to_state}}。
_TRANSITIONS: dict[str, dict[str, str]] = {
    AI_LIVE: {"emergency_stop": EMERGENCY_STOP, "degrade": SAFE},
    EMERGENCY_STOP: {"confirm_safe": SAFE, "abort": AI_LIVE},
    SAFE: {"recover": AI_LIVE, "emergency_stop": EMERGENCY_STOP},
}


class StateConflict(RuntimeError):
    """从非 SAFE 状态请求 recover -> HTTP 409。"""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    from_state: str
    to_state: str | None
    action: str
    actor: str
    source: str
    reason: str


@dataclass(frozen=True)
class StopResult:
    state: str
    latency_ms: int
    ai_label_visible: bool
    request_id: str
    audit_id: int
    replay: bool = False


class ComplianceGate:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = AI_LIVE
        self._conn: sqlite3.Connection | None = None
        self._policy: dict = {}
        self._env = "GRAY"
        self._restricted = RestrictedObsClient()
        self._privileged = FullObsClient()
        self._timers: set[threading.Timer] = set()

    # -- 生命周期 -------------------------------------------------------
    def reset(self) -> None:
        with self._lock:
            for t in list(self._timers):
                t.cancel()
            self._timers.clear()
            self._state = AI_LIVE
            self._conn = None
            self._policy = {}
            self._env = "GRAY"

    def bind(self, conn: sqlite3.Connection, policy: dict | None = None,
             env: str = "GRAY") -> None:
        with self._lock:
            self._conn = conn
            self._policy = policy or {}
            self._env = env
            # 存在则恢复持久化状态；冷启动 = AI_LIVE。
            row = conn.execute(
                "SELECT state_json FROM session_state "
                "WHERE room_id=? AND session_id=? AND session_key=?",
                ("default", "broadcast_director", "compliance_state"),
            ).fetchone()
            if row:
                try:
                    saved = json.loads(row["state_json"]).get("state")
                    if saved in STATES:
                        self._state = str(saved)
                except (ValueError, AttributeError):
                    pass

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    # -- 提案权 --------------------------------------------------
    def propose(self, action: str, actor: str, source: str) -> Decision:
        """Scheduler 只提案；由门禁决定。状态绝不改变。"""
        with self._lock:
            cur = self._state
            target = _TRANSITIONS.get(cur, {}).get(action)
            if actor == "scheduler" or source == "scheduler":
                return Decision(False, cur, target, action, actor, source,
                                "scheduler holds proposal right only; gate decides")
            if target is None:
                return Decision(False, cur, None, action, actor, source,
                                f"no explicit transition for {cur}/{action}")
            return Decision(True, cur, target, action, actor, source,
                            "transition proposed and validated against table")

    # -- 持久化 -----------------------------------------------------
    def _persist(self, conn: sqlite3.Connection, value: str,
                 extra: dict | None = None) -> None:
        now = wall_ms()
        payload = {"state": value, "updated_at_ms": now, **(extra or {})}
        conn.execute(
            "INSERT INTO session_state"
            "(room_id,session_id,session_key,state_json,last_event_at_ms,"
            " created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(room_id,session_id,session_key) DO UPDATE SET "
            "state_json=excluded.state_json, last_event_at_ms=excluded.last_event_at_ms,"
            " updated_at_ms=excluded.updated_at_ms",
            ("default", "broadcast_director", "compliance_state",
             json.dumps(payload, ensure_ascii=False, sort_keys=True),
             now, now, now),
        )

    # -- watchdog --------------------------------------------------------
    def _watchdog_fire(self, conn: sqlite3.Connection, request_id: str,
                       trace_id: str, env: str) -> None:
        with self._lock:
            if self._state == SAFE:
                return
            self._state = SAFE
        try:
            now = wall_ms()
            write_audit(
                conn,
                event_id=make_key("REQ", "watchdog", request_id),
                event_type="takeover",
                action="watchdog_force_safe",
                actor="watchdog",
                actor_role="gate",
                actor_source="watchdog",
                result="degrade",
                reason="brake exceeded the 180ms watchdog; forced SAFE",
                request_ts_ms=now,
                effective_ts_ms=now,
                latency_ms=WATCHDOG_MS,
                trace_id=_trace(trace_id, "watchdog", request_id),
                room_id="default",
                target_clip_id=None,
                bundle_version=None,
                before_json=json.dumps({"state": EMERGENCY_STOP}, sort_keys=True),
                after_json=json.dumps({"target_state": SAFE,
                                       "watchdog": True}, sort_keys=True),
                action_kind="emergency_stop",
                policy_version=None,
                env=env,
            )
            self._persist(conn, SAFE, {"watchdog": True, "request_id": request_id})
        except sqlite3.Error:
            pass

    # -- 紧急刹车 -------------------------------------------------
    def emergency_stop(
        self,
        conn: sqlite3.Connection,
        *,
        request_id: str,
        actor: str,
        actor_role: str,
        actor_source: str,
        reason: str | None = None,
        trace_id: str = "",
        room_id: str = "default",
        env: str = "GRAY",
        policy_version: str | None = None,
        bundle_version: str | None = None,
        action_kind: str = "emergency_stop",
    ) -> StopResult:
        """刹车到 SAFE。基于 request_id 的 REQ 幂等；无 uuid 回退。"""
        if not request_id or not request_id.strip():
            raise ValueError("request_id is required for emergency_stop")
        key = make_key("REQ", "emergency_stop", request_id)
        verdict, first = check_and_register(
            conn, key, "REQ",
            {"route": "emergency_stop", "request_id": request_id,
             "state": SAFE, "status": "pending"},
        )
        if verdict == "replay":
            d = first or {}
            return StopResult(
                state=str(d.get("state", SAFE)),
                latency_ms=int(d.get("latency_ms", 0)),
                ai_label_visible=bool(d.get("ai_label_visible", True)),
                request_id=request_id,
                audit_id=int(d.get("audit_id", 0)),
                replay=True,
            )

        start_ns = stamp_mono()
        request_ts = wall_ms()
        eff_trace = _trace(trace_id, "emergency_stop", request_id)
        with self._lock:
            from_state = self._state
            self._state = EMERGENCY_STOP

        timer = threading.Timer(WATCHDOG_MS / 1000.0, self._watchdog_fire,
                                args=(conn, request_id, eff_trace, env))
        timer.daemon = True
        with self._lock:
            self._timers.add(timer)
        timer.start()

        issues: list[str] = []
        ai_label_visible = True
        scene_switched = False
        try:
            # 授权刹车路径：通过真实客户端切换到 SAFE 场景。
            # 缺失/被拒绝的 OBS 调用记录为一个问题；绝不
            # 转换成虚假的 accepted 回执，也不阻断本地状态与身份持久化。
            try:
                receipt = self._privileged.call("SetCurrentProgramScene",
                                                {"sceneName": SCENE_SAFE})
                scene_switched = bool(receipt.accepted)
                if not receipt.accepted:
                    issues.append(f"{SCENE_SAFE} scene switch refused: {receipt.detail}")
            except Exception as exc:
                issues.append(f"{type(exc).__name__}: {exc}")
            decision = self.propose("confirm_safe", actor, actor_source)
            if not decision.allowed:
                issues.append(decision.reason)
            with self._lock:
                self._state = decision.to_state or SAFE
            # 安全帧标签回读：false -> 恢复审计 + 拒绝该帧。
            status = check_ai_label(
                conn=conn, trace_id=eff_trace,
                event_id=make_key("REQ", "ai_label", request_id),
                room_id=room_id, env=env, actor=actor,
                actor_role=actor_role, actor_source=actor_source,
            )
            ai_label_visible = status.visible
            if status.reject_frame:
                issues.append("safety frame rejected: AI label absent")
            self._persist(conn, SAFE, {
                "request_id": request_id,
                "from_state": from_state,
                # D-B15：记住真实的刹车身份，这样裸
                # recover({request_id}) 可以复用它，而不是捏造
                # 'system' / 'unknown' 占位符。bind() 只读取
                # "state" 键，因此这些额外键对重启无害。
                "actor": actor,
                "actor_role": actor_role,
                "actor_source": actor_source,
            })
        except Exception as exc:
            issues.append(f"{type(exc).__name__}: {exc}")
        finally:
            timer.cancel()
            with self._lock:
                self._timers.discard(timer)
                self._state = SAFE

        effective_ts = wall_ms()
        latency_ms = mono_delta_ms(start_ns)
        # 'target_state=SAFE' 只属于成功的刹车。出错时
        # after_json 必须描述真实结果，绝不声称 SAFE。
        result_value = "restore" if not issues else "error"
        reason_text = reason or "operator emergency brake"
        if issues:
            reason_text = f"{reason_text}; issues={';'.join(issues)}"
        if latency_ms > HARD_CAP_MS:
            # 仅遥测。这不是 SLA 达标声明。
            reason_text = f"{reason_text}; hard_cap_exceeded_ms={latency_ms}"
        if issues:
            after_payload = {
                "result": "error",
                "state": SAFE,
                "issues": issues,
                "ai_label_visible": ai_label_visible,
                "request_id": request_id,
                "scene_switched": scene_switched,
            }
        else:
            after_payload = {
                "target_state": SAFE,
                "action_kind": action_kind,
                "ai_label_visible": ai_label_visible,
                "request_id": request_id,
                "scene_switched": scene_switched,
            }
        audit_id = write_audit(
            conn,
            event_id=key,
            event_type="takeover",
            action=action_kind,
            actor=actor,
            actor_role=actor_role,
            actor_source=actor_source,
            result=result_value,
            reason=reason_text,
            request_ts_ms=request_ts,
            effective_ts_ms=effective_ts,
            latency_ms=latency_ms,
            trace_id=eff_trace,
            room_id=room_id,
            target_clip_id=None,
            bundle_version=bundle_version,
            before_json=json.dumps({"state": from_state}, sort_keys=True),
            after_json=json.dumps(after_payload, ensure_ascii=False, sort_keys=True),
            action_kind=action_kind,
            policy_version=policy_version,
            env=env,
        )
        result = StopResult(state=SAFE, latency_ms=latency_ms,
                            ai_label_visible=ai_label_visible,
                            request_id=request_id, audit_id=audit_id)
        conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                     (json.dumps({**asdict(result), "replay": False},
                                 ensure_ascii=False, sort_keys=True, default=str), key))
        return result

    # -- 恢复 --------------------------------------------------------
    def recover(
        self,
        conn: sqlite3.Connection,
        *,
        request_id: str,
        actor: str,
        actor_role: str,
        actor_source: str,
        reason: str | None = None,
        trace_id: str = "",
        room_id: str = "default",
        env: str = "GRAY",
        policy_version: str | None = None,
    ) -> dict[str, Any]:
        """只有 SAFE 可以恢复。任何其他状态都抛出 StateConflict（409）。"""
        if not request_id or not request_id.strip():
            raise ValueError("request_id is required for recover")
        with self._lock:
            if self._state != SAFE:
                raise StateConflict(
                    f"recover allowed only from SAFE; current={self._state}")
        key = make_key("REQ", "recover", request_id)
        verdict, first = check_and_register(
            conn, key, "REQ",
            {"route": "recover", "request_id": request_id,
             "state": AI_LIVE, "status": "pending"},
        )
        if verdict == "replay":
            return {"replay": True, "decision": first, "request_id": request_id,
                    "state": AI_LIVE}

        start_ns = stamp_mono()
        request_ts = wall_ms()
        issues: list[str] = []
        scene_switched = False
        try:
            receipt = self._privileged.call("SetCurrentProgramScene",
                                            {"sceneName": SCENE_AI_LIVE})
            scene_switched = bool(receipt.accepted)
            if not scene_switched:
                issues.append(f"{SCENE_AI_LIVE} scene switch refused: {receipt.detail}")
        except Exception as exc:
            # 未配置 OBS 时仍恢复本地合规状态，但如实记录外部切换失败，
            # 绝不把未发生的场景切换写成成功回执。
            issues.append(f"{type(exc).__name__}: {exc}")
        with self._lock:
            self._state = AI_LIVE
        self._persist(conn, AI_LIVE, {"request_id": request_id})
        effective_ts = wall_ms()
        latency_ms = mono_delta_ms(start_ns)
        result_value = "restore" if not issues else "error"
        reason_text = reason or "operator recovered AI live from SAFE"
        if issues:
            reason_text = f"{reason_text}; issues={';'.join(issues)}"
        after_payload = {
            "target_state": AI_LIVE,
            "request_id": request_id,
            "scene_switched": scene_switched,
            "result": result_value,
        }
        if issues:
            after_payload["issues"] = issues
        audit_id = write_audit(
            conn,
            event_id=key,
            event_type="takeover",
            action="recover",
            actor=actor,
            actor_role=actor_role,
            actor_source=actor_source,
            result=result_value,
            reason=reason_text,
            request_ts_ms=request_ts,
            effective_ts_ms=effective_ts,
            latency_ms=latency_ms,
            trace_id=_trace(trace_id, "recover", request_id),
            room_id=room_id,
            target_clip_id=None,
            bundle_version=None,
            before_json=json.dumps({"state": SAFE}, sort_keys=True),
            after_json=json.dumps(after_payload, ensure_ascii=False, sort_keys=True),
            action_kind="other",
            policy_version=policy_version,
            env=env,
        )
        result = {"replay": False, "request_id": request_id, "state": AI_LIVE,
                  "latency_ms": latency_ms, "audit_id": audit_id,
                  "recovered": True, "env": env, "scene_switched": scene_switched}
        conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                     (json.dumps(result, ensure_ascii=False, sort_keys=True), key))
        return result


_GATE = ComplianceGate()


def get_gate() -> ComplianceGate:
    """唯一的全局三态单例。"""
    return _GATE


def reset_gate() -> None:
    _GATE.reset()


def last_brake_identity(conn: sqlite3.Connection) -> tuple[str, str, str] | None:
    """D-B15：恢复上一次成功紧急刹车的真实 (actor, actor_role, actor_source)，
    这样裸 ``recover({request_id})`` 可以复用它，
    而不必由调用方重新声明三元组。

    绝不捏造 'system' / 'unknown' / 任何其他占位符。有两个来源，
    按优先级排序：
      1. ``session_state.compliance_state`` -> ``state_json``，由
         ``ComplianceGate.emergency_stop`` 通过 ``_persist`` 写入，
         其中身份在刹车时已解析；
      2. ``audit_event`` 回退：最新的成功刹车，既可能是普通的
         emergency_stop，也可能是 ``/api/takeover`` 兼容别名
         （``action_kind IN('emergency_stop','legacy_takeover')`` 且
         ``result='restore'``）。Watchdog 行是 ``result='degrade'``，失败的
         刹车是 ``result='error'``，恢复行是 ``action_kind='other'`` ->
         全部刻意排除。绝不能加入 'other'：恢复行本身就是
         ``action_kind='other' AND result='restore'``，若纳入它
         就会把一次恢复误认作它自己之前的那次刹车。
    只有当三个字段都非空、且
    ``actor_source`` 是 DDL 六值之一时，来源才可信（非法值绝不可能
    被写回 audit_event）。两个来源都不存在 -> None，
    调用方会将其转为明确的 400，而不是捏造身份。
    """
    row = conn.execute(
        "SELECT state_json FROM session_state "
        "WHERE room_id='default' AND session_id='broadcast_director' "
        "AND session_key='compliance_state'",
    ).fetchone()
    if row is not None:
        try:
            saved = json.loads(row["state_json"])
        except (ValueError, TypeError):
            saved = {}
        ident = _identity_from_mapping(saved)
        if ident is not None:
            return ident

    audit = conn.execute(
        "SELECT actor,actor_role,actor_source FROM audit_event "
        "WHERE action_kind IN('emergency_stop','legacy_takeover') "
        "AND result='restore' ORDER BY audit_id DESC LIMIT 1",
    ).fetchone()
    if audit is not None:
        return _identity_from_mapping(audit)
    return None


def _identity_from_mapping(row: Any) -> tuple[str, str, str] | None:
    """在复用前校验一条身份记录（dict 或 sqlite3.Row）。"""
    try:
        actor = row["actor"]
        role = row["actor_role"]
        src = row["actor_source"]
    except (KeyError, TypeError, IndexError):
        return None
    if not (actor and str(actor).strip()
            and role and str(role).strip()
            and src and str(src).strip()):
        return None
    src = str(src).strip()
    if src not in _ACTOR_SOURCES:      # DDL CHECK 门禁：绝不复用非法值
        return None
    return (str(actor).strip(), str(role).strip(), src)
