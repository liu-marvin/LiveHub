"""系统 B Web 入口（端口 8766）。单一 FastAPI 应用，统一信封。

所有端点均为同步 def。每个请求模型都使用 extra="forbid"；
env / provider_mode 由服务端写入，客户端若提供则以 422 信封拒绝。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import random
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

import infra.db as db
from infra.monitor import probe
from infra.timebase import wall_ms
from shared_core.dispatch_index import IndexError_, build_five_indexes as build_five_indexes_core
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
from .bundle_state_machine import (
    BundlePhase, BundleStateMachine, SceneController, BundleContext
)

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
    """纯管道启动：可选 clip_id 强制首片（注入 play_clip action）。"""
    model_config = ConfigDict(extra="forbid")
    clip_id: str | None = None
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
    # cold_scene_trigger_ms 在 bundle manifest 中配置，不在场景配置中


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


# =====================================================================
# General Audio Manager: 全局预置音频管理器
# =====================================================================
class GeneralAudioManager:
    """General Audio 全局预置管理器

    管理通用互动音频的播放：
    - user_enter_welcome: 进场欢迎
    - user_like_thanks: 点赞感谢
    - user_gift_thanks: 礼物感谢
    - user_share_guide: 分享引导
    - user_follow_remind: 关注提醒
    - user_comment_reply: 评论回复
    - idle_reminder: 闲置提醒
    - network_unstable: 网络不稳定

    音频文件存储在 v-general-* bundle 中，通过 scene="general" 导入。
    播放时：音乐鸭降(-60dB) -> 播放 general_audio -> 音乐恢复(0dB)
    """

    def __init__(
        self,
        bundles_dir: Path,
        active_getter: Callable[[], dict | None],
        scene_controller: SceneController | None,
        on_play_audio: Callable[[str, dict, str, bool, bool], None],  # clip_id, active, request_id, muted, is_music
        on_duck_music: Callable[[int], bool],
        on_restore_music: Callable[[int], bool],
    ):
        self.bundles_dir = bundles_dir
        self.active_getter = active_getter
        self.scene_controller = scene_controller
        self.on_play_audio = on_play_audio
        self.on_duck_music = on_duck_music
        self.on_restore_music = on_restore_music

        # General Audio 触发类型配置
        self.trigger_configs: dict[str, dict] = {
            "user_enter": {"cooldown": 30, "accumulated": None, "clip_prefix": "user_enter_welcome"},
            "user_like": {"cooldown": 0, "accumulated": "accumulated_likes", "clip_prefix": "user_like_thanks"},
            "user_gift": {"cooldown": 10, "accumulated": "accumulated_gifts", "clip_prefix": "user_gift_thanks"},
            "user_share": {"cooldown": 60, "accumulated": None, "clip_prefix": "user_share_guide"},
            "user_follow": {"cooldown": 30, "accumulated": None, "clip_prefix": "user_follow_remind"},
        }

        # 运行时状态：每个 trigger_type 的冷却和累计计数
        self._cooldown_state: dict[str, int] = {}  # trigger_type -> next_available_ts_ms
        self._accumulated_counts: dict[str, int] = {}  # trigger_type -> count
        self._lock = threading.Lock()

    def handle_trigger(
        self,
        trigger_type: str,
        event_data: dict,
        active: dict | None,
        request_id: str,
    ) -> bool:
        """处理 General Audio 触发事件

        Returns:
            是否触发了播放
        """
        if trigger_type not in self.trigger_configs:
            log.debug(f"Unknown general audio trigger: {trigger_type}")
            return False

        config = self.trigger_configs[trigger_type]
        now_ms = wall_ms()

        with self._lock:
            # 检查冷却
            next_available = self._cooldown_state.get(trigger_type, 0)
            if now_ms < next_available:
                log.debug(f"General audio {trigger_type} in cooldown")
                return False

            # 检查累计条件
            if config["accumulated"]:
                key = f"{trigger_type}:{event_data.get('user_hash', '')}"
                count = self._accumulated_counts.get(key, 0) + 1
                self._accumulated_counts[key] = count
                threshold = event_data.get(config["accumulated"], 1)
                if count < threshold:
                    log.debug(f"General audio {trigger_type} accumulated {count} < {threshold}")
                    return False
                # 达到阈值，重置计数
                self._accumulated_counts[key] = 0

            # 更新冷却
            if config["cooldown"] > 0:
                self._cooldown_state[trigger_type] = now_ms + config["cooldown"] * 1000

        # 查找对应的 general_audio clip
        clip_id = self._find_general_audio_clip(config["clip_prefix"], active)
        if not clip_id:
            log.warning(f"No general audio clip found for {config['clip_prefix']}")
            return False

        # 执行三层兜底中的音频播放逻辑
        # 1. 音乐鸭降
        self.on_duck_music(120)

        # 2. 播放 general_audio (音频，有声，不循环)
        # general_audio 是音频类型，muted=False, is_music=False (特殊处理)
        self.on_play_audio(clip_id, active, request_id, muted=False, is_music=False)

        # 3. 安排音乐恢复（需要估算 general_audio 时长，这里简化为固定延迟）
        # 实际应该监听 general_audio 结束事件
        threading.Timer(3.0, lambda: self.on_restore_music(120)).start()

        log.info(f"General audio triggered: {trigger_type} -> {clip_id}")
        return True

    def _find_general_audio_clip(self, prefix: str, active: dict | None) -> str | None:
        """在通用 bundle 中查找匹配的 general_audio clip"""
        if not active:
            return None

        # 扫描通用 bundle (v-general-*)
        general_versions = _scan_general_bundles(self.bundles_dir)
        for version in general_versions:
            manifest_path = self.bundles_dir / version / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                for clip in data.get("clips", []):
                    clip_id = clip.get("clip_id", "")
                    if clip_id.startswith(prefix):
                        return clip_id
            except (OSError, ValueError):
                continue
        return None


# =====================================================================
# Cold Scene Engine: 冷场策略引擎
# =====================================================================
class ColdSceneEngine:
    """冷场策略引擎

    当音乐播放结束且无互动时，自动切换到下一 bundle_group。

    三种策略：
    1. round_robin: 按 bundle_groups 顺序轮流切换
    2. weighted: 根据历史互动热度加权随机
    3. fixed_sequence: 预设的 bundle 切换顺序
    """

    STRATEGY_ROUND_ROBIN = "round_robin"
    STRATEGY_WEIGHTED = "weighted"
    STRATEGY_FIXED_SEQUENCE = "fixed_sequence"
    STRATEGY_DISABLED = "disabled"

    def __init__(
        self,
        scene_controller: SceneController,
        bundles_dir: Path,
        scene_config: scene_registry.SceneConfig,
        interaction_tracker: Any,  # 互动追踪器，提供最近互动事件
        on_switch_bundle: Callable[[str], bool],  # 切换 bundle 的回调
    ):
        self.scene_controller = scene_controller
        self.bundles_dir = bundles_dir
        self.scene_config = scene_config
        self.interaction_tracker = interaction_tracker
        self.on_switch_bundle = on_switch_bundle

        # 从场景配置读取冷场策略
        self.strategy = getattr(scene_config, "cold_scene_strategy", self.STRATEGY_ROUND_ROBIN)
        self.strategy_config = getattr(scene_config, "cold_scene_config", {}) or {}

        # 轮询策略的当前索引
        self._round_robin_index = self.strategy_config.get("round_robin", {}).get("current_index", 0)
        # 固定序列策略的当前位置
        self._fixed_sequence = self.strategy_config.get("fixed_sequence", [])
        self._fixed_sequence_index = 0

        self._lock = threading.Lock()

    def check_and_trigger(self, bundle_version: str) -> bool:
        """检查是否触发冷场切换

        Args:
            bundle_version: 当前播放结束的 bundle 的 music clip

        Returns:
            是否触发了切换
        """
        # 检查最近是否有互动（通过 interaction_tracker）
        if self._has_recent_interaction():
            log.debug("Recent interaction detected, skipping cold scene switch")
            return False

        # 只有在当前 bundle 的 music 结束时才触发
        current_machine = self.scene_controller.get_current_machine()
        if not current_machine or current_machine.bundle_version != bundle_version:
            return False

        # 获取当前 bundle 在 bundle_groups 中的位置
        groups = self.scene_config.bundle_groups
        if len(groups) <= 1:
            log.debug("Only one bundle group, cold scene switch disabled")
            return False

        current_index = self._find_current_group_index(bundle_version)
        if current_index < 0:
            return False

        # 根据策略选择下一 bundle
        next_version = self._select_next_bundle(current_index, groups)
        if not next_version or next_version == bundle_version:
            return False

        # 执行切换
        log.info(f"Cold scene switch: {bundle_version} -> {next_version} (strategy: {self.strategy})")
        return self.on_switch_bundle(next_version)

    def _has_recent_interaction(self) -> bool:
        """检查最近是否有互动事件（默认 5 分钟窗口）"""
        if self.interaction_tracker is None:
            return False
        # interaction_tracker 应该提供 has_recent_interaction 方法
        if hasattr(self.interaction_tracker, "has_recent_interaction"):
            return self.interaction_tracker.has_recent_interaction(window_ms=5 * 60 * 1000)
        # 兼容：如果是简单的列表
        if hasattr(self.interaction_tracker, "get_recent_interactions"):
            interactions = self.interaction_tracker.get_recent_interactions(window_ms=5 * 60 * 1000)
            return len(interactions) > 0
        return False

    def _find_current_group_index(self, bundle_version: str) -> int:
        """在 bundle_groups 中找到当前 bundle 的索引"""
        for i, g in enumerate(self.scene_config.bundle_groups):
            if g.bundle_version == bundle_version:
                return i
        return -1

    def _select_next_bundle(self, current_index: int, groups: tuple) -> str | None:
        """根据策略选择下一 bundle"""
        with self._lock:
            if self.strategy == self.STRATEGY_ROUND_ROBIN:
                next_index = (current_index + 1) % len(groups)
                self._round_robin_index = next_index
                return groups[next_index].bundle_version

            elif self.strategy == self.STRATEGY_WEIGHTED:
                weights = self.strategy_config.get("weighted", {}).get("weights", {})
                if not weights:
                    # 退化为轮询
                    next_index = (current_index + 1) % len(groups)
                    return groups[next_index].bundle_version

                # 过滤掉当前 bundle
                candidates = []
                candidate_weights = []
                for g in groups:
                    if g.bundle_version and g.name in weights:
                        candidates.append(g.bundle_version)
                        candidate_weights.append(weights[g.name])

                if not candidates:
                    return None

                # 加权随机选择
                chosen = random.choices(candidates, weights=candidate_weights, k=1)[0]
                return chosen

            elif self.strategy == self.STRATEGY_FIXED_SEQUENCE:
                sequence = self._fixed_sequence
                if not sequence:
                    # 退化为轮询
                    next_index = (current_index + 1) % len(groups)
                    return groups[next_index].bundle_version

                # 找到当前 bundle 在序列中的位置
                current_group_name = groups[current_index].name
                try:
                    seq_idx = sequence.index(current_group_name)
                except ValueError:
                    seq_idx = -1

                next_seq_idx = (seq_idx + 1) % len(sequence)
                next_group_name = sequence[next_seq_idx]

                # 找到对应的 bundle_version
                for g in groups:
                    if g.name == next_group_name and g.bundle_version:
                        self._fixed_sequence_index = next_seq_idx
                        return g.bundle_version
                return None

            elif self.strategy == self.STRATEGY_DISABLED:
                return None

            return None


# =====================================================================
# Interaction Tracker: 互动追踪器
# =====================================================================
class InteractionTracker:
    """追踪最近的互动事件，用于冷场检测"""

    def __init__(self, window_ms: int = 5 * 60 * 1000):
        self.window_ms = window_ms
        self._interactions: list[dict] = []  # {"type": ..., "timestamp": ..., "user_hash": ...}
        self._lock = threading.Lock()

    def record(self, interaction_type: str, user_hash: str = "", timestamp: int | None = None) -> None:
        """记录一个互动事件"""
        if timestamp is None:
            timestamp = wall_ms()
        with self._lock:
            self._interactions.append({
                "type": interaction_type,
                "timestamp": timestamp,
                "user_hash": user_hash,
            })
            self._cleanup_old(timestamp)

    def has_recent_interaction(self, window_ms: int | None = None) -> bool:
        """检查最近是否有互动"""
        if window_ms is None:
            window_ms = self.window_ms
        cutoff = wall_ms() - window_ms
        with self._lock:
            self._cleanup_old(wall_ms())
            return any(i["timestamp"] >= cutoff for i in self._interactions)

    def get_recent_interactions(self, window_ms: int | None = None) -> list[dict]:
        """获取最近的互动列表"""
        if window_ms is None:
            window_ms = self.window_ms
        cutoff = wall_ms() - window_ms
        with self._lock:
            self._cleanup_old(wall_ms())
            return [i for i in self._interactions if i["timestamp"] >= cutoff]

    def _cleanup_old(self, now_ms: int) -> None:
        """清理过期的互动记录"""
        cutoff = now_ms - self.window_ms
        self._interactions = [i for i in self._interactions if i["timestamp"] >= cutoff]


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

    # 当前 clip 由 streamer._RUNTIME 维护（OBS 实际播放位置）
    current_clip = streamer._RUNTIME.current_clip or ""
    bundle_version = current_machine.manifest.bundle_version
    return (current_clip or None, bundle_version)


def _emit_status_frame(request: Request, s: BState) -> None:
    """发布 status WebSocket 帧：streaming + current_clip + bundle_version + phase。"""
    hub: WsHub = request.app.state.ws_hub
    snapshot = streamer.snapshot()
    bundle_info = {}
    if s.scene_controller:
        bundle_info = s.scene_controller.get_bundle_state_info()
    hub.publish("status", {
        "streaming": snapshot.get("streaming"),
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

        # 启动时若有 active bundle 且场景已配置，预加载该场景的 bundle_indexes
        if active_version and matched and matched.configured:
            available, _ = _available_scene_versions(state.bundles_dir, list(matched.bundle_versions))
            general_versions = _scan_general_bundles(state.bundles_dir)
            all_available = available + general_versions
            if all_available:
                taxonomy = _taxonomy(state)
                state.bundle_indexes = _build_bundle_indexes(state.bundles_dir, all_available, taxonomy)
                state.current_bundle_version = active_version if active_version in all_available else all_available[0]
                # 兼容旧代码：同时加载当前 bundle 的 indexes 到 state.indexes
                if state.current_bundle_version in state.bundle_indexes:
                    state.indexes = state.bundle_indexes[state.current_bundle_version]

                # 初始化 SceneController（管理 bundle 状态机）
                if state.current_bundle_version:
                    bundle_groups = [
                        {"name": g.name, "bundle_version": g.bundle_version}
                        for g in matched.bundle_groups if g.bundle_version
                    ]

                    def _on_bundle_activated(version: str) -> None:
                        """Bundle 激活回调：更新当前 bundle version"""
                        state.current_bundle_version = version
                        log.info(f"SceneController: bundle activated -> {version}, updated current_bundle_version")

                    def _on_action_callback(action) -> None:
                        """SceneController 动作回调：处理各种 ScheduleAction 类型"""
                        s = app.state.state
                        try:
                            action_type = action.type
                            collector = getattr(s, '_action_collector', None)

                            # 推导 reason：opening 阶段 = opening，ending 阶段 = ending，
                            # main_loop 阶段 = main_loop（默认）
                            machine = s.scene_controller.get_current_machine() if s.scene_controller else None
                            phase_val = getattr(machine.phase, "value", "main_loop") if machine else "main_loop"
                            if action_type == "queue_ending":
                                default_reason = "ending"
                            elif action_type == "play_music":
                                default_reason = "music"
                            elif phase_val == "opening":
                                default_reason = "opening"
                            elif phase_val == "ending":
                                default_reason = "ending"
                            else:
                                default_reason = "main_loop"
                            req_id = getattr(action, 'request_id', None) or f"auto-{wall_ms()}"

                            def _publish_play(clip_id: str) -> None:
                                hub = app.state.ws_hub
                                current_bundle_version = (state.active or {}).get("bundle_version")
                                hub.publish("play", {
                                    "clip_id": clip_id,
                                    "room_id": "default",
                                    "event_id": req_id,
                                    "bundle_version": current_bundle_version,
                                    "reason": default_reason,
                                })

                            if action_type == "play_clip":
                                result = streamer.switch_clip(
                                    action.clip_id, s.bundles_dir, state.active, req_id,
                                    muted=action.muted,
                                    is_music=action.is_music if hasattr(action, 'is_music') else False,
                                )
                                if collector is not None:
                                    collector.append(action.clip_id)
                                if result.get("accepted"):
                                    _publish_play(action.clip_id)
                            elif action_type == "play_music":
                                result = streamer.play_music_clip(
                                    action.clip_id, s.bundles_dir, state.active, req_id,
                                    loop=action.loop if hasattr(action, 'loop') else False,
                                    fade_in=action.fade_in if hasattr(action, 'fade_in') else False,
                                )
                                if collector is not None:
                                    collector.append(action.clip_id)
                                if result.get("accepted"):
                                    _publish_play(action.clip_id)
                            elif action_type == "duck_music":
                                result = streamer.duck_music()
                            elif action_type == "restore_music":
                                result = streamer.restore_music()
                            elif action_type == "queue_ending":
                                result = streamer.switch_clip(
                                    action.clip_id, s.bundles_dir, state.active, req_id,
                                    muted=True,
                                )
                                if collector is not None:
                                    collector.append(action.clip_id)
                                if result.get("accepted"):
                                    _publish_play(action.clip_id)
                            elif action_type == "obs_transition":
                                # OBS 转场效果由 switch_bundle 内部处理
                                log.info(f"OBS transition: {action.transition}")
                                result = {"accepted": True}
                            elif action_type == "switch_bundle":
                                # 执行 bundle 切换：ending 已由 queue_ending 动作处理，直接激活新 bundle
                                log.info(f"Switch bundle to: {action.target_bundle}")
                                if state.scene_controller:
                                    result = state.scene_controller.switch_to_bundle(
                                        action.target_bundle,
                                        skip_ending=True  # ending 已通过 queue_ending 排队播放
                                    )
                                else:
                                    result = {"accepted": False, "error": "scene_controller not initialized"}
                            else:
                                log.warning(f"Unknown action type: {action_type}")
                                return

                            if hasattr(result, 'get') and not result.get("accepted"):
                                log.warning(f"Action {action_type} failed: {result.get('error')}")
                        except Exception as exc:
                            log.error(f"Error executing action {action.type}: {exc}")

                    state.scene_controller = SceneController(
                        scene_key=state.scene,
                        bundles_dir=state.bundles_dir,
                        bundle_groups=bundle_groups,
                        active_getter=lambda: state.active,
                        on_action=_on_action_callback,
                        on_music_end=_on_music_end_callback,
                        on_scene_switch=_on_scene_switch_callback,
                        on_bundle_activated=_on_bundle_activated,
                    )
                    # 进入初始 bundle
                    state.scene_controller.enter_initial_bundle()

                    # 初始化 InteractionTracker（互动追踪器，用于冷场检测）
                    state.interaction_tracker = InteractionTracker()

                    # 初始化 GeneralAudioManager（全局预置音频管理器）
                    state.general_audio_manager = GeneralAudioManager(
                        bundles_dir=state.bundles_dir,
                        active_getter=lambda: state.active,
                        scene_controller=state.scene_controller,
                        on_play_audio=_on_play_audio_callback,
                        on_duck_music=streamer.duck_music,
                        on_restore_music=streamer.restore_music,
                    )

                    # 初始化 ColdSceneEngine（冷场策略引擎）
                    state.cold_scene_engine = ColdSceneEngine(
                        scene_controller=state.scene_controller,
                        bundles_dir=state.bundles_dir,
                        scene_config=matched,
                        interaction_tracker=state.interaction_tracker,
                        on_switch_bundle=_on_cold_scene_switch,
                    )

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

        # 先注册 hook，再启动 supervisor —— 避免早期轮询漏掉结束事件
        # 注册 clip 结束回调：连接 streamer.watch_media 到 BundlePlaybackState
        if state.scene_controller:
            def _clip_ended_hook(clip_id: str) -> None:
                current_machine = state.scene_controller.get_current_machine()
                if current_machine:
                    # 1. 原有逻辑：处理 ending/music 结束
                    current_machine.on_clip_ended(clip_id)
                    # 2. 关键：触发续播条件
                    #    - 条件 A: MAIN_LOOP 阶段且非 ending/music clip（正常调度流程）
                    #    - 条件 B: OBS 正在推流（手动开始推流/任何方式启动的推流，clip 结束都应续播）
                    try:
                        phase = getattr(current_machine, 'phase', None)
                        ending_id = getattr(current_machine, 'ending_clip_id', None)
                        music_id = getattr(current_machine, 'music_clip_id', None)
                        in_main_loop = (phase is not None and phase.value == 'main_loop'
                                        and clip_id != ending_id and clip_id != music_id)

                        # 检查 OBS 是否正在推流
                        obs_streaming = False
                        try:
                            obs_streaming = streamer._obs_streaming() is True
                        except Exception:
                            pass

                        if in_main_loop or obs_streaming:
                            current_machine.on_main_clip_ended()
                    except Exception:
                        # 兜底：兼容旧架构字段名
                        if hasattr(current_machine, 'main_clip_ids') and clip_id in current_machine.main_clip_ids:
                            current_machine.on_main_clip_ended()
            streamer.set_clip_ended_hook(_clip_ended_hook)

            # 注册 clip 切换回调：watch_media 切换成功后发布 play 帧给前端（双重保险）
            def _clip_switch_hook(clip_id: str) -> None:
                hub = app.state.ws_hub
                current_bundle_version = (state.active or {}).get("bundle_version")
                hub.publish("play", {
                    "clip_id": clip_id,
                    "room_id": "default",
                    "event_id": f"auto-{wall_ms()}",
                    "bundle_version": current_bundle_version,
                })
            streamer.set_clip_switch_hook(_clip_switch_hook)

        # P0/D3：后台重连守护进程。每次 tick 读取 s.active，
        # 因此 bundle 导入/回滚无需重启应用即可生效。
        streamer.start_supervisor(state.bundles_dir, lambda: state.active)

        # Ticket 05: status frame 1s cadence while streaming
        _STATUS_TIMER_STOP = threading.Event()

        def _status_cadence_loop() -> None:
            """每秒发布 status 帧（仅当 streaming=true）。"""
            while not _STATUS_TIMER_STOP.wait(1.0):
                try:
                    s = app.state.state
                    if not s:
                        continue
                    snapshot = streamer.snapshot()
                    if snapshot.get("streaming") is True:
                        bundle_info = {}
                        if s.scene_controller:
                            bundle_info = s.scene_controller.get_bundle_state_info()
                        hub = app.state.ws_hub
                        hub.publish("status", {
                            "streaming": snapshot.get("streaming"),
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
                except Exception as exc:
                    log.debug(f"status cadence error: {exc}")

        _STATUS_CADENCE_THREAD = threading.Thread(
            target=_status_cadence_loop, name="ws-status-cadence", daemon=True
        )
        _STATUS_CADENCE_THREAD.start()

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
            # 清理 status cadence 线程
            _STATUS_TIMER_STOP.set()
            if _STATUS_CADENCE_THREAD.is_alive():
                _STATUS_CADENCE_THREAD.join(timeout=1.0)

    # 回调函数定义（必须在 lifespan 之前定义，但在这里为了逻辑清晰放在 create_app 内部）
    def _on_play_clip_callback(clip_id: str, active: dict, request_id: str) -> None:
        """场景控制器播放 clip 回调：调用 streamer.switch_clip"""
        s = app.state.state
        try:
            result = streamer.switch_clip(clip_id, s.bundles_dir, active, request_id)
            if not result.get("accepted"):
                log.warning(f"Failed to play clip {clip_id}: {result.get('error')}")
        except Exception as exc:
            log.error(f"Error playing clip {clip_id}: {exc}")

    def _on_play_audio_callback(clip_id: str, active: dict, request_id: str,
                                 muted: bool = False, is_music: bool = False) -> None:
        """GeneralAudioManager 播放音频回调：调用 streamer.switch_clip（支持 muted/is_music）"""
        s = app.state.state
        try:
            result = streamer.switch_clip(clip_id, s.bundles_dir, active, request_id,
                                          muted=muted, is_music=is_music)
            if not result.get("accepted"):
                log.warning(f"Failed to play audio {clip_id}: {result.get('error')}")
        except Exception as exc:
            log.error(f"Error playing audio {clip_id}: {exc}")

    def _on_music_end_callback(bundle_version: str) -> None:
        """音乐结束回调：触发冷场检测"""
        s = app.state.state
        if s.cold_scene_engine:
            s.cold_scene_engine.check_and_trigger(bundle_version)

    def _on_scene_switch_callback(from_version: str) -> None:
        """场景切换完成回调：由外部处理（如 API 切换）"""
        log.info(f"Scene switch complete from {from_version}")

    def _on_cold_scene_switch(next_version: str) -> bool:
        """冷场切换回调：冷场触发时，bundle 切换已通过 request_switch -> switch_bundle action 处理
        此回调仅返回 True 表示已触发，实际切换由 _on_action_callback 处理 switch_bundle action"""
        log.info(f"Cold scene switch triggered for: {next_version}")
        return True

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

        # 若索引快照尚未加载，则惰性重建（使用新的 _build_bundle_indexes）。
        if not s.indexes and s.active:
            try:
                version = str(s.active["bundle_version"])
                s.bundle_indexes = _build_bundle_indexes(s.bundles_dir, [version], _taxonomy(s))
                if version in s.bundle_indexes:
                    s.indexes = s.bundle_indexes[version]
            except (OSError, ValueError, IndexError_):
                pass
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

            # 提取 intent（在函数开头提取，供后续使用）
            intent = _event_value(evt, "intent")

            # 记录互动事件（用于冷场检测）
            if s.interaction_tracker:
                user_hash = evt.user_hash or ""
                # 只有特定 intent 才记录为互动
                interaction_intents = {"gift_thanks", "follow_thanks", "user_enter", "user_like", "user_gift", "user_share", "user_follow"}
                if intent in interaction_intents:
                    s.interaction_tracker.record(intent, user_hash)

            # 检查是否为 General Audio 触发事件
            general_audio_triggered = False
            if s.general_audio_manager:
                # 映射 intent 到 General Audio trigger_type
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
                if trigger_type:
                    event_data = {
                        "user_hash": evt.user_hash or "",
                        "accumulated_likes": getattr(evt, "accumulated_likes", 0),
                        "accumulated_gifts": getattr(evt, "accumulated_gifts", 0),
                    }
                    general_audio_triggered = s.general_audio_manager.handle_trigger(
                        trigger_type, event_data, s.active, f"ga-{evt.dedup_id}"
                    )

            # 使用新架构：SceneController 处理事件
            # 初始化 action collector 以收集播放的 clip_id
            s._action_collector = []
            try:
                # 1. 处理用户事件：关键词匹配 bundle.keywords，触发 bundle 切换
                if s.scene_controller:
                    event_dict = {
                        "text": str(req.text or ""),
                        "intent": intent,
                        "kind": str(req.kind or ""),
                        "user_hash": evt.user_hash or "",
                        "value": float(evt.value),
                    }
                    all_machines = s.scene_controller.get_all_machines()
                    s.scene_controller.handle_user_event(event_dict, all_machines)

                    # 2. 处理全局事件：General Audio（鸭降+播放音频+恢复）
                    # GeneralAudioManager 已经处理了，这里不再重复调用
                    # 但为了兼容性，如果 General Audio 被触发，也通过 SceneController 处理
                    if general_audio_triggered and trigger_type:
                        s.scene_controller.handle_global_event(trigger_type)

                    # 3. 检查冷场触发
                    s.scene_controller.check_cold_scene()

                # 等待 action callback 执行完成（同步调用）
                played_clips = s._action_collector
            finally:
                # 清理 collector
                s._action_collector = []

            # 如果没有播放任何 clip，记录 unmatched
            if not played_clips:
                _record_unmatched(evt, "no clip selected by new architecture")
                return {"status": "unmatched", "reason": "no clip selected",
                        "clips": [], "played": 0, "overlay": overlay,
                        "product_id": getattr(evt, "product_id", None),
                        "trigger_phrase": getattr(evt, "trigger_phrase", None)}

            # 为每个播放的 clip 落库 play_event
            played = 0
            for cid in played_clips:
                try:
                    # 使用 scheduler.prepare/switch 进行预算检查和落库
                    # 需要找到 clip 所属的 indexes
                    clip_indexes = None
                    if s.bundle_indexes:
                        for version, idx in s.bundle_indexes.items():
                            if cid in idx.get("by_clip_id", {}):
                                clip_indexes = idx
                                break
                    if clip_indexes is None and s.indexes:
                        clip_indexes = s.indexes

                    if clip_indexes:
                        prepared = scheduler.prepare(cid, clip_indexes)
                        receipt = scheduler.switch(prepared, "composed")
                        if not receipt.accepted:
                            _record_throttled(evt, receipt.detail)
                            return {"status": "throttled", "reason": receipt.detail,
                                    "clips": played_clips[:played], "played": played, "overlay": overlay}

                    scheduler.record_play(s.conn, room_id, cid,
                                          0, 0, evt.occurred_at_ms)  # ai_label_state=0, delay=0
                    played += 1
                    # 发布播放帧，包含当前激活的 bundle_version（用于前端同步 bundle 切换）
                    current_bundle_version = (s.active or {}).get("bundle_version")
                    request.app.state.ws_hub.publish("play", {
                        "clip_id": cid, "room_id": room_id,
                        "event_id": evt.dedup_id, "played": played,
                        "bundle_version": current_bundle_version,
                    })
                except Exception as exc:
                    _record_degraded(evt, str(exc))
                    return {"status": "degraded", "reason": str(exc),
                            "clips": played_clips, "played": played}

            result = {"status": "accepted", "clips": played_clips, "played": played,
                      "queued": len(played_clips), "room_id": room_id,
                      "rule_hits": [], "overlay": overlay,
                      "fallback_layer": "new_architecture"}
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

        # 策略动作 placeholder
        ACTION_PLACEHOLDERS: dict[str, str] = {
            "ecommerce": "例如 show_back / qa_size / idle",
            "talent": "例如 sing / dance / costume_change / encore",
            "chitchat": "例如 greet / comfort / follow_up",
            "knowledge": "例如 explain / example / summarize",
            "local": "例如 show_store / show_package / route",
            "matrix": "例如 identity / ice_break / loop",
        }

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

            
            # Bundle 级字段（仅才艺场景需要：关键词、冷场景触发阈值）
            bundle_fields = []
            if scene.key == "talent":
                bundle_fields = [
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
                "bundle_groups": [{"name": g.name, "bundle_version": g.bundle_version} for g in scene.bundle_groups] if scene.bundle_groups else [],
            })

        # 添加通用互动素材导入（特殊模式：非真实场景，用于向各场景的 bundle_group 导入通用互动视频/音频）
        # 通用素材自动导入到默认场景的 "general" bundle group，无需用户选择目标场景和分组
        scenes.append({
            "key": "general",
            "label": "通用互动素材",
            "description": "导入通用互动视频/音频（进场欢迎、点赞感谢、礼物回应、分享引导、关注提醒等），自动归入默认场景的 general 分组",
            "icon": "",
            "acceptedFileTypes": ["video/mp4,video/webm,video/quicktime", "audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac"],
            "maxFileSize": 500 * 1024 * 1024,
            "maxFiles": 20,
            "fileTypes": [
                {"type": "video", "label": "视频文件", "accept": "video/mp4,video/webm,video/quicktime", "max_count": 20},
                {"type": "audio", "label": "音频文件", "accept": "audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac", "max_count": 20},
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
                        # 优先使用中文名，fallback 到 code，再 fallback 到 default
                        group = str(bundle.get("bundleGroupName") or bundle.get("bundleGroupCode") or bundle.get("bundleGroup") or "default").strip() or "default"
                        if not version:
                            continue
                        scene_registry.write_bundle_group_version(
                            config_dir, req.scene, group, version)
                        registered.append(version)
                    if registered:
                        request.app.state.scene_catalog = scene_registry.load_catalog(config_dir)

                # 通用素材导入后：所有场景都需刷新索引（通用 bundle 全局可用）
                # 普通场景素材导入后：仅当前场景刷新
                should_refresh = (req.scene == "general") or (s.scene == req.scene)

                if should_refresh:
                    catalog: scene_registry.SceneCatalog = request.app.state.scene_catalog
                    # 刷新当前场景的索引（包含通用 bundle）
                    if s.scene:
                        scene_config = catalog.get(s.scene)
                        if scene_config.configured:
                            available, _missing = _available_scene_versions(
                                s.bundles_dir, list(scene_config.bundle_versions))
                            general_versions = _scan_general_bundles(s.bundles_dir)
                            all_available = available + general_versions
                            if all_available:
                                taxonomy = _taxonomy(s)
                                bundle_indexes = _build_bundle_indexes(s.bundles_dir, all_available, taxonomy)
                                if bundle_indexes:
                                    s.bundle_indexes = bundle_indexes
                                    # 保持当前 bundle_version，若不在新索引中则用第一个
                                    if s.current_bundle_version not in bundle_indexes:
                                        s.current_bundle_version = all_available[0]
                                    bundle_importer.switch_scene_pointer(
                                        s.bundles_dir, s.current_bundle_version,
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

        # ACTIVE 指针指向选中的 bundle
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
            bundle_groups = [
                {"name": g.name, "bundle_version": g.bundle_version}
                for g in scene.bundle_groups if g.bundle_version
            ]

            def _on_bundle_activated(version: str) -> None:
                """Bundle 激活回调：更新当前 bundle version"""
                state.current_bundle_version = version
                log.info(f"SceneController: bundle activated -> {version}, updated current_bundle_version")

            def _on_action_callback(action) -> None:
                """SceneController 动作回调：处理各种 ScheduleAction 类型"""
                s = app.state.state
                try:
                    action_type = action.type
                    machine = s.scene_controller.get_current_machine() if s.scene_controller else None
                    phase_val = getattr(machine.phase, "value", "main_loop") if machine else "main_loop"
                    if action_type == "queue_ending":
                        default_reason = "ending"
                    elif action_type == "play_music":
                        default_reason = "music"
                    elif phase_val == "opening":
                        default_reason = "opening"
                    elif phase_val == "ending":
                        default_reason = "ending"
                    else:
                        default_reason = "main_loop"
                    req_id = getattr(action, 'request_id', None) or f"auto-{wall_ms()}"

                    def _publish_play(clip_id: str) -> None:
                        hub = app.state.ws_hub
                        current_bundle_version = (state.active or {}).get("bundle_version")
                        hub.publish("play", {
                            "clip_id": clip_id,
                            "room_id": "default",
                            "event_id": req_id,
                            "bundle_version": current_bundle_version,
                            "reason": default_reason,
                        })

                    if action_type == "play_clip":
                        result = streamer.switch_clip(
                            action.clip_id, s.bundles_dir, state.active, req_id,
                            muted=action.muted,
                            is_music=action.is_music if hasattr(action, 'is_music') else False,
                        )
                        if result.get("accepted"):
                            _publish_play(action.clip_id)
                    elif action_type == "play_music":
                        result = streamer.play_music_clip(
                            action.clip_id, s.bundles_dir, state.active, req_id,
                            loop=action.loop if hasattr(action, 'loop') else False,
                            fade_in=action.fade_in if hasattr(action, 'fade_in') else False,
                        )
                        if result.get("accepted"):
                            _publish_play(action.clip_id)
                    elif action_type == "duck_music":
                        result = streamer.duck_music()
                    elif action_type == "restore_music":
                        result = streamer.restore_music()
                    elif action_type == "queue_ending":
                        result = streamer.switch_clip(
                            action.clip_id, s.bundles_dir, state.active, req_id,
                            muted=True,
                        )
                        if result.get("accepted"):
                            _publish_play(action.clip_id)
                    elif action_type == "obs_transition":
                        log.info(f"OBS transition: {action.transition}")
                        result = {"accepted": True}
                    elif action_type == "switch_bundle":
                        # 执行 bundle 切换：ending 已由 queue_ending 动作处理，直接激活新 bundle
                        log.info(f"Switch bundle to: {action.target_bundle}")
                        if state.scene_controller:
                            result = state.scene_controller.switch_to_bundle(
                                action.target_bundle,
                                skip_ending=True  # ending 已通过 queue_ending 排队播放
                            )
                        else:
                            result = {"accepted": False, "error": "scene_controller not initialized"}
                    else:
                        log.warning(f"Unknown action type: {action_type}")
                        return

                    if hasattr(result, 'get') and not result.get("accepted"):
                        log.warning(f"Action {action_type} failed: {result.get('error')}")
                except Exception as exc:
                    log.error(f"Error executing action {action.type}: {exc}")

            state.scene_controller = SceneController(
                scene_key=state.scene,
                bundles_dir=state.bundles_dir,
                bundle_groups=bundle_groups,
                active_getter=lambda: state.active,
                on_action=_on_action_callback,
                on_music_end=_on_music_end_callback,
                on_scene_switch=_on_scene_switch_callback,
                on_bundle_activated=_on_bundle_activated,
            )
            # 直接激活目标 bundle（场景切换不需要播放 ending 过渡）
            state.scene_controller.switch_to_bundle(target_version, skip_ending=True)

        request.app.state.ws_hub.publish(
            "status", {"scene": scene.key, "bundle_versions": available, "current_bundle_version": target_version})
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
            scene = catalog.get(scene_key.strip())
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
                break
        else:
            return envelope_err(422, f"scene not found: {scene_key}", tid)

        # 原子写回
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

        # 重新加载目录
        request.app.state.scene_catalog = scene_registry.load_catalog(config_dir)

        # 如果是当前场景，更新运行时的 ColdSceneEngine
        if s.scene == scene_key and s.cold_scene_engine:
            s.cold_scene_engine.strategy = req.cold_scene_strategy or s.cold_scene_engine.strategy
            s.cold_scene_engine.strategy_config = req.cold_scene_config or s.cold_scene_engine.strategy_config

        return envelope_ok({"scene": scene_key, "cold_scene_strategy": req.cold_scene_strategy, "cold_scene_config": req.cold_scene_config}, tid)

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
        """纯管道启动：确保 SceneController 在 MAIN_LOOP → 打开 OBS 推流管道。

        不选片、不决定下一 clip——调度权完全交给 SceneController。
        clip_id 可选，用于强制首片（注入 play_clip action 到当前 machine）。
        """
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        s = st(request)
        request_id = (req.request_id or tid).strip()
        try:
            # 1. 确保调度器激活（可能触发 enter_initial_bundle → play opening+music）
            current_clip_id, bundle_version = _ensure_scheduler_active(s)
        except ValueError as exc:
            return envelope_err(400, str(exc), tid)

        # 2. 可选：强制首片
        if req.clip_id and req.clip_id.strip():
            forced_clip = req.clip_id.strip()
            machine = s.scene_controller.get_current_machine()
            if machine is not None:
                from .bundle_playback_state import ScheduleAction
                machine.on_action(ScheduleAction(
                    type="play_clip",
                    clip_id=forced_clip,
                    muted=True,
                ))
            current_clip_id = forced_clip

        # 3. 打开推流管道
        result = streamer.start_streaming(
            current_clip_id, s.bundles_dir, s.active, request_id,
        )
        if not result.get("accepted"):
            return envelope_err(422, result.get("error", "stream rejected"), tid)

        # 4. 发布 status 帧（streaming=true）
        _emit_status_frame(request, s)

        # 5. 注册 DyHub webhook（沿用旧行为）
        linked, reason = dyhub_bridge.register_stream_callback(req.room_id or "")
        result = dict(result)
        result["dyhub"] = {"registered": linked, "reason": reason}
        return envelope_ok(result, tid)

    @app.post("/api/stream/stop")
    def post_stream_stop(req: StreamStopRequest, request: Request) -> Any:
        """纯管道停止：关闭 OBS 推流，保留 SceneController 状态。"""
        tid = uuid.uuid4().hex
        s = st(request)
        request_id = (req.request_id or tid).strip()
        result = streamer.stop_streaming(request_id)
        _emit_status_frame(request, s)
        return envelope_ok(result, tid)

    @app.post("/api/stream/force_next")
    def post_stream_force_next(req: StreamForceNextRequest, request: Request) -> Any:
        """强制下一 clip：注入 play_clip action 到当前 SceneController。

        不绕过调度器，而是通过 action 系统统一切片切换。
        """
        tid = uuid.uuid4().hex
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        s = st(request)
        if s.scene_controller is None:
            return envelope_err(400, "scene_controller not initialized", tid)
        machine = s.scene_controller.get_current_machine()
        if machine is None:
            return envelope_err(400, "no active bundle machine", tid)
        request_id = (req.request_id or tid).strip()
        from .bundle_playback_state import ScheduleAction
        machine.on_action(ScheduleAction(
            type="play_clip",
            clip_id=req.clip_id,
            muted=True,
        ))
        return envelope_ok({"accepted": True, "action": "play_clip", "clip_id": req.clip_id}, tid)

    @app.post("/api/stream/play")
    def post_stream_play(req: StreamPlayRequest, request: Request) -> Any:
        """已废弃：请使用 POST /api/stream/start 代替。

        旧行为：直接播放指定 clip 并启动推流（绕过 SceneController 调度）。
        新架构：推流管道与调度器分离，使用 /api/stream/start + SceneController 自动续播。
        """
        return envelope_err(422, "deprecated: use POST /api/stream/start instead (streaming pipe redesign)", uuid.uuid4().hex)

    return app


app = create_app()
