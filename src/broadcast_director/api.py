"""系统 B Web 入口（端口 8766）。单一 FastAPI 应用，统一信封。

所有端点均为同步 def。每个请求模型都使用 extra="forbid"；
env / provider_mode 由服务端写入，客户端若提供则以 422 信封拒绝。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

import infra.db as db
from infra.monitor import probe
from infra.timebase import wall_ms
from shared_core.dispatch_index import IndexError_
from shared_core.policy_config import assert_client_safe, server_snapshot
from shared_core.policy_config import get as policy_get
from shared_core.ref_data_registry import load_registry

from . import (
    bundle_importer,
    dyhub_bridge,
    event_adapter,
    rank_service,
    realism,
    rules,
    scene_registry,
    scheduler,
    selector,
    streamer,
)
from .audit import write_audit
from .compliance_gate import SAFE, StateConflict, last_brake_identity
from .envelope import envelope_err, envelope_ok
from .obs_client import ObsUnavailable, set_product_info_text
from .state import BState, build_default_state

ROLE = Literal["operator", "gate"]
SOURCE = Literal["console", "http", "gate", "watchdog",
                 "output_guard", "sensitive_topic"]


def _apply_rank(state: Any, conn: sqlite3.Connection, evt: Any,
                room_id: str, now_ms: int) -> tuple[dict, list[str]]:
    """计分并产出待播放 cue；异常显式上抛，由 decide 转为可见降级。

    只在 ingest 判定为首次事件后被调用，因此重放不会重复计分。
    """
    cfg = state.rank
    if cfg is None or evt.value <= 0 or not evt.user_hash:
        return {}, []
    board = rank_service.load_board(conn, room_id, now_ms, cfg)
    outcome = rank_service.apply_gift(
        board, evt.user_hash, evt.value, now_ms, cfg)
    rank_service.save_board(conn, room_id, outcome.board, now_ms)
    by_clip = (state.indexes or {}).get("by_clip_id") or {}
    clips = [cue.clip_id for cue in outcome.cues if cue.clip_id in by_clip]
    missing = [cue.clip_id for cue in outcome.cues if cue.clip_id not in by_clip]
    detail: dict[str, object] = {
        "total_diamonds": outcome.total_diamonds,
        "score_delta": outcome.score_delta,
        "round_no": outcome.round_no,
        "cues": [{"clip_id": cue.clip_id, "reason": cue.reason} for cue in outcome.cues],
        "cues_missing_from_bundle": missing,
    }
    return detail, clips
# audit_event.actor_source 上的 DDL CHECK：只有这六个值可以写入数据库。
_LEGAL_ACTOR_SOURCES = frozenset({
    "console", "http", "gate", "watchdog", "output_guard", "sensitive_topic",
})


def ws_protocol_available() -> bool:
    """uvicorn 的 /ws 升级需要服务端 WS 协议实现。

    裸 uvicorn 只带 click/h11：缺库时握手返回 404，B 侧调度成功但
    play/status/alert 一个都推不出去。/ready 必须把这种部署缺陷暴露出来。
    """
    return any(importlib.util.find_spec(name) is not None
               for name in ("websockets", "wsproto"))


class EventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str | None = None
    # D-B15：console/pages/app.js 提交此事件类型标签。它是宽松的
    # str（绝不是 Literal），因此新的前端值不会被 422 拒绝。
    # normalize() 通过 getattr 读取字段但不消费它：它既不属于 EVT 幂等键，
    # 也不改变归一化语义。
    kind: str | None = None
    upstream_event_id: str | None = None
    event_id: str | None = None
    user: str | None = None
    text: str | None = None
    intent: str | None = None
    occurred_at_ms: int | None = None
    room_id: str | None = None
    product_id: str | None = None
    trigger_phrase: str | None = None
    # 礼物钻石数；不进 EVT 幂等键，缺省 0（老客户端无需改动）。
    value: int | None = None


class BundleImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bundle_version: str | None = None


class BundleRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    actor: str | None = None
    actor_role: ROLE | None = None
    actor_source: SOURCE | None = None
    # D-B15：console 形状（宽松 str，绝不是 Literal），与上面的旧版
    # actor / actor_role / actor_source 三元组并存。
    source: str | None = None
    operator: str | None = None
    reason: str | None = None
    room_id: str | None = None


class EmergencyStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    actor: str | None = None
    actor_role: ROLE | None = None
    actor_source: SOURCE | None = None
    source: str | None = None
    operator: str | None = None
    reason: str | None = None
    room_id: str | None = None


class RecoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    actor: str | None = None
    actor_role: ROLE | None = None
    actor_source: SOURCE | None = None
    source: str | None = None
    operator: str | None = None
    reason: str | None = None
    room_id: str | None = None


class TakeoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    actor: str | None = None
    actor_role: ROLE | None = None
    actor_source: SOURCE | None = None
    source: str | None = None
    operator: str | None = None
    reason: str | None = None
    room_id: str | None = None


class ModeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["live"] = "live"
    rtmp_url: str | None = None
    request_id: str | None = None
    operator: str | None = None


class StreamPlayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clip_id: str | None = None
    request_id: str | None = None
    room_id: str | None = None


class SceneSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: str


def _resolve_identity(
    req: Any, tid: str, s: BState,
) -> tuple[str, str, str] | JSONResponse:
    """D-B15：返回真实的 (actor, actor_role, actor_source) 三元组。

    接受三种形状，按优先级排序：
      1. 旧版 actor / actor_role / actor_source 全部存在 -> 原样使用；
      2. console operator（+ 可选的宽松 source）-> actor=operator，
         actor_role='operator' 仅由服务端决定，actor_source 被
         钳制到 DDL 六值集合内（新颖的前端值不应被 422 拒绝，
         但也绝不能进入 audit_event 导致插入失败）；
      3. 裸 recover({request_id}) -> 从 session_state / audit_event 恢复
         上一次刹车的真实身份。绝不捏造 'system'、'unknown'
         或任何其他占位符。
    ``request_id`` 在每种形状中都是必填的；没有服务端 uuid 回退。
    """
    if not req.request_id or not str(req.request_id).strip():
        return envelope_err(400, "request_id is required", tid)

    actor = getattr(req, "actor", None)
    role = getattr(req, "actor_role", None)
    source = getattr(req, "actor_source", None)
    if (actor and str(actor).strip()
            and role and str(role).strip()
            and source and str(source).strip()):
        # 1) 旧版三列：绝不改写调用方的身份。
        return (str(actor).strip(), str(role), str(source))

    operator = getattr(req, "operator", None)
    if operator and str(operator).strip():
        # 2) console 形状。actor_role 由服务端定义，客户端不能设置。
        raw_source = getattr(req, "source", None)
        src = (str(raw_source).strip()
               if raw_source and str(raw_source).strip() else "console")
        if src not in _LEGAL_ACTOR_SOURCES:
            src = "console"
        return (str(operator).strip(), "operator", src)

    # 3) 裸 recover：复用上次刹车持久化的真实身份。
    restored = last_brake_identity(s.conn)
    if restored is None:
        return envelope_err(
            400,
            "no prior operator identity to recover with: supply operator or "
            "actor/actor_role/actor_source",
            tid,
        )
    return restored


class WsHub:
    """B 核心 ``WS /ws`` 的进程内 play/status/alert 广播器。

    同步端点运行在线程池中；``publish`` 通过 ``run_coroutine_threadsafe``
    在捕获到的事件循环上调度发送。没有无界队列：发送失败时慢速/失联客户端
    会被丢弃。
    """

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def bind_loop(self) -> None:
        self._loop = asyncio.get_running_loop()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        with self._lock:
            self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.discard(ws)

    async def _broadcast(self, message: str) -> None:
        for ws in list(self._clients):
            try:
                await ws.send_text(message)
            except Exception:
                self.disconnect(ws)

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        """线程安全的推送；仅当未绑定事件循环时（测试/离线）为空操作。"""
        if self._loop is None:
            return
        message = json.dumps(
            {"kind": kind, "data": data, "ts": wall_ms()},
            ensure_ascii=False, sort_keys=True,
        )
        asyncio.run_coroutine_threadsafe(self._broadcast(message), self._loop)

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)


def _taxonomy(s: BState) -> dict | None:
    try:
        return load_registry(str(policy_get("config_dir", "config", s.policy)))["taxonomy"]
    except (OSError, KeyError, ValueError):
        return None


def _clips_from_indexes(indexes: dict) -> list[dict]:
    """将五索引快照展平为 realism 片段行（id/intent/role）。"""
    rows: dict[str, dict] = {}
    for intent, ids in (indexes.get("by_intent") or {}).items():
        for cid in ids:
            rows.setdefault(str(cid), {"id": str(cid), "intent": str(intent), "role": "single"})
    for (intent, role), ids in (indexes.get("by_intent_role") or {}).items():
        for cid in ids:
            rows.setdefault(str(cid), {"id": str(cid), "intent": str(intent), "role": str(role)})
            rows[str(cid)]["intent"] = str(intent)
            rows[str(cid)]["role"] = str(role)
    return list(rows.values())


def _scene_result(scene: scene_registry.SceneConfig) -> dict[str, object]:
    return {
        "scene": scene.key,
        "label": scene.label,
        "bundle_version": scene.bundle_version,
        "configured": scene.configured,
        "events": [preset.as_dict() for preset in scene.presets],
    }


def _scene_pointer_matches(s: BState, scene: scene_registry.SceneConfig) -> bool:
    return (s.active or {}).get("bundle_version") == scene.bundle_version


def _cooldown_map(conn: Any, room_id: str) -> dict[str, int]:
    out: dict[str, int] = {}
    rows = conn.execute(
        "SELECT subject,last_play_at_ms,min_replay_interval_ms FROM cooldown_state "
        "WHERE room_id=? AND scope='clip'", (room_id,),
    ).fetchall()
    for r in rows:
        if r["last_play_at_ms"] is None:
            continue
        out[r["subject"]] = int(r["last_play_at_ms"]) + int(r["min_replay_interval_ms"])
    return out


def _brake(s: BState, req: Any, tid: str, action_kind: str,
           ident: tuple[str, str, str], hub: WsHub | None = None) -> Any:
    # D-B15：处理器已解析过一次身份（三种接受的形状）。在 console 形状下
    # req.actor / req.actor_role / req.actor_source 为 None，
    # 因此在这里读取它们会在 .strip() 时崩溃。绝不捏造占位符。
    actor, role, src = ident
    try:
        res = s.gate.emergency_stop(
            s.conn,
            request_id=req.request_id.strip(),
            actor=actor,
            actor_role=role,
            actor_source=src,
            reason=req.reason,
            trace_id=tid,
            room_id=req.room_id or "default",
            env=s.env,
            policy_version=str(policy_get("schema_version", "1", s.policy)),
            bundle_version=(s.active or {}).get("bundle_version"),
            action_kind=action_kind,
        )
    except ValueError as exc:
        return envelope_err(400, str(exc), tid)
    except StateConflict as exc:
        return envelope_err(409, str(exc), tid)
    data = asdict(res)
    data["alias_of"] = "emergency_stop" if action_kind == "legacy_takeover" else None
    if hub is not None:
        hub.publish("status", {"state": res.state, "request_id": req.request_id})
        if res.latency_ms > 200 or not res.ai_label_visible:
            hub.publish("alert", {
                "kind": "brake_degraded", "request_id": req.request_id,
                "latency_ms": res.latency_ms,
                "ai_label_visible": res.ai_label_visible,
            })
    return envelope_ok(data, tid)


async def _ensure_dyhub_webhook() -> None:
    """启动时幂等注册 dyhub 回调；dyhub 可能晚于 B 就绪，故有界重试。"""
    for _ in range(10):
        if not dyhub_bridge.enabled():
            return
        ok, reason = await asyncio.to_thread(
            dyhub_bridge.register_stream_callback, "",
        )
        if ok or "room id missing" in reason or "not configured" in reason:
            return
        await asyncio.sleep(2)


def create_app(state: BState | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal state
        if state is None:
            state = build_default_state()
        app.state.state = state
        catalog = scene_registry.load_catalog(
            str(policy_get("config_dir", "config", state.policy)))
        app.state.scene_catalog = catalog
        active_version = (state.active or {}).get("bundle_version")
        matched = catalog.find_by_bundle(str(active_version) if active_version else None)
        state.scene = matched.key if matched else catalog.default_scene
        hub = WsHub()
        hub.bind_loop()
        app.state.ws_hub = hub
        db.assert_schema(state.conn)       # 启动门禁：不匹配则拒绝
        state.gate.reset()
        state.gate.bind(state.conn, state.policy, state.env)
        scheduler.reset_runtime()
        scheduler.ensure_runtime(state)
        # P3：可选的 realism/rules 引擎。两者默认关闭，以保持冻结的
        # V2 事件语义（总是选择、总是播放一个）不变。
        state.realism = None
        state.rules = None
        if bool(policy_get("realism_enabled", False, state.policy)):
            clips = _clips_from_indexes(state.indexes)
            state.realism = realism.RealismPolicy(clips)
        rules_path = str(policy_get("rules_path", "", state.policy) or "").strip()
        if rules_path:
            try:
                state.rules = rules.RuleLoader.from_json(rules_path)
            except (OSError, ValueError, rules.RuleError):
                state.rules = None
        state.rank = None
        if bool(policy_get("rank_enabled", False, state.policy)):
            rank_path = str(policy_get("rank_config", "", state.policy) or "").strip()
            if not rank_path:
                raise ValueError("rank_enabled requires rank_config")
            config_dir = Path(str(policy_get("config_dir", "config", state.policy)))
            resolved = (config_dir / rank_path).resolve()
            if not resolved.is_relative_to(config_dir.resolve()):
                raise ValueError("rank_config escapes config dir")
            state.rank = rank_service.load_config(resolved)
        streamer.reset_runtime()
        # P0/D3：后台重连守护进程。每次 tick 读取 s.active，
        # 因此 bundle 导入/回滚无需重启应用即可生效。
        streamer.start_supervisor(state.bundles_dir, lambda: state.active)
        state.ready = True
        webhook_task = (
            asyncio.create_task(_ensure_dyhub_webhook())
            if dyhub_bridge.enabled() else None
        )
        try:
            yield
        finally:
            if webhook_task is not None:
                webhook_task.cancel()
                try:
                    await webhook_task
                except asyncio.CancelledError:
                    pass
            state.ready = False
            streamer.stop_supervisor()
            streamer.stop()

    app = FastAPI(title="broadcast-director B / V2.0", version="2.0.0",
                  lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # 框架层面的校验也必须保持统一信封。
        return envelope_err(422, f"invalid request payload: {exc}", uuid.uuid4().hex)

    def st(request: Request) -> BState:
        return request.app.state.state

    @app.websocket("/ws")
    async def ws_play_log(websocket: WebSocket) -> None:
        """仅 B 核心（8766）：真实的 play/status/alert 推送。DyHub 8757 拥有
        自己的 /ws，此处刻意不触碰。"""
        hub: WsHub = websocket.app.state.ws_hub
        await hub.connect(websocket)
        hub.publish("status", {"ready": bool(websocket.app.state.state.ready)})
        try:
            while True:
                await websocket.receive_text()  # 入站保活；忽略
        except WebSocketDisconnect:
            hub.disconnect(websocket)

    @app.get("/health")
    def health() -> dict:
        return envelope_ok({"status": "ok", "env": server_snapshot()["env"],
                            "profile": "B"}, uuid.uuid4().hex)

    @app.get("/ready")
    def ready(request: Request) -> Any:
        tid = uuid.uuid4().hex
        checks = probe(st(request).conn)   # 原样暴露；ffmpeg 门禁不变
        if not st(request).ready or not checks["ready"]:
            return envelope_err(503, "not ready", tid)
        if not ws_protocol_available():
            return envelope_err(503, "websocket protocol library missing", tid)
        return envelope_ok(checks, tid)

    @app.get("/api/status")
    def status(request: Request, profile: str = "B") -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        if profile != "B":
            return envelope_err(400, "only profile=B is implemented this round", tid)

        def _n(sql: str, args: tuple = ()) -> int:
            return int(s.conn.execute(sql, args).fetchone()["n"])

        review: dict = {}
        row = s.conn.execute(
            "SELECT state_json FROM session_state WHERE room_id=? AND session_key=?",
            ("default", "bundle_review"),
        ).fetchone()
        if row:
            try:
                review = json.loads(row["state_json"])
            except (ValueError, TypeError):
                review = {}
        lat = s.conn.execute(
            "SELECT latency_ms FROM audit_event WHERE latency_ms IS NOT NULL "
            "ORDER BY audit_id DESC LIMIT 1",
        ).fetchone()
        lat_samples = int(s.conn.execute(
            "SELECT COUNT(*) AS n FROM audit_event WHERE latency_ms IS NOT NULL",
        ).fetchone()["n"])
        snapshot = server_snapshot()
        data = {
            "env": snapshot["env"],
            "provider_mode": snapshot["provider_mode"],
            "profile": profile,
            "compliance_state": s.gate.state,
            "schema_version": s.schema_version,
            "active_bundle": (s.active or {}).get("bundle_version"),
            "broadcast_events": _n("SELECT COUNT(*) AS n FROM broadcast_event"),
            "play_events": _n("SELECT COUNT(*) AS n FROM play_event"),
            "audit_events": _n("SELECT COUNT(*) AS n FROM audit_event"),
            "bundle_versions": _n("SELECT COUNT(*) AS n FROM bundle_version"),
            "event_idem": _n("SELECT COUNT(*) AS n FROM event_idem"),
            "session_states": _n("SELECT COUNT(*) AS n FROM session_state"),
            "cooldown_states": _n("SELECT COUNT(*) AS n FROM cooldown_state"),
            "clip_policies": _n("SELECT COUNT(*) AS n FROM clip_policy"),
            "projection_dirty": _n(
                "SELECT COUNT(*) AS n FROM bundle_version WHERE projection_dirty=1"),
            # 真实的复核计数：由 import_bundle 在实际运行 validate_v2
            # 并回读每一个 XMP 标签后持久化。
            "review_checked": int(review.get("review_checked", 0)),
            "implicit_label_checked": int(review.get("implicit_label_checked", 0)),
            "review_source": "real validate_v2 + XMP label read-back at import time",
            # 仅遥测：证明探测链存在且非负；
            # 它并非 1 秒 SLA 达标声明。
            "latency_ms": int(lat["latency_ms"]) if lat else 0,
            "latency_probe_present": lat is not None,
            "latency_samples": lat_samples,
            "latency_note": "mono_delta_ms telemetry only; non-negative; no SLA claim",
            "rank_board": rank_service.load_board_for_status(
                s.conn, str(policy_get("room_id", "default", s.policy))),
        }
        return envelope_ok(data, tid)

    def _handle_event(request: Request, req: EventRequest) -> Any:
        try:
            assert_client_safe(req.model_dump())          # ① env/provider_mode -> 422
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        # ② source 缺失 / 空 / 全空白 -> 400
        if not req.source or not req.source.strip():
            return envelope_err(400, "source is required", tid)
        # ③ dedup_id = upstream_event_id 或 event_id；两者皆空 -> 400
        up = (req.upstream_event_id or "").strip() or None
        eid = (req.event_id or "").strip() or None
        if not up and not eid:
            return envelope_err(400, "one of upstream_event_id / event_id is required", tid)
        # ④ 两者皆非空且不相等 -> 409
        if up and eid and up != eid:
            return envelope_err(409, "upstream_event_id and event_id disagree", tid)
        # ⑤ 服务端绝不捏造 id（此处没有任何 uuid 回退）。

        room_id = req.room_id or "default"
        occurred = req.occurred_at_ms if req.occurred_at_ms is not None else wall_ms()
        recent = [r["clip_id"] for r in s.conn.execute(
            "SELECT clip_id FROM play_event WHERE room_id=? ORDER BY play_seq DESC LIMIT 6",
            (room_id,),
        ).fetchall()]
        cooldown = _cooldown_map(s.conn, room_id)

        # 若索引快照尚未加载，则惰性重建。
        if not s.indexes and s.active:
            try:
                s.indexes = selector.load_indexes(
                    s.bundles_dir / str(s.active["bundle_version"]), _taxonomy(s))
            except (OSError, ValueError, IndexError_):
                pass

        def _overlay_product(product_id: str | None) -> dict:
            if not product_id or s.gate.state == SAFE:
                return {"attempted": False, "accepted": False, "reason": "skipped"}
            info = load_registry()["lexicon"].get("product_db", {}).get(product_id, {})
            if not info:
                return {"attempted": False, "accepted": False, "reason": "unknown_product"}
            text = f"{info.get('name') or product_id} {info.get('spec') or ''}".strip()
            try:
                receipt = set_product_info_text(text)
                return {"attempted": True, "accepted": receipt.accepted, "detail": receipt.detail}
            except ObsUnavailable as exc:
                return {"attempted": True, "accepted": False, "reason": str(exc)}

        def _record_decision_audit(evt: Any, reason: str | None,
                                   action: str, event_id: str) -> None:
            """无 play 帧的决策必须留审计，否则前端事件永远停在待调度。"""
            source = str(req.source or "").strip()
            actor_source = source if source in _LEGAL_ACTOR_SOURCES else "http"
            write_audit(
                s.conn,
                event_id=event_id,
                event_type="spot_check",
                action=action,
                actor="operator",
                actor_role="operator",
                actor_source=actor_source,
                result="degrade",
                reason=reason or "no matching clip",
                request_ts_ms=evt.occurred_at_ms,
                effective_ts_ms=wall_ms(),
                latency_ms=max(0, wall_ms() - evt.occurred_at_ms),
                trace_id=tid,
                room_id=room_id,
                target_clip_id=None,
                bundle_version=(s.active or {}).get("bundle_version"),
                before_json=None,
                after_json=json.dumps({
                    "product_id": getattr(evt, "product_id", None),
                    "trigger_phrase": getattr(evt, "trigger_phrase", None),
                    "reason": reason,
                }, ensure_ascii=False, sort_keys=True),
                action_kind="other",
                policy_version="sku-clip-v1",
                env=server_snapshot()["env"],
            )

        def _record_unmatched(evt: Any, reason: str | None) -> None:
            _record_decision_audit(
                evt, reason, "clip_unmatched",
                f"unmatched-{evt.source}-{evt.dedup_id}")

        def _record_throttled(evt: Any, reason: str | None) -> None:
            _record_decision_audit(
                evt, reason, "clip_throttled",
                f"throttled-{evt.source}-{evt.dedup_id}")

        def _record_rejected(evt: Any, reason: str | None) -> None:
            _record_decision_audit(
                evt, reason, "clip_rejected",
                f"rejected-{evt.source}-{evt.dedup_id}")

        def _record_ignored(evt: Any, reason: str | None) -> None:
            _record_decision_audit(
                evt, reason, "clip_ignored",
                f"ignored-{evt.source}-{evt.dedup_id}")

        def _record_degraded(evt: Any, reason: str | None) -> None:
            _record_decision_audit(
                evt, reason, "clip_degraded",
                f"degraded-{evt.source}-{evt.dedup_id}")

        def decide(evt: Any) -> dict:
            # ⑦ 仅首次：计分 -> 选择 -> 有界队列 -> play_event
            rank_detail: dict[str, object] = {}
            rank_clips: list[str] = []
            try:
                rank_detail, rank_clips = _apply_rank(
                    s, s.conn, evt, room_id, occurred)
            except (ValueError, OSError, sqlite3.Error) as exc:
                _record_degraded(evt, f"rank_board_error: {exc}")
                return {"status": "degraded", "reason": f"rank_board_error: {exc}",
                        "clips": [], "played": 0}
            overlay = _overlay_product(getattr(evt, "product_id", None))
            realism_decision = None
            if s.realism is not None:
                event_view = {
                    "kind": str(req.kind or ""), "text": str(req.text or ""),
                    "value": float(evt.value), "user_hash": evt.user_hash or "",
                    "clip_id": "",
                }
                realism_decision = s.realism.decide(event_view)
                if not realism_decision.accept:
                    _record_ignored(evt, realism_decision.reason)
                    return {"status": "ignored", "reason": realism_decision.reason,
                            "clips": [], "played": 0,
                            "realism": {"reason": realism_decision.reason}}

            try:
                picks, unmatched_reason = selector.pick_composed_with_reason(
                    evt, s.indexes, cooldown, recent)
            except IndexError_ as exc:
                # 整包拒绝必须留 audit：否则前端 dyhub 事件永远停在待调度。
                _record_rejected(evt, str(exc))
                return {"status": "rejected", "reason": str(exc), "clips": [],
                        "played": 0, "selection": "whole_bundle_rejected", "overlay": overlay}
            if rank_clips:
                picks = rank_clips + [c for c in picks if c not in rank_clips]
            if not picks:
                _record_unmatched(evt, unmatched_reason)
                return {"status": "unmatched", "reason": unmatched_reason,
                        "clips": [], "played": 0, "overlay": overlay,
                        "product_id": getattr(evt, "product_id", None),
                        "trigger_phrase": getattr(evt, "trigger_phrase", None)}

            # P3：规则命中作为候选（按优先级排序）暴露，
            # 并在选择器挑选之后交错插入；它们绝不绕过上方的
            # 整个 bundle 拒绝门禁。
            rule_hits: list[str] = []
            if s.rules is not None:
                rule_hits = [m.clip_id for m in s.rules.match({
                    "kind": str(req.kind or ""), "text": str(req.text or ""),
                    "value": float(evt.value),
                })]
                ordered = [c for c in rule_hits if c in picks]
                picks = ordered + [c for c in picks if c not in ordered]

            # 当 realism 提出组合片段时，限制到配置的上限
            # （默认 1，保持冻结的“每事件一行”不变量）。
            play_max = 1
            if realism_decision is not None and realism_decision.clip_ids:
                proposed = [c for c in realism_decision.clip_ids if c in picks]
                picks = proposed + [c for c in picks if c not in proposed]
                play_max = max(1, int(policy_get("realism_max_clips", 1, s.policy)))
            played = 0
            for cid in picks[:play_max]:    # 受 switch() 中的切换预算约束
                try:
                    prepared = scheduler.prepare(cid, s.indexes)
                    receipt = scheduler.switch(prepared, "composed")
                    if not receipt.accepted:
                        # 切换预算拒绝时既不发 play 帧也不排队：必须留审计，
                        # 否则这条事件在前端永远停在待调度。
                        _record_throttled(evt, receipt.detail)
                        return {"status": "throttled", "reason": receipt.detail,
                                "clips": picks[:played], "played": played, "overlay": overlay}

                    # 先落库 play_event、发 WS，再尝试同步 OBS 媒体源。
                    # OBS 未配置或切源失败不阻断本地派发，只记录 last_error。
                    scheduler.record_play(s.conn, room_id, cid,
                                          prepared.ai_label_state, 0,
                                          evt.occurred_at_ms)
                    played += 1
                    request.app.state.ws_hub.publish("play", {
                        "clip_id": cid, "room_id": room_id,
                        "event_id": evt.dedup_id, "played": played,
                    })

                    # 尝试同步 OBS 媒体源；失败不改变本地派发结果
                    try:
                        obs_result = streamer.switch_clip(
                            cid, s.bundles_dir, s.active, evt.dedup_id)
                        if not obs_result.get("accepted"):
                            # OBS 未配置或切源失败：记录错误，不阻断流程
                            streamer.set_last_error(f"OBS switch failed: {obs_result.get('error')}")
                    except Exception as exc:
                        streamer.set_last_error(f"OBS switch error: {exc}")

                except Exception as exc:
                    _record_degraded(evt, str(exc))
                    return {"status": "degraded", "reason": str(exc),
                            "clips": picks, "played": played}
            result = {"status": "accepted", "clips": picks, "played": played,
                      "queued": len(picks), "room_id": room_id,
                      "rule_hits": rule_hits, "overlay": overlay}
            if rank_detail:
                result["rank"] = rank_detail
            if realism_decision is not None:
                # delay_ms 只上报、不休眠：同步端点不得跨计时器
                # 持有 SQLite 连接（线程安全）。
                result["realism"] = {
                    "reason": realism_decision.reason,
                    "delay_ms": realism_decision.delay_ms,
                    "emotion": realism_decision.emotion,
                    "deferred": realism_decision.delay_ms > 0,
                }
            return result

        # ⑥ 重放短路：不重新选择、不写 play_event、不产生第二行。
        evt = event_adapter.normalize(req, room_id, occurred)
        is_first, decision = event_adapter.ingest(s.conn, evt, decide)
        return envelope_ok({
            "accepted": True,
            "replay": not is_first,
            "duplicate": not is_first,
            "decision": decision,
            "source": evt.source,
            "dedup_id": evt.dedup_id,
        }, tid)

    @app.post("/api/event")
    def post_event(req: EventRequest, request: Request) -> Any:
        return _handle_event(request, req)

    @app.post("/api/dyhub/callback")
    async def dyhub_callback(request: Request) -> Any:
        if not dyhub_bridge.enabled():
            return envelope_err(503, "dyhub integration disabled", uuid.uuid4().hex)
        expected = dyhub_bridge.secret()
        if not expected:
            return envelope_err(422, "DYHUB_CALLBACK_SECRET is not configured", uuid.uuid4().hex)
        raw = await request.body()
        if not dyhub_bridge.verify_signature(
            raw, request.headers.get("X-DyHub-Signature", ""), expected,
        ):
            return envelope_err(422, "invalid dyhub signature", uuid.uuid4().hex)
        payload = dyhub_bridge.parse_payload(raw)
        if payload is None:
            return envelope_err(422, "invalid dyhub payload", uuid.uuid4().hex)
        if dyhub_bridge.is_mirror(payload):
            return envelope_ok({
                "accepted": False, "mirror": True,
                "reason": "loop prevention: mirrored event",
            }, uuid.uuid4().hex)
        fields = dyhub_bridge.to_event_fields(
            payload, infer_intent=dyhub_bridge.infer_intent_enabled(),
        )
        if fields is None:
            return envelope_ok({
                "accepted": False, "skipped": True,
                "reason": "unsupported dyhub event type",
            }, uuid.uuid4().hex)
        return _handle_event(request, EventRequest(**fields))

    @app.post("/api/bundle/import")
    def post_bundle_import(req: BundleImportRequest, request: Request) -> Any:
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        try:
            result = bundle_importer.import_bundle(
                s.conn, s.bundles_dir, bundle_version=req.bundle_version,
                taxonomy=_taxonomy(s), policy=s.policy, trace_id=tid,
            )
        except (ValueError, OSError, IndexError_) as exc:
            return envelope_err(422, f"bundle import refused (result=block): {exc}", tid)
        s.indexes = result.pop("indexes", s.indexes)
        s.active = bundle_importer.read_active(s.bundles_dir)
        return envelope_ok(result, tid)

    @app.post("/api/bundle/rollback")
    def post_bundle_rollback(req: BundleRollbackRequest, request: Request) -> Any:
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        ident = _resolve_identity(req, tid, s)
        if isinstance(ident, JSONResponse):
            return ident
        actor, role, src = ident
        try:
            result = bundle_importer.rollback_bundle(
                s.conn, s.bundles_dir,
                request_id=req.request_id.strip(), actor=actor,
                actor_role=role, actor_source=src,
                reason=req.reason, trace_id=tid, env=s.env,
                policy_version=str(policy_get("schema_version", "1", s.policy)),
                taxonomy=_taxonomy(s), policy=s.policy,
            )
        except (ValueError, OSError, IndexError_) as exc:
            return envelope_err(422, f"bundle rollback refused (result=block): {exc}", tid)
        s.active = bundle_importer.read_active(s.bundles_dir)
        try:
            target = (s.active or {}).get("bundle_version")
            if target:
                s.indexes = selector.load_indexes(s.bundles_dir / str(target), _taxonomy(s))
        except (OSError, ValueError, IndexError_):
            pass
        return envelope_ok(result, tid)

    @app.post("/api/emergency_stop")
    def post_emergency_stop(req: EmergencyStopRequest, request: Request) -> Any:
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        ident = _resolve_identity(req, tid, s)
        if isinstance(ident, JSONResponse):
            return ident
        return _brake(s, req, tid, "emergency_stop", ident, request.app.state.ws_hub)

    @app.post("/api/takeover")
    def post_takeover(req: TakeoverRequest, request: Request) -> Any:
        # 兼容性别名：内部委托给 emergency_stop。
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        ident = _resolve_identity(req, tid, s)
        if isinstance(ident, JSONResponse):
            return ident
        return _brake(s, req, tid, "legacy_takeover", ident, request.app.state.ws_hub)

    @app.post("/api/recover")
    def post_recover(req: RecoverRequest, request: Request) -> Any:
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), uuid.uuid4().hex)
        tid = uuid.uuid4().hex
        s = st(request)
        ident = _resolve_identity(req, tid, s)
        if isinstance(ident, JSONResponse):
            return ident
        actor, role, src = ident
        try:
            result = s.gate.recover(
                s.conn,
                request_id=req.request_id.strip(), actor=actor,
                actor_role=role, actor_source=src,
                reason=req.reason, trace_id=tid,
                room_id=req.room_id or "default", env=s.env,
                policy_version=str(policy_get("schema_version", "1", s.policy)),
            )
        except StateConflict as exc:
            return envelope_err(409, str(exc), tid)
        except ValueError as exc:
            return envelope_err(400, str(exc), tid)
        request.app.state.ws_hub.publish("status", {
            "state": result.get("state", "AI_LIVE"),
            "request_id": req.request_id,
        })
        return envelope_ok(result, tid)

    # ---- 场景选择：场景 -> 切片库版本 + 事件库 -------
    @app.get("/api/scenes")
    def get_scenes(request: Request) -> Any:
        tid = uuid.uuid4().hex
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
        return envelope_ok(catalog.as_dict(st(request).scene), tid)

    @app.post("/api/scene/switch")
    def post_scene_switch(req: SceneSwitchRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
        try:
            scene = catalog.get(req.scene.strip())
        except KeyError as exc:
            return envelope_err(422, str(exc), tid)
        if scene.key == s.scene and _scene_pointer_matches(s, scene):
            return envelope_ok(_scene_result(scene), tid)
        if not scene.configured:
            s.active = None
            s.indexes = {}
            s.scene = scene.key
            request.app.state.ws_hub.publish(
                "status", {"scene": scene.key, "bundle_version": None})
            return envelope_ok(_scene_result(scene), tid)
        version = str(scene.bundle_version)
        try:
            indexes = selector.load_indexes(s.bundles_dir / version, _taxonomy(s))
            bundle_importer.switch_scene_pointer(s.bundles_dir, version)
        except (OSError, ValueError, IndexError_) as exc:
            return envelope_err(422, f"scene switch refused: {exc}", tid)
        s.active = bundle_importer.read_active(s.bundles_dir)
        s.indexes = indexes
        s.scene = scene.key
        request.app.state.ws_hub.publish(
            "status", {"scene": scene.key, "bundle_version": version})
        return envelope_ok(_scene_result(scene), tid)

    # ---- 运行时模式 + RTMP 流控制（增量能力） -------
    @app.get("/api/mode")
    def get_mode() -> Any:
        return envelope_ok(streamer.snapshot(), uuid.uuid4().hex)

    @app.post("/api/mode")
    def post_mode(req: ModeRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        try:
            result = streamer.configure(req.rtmp_url or "")
        except (ValueError, RuntimeError) as exc:
            return envelope_err(400, str(exc), tid)
        return envelope_ok(result, tid)

    @app.get("/api/stream/status")
    def get_stream_status() -> Any:
        return envelope_ok(streamer.snapshot(), uuid.uuid4().hex)

    @app.post("/api/stream/stop")
    def post_stream_stop() -> Any:
        return envelope_ok(streamer.stop(), uuid.uuid4().hex)

    @app.post("/api/stream/play")
    def post_stream_play(req: StreamPlayRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        clip_id = (req.clip_id or "").strip()
        if not clip_id:
            # 默认使用最近播放的片段，否则明确失败（fail-loud）。
            row = s.conn.execute(
                "SELECT clip_id FROM play_event ORDER BY play_seq DESC LIMIT 1").fetchone()
            clip_id = str(row["clip_id"]) if row else ""
        if not clip_id:
            return envelope_err(400, "clip_id required (no play_event available)", tid)
        result = streamer.play(clip_id, s.bundles_dir, s.active,
                               req.request_id or tid)
        if not result.get("accepted"):
            return envelope_err(422, result.get("error", "stream rejected"), tid)
        linked, reason = dyhub_bridge.register_stream_callback(req.room_id or "")
        result = dict(result)
        result["dyhub"] = {"registered": linked, "reason": reason}
        return envelope_ok(result, tid)

    return app


app = create_app()
