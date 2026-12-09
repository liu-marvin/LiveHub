"""系统 B Web 入口（端口 8766）。单一 FastAPI 应用，统一信封。

所有端点均为同步 def。每个请求模型都使用 extra="forbid"；
env / provider_mode 由服务端写入，客户端若提供则以 422 信封拒绝。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager, nullcontext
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
from shared_core.dispatch_index import build_five_indexes as build_five_indexes_core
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
from .bundle_playback_state import BundlePhase, ScheduleAction
from .bundle_state_machine import SceneController
from .compliance_gate import SAFE, StateConflict, last_brake_identity
from .envelope import envelope_err, envelope_ok
from .obs_client import ObsUnavailable, set_product_info_text
from .playout_executor import (
    PlayoutClock,
    PlayoutExecutor,
    list_general_audio_events,
)
from .state import BState, build_default_state

log = logging.getLogger(__name__)

ROLE = Literal["operator", "gate"]
SOURCE = Literal["console", "http", "gate", "watchdog",
                 "output_guard", "sensitive_topic"]


def _event_value(evt: Any, name: str) -> Any:
    if isinstance(evt, dict):
        return evt.get(name)
    return getattr(evt, name, None)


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


class StreamStartRequest(BaseModel):
    """纯管道启动：只开关 OBS 推流，选片由调度器决定。"""
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    room_id: str | None = None


class StreamStopRequest(BaseModel):
    """纯管道停止：只关 OBS 推流，不动调度器。"""
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None


class StreamForceNextRequest(BaseModel):
    """强制下一 clip：注入 play_clip action 到当前 SceneController。"""
    model_config = ConfigDict(extra="forbid")
    clip_id: str
    reason: str = "manual_override"
    request_id: str | None = None


class DyhubRegisterRequest(BaseModel):
    """前端连接/切换房间时触发 DyHub Webhook 幂等重注册。"""
    model_config = ConfigDict(extra="forbid")
    room_id: str


class SceneSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: str
    # 可选：显式指定场景内的 bundle_group（对应 bundle_version）
    # 不指定时：首次进入场景用第一个可用 bundle；再次切换同场景保持当前 bundle
    bundle_group: str | None = None
    bundle_version: str | None = None


class SceneConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cold_scene_strategy: str | None = None  # round_robin | weighted | fixed_sequence | disabled
    cold_scene_config: dict | None = None
    # 冷场阈值与最小间隔同样以 config/scenes.json 为唯一来源
    cold_scene_trigger_ms: int | None = None
    cold_scene_min_interval_ms: int | None = None


class MaterialMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")
    clipCategory: str | None = None
    action: str | None = None
    triggerPhrases: list[str] | str | None = None
    hasVariableInfo: bool | None = None
    interruptible: bool | None = None
    inPose: str | None = None
    outPose: str | None = None
    danceStyle: str | None = None


class MaterialItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fileName: str
    fileType: str
    fileSize: int
    fileData: str  # base64 encoded
    metadata: MaterialMetadata
    bundleGroup: str | None = None  # 才艺场景的 bundle 分组 ID
    bundleGroupCode: str | None = None  # 分组的英文 code，用于版本号命名 v-{scene}-{code}-{timestamp}
    bundleGroupName: str | None = None  # 分组的中文名，用于 manifest 显示


class MaterialImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: str
    materials: list[MaterialItem]
    requestId: str


class MaterialImportError(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fileName: str
    error: str


class MaterialImportClip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clipId: str
    clipCategory: str | None = None
    action: str | None = None
    fileName: str


class MaterialImportBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bundleVersion: str
    clips: list[MaterialImportClip]


class MaterialImportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted: bool
    importedBundleCount: int
    bundles: list[MaterialImportBundle] | None = None
    errors: list[MaterialImportError] | None = None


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
        with self._lock:
            clients = list(self._clients)
        for ws in clients:
            try:
                await ws.send_text(message)
            except Exception:
                self.disconnect(ws)

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        """线程安全的推送；仅当未绑定事件循环时（测试/离线）为空操作。"""
        loop = self._loop
        if loop is None:
            return
        message = json.dumps(
            {"kind": kind, "data": data, "ts": wall_ms()},
            ensure_ascii=False, sort_keys=True,
        )
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(message), loop)
        except RuntimeError:
            pass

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


def _scene_result(scene: scene_registry.SceneConfig, bundle_versions: list[str] | None = None) -> dict[str, object]:
    # 优先使用传入的 bundle_versions（来自 FS 扫描），回退到场景配置的 versions
    versions = bundle_versions if bundle_versions is not None else list(scene.bundle_versions)
    primary_version = versions[0] if versions else scene.primary_bundle_version
    return {
        "scene": scene.key,
        "label": scene.label,
        # 兼容旧契约：主 bundle 版本
        "bundle_version": primary_version,
        "primary_bundle_version": primary_version,
        "bundle_versions": versions,
        "bundle_groups": [g.as_dict() for g in scene.bundle_groups],
        "configured": scene.configured,
        "events": [preset.as_dict() for preset in scene.presets],
    }


def _available_scene_versions(bundles_dir: Path, versions: list[str]) -> tuple[list[str], list[str]]:
    """把场景声明的 bundle 版本分成「磁盘上可读」与「缺失」两段。

    场景 -> bundle 的映射以 config/scenes.json 的 bundle_group 为准；
    目录扫描不参与判定，否则磁盘上任何同前缀的旧 bundle 都会被卷进来。
    """
    root = Path(bundles_dir)
    available: list[str] = []
    missing: list[str] = []
    for version in versions:
        manifest = root / version / "manifest.json"
        if manifest.is_file():
            available.append(version)
        else:
            missing.append(version)
    return available, missing


def _scan_general_bundles(bundles_dir: Path) -> list[str]:
    """扫描磁盘上的通用 bundle（v-general-* 前缀），返回可读的版本列表。

    通用 bundle 任何场景都可调度，不在 config/scenes.json 中声明。
    """
    root = Path(bundles_dir)
    general_versions: list[str] = []
    if not root.exists():
        return general_versions
    for entry in root.iterdir():
        if entry.is_dir() and entry.name.startswith("v-general-"):
            manifest = entry / "manifest.json"
            if manifest.is_file():
                general_versions.append(entry.name)
    # 按版本号排序，最新的在前
    general_versions.sort(reverse=True)
    return general_versions


def _ensure_semantic(clip: dict) -> dict:
    """为缺少 semantic 的旧 clip 补出索引所需的最小语义结构。"""
    semantic = clip.get("semantic")
    if isinstance(semantic, dict) and semantic.get("intent"):
        return clip
    clip_category = str(clip.get("clip_category") or "opening")
    action = str(clip.get("action") or "")
    trigger_phrases = clip.get("trigger_phrases") or []
    if not isinstance(trigger_phrases, list):
        trigger_phrases = []
    clip["semantic"] = {
        "clip_id": str(clip.get("clip_id") or ""),
        "intent": action or clip_category,
        "role": "single",
        "topic": clip_category,
        "kind": "speech",
        "clip_category": clip_category,
        "trigger_phrases": trigger_phrases,
        "product_id": clip.get("product_id"),
        "transcript": "",
        "in_seam": 0.4,
        "out_seam": 0.4,
    }
    return clip


def _build_bundle_indexes(bundles_dir: Path, versions: list[str],
                          taxonomy: dict | None) -> dict[str, dict]:
    """为场景的每个 bundle_version 单独构建五索引。

    返回 {bundle_version: indexes} 字典，不再合并跨 bundle 的 clips。
    这样调度时可先选 bundle_group，再在该 bundle 内选 clip。
    """
    result: dict[str, dict] = {}
    root = Path(bundles_dir)
    for version in versions:
        manifest_path = root / version / "manifest.json"
        if not manifest_path.exists():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            clips = []
            for clip in manifest.get("clips", []):
                if isinstance(clip, dict):
                    clip = _ensure_semantic(dict(clip))
                    clip["_source_bundle_version"] = version
                    clips.append(clip)
            if not clips:
                continue
            merged_manifest = {
                "schema_version": "2.0.0",
                "bundle_version": version,
                "clip_count": len(clips),
                "clips": clips,
            }
            result[version] = build_five_indexes_core(merged_manifest, taxonomy)
        except (OSError, ValueError, IndexError_):
            continue
    return result


def _load_clips_with_source(bundles_dir: Path, versions: list[str]) -> list[dict]:
    """加载指定版本列表的 clips，并为每个 clip 标记 _source_bundle_version"""
    clips: list[dict] = []
    root = Path(bundles_dir)
    for version in versions:
        manifest_path = root / version / "manifest.json"
        if not manifest_path.exists():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for clip in manifest.get("clips", []):
                if isinstance(clip, dict):
                    clip = _ensure_semantic(dict(clip))
                    clip["_source_bundle_version"] = version
                    clips.append(clip)
        except (OSError, ValueError):
            continue
    return clips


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
    if s.playout_executor is not None:
        s.playout_executor.on_paused(compliance_state=res.state)
    sync_safe = getattr(streamer, "sync_safe_state", None)
    if callable(sync_safe):
        try:
            sync_safe()
        except Exception as exc:
            log.warning("streamer.sync_safe_state failed: %s", exc)
    if hub is not None:
        if s.playout_executor is None:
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


def _ensure_scheduler_active(s: BState) -> tuple[str | None, str]:
    """确保 SceneController 处于 MAIN_LOOP 阶段。

    若无 current_machine 或 phase=IDLE，则调用 enter_initial_bundle()。
    返回 (current_clip_id, bundle_version)。
    幂等：已激活时直接返回当前 clip。
    """
    if s.scene_controller is None:
        raise ValueError("scene_controller not initialized")

    current_machine = s.scene_controller.get_current_machine()
    if current_machine is None:
        log.info("_ensure_scheduler_active: no current machine, entering initial bundle")
        s.scene_controller.enter_initial_bundle()
        current_machine = s.scene_controller.get_current_machine()

    if current_machine is None:
        raise ValueError("scene_controller has no available bundles")

    # 再次检查 phase（enter_initial_bundle 后应为 MAIN_LOOP）
    phase_value = getattr(current_machine.phase, "value", str(current_machine.phase))
    if phase_value == "idle":
        log.info("_ensure_scheduler_active: phase=idle, re-entering initial bundle")
        s.scene_controller.enter_initial_bundle()

    # 唯一真相源：BundlePlaybackState.current_clip_id（由 executor 成功后回写）
    bundle_version = current_machine.manifest.bundle_version
    return (current_machine.current_clip_id or None, bundle_version)


def _emit_status_frame(request: Request, s: BState) -> None:
    """发布 status WebSocket 帧（优先委托 PlayoutExecutor）。"""
    if s.playout_executor is not None:
        s.playout_executor.publish_status(ready=bool(s.ready))
        return
    hub: WsHub = request.app.state.ws_hub
    snapshot = streamer.snapshot()
    bundle_info = {}
    if s.scene_controller:
        bundle_info = s.scene_controller.get_bundle_state_info()
    hub.publish("status", {
        "ready": bool(s.ready),
        "streaming": snapshot.get("streaming"),
        "obs_pipe_enabled": bool(s.obs_pipe_enabled),
        "mode": snapshot.get("mode"),
        "current_clip": snapshot.get("current_clip"),
        "media_cursor_ms": snapshot.get("media_cursor_ms"),
        "media_state": snapshot.get("media_state"),
        "bundle_version": bundle_info.get("bundle_version"),
        "phase": bundle_info.get("phase"),
        "rtmp_endpoint_redacted": snapshot.get("rtmp_endpoint_redacted"),
        "started_at_ms": snapshot.get("started_at_ms"),
        "restart_count": snapshot.get("restart_count", 0),
    })


def _merge_active_bundle_versions(
    bundles_dir: Path,
    existing_active: dict[str, Any] | None,
    scene_key: str,
    incoming: list[str],
) -> list[str]:
    """合并同场景的 active_bundle.json 已有版本与新版本（保序去重，仅保留磁盘存在的目录）。"""
    merged: list[str] = []
    if isinstance(existing_active, dict):
        extra = existing_active.get("extra") or {}
        if isinstance(extra, dict) and str(extra.get("scene") or "") == scene_key:
            for ver in extra.get("bundle_versions") or []:
                v = str(ver).strip()
                if v and v not in merged and (bundles_dir / v / "manifest.json").is_file():
                    merged.append(v)
    for ver in incoming:
        v = str(ver).strip()
        if v and v not in merged and (bundles_dir / v / "manifest.json").is_file():
            merged.append(v)
    return merged


def _sync_bundle_activated(state: BState, version: str) -> None:
    """Bundle 激活回调：同步更新 current_bundle_version、indexes、active 及 active_bundle.json。"""
    state.current_bundle_version = version
    if version in state.bundle_indexes:
        state.indexes = state.bundle_indexes[version]
    current_active_ver = str((state.active or {}).get("bundle_version") or "")
    if current_active_ver != version:
        incoming: list[str] = []
        if state.scene_controller is not None:
            incoming = list(state.scene_controller.machines.keys())
        if version not in incoming:
            incoming.append(version)
        existing_active = bundle_importer.read_active(state.bundles_dir)
        versions = _merge_active_bundle_versions(
            state.bundles_dir, existing_active, state.scene, incoming
        ) or [version]
        try:
            bundle_importer.switch_scene_pointer(
                state.bundles_dir,
                version,
                extra={"scene": state.scene, "bundle_versions": versions},
            )
            state.active = bundle_importer.read_active(state.bundles_dir)
        except (OSError, ValueError) as exc:
            log.warning("switch_scene_pointer failed for %s: %s", version, exc)
    log.info("SceneController: bundle activated -> %s", version)


def execute_action(app: FastAPI, state: BState, action: ScheduleAction) -> dict[str, Any]:
    """统一 Action 执行器：委托 PlayoutExecutor 执行。"""
    executor = getattr(state, "playout_executor", None)
    if executor is None:
        return {"accepted": False, "error": "playout_executor not initialized"}
    return executor.execute_action(action)


def create_app(state: BState | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal state
        if state is None:
            state = build_default_state()
        app.state.state = state

        # 1. 最先构建 WsHub 并绑定事件循环
        hub = WsHub()
        hub.bind_loop()
        app.state.ws_hub = hub

        # 2. DB 校验、ComplianceGate、scheduler 与 streamer 运行时复位
        db.assert_schema(state.conn)       # 启动门禁：不匹配则拒绝
        state.gate.reset()
        state.gate.bind(state.conn, state.policy, state.env)
        scheduler.reset_runtime()
        scheduler.ensure_runtime(state)
        streamer.reset_runtime()
        streamer.configure_general_audio(state.general_audio_dir, state.policy)

        # 3. 初始化执行层核心 PlayoutExecutor
        def _on_pipe_state_change(pipe_state: str) -> None:
            state.obs_pipe_enabled = pipe_state == "OBS_STREAMING"

        executor = PlayoutExecutor(
            bundles_dir=state.bundles_dir,
            policy=state.policy,
            ws_hub=hub,
            obs_adapter=streamer,
            active_getter=lambda: state.active,
            general_audio_dir=state.general_audio_dir,
            on_pipe_state_change=_on_pipe_state_change,
        )
        executor.set_ready_getter(lambda: bool(state.ready))
        state.playout_executor = executor
        streamer.set_snapshot_getter(executor.snapshot)

        # 4. 加载场景目录与可用 bundle，初始化 SceneController（含单 bundle 兜底）
        catalog = scene_registry.load_catalog(
            str(policy_get("config_dir", "config", state.policy)))
        app.state.scene_catalog = catalog
        active_version = (state.active or {}).get("bundle_version")
        matched = catalog.find_by_bundle(str(active_version) if active_version else None)
        state.scene = matched.key if matched else catalog.default_scene
        executor.set_scene(state.scene)

        def _on_controller_action(action: ScheduleAction) -> None:
            if executor.is_action_callback_suppressed():
                return
            executor.execute_action(action)

        def _on_bundle_activated(version: str) -> None:
            _sync_bundle_activated(state, version)

        if state.scene_controller is not None:
            # 保留调用方（如测试夹具）预先注入的 SceneController，仅接管回调与执行器绑定
            state.scene_controller.on_action = _on_controller_action
            if state.scene_controller.on_bundle_activated is None:
                state.scene_controller.on_bundle_activated = _on_bundle_activated
            executor.bind_scheduler(state.scene_controller)
            cur_m = state.scene_controller.get_current_machine()
            if cur_m is not None and state.gate.state == "AI_LIVE":
                if cur_m.current_clip_id:
                    executor.execute_action(ScheduleAction(
                        type="play_clip", clip_id=cur_m.current_clip_id, muted=True,
                    ))
                if cur_m.music_clip_id:
                    executor.execute_action(ScheduleAction(
                        type="play_music", clip_id=cur_m.music_clip_id, loop=False,
                    ))
        else:
            target_scene: scene_registry.SceneConfig | None = None
            if matched and matched.configured:
                target_scene = matched
            elif not active_version or not (state.bundles_dir / str(active_version) / "manifest.json").is_file():
                try:
                    default_cfg = catalog.get(catalog.default_scene) if catalog.default_scene else None
                except KeyError:
                    default_cfg = None
                if default_cfg is not None and default_cfg.configured:
                    target_scene = default_cfg

            if target_scene is not None:
                available, _ = _available_scene_versions(state.bundles_dir, list(target_scene.bundle_versions))
                if available:
                    general_versions = _scan_general_bundles(state.bundles_dir)
                    all_available = available + general_versions
                    taxonomy = _taxonomy(state)
                    state.bundle_indexes = _build_bundle_indexes(state.bundles_dir, all_available, taxonomy)
                    state.scene = target_scene.key
                    executor.set_scene(state.scene)
                    state.current_bundle_version = (
                        active_version if (active_version and active_version in available) else available[0]
                    )
                    if state.current_bundle_version in state.bundle_indexes:
                        state.indexes = state.bundle_indexes[state.current_bundle_version]
                    bundle_groups = [
                        {"name": g.name, "bundle_version": g.bundle_version}
                        for g in target_scene.bundle_groups if g.bundle_version
                    ]
                    state.scene_controller = SceneController(
                        scene_key=state.scene,
                        bundles_dir=state.bundles_dir,
                        bundle_groups=bundle_groups,
                        active_getter=lambda: state.active,
                        on_action=_on_controller_action,
                        on_scene_switch=_on_scene_switch_callback,
                        on_bundle_activated=_on_bundle_activated,
                        scene_config=target_scene,
                        require_all_roles=True,
                    )
            elif active_version and (state.bundles_dir / str(active_version) / "manifest.json").is_file():
                # 未登记在 scenes.json 的 ab_env 单 bundle 兜底：require_all_roles=False
                taxonomy = _taxonomy(state)
                general_versions = _scan_general_bundles(state.bundles_dir)
                all_available = [str(active_version)] + general_versions
                state.bundle_indexes = _build_bundle_indexes(state.bundles_dir, all_available, taxonomy)
                state.current_bundle_version = str(active_version)
                state.indexes = state.bundle_indexes.get(str(active_version), {})
                state.scene_controller = SceneController(
                    scene_key=state.scene or "default",
                    bundles_dir=state.bundles_dir,
                    bundle_groups=[{"name": "default", "bundle_version": str(active_version)}],
                    active_getter=lambda: state.active,
                    on_action=_on_controller_action,
                    on_scene_switch=_on_scene_switch_callback,
                    on_bundle_activated=_on_bundle_activated,
                    scene_config=matched,
                    require_all_roles=False,
                )

        executor.bind_scheduler(state.scene_controller)

        # 5. 若处于 AI_LIVE 且尚未激活初始 bundle，进入初始 bundle（仅进内存/WS 镜像，绝不写 play_event）
        if (
            state.scene_controller
            and state.gate.state == "AI_LIVE"
            and state.scene_controller.get_current_machine() is None
        ):
            state.scene_controller.enter_initial_bundle()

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

        # P0/D3：后台重连守护进程。
        streamer.start_supervisor(state.bundles_dir, lambda: state.active)

        # 6. 启动 ObsPipeWorker 与 PlayoutClock（0.1s Tick）
        executor.start_worker()
        playout_clock = PlayoutClock(executor, tick_interval_s=0.1)
        playout_clock.start()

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
            playout_clock.stop()
            playout_clock.join(timeout=1.0)
            executor.stop_worker(timeout=1.0)
            streamer.stop_supervisor()
            streamer.stop()

    def _on_scene_switch_callback(from_version: str) -> None:
        """场景切换完成回调：由外部处理（如 API 切换）"""
        log.info(f"Scene switch complete from {from_version}")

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
        s: BState = websocket.app.state.state
        if s.playout_executor is not None:
            status_data = s.playout_executor.build_ws_status_payload(ready=bool(s.ready))
        else:
            status_data = {"ready": bool(s.ready)}
        first_frame = json.dumps(
            {"kind": "status", "data": status_data, "ts": wall_ms()},
            ensure_ascii=False, sort_keys=True,
        )
        await websocket.send_text(first_frame)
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

        # 获取 bundle 状态信息
        bundle_state_info = {}
        if s.scene_controller:
            bundle_state_info = s.scene_controller.get_bundle_state_info()
        elif s.active:
            # 兼容：未初始化 SceneController 时，从 active bundle 构建基本状态
            active_version = (s.active or {}).get("bundle_version")
            if active_version:
                try:
                    manifest_path = s.bundles_dir / active_version / "manifest.json"
                    if manifest_path.exists():
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        bundle_state_info = {
                            "bundle_version": active_version,
                            "bundle_group": manifest.get("bundle_group", "unknown"),
                            "bundle_group_code": manifest.get("bundle_group_code", "unknown"),
                            "phase": "idle",
                            "current_clip_id": None,
                            "music_clip_id": None,
                            "has_main_general": False,
                            "is_interruptible": manifest.get("interruptible", True),
                            "cold_scene_strategy": manifest.get("cold_scene_strategy", "round_robin"),
                            "cold_scene_triggered": False,
                            "cold_scene_trigger_ms": manifest.get("cold_scene_trigger_ms", 5000),
                            "music_remaining_ms": 0,
                            "music_duration_ms": 0,
                        }
                except (OSError, ValueError):
                    pass

        data = {
            "env": snapshot["env"],
            "provider_mode": snapshot["provider_mode"],
            "profile": profile,
            "compliance_state": s.gate.state,
            "obs_pipe_enabled": bool(s.obs_pipe_enabled),
            "playout_snapshot": (
                asdict(s.playout_executor.snapshot())
                if s.playout_executor is not None else None
            ),
            "general_audio": list_general_audio_events(
                s.bundles_dir, s.policy, s.general_audio_dir
            ),
            "schema_version": s.schema_version,
            "active_bundle": (s.active or {}).get("bundle_version"),
            "bundle_state": bundle_state_info,  # Bundle 状态机信息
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
        if s.gate.state != "AI_LIVE":
            return envelope_err(409, f"compliance gate is {s.gate.state}", tid)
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
        with s.db_lock:
            recent = [r["clip_id"] for r in s.conn.execute(
                "SELECT clip_id FROM play_event WHERE room_id=? ORDER BY play_seq DESC LIMIT 6",
                (room_id,),
            ).fetchall()]
            cooldown = _cooldown_map(s.conn, room_id)

        # 若索引快照尚未加载，则惰性重建（使用新的 _build_bundle_indexes）。
        if not s.indexes and s.active:
            try:
                version = str(s.active["bundle_version"])
                s.bundle_indexes = _build_bundle_indexes(s.bundles_dir, [version], _taxonomy(s))
                if version in s.bundle_indexes:
                    s.indexes = s.bundle_indexes[version]
            except (OSError, ValueError, IndexError_):
                pass
        # 惰性兜底 SceneController（例如先启动空 app 再 /api/bundle/import 的场景）
        if s.scene_controller is None and s.active and s.active.get("bundle_version"):
            active_ver = str(s.active["bundle_version"])
            if (s.bundles_dir / active_ver / "manifest.json").is_file():
                executor = s.playout_executor

                def _lazy_on_action(action: ScheduleAction) -> None:
                    if executor is not None and not executor.is_action_callback_suppressed():
                        executor.execute_action(action)

                s.scene_controller = SceneController(
                    scene_key=s.scene or "default",
                    bundles_dir=s.bundles_dir,
                    bundle_groups=[{"name": "default", "bundle_version": active_ver}],
                    active_getter=lambda: s.active,
                    on_action=_lazy_on_action,
                    on_bundle_activated=lambda v: _sync_bundle_activated(s, v),
                    require_all_roles=False,
                )
                if executor is not None:
                    executor.bind_scheduler(s.scene_controller)
                s.scene_controller.enter_initial_bundle()
        # 同时确保 bundle_indexes 已加载（首次进入场景时）
        if not s.bundle_indexes and s.scene:
            catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
            scene_config = catalog.get(s.scene)
            if scene_config.configured:
                available, _ = _available_scene_versions(s.bundles_dir, list(scene_config.bundle_versions))
                # 额外加载通用 bundle
                general_versions = _scan_general_bundles(s.bundles_dir)
                all_available = available + general_versions
                if all_available:
                    taxonomy = _taxonomy(s)
                    s.bundle_indexes = _build_bundle_indexes(s.bundles_dir, all_available, taxonomy)
                    if not s.current_bundle_version:
                        s.current_bundle_version = all_available[0]
                    if s.current_bundle_version in s.bundle_indexes:
                        s.indexes = s.bundle_indexes[s.current_bundle_version]

        def _overlay_product(product_id: str | None) -> dict:
            if not product_id or s.gate.state == SAFE:
                return {"attempted": False, "accepted": False, "reason": "skipped"}
            if s.playout_executor is not None and not s.playout_executor.is_obs_streaming():
                return {"attempted": False, "accepted": False, "reason": "obs_pipe_off"}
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
            if s.gate.state != "AI_LIVE":
                _record_rejected(evt, f"compliance gate is {s.gate.state}")
                return {"status": "rejected", "reason": f"compliance gate is {s.gate.state}",
                        "clips": [], "played": 0}
            # ⑦ 仅首次：计分 -> 规则 -> SceneController 决策 -> PlayoutExecutor -> play_event
            rank_detail: dict[str, object] = {}
            rank_clips: list[str] = []
            try:
                with s.db_lock:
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

            intent = _event_value(evt, "intent") or ""
            rule_hits: list[str] = []
            if s.rules is not None:
                try:
                    matched_rules = s.rules.match({
                        "kind": str(req.kind or ""),
                        "text": str(req.text or ""),
                        "intent": intent,
                        "value": float(evt.value),
                    })
                    for hit in matched_rules or ():
                        rid = getattr(hit, "rule_id", None) or str(hit)
                        rule_hits.append(rid)
                        if not intent and getattr(hit, "intent", None):
                            intent = str(hit.intent)
                except Exception as exc:
                    log.debug("rules.match error: %s", exc)

            # 全局音频：intent 映射到单一 play_general_audio action 的事件类型
            intent_to_trigger = {
                "user_enter": "user_enter",
                "user_like": "user_like",
                "user_gift": "user_gift",
                "user_share": "user_share",
                "user_follow": "user_follow",
                "gift_thanks": "user_gift",
                "follow_thanks": "user_follow",
            }
            trigger_type = intent_to_trigger.get(intent)

            event_dict = {
                "text": str(req.text or ""),
                "intent": intent,
                "kind": str(req.kind or ""),
                "user_hash": evt.user_hash or "",
                "value": float(evt.value),
                "product_id": getattr(evt, "product_id", None),
                "trigger_phrase": getattr(evt, "trigger_phrase", None),
            }

            actions: list[ScheduleAction] = []
            executor = s.playout_executor
            if s.scene_controller:
                ctx = (
                    executor.suppress_action_callback()
                    if executor is not None
                    else nullcontext()
                )
                with ctx:
                    all_machines = s.scene_controller.get_all_machines()
                    actions.extend(
                        s.scene_controller.handle_user_event(
                            event_dict,
                            all_machines,
                            indexes=s.indexes,
                            cooldown=cooldown,
                            recent=recent,
                        )
                    )
                    if trigger_type:
                        evt_count = max(1, int(evt.value)) if evt.value and evt.value >= 1 else 1
                        actions.extend(
                            s.scene_controller.handle_global_event(trigger_type, count=evt_count)
                        )

            # ab_env 最小空事件兜底：仅在无状态机或 MAIN_LOOP 阶段且无动作/文本/intent 时选播 1 条 main 切片
            cur_m = s.scene_controller.get_current_machine() if s.scene_controller else None
            if (
                not actions
                and (cur_m is None or getattr(cur_m.phase, "value", "") == "main_loop")
                and not intent
                and not (req.text or "").strip()
                and not getattr(evt, "product_id", None)
                and not getattr(evt, "trigger_phrase", None)
                and s.indexes
            ):
                try:
                    picked_clips, _pick_reason = selector.pick_composed_with_reason(
                        event_dict, s.indexes, cooldown, recent
                    )
                except IndexError_:
                    picked_clips = []
                if picked_clips:
                    actions.append(ScheduleAction(
                        type="play_clip",
                        clip_id=picked_clips[0],
                        muted=True,
                        request_id=evt.dedup_id,
                    ))

            if executor is None:
                _record_degraded(evt, "playout_executor not initialized")
                return {"status": "degraded", "reason": "playout_executor not initialized",
                        "clips": [], "played": 0}

            exec_results = executor.execute_actions(actions, request_id=evt.dedup_id)
            played_clips: list[str] = []
            general_audio_ok = False
            for res in exec_results:
                if not res.get("accepted"):
                    continue
                atype = res.get("action_type")
                if atype in ("play_clip", "queue_ending", "play_music") and res.get("clip_id"):
                    played_clips.append(str(res["clip_id"]))
                elif atype == "play_general_audio":
                    general_audio_ok = True

            if not played_clips and not general_audio_ok:
                _record_unmatched(evt, "no clip selected by new architecture")
                return {"status": "unmatched", "reason": "no clip selected",
                        "clips": [], "played": 0, "overlay": overlay,
                        "product_id": getattr(evt, "product_id", None),
                        "trigger_phrase": getattr(evt, "trigger_phrase", None)}

            played = 0
            for cid in played_clips:
                try:
                    with s.db_lock:
                        scheduler.record_play(
                            s.conn, room_id, cid, "present", 0, evt.occurred_at_ms
                        )
                    played += 1
                except Exception as exc:
                    _record_degraded(evt, str(exc))
                    return {"status": "degraded", "reason": str(exc),
                            "clips": played_clips, "played": played}

            result = {
                "status": "accepted",
                "clips": played_clips,
                "played": played,
                "queued": len(played_clips),
                "general_audio": general_audio_ok,
                "room_id": room_id,
                "rule_hits": rule_hits,
                "overlay": overlay,
                "fallback_layer": "new_architecture",
            }
            if realism_decision is not None:
                result["realism"] = {
                    "reason": realism_decision.reason,
                    "delay_ms": realism_decision.delay_ms,
                    "emotion": realism_decision.emotion,
                    "deferred": realism_decision.delay_ms > 0,
                }
            return result

        # ⑥ 重放短路：不重新选择、不写 play_event、不产生第二行。
        evt = event_adapter.normalize(req, room_id, occurred)
        with s.db_lock:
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

    @app.post("/api/dyhub/register")
    async def dyhub_register(req: DyhubRegisterRequest) -> Any:
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        room_id = req.room_id.strip()
        if not room_id or not room_id.isascii() or not room_id.isdigit() or len(room_id) > 32:
            return envelope_err(422, "invalid dyhub room_id", tid)
        linked, reason = await asyncio.to_thread(
            dyhub_bridge.register_stream_callback, room_id, replace_stale=True,
        )
        return envelope_ok({
            "registered": linked,
            "reason": reason,
            "room_id": room_id,
        }, tid)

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
            if target and s.scene_controller:
                # 重新构建 bundle_indexes
                catalog = request.app.state.scene_catalog
                matched = catalog.find_by_bundle(target)
                if matched and matched.configured:
                    available, _ = _available_scene_versions(s.bundles_dir, list(matched.bundle_versions))
                    general_versions = _scan_general_bundles(s.bundles_dir)
                    all_available = available + general_versions
                    if all_available:
                        s.bundle_indexes = _build_bundle_indexes(s.bundles_dir, all_available, _taxonomy(s))
                        # 兼容旧代码：同时加载当前 bundle 的 indexes 到 state.indexes
                        if target in s.bundle_indexes:
                            s.indexes = s.bundle_indexes[target]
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
        if s.playout_executor is not None:
            s.playout_executor.on_recovered(scheduler=s.scene_controller)
        else:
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

    # ---- 素材导入：获取场景配置 / 导入素材 -------
    @app.get("/api/material/scenes")
    def get_material_scenes(request: Request) -> Any:
        tid = uuid.uuid4().hex
        # 复用现有的场景注册表，转换为素材导入需要的格式
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog

        # 场景文件类型映射（复用前端 materialImportConfig.ts 的逻辑）
        _VIDEO_ACCEPT = "video/mp4,video/webm,video/quicktime"
        _IMAGE_ACCEPT = "image/jpeg,image/png,image/webp"
        SCENE_FILE_TYPES: dict[str, list[dict]] = {
            "ecommerce": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20},
                {"type": "image", "label": "商品图片", "accept": _IMAGE_ACCEPT, "max_count": 30},
            ],
            "talent": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20},
                {"type": "audio", "label": "音乐/伴奏",
                 "accept": "audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac", "max_count": 20},
            ],
            "chitchat": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20},
            ],
            "knowledge": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20},
                {"type": "document", "label": "讲义/课件",
                 "accept": "application/pdf,.ppt,.pptx,.doc,.docx", "max_count": 10},
            ],
            "local": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20},
                {"type": "image", "label": "门店/环境图", "accept": _IMAGE_ACCEPT, "max_count": 20},
            ],
            "matrix": [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 50},
            ],
        }

        # 场景分类映射（复用 ConsoleA 的 SCENE_STRATEGY）
        SCENE_CATEGORIES: dict[str, list[str]] = {
            "ecommerce": ["opening", "introduction", "demonstration", "qa",
                          "interaction", "transition", "marketing", "rhythm", "fallback"],
            "talent": ["opening", "demonstration", "interaction", "transition", "rhythm", "outro", "fallback"],
            "chitchat": ["opening", "interaction", "qa", "rhythm", "fallback"],
            "knowledge": ["opening", "introduction", "demonstration", "qa", "transition"],
            "local": ["opening", "introduction", "demonstration", "qa", "marketing"],
            "matrix": ["opening", "interaction", "rhythm", "fallback"],
        }

        # 分类标签
        CATEGORY_LABELS: dict[str, str] = {
            "opening": "开场",
            "introduction": "讲解/商品讲解",
            "demonstration": "展示/商品展示",
            "qa": "问答/互动问答",
            "interaction": "互动/自然动作",
            "transition": "转场/过渡转场",
            "marketing": "营销/商品营销",
            "rhythm": "节奏/节奏控制",
            "fallback": "备用/异常备用",
            "outro": "退场",
        }

        # 策略动作 placeholder（保留配置映射供后续扩展，避免 F841）
        _action_placeholders: dict[str, str] = {
            "ecommerce": "例如 show_back / qa_size / idle",
            "talent": "例如 sing / dance / costume_change / encore",
            "chitchat": "例如 greet / comfort / follow_up",
            "knowledge": "例如 explain / example / summarize",
            "local": "例如 show_store / show_package / route",
            "matrix": "例如 identity / ice_break / loop",
        }
        del _action_placeholders

        # 触发关键词 placeholder
        TRIGGER_PLACEHOLDERS: dict[str, str] = {
            "ecommerce": "背后再看一下呗\n显瘦吗\n可以转身看看后面吗",
            "talent": "点一首歌\n跳段舞\n换装\n再来一段",
            "chitchat": "陪我聊聊\n今天有点累\n讲个故事",
            "knowledge": "怎么入门\n举个例子\n再讲一遍",
            "local": "地址在哪\n有什么套餐\n怎么走",
            "matrix": "你是谁\n今天聊什么\n打个招呼",
        }

        # 通用互动触发事件类型（调度策略）
        GENERAL_TRIGGER_TYPES: list[dict] = [
            {"value": "user_enter", "label": "用户进场", "params": ["cooldown"]},
            {"value": "user_like", "label": "用户点赞", "params": ["accumulated_likes"]},
            {"value": "user_gift", "label": "用户刷礼物", "params": ["cooldown", "accumulated_gifts"]},
            {"value": "user_share", "label": "用户分享直播间", "params": ["cooldown"]},
            {"value": "user_follow", "label": "用户关注", "params": ["cooldown"]},
        ]

        scenes = []
        for scene in catalog.scenes:
            file_types = SCENE_FILE_TYPES.get(scene.key, [
                {"type": "video", "label": "视频文件", "accept": _VIDEO_ACCEPT, "max_count": 20}])
            categories = SCENE_CATEGORIES.get(scene.key, ["opening", "fallback"])

            # 构建元数据字段
            category_options = [{"value": k, "label": CATEGORY_LABELS.get(k, k)} for k in categories]
            metadata_fields = [
                {"key": "clipCategory", "label": "切片环节", "type": "select",
                 "required": True, "options": category_options, "placeholder": "请选择切片环节"},
            ]

            # 才艺场景特有：素材结构类型
            if scene.key == "talent":
                metadata_fields.extend([
                    {"key": "clip_struct_type", "label": "素材结构类型", "type": "select",
                     "required": True,
                     "options": [
                         {"value": "opening", "label": "开场视频（静音，不参与调度）"},
                         {"value": "main", "label": "正片视频（静音，参与调度）"},
                         {"value": "ending", "label": "退场视频（静音，不参与调度）"},
                         {"value": "music", "label": "背景音乐（有声，一次性，不循环）"},
                     ],
                     "placeholder": "请选择素材结构类型",
                     "hint": "定义素材在 Bundle 中的结构角色：开场/正片/退场为视频静音；音乐为音频有声"},
                ])
            else:
                # 其他场景：触发关键词（必填）
                metadata_fields.append({
                    "key": "triggerPhrases", "label": "触发关键词", "type": "textarea",
                    "required": True,
                    "placeholder": TRIGGER_PLACEHOLDERS.get(scene.key, "换行或逗号分隔，最多 50 条"),
                    "hint": "换行或逗号分隔，最多 50 条；前端会自动去重去空",
                })

            # 电商显示衔接姿势
            if scene.key == "ecommerce":
                metadata_fields.extend([
                    {"key": "inPose", "label": "入姿势", "type": "text", "required": False,
                     "placeholder": "例如：站立、坐姿、走入画面"},
                    {"key": "outPose", "label": "出姿势", "type": "text", "required": False,
                     "placeholder": "例如：鞠躬、转身离场、淡出"},
                ])

            # 电商特有：商品 SKU 关联
            if scene.key == "ecommerce":
                metadata_fields.append({
                    "key": "productId",
                    "label": "关联商品 SKU",
                    "type": "select",
                    "required": False,
                    "options": [],
                    "placeholder": "请选择商品（可选）",
                    "hint": "留空则为通用切片，不绑定特定商品",
                })

            # 知识讲解特有：讲解深度
            if scene.key == "knowledge":
                metadata_fields.append({
                    "key": "depth",
                    "label": "讲解深度",
                    "type": "select",
                    "required": False,
                    "options": [
                        {"value": "beginner", "label": "入门"},
                        {"value": "intermediate", "label": "进阶"},
                        {"value": "advanced", "label": "高阶"},
                    ],
                    "placeholder": "请选择讲解深度",
                })

            # 本地生活特有：门店/套餐
            if scene.key == "local":
                metadata_fields.extend([
                    {"key": "storeName", "label": "门店名称", "type": "text",
                     "required": False, "placeholder": "例如：王记烤鸭"},
                    {"key": "package", "label": "团购套餐", "type": "text",
                     "required": False, "placeholder": "例如：双人套餐 99 元"},
                ])

            # 电商、本地生活显示「含可变信息」
            if scene.key in ("ecommerce", "local"):
                metadata_fields.append({
                    "key": "hasVariableInfo",
                    "label": "含可变信息（价格/库存/优惠/倒计时）",
                    "type": "checkbox",
                    "required": False,
                    "hint": "勾选后该切片会被合规门禁拦截，请改用商品数据图层动态注入",
                })

            # 除知识、矩阵号、才艺外显示「允许打断」
            if scene.key not in ("knowledge", "matrix", "talent"):
                metadata_fields.append({
                    "key": "interruptible",
                    "label": "允许高优先级弹幕打断",
                    "type": "checkbox",
                    "required": False,
                    "hint": "开启后，高优先级事件（如大额礼物）可打断当前切片播放",
                })

            
            # Bundle 级字段（仅才艺场景需要：节目/曲目名称、关键词、冷场景触发阈值）
            bundle_fields = []
            if scene.key == "talent":
                bundle_fields = [
                    {
                        "key": "bundle_group_name",
                        "label": "节目/曲目名称（用于分组与切片命名）",
                        "type": "text",
                        "required": True,
                        "placeholder": "例如: 怎么说我不爱你DJ版（默认自动取自上传的音频文件名）",
                        "hint": "用于生成独立 Bundle 分组与切片前缀，避免覆盖已有曲目",
                    },
                    {
                        "key": "bundle_keywords",
                        "label": "Bundle 关键词（逗号分隔，用于冷场景触发）",
                        "type": "text",
                        "required": True,
                        "placeholder": "例如: 欢迎,开场,互动,才艺,退场",
                        "hint": "输入逗号分隔的关键词，用于生成 manifest 中的 keywords 字段",
                    },
                    {
                        "key": "cold_scene_trigger_ms",
                        "label": "冷场景触发阈值（毫秒）",
                        "type": "number",
                        "required": True,
                        "placeholder": "5000",
                        "hint": "音乐剩余时长小于等于此值时触发冷场景切换，默认 5000ms (5秒)",
                        "min": 1000,
                        "max": 300000,
                    },
                ]

            scenes.append({
                "key": scene.key,
                "label": scene.label,
                "description": f"{scene.label}场景素材导入",
                "icon": "",
                "acceptedFileTypes": [ft["accept"] for ft in file_types],
                "maxFileSize": 500 * 1024 * 1024,
                "maxFiles": 20,
                "fileTypes": file_types,
                "maxTotalFiles": 20 if scene.key != "matrix" else 50,
                "metadataFields": metadata_fields,
                "bundleFields": bundle_fields,
                "supportsBatchApply": scene.key != "talent",
                "requiresBundleGroup": scene.key == "talent",
                "videoOnlyMetadata": scene.key == "talent",
                "bundle_groups": (
                    [{"name": g.name, "bundle_version": g.bundle_version} for g in scene.bundle_groups]
                    if scene.bundle_groups else []
                ),
            })

        # 添加通用互动素材导入（特殊模式：非真实场景，用于向各场景的 bundle_group 导入通用互动视频/音频）
        # 通用素材自动导入到默认场景的 "general" bundle group，无需用户选择目标场景和分组
        scenes.append({
            "key": "general",
            "label": "通用互动素材",
            "description": (
                "导入通用互动视频/音频（进场欢迎、点赞感谢、礼物回应、分享引导、关注提醒等），"
                "自动归入默认场景的 general 分组"
            ),
            "icon": "",
            "acceptedFileTypes": [
                "video/mp4,video/webm,video/quicktime",
                "audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac",
            ],
            "maxFileSize": 500 * 1024 * 1024,
            "maxFiles": 20,
            "fileTypes": [
                {
                    "type": "video",
                    "label": "视频文件",
                    "accept": "video/mp4,video/webm,video/quicktime",
                    "max_count": 20,
                },
                {
                    "type": "audio",
                    "label": "音频文件",
                    "accept": "audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac",
                    "max_count": 20,
                },
            ],
            "maxTotalFiles": 20,
            "metadataFields": [
                {"key": "triggerType", "label": "触发事件类型（必填）", "type": "select", "required": True,
                 "options": [{"value": t["value"], "label": t["label"]} for t in GENERAL_TRIGGER_TYPES],
                 "placeholder": "请选择触发事件类型",
                 "hint": "选择该素材响应的互动事件类型"},
                {"key": "cooldown", "label": "冷却时间（秒）", "type": "number", "required": False,
                 "placeholder": "例如：30",
                 "hint": "同一素材两次播放之间的最小间隔，0 表示无冷却",
                 "showWhen": {"triggerType": ["user_enter", "user_gift", "user_share", "user_follow"]}},
                {"key": "accumulated_likes", "label": "累计点赞数", "type": "number", "required": False,
                 "placeholder": "例如：10",
                 "hint": "达到该点赞数时触发播放，0 表示每次点赞都触发",
                 "showWhen": {"triggerType": ["user_like"]}},
                {"key": "accumulated_gifts", "label": "累计礼物数", "type": "number", "required": False,
                 "placeholder": "例如：5",
                 "hint": "达到该礼物数时触发播放，配合冷却时间使用",
                 "showWhen": {"triggerType": ["user_gift"]}},
                {"key": "triggerPhrases", "label": "触发关键词（选填）", "type": "textarea", "required": False,
                 "placeholder": "谢谢\n感谢\n再见\n拜拜\n爱心\n比心",
                 "hint": "备用触发词，换行或逗号分隔，最多 50 条；可留空"},
            ],
            "supportsBatchApply": False,
            "requiresBundleGroup": False,
            "isGlobal": True,  # 标记为全局素材，任何场景均可调度
        })
        return envelope_ok({"scenes": scenes}, tid)

    @app.post("/api/material/import")
    def post_material_import(req: MaterialImportRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)

        try:
            # 导入素材并创建 bundle
            # 将 Pydantic 模型转为 dict
            materials = [m.model_dump() for m in req.materials]
            result = bundle_importer.import_materials(
                s.conn,
                s.bundles_dir,
                scene=req.scene,
                materials=materials,
                request_id=req.requestId,
            )

            if result.get("accepted"):
                # 通用素材（scene="general"）不登记到 scenes.json，因为它不是真实场景
                # 通用 bundle 通过磁盘扫描（v-general-*）自动被所有场景发现
                if req.scene != "general":
                    # 把新 bundle 登记回场景的 bundle_group：场景 -> bundle 的映射
                    # 以 config/scenes.json 为准，不登记的话它只是磁盘上的孤儿目录。
                    # 使用 bundleGroupName (中文名) 作为 group_name，符合正则校验(支持中文)；code 保留在 manifest
                    config_dir = Path(str(policy_get("config_dir", "config", s.policy)))
                    registered: list[str] = []
                    for bundle in result.get("bundles") or []:
                        version = str(bundle.get("bundleVersion") or "").strip()
                        # 优先使用中文名，fallback 到 code，再 fallback 到 default；清洗为 scene_registry 合法分组名
                        raw_group = (
                            str(
                                bundle.get("bundleGroupName")
                                or bundle.get("bundleGroupCode")
                                or bundle.get("bundleGroup")
                                or "default"
                            ).strip()
                            or "default"
                        )
                        group = re.sub(r"[^一-龥a-zA-Z0-9_-]", "", raw_group)[:32]
                        if not group or not re.match(r"^[一-龥a-zA-Z]", group):
                            fallback_code = re.sub(
                                r"[^a-zA-Z0-9_-]", "", str(bundle.get("bundleGroupCode") or "")
                            )[:32]
                            group = (
                                fallback_code
                                if fallback_code and re.match(r"^[a-zA-Z]", fallback_code)
                                else "default"
                            )
                        if not version:
                            continue
                        scene_registry.write_bundle_group_version(
                            config_dir, req.scene, group, version)
                        registered.append(version)
                    if registered:
                        request.app.state.scene_catalog = scene_registry.load_catalog(config_dir)

                # 刷新 active_bundle.json、内存索引与 SceneController：
                # 1. 通用素材导入：刷新当前场景
                # 2. 场景素材导入：当前场景匹配、或 active_bundle.json 属于该场景、或尚未初始化 active 指针时均刷新
                existing_active = bundle_importer.read_active(s.bundles_dir)
                active_scene = (
                    str((existing_active.get("extra") or {}).get("scene") or "")
                    if isinstance(existing_active, dict) else ""
                )
                target_scene_key = s.scene if req.scene == "general" else req.scene
                should_refresh = (
                    req.scene == "general"
                    or s.scene == req.scene
                    or active_scene == req.scene
                    or existing_active is None
                )

                if should_refresh and target_scene_key:
                    catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
                    scene_config = catalog.get(target_scene_key)
                    if scene_config.configured:
                        available, _missing = _available_scene_versions(
                            s.bundles_dir, list(scene_config.bundle_versions))
                        general_versions = _scan_general_bundles(s.bundles_dir)
                        all_available = _merge_active_bundle_versions(
                            s.bundles_dir,
                            existing_active,
                            scene_config.key,
                            available + general_versions,
                        )
                        if all_available:
                            taxonomy = _taxonomy(s)
                            bundle_indexes = _build_bundle_indexes(s.bundles_dir, all_available, taxonomy)
                            if bundle_indexes:
                                pointer_version = (
                                    s.current_bundle_version
                                    if s.current_bundle_version in bundle_indexes
                                    else (
                                        str(existing_active.get("bundle_version") or "")
                                        if isinstance(existing_active, dict)
                                        and str(existing_active.get("bundle_version") or "") in bundle_indexes
                                        else all_available[0]
                                    )
                                )
                                if s.scene == target_scene_key or req.scene == "general":
                                    s.bundle_indexes = bundle_indexes
                                    s.current_bundle_version = pointer_version
                                    if s.scene_controller is not None:
                                        s.scene_controller.sync_bundle_groups([
                                            {"name": g.name, "bundle_version": g.bundle_version}
                                            for g in scene_config.bundle_groups if g.bundle_version
                                        ])
                                bundle_importer.switch_scene_pointer(
                                    s.bundles_dir, pointer_version,
                                    extra={"scene": scene_config.key,
                                           "bundle_versions": all_available})
                                s.active = bundle_importer.read_active(s.bundles_dir)

                return envelope_ok(result, tid)
            else:
                errors = "; ".join(str(e.get("error", "")) for e in result.get("errors", []))
                return envelope_err(422, "导入失败: " + errors, tid)
        except Exception as exc:
            return envelope_err(500, f"导入异常: {exc}", tid)

    @app.post("/api/scene/switch")
    def post_scene_switch(req: SceneSwitchRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
        try:
            scene = catalog.get(req.scene.strip())
        except KeyError as exc:
            return envelope_err(422, str(exc), tid)

        if not scene.configured:
            # 未配置场景：清空运行时，但保留磁盘上的 ACTIVE 指针
            s.active = None
            s.indexes = {}
            s.bundle_indexes = {}
            s.current_bundle_version = None
            s.scene = scene.key
            request.app.state.ws_hub.publish(
                "status", {"scene": scene.key, "primary_bundle_version": None, "bundle_versions": []})
            return envelope_ok(_scene_result(scene, []), tid)

        # 场景 -> bundle 的映射来自 config/scenes.json 的 bundle_group
        declared = list(scene.bundle_versions)
        available, missing = _available_scene_versions(s.bundles_dir, declared)

        # 额外扫描通用 bundle（v-general-*），全局可用
        general_versions = _scan_general_bundles(s.bundles_dir)
        all_available = available + general_versions

        if not all_available:
            return envelope_err(
                422, "scene switch refused: bundle not found: " + ", ".join(missing), tid)

        # 为该场景每个 bundle 单独构建五索引（不再合并跨 bundle clips）
        # 包含场景专属 bundle + 通用 bundle
        taxonomy = _taxonomy(s)
        try:
            bundle_indexes = _build_bundle_indexes(s.bundles_dir, all_available, taxonomy)
        except (OSError, ValueError, IndexError_) as exc:
            return envelope_err(422, f"scene switch refused: {exc}", tid)
        if not bundle_indexes:
            return envelope_err(422, "scene switch refused: scene has no usable clips", tid)

        # 解析目标 bundle_version：优先显式指定的 bundle_version > bundle_group > 当前 bundle > 第一个可用
        target_version: str | None = None
        if req.bundle_version and req.bundle_version in bundle_indexes:
            target_version = req.bundle_version
        elif req.bundle_group:
            # 通过 bundle_group 名称查找对应的 version
            for g in scene.bundle_groups:
                if g.name == req.bundle_group and g.bundle_version in bundle_indexes:
                    target_version = g.bundle_version
                    break
        if not target_version:
            # 同场景再次切换：保持当前 bundle；首次进入：用第一个可用
            if s.scene == scene.key and s.current_bundle_version in bundle_indexes:
                target_version = s.current_bundle_version
            else:
                target_version = available[0]

        # 同场景切换 bundle：保留现有 SceneController，走 switch_to_bundle(skip_ending=False)
        # 触发当前 bundle 的 ending → opening，待 _on_bundle_activated 回调再更新 active_bundle.json 与索引。
        bundle_groups = [
            {"name": g.name, "bundle_version": g.bundle_version}
            for g in scene.bundle_groups if g.bundle_version
        ]
        if s.scene == scene.key and s.scene_controller is not None:
            s.bundle_indexes = bundle_indexes
            s.scene_controller.sync_bundle_groups(bundle_groups)
            if s.scene_controller.on_bundle_activated is None:
                s.scene_controller.on_bundle_activated = lambda version: _sync_bundle_activated(s, version)
            cur_machine = s.scene_controller.get_current_machine()
            if cur_machine is not None and target_version in s.scene_controller.machines:
                cur_ver = cur_machine.manifest.bundle_version
                if cur_ver != target_version or getattr(cur_machine.phase, "value", "") == "ending":
                    s.scene_controller.switch_to_bundle(target_version, skip_ending=False)
                _emit_status_frame(request, s)
                result = _scene_result(scene, available)
                if missing:
                    result["missing_bundle_versions"] = missing
                return envelope_ok(result, tid)

        # 跨场景切换（或首次初始化 SceneController）：立即更新 ACTIVE 指针并重建 SceneController
        try:
            bundle_importer.switch_scene_pointer(
                s.bundles_dir, target_version,
                extra={"scene": scene.key, "bundle_versions": available})
        except (OSError, ValueError) as exc:
            return envelope_err(422, f"scene switch refused: {exc}", tid)

        s.active = bundle_importer.read_active(s.bundles_dir)
        s.bundle_indexes = bundle_indexes
        s.current_bundle_version = target_version
        # 兼容旧契约：state.indexes 始终是当前 bundle 的索引
        if target_version in bundle_indexes:
            s.indexes = bundle_indexes[target_version]
        s.scene = scene.key

        # 重新初始化 SceneController 以适配新场景的 bundle groups
        if s.current_bundle_version:
            executor = s.playout_executor

            def _on_bundle_activated(version: str) -> None:
                _sync_bundle_activated(s, version)

            def _on_switch_action(action: ScheduleAction) -> None:
                if executor is not None and not executor.is_action_callback_suppressed():
                    executor.execute_action(action)

            s.scene_controller = SceneController(
                scene_key=s.scene,
                bundles_dir=s.bundles_dir,
                bundle_groups=bundle_groups,
                active_getter=lambda: s.active,
                on_action=_on_switch_action,
                on_scene_switch=_on_scene_switch_callback,
                on_bundle_activated=_on_bundle_activated,
                scene_config=scene,
            )
            if executor is not None:
                executor.set_scene(scene.key)
                executor.bind_scheduler(s.scene_controller)
            execute_action(app, s, ScheduleAction(
                type="switch_bundle", target_bundle=target_version))

        _emit_status_frame(request, s)
        result = _scene_result(scene, available)
        if missing:
            result["missing_bundle_versions"] = missing
        return envelope_ok(result, tid)

    @app.patch("/api/scene/{scene_key}/config")
    def patch_scene_config(scene_key: str, req: SceneConfigUpdateRequest, request: Request) -> Any:
        """更新场景配置（冷场策略等）"""
        tid = uuid.uuid4().hex
        s = st(request)
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
        try:
            catalog.get(scene_key.strip())
        except KeyError as exc:
            return envelope_err(422, str(exc), tid)

        config_dir = Path(str(policy_get("config_dir", "config", s.policy)))
        path = config_dir / "scenes.json"
        data = json.loads(path.read_text(encoding="utf-8"))

        scenes = data.get("scenes", [])
        for scene_data in scenes:
            if scene_data.get("key") == scene_key:
                if req.cold_scene_strategy is not None:
                    valid_strategies = {"round_robin", "weighted", "fixed_sequence", "disabled"}
                    if req.cold_scene_strategy not in valid_strategies:
                        return envelope_err(422, f"invalid cold_scene_strategy: must be one of {valid_strategies}", tid)
                    scene_data["cold_scene_strategy"] = req.cold_scene_strategy
                if req.cold_scene_config is not None:
                    scene_data["cold_scene_config"] = req.cold_scene_config
                if req.cold_scene_trigger_ms is not None:
                    scene_data["cold_scene_trigger_ms"] = req.cold_scene_trigger_ms
                if req.cold_scene_min_interval_ms is not None:
                    scene_data["cold_scene_min_interval_ms"] = req.cold_scene_min_interval_ms
                break
        else:
            return envelope_err(422, f"scene not found: {scene_key}", tid)

        # 原子写回（Path.replace 与 os.replace 等价，避免额外依赖）
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)

        # 重新加载目录
        request.app.state.scene_catalog = scene_registry.load_catalog(config_dir)

        # 当前场景：把新策略同步到运行中的调度器（scenes.json 是唯一来源）
        if s.scene == scene_key and s.scene_controller:
            s.scene_controller.apply_scene_policy(
                request.app.state.scene_catalog.get(scene_key))

        return envelope_ok({
            "scene": scene_key,
            "cold_scene_strategy": req.cold_scene_strategy,
            "cold_scene_config": req.cold_scene_config,
            "cold_scene_trigger_ms": req.cold_scene_trigger_ms,
            "cold_scene_min_interval_ms": req.cold_scene_min_interval_ms,
        }, tid)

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

    @app.post("/api/stream/start")
    def post_stream_start(req: StreamStartRequest, request: Request) -> Any:
        """纯管道启动：确保 SceneController 就绪 → 闸门同步 → 打开 OBS 推流管道。"""
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        s = st(request)
        if s.gate.state != "AI_LIVE":
            return envelope_err(409, f"compliance gate is {s.gate.state}", tid)
        catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
        try:
            scene_config = catalog.get(s.scene)
        except KeyError:
            scene_config = None
        if (scene_config is None or not scene_config.configured) and s.scene_controller is None:
            return envelope_err(422, "scene not configured", tid)
        request_id = (req.request_id or tid).strip()
        try:
            # 1. 确保调度器激活（可能触发 enter_initial_bundle → play opening+music）
            current_clip_id, bundle_version = _ensure_scheduler_active(s)
        except ValueError as exc:
            return envelope_err(400, str(exc), tid)

        executor = s.playout_executor
        if executor is not None:
            ok, gate_reason = executor.try_begin_obs_sync()
            if not ok:
                code = 422 if gate_reason == "no_active_video" else 409
                return envelope_err(code, gate_reason, tid)

        # 2. 打开推流管道（传入 PlayoutSnapshot 同步三通道与游标）
        try:
            snap = executor.snapshot() if executor is not None else None
            result = streamer.start_streaming(
                current_clip_id, s.bundles_dir, s.active, request_id,
                snapshot=snap,
            )
        except Exception as exc:
            if executor is not None:
                executor.rollback_obs_sync()
            return envelope_err(500, f"stream start error: {exc}", tid)

        if not result.get("accepted"):
            if executor is not None:
                executor.rollback_obs_sync()
            return envelope_err(422, result.get("error", "stream rejected"), tid)

        if executor is not None:
            executor.commit_obs_streaming()
            latest = executor.snapshot()
            if snap is not None and latest.compliance_state == "AI_LIVE" and latest.seq != snap.seq + 1:
                executor._enqueue_obs_resync(request_id=f"sync-drift-{request_id}")
        else:
            _emit_status_frame(request, s)

        # 3. 注册 DyHub webhook（沿用旧行为）
        linked, reason = dyhub_bridge.register_stream_callback(req.room_id or "")
        result = dict(result)
        bundle_info = (s.scene_controller.get_bundle_state_info()
                       if s.scene_controller else {})
        result["phase"] = bundle_info.get("phase")
        result["obs_pipe_enabled"] = bool(s.obs_pipe_enabled)
        result["dyhub"] = {"registered": linked, "reason": reason}
        return envelope_ok(result, tid)

    @app.post("/api/stream/stop")
    def post_stream_stop(req: StreamStopRequest, request: Request) -> Any:
        """纯管道停止：关闭 OBS 推流，保留 PlayoutExecutor 与 SceneController 状态。"""
        tid = uuid.uuid4().hex
        s = st(request)
        request_id = (req.request_id or tid).strip()
        if s.playout_executor is not None:
            s.playout_executor.disable_obs_pipe()
        result = streamer.stop_streaming(request_id)
        if s.playout_executor is None:
            _emit_status_frame(request, s)
        return envelope_ok(result, tid)

    @app.post("/api/stream/force_next")
    def post_stream_force_next(req: StreamForceNextRequest, request: Request) -> Any:
        """强制下一 clip：仅限 AI_LIVE 与 MAIN_LOOP 阶段，且校验 clip_id 属当前 bundle main 切片。"""
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        s = st(request)
        if s.gate.state != "AI_LIVE":
            return envelope_err(409, f"compliance gate is {s.gate.state}", tid)
        if s.scene_controller is None:
            return envelope_err(400, "scene_controller not initialized", tid)
        machine = s.scene_controller.get_current_machine()
        if machine is None:
            return envelope_err(400, "no active bundle machine", tid)
        if machine.phase != BundlePhase.MAIN_LOOP:
            return envelope_err(409, f"force_next only allowed in main_loop (current: {machine.phase.value})", tid)
        if req.clip_id not in machine.main_clip_ids:
            return envelope_err(422, f"clip_id {req.clip_id} is not a main clip of current bundle", tid)

        request_id = (req.request_id or tid).strip()
        action = ScheduleAction(
            type="play_clip",
            clip_id=req.clip_id,
            muted=True,
            request_id=request_id,
        )
        if s.playout_executor is not None:
            res = s.playout_executor.execute_action(action, request_id=request_id)
            if not res.get("accepted"):
                return envelope_err(422, str(res.get("error", "force_next failed")), tid)
        else:
            machine.on_action(action)

        with s.db_lock:
            scheduler.record_play(s.conn, "default", req.clip_id, "present", 0, wall_ms())

        return envelope_ok({"accepted": True, "action": "play_clip", "clip_id": req.clip_id}, tid)

    @app.post("/api/stream/play")
    def post_stream_play(req: StreamPlayRequest, request: Request) -> Any:
        """已废弃：请使用 POST /api/stream/start 代替。

        旧行为：直接播放指定 clip 并启动推流（绕过 SceneController 调度）。
        新架构：推流管道与调度器分离，使用 /api/stream/start + SceneController 自动续播。
        """
        return envelope_err(
            422,
            "deprecated: use POST /api/stream/start instead (streaming pipe redesign)",
            uuid.uuid4().hex,
        )

    return app


app = create_app()
