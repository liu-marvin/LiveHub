"""OBS 适配器：通过 ``obsws-python`` 的 ReqClient 使用真实的 obs-websocket v5。

保留两级权限划分（restricted = 只读选择，
full = 授权刹车路径）。未配置 ``OBS_WS_HOST`` 的调用会抛出
:class:`ObsUnavailable`——没有仅凭意图的逃生通道，也没有伪造的
``accepted=True`` 回执。每个 accepted 回执都对应真实的 v5 请求。

配置（仅环境变量，绝不来自策略文件）：
  OBS_WS_HOST、OBS_WS_PORT（4455）、OBS_WS_PASSWORD、
  OBS_SCENE_AI_LIVE（默认 AI_Live）、OBS_SCENE_SAFE（默认 SAFE）、
  OBS_MEDIA_SOURCE（默认 媒体）、OBS_VIP_TEXT_SOURCE（默认 vip_nickname）。
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from threading import RLock
from typing import Any

from obsws_python.error import OBSSDKRequestError

# obsws-python 在连接失败时用 logger.exception() 打印整段 traceback，
# 且在连接时用 logger.info() 输出明文密码。服务启动早于 OBS 时这会
# 造成日志风暴并泄露凭据；错误改由本模块以 requestStatus 结构化返回。
logging.getLogger("obsws_python").setLevel(logging.CRITICAL)

SCENE_AI_LIVE = os.environ.get("OBS_SCENE_AI_LIVE", "AI_LIVE").strip() or "AI_LIVE"
SCENE_SAFE = os.environ.get("OBS_SCENE_SAFE", "SAFE").strip() or "SAFE"
# 单源模式（兼容旧配置）
MEDIA_SOURCE = os.environ.get("OBS_MEDIA_SOURCE", "媒体").strip() or "媒体"
# A/B 双缓冲模式：需在 OBS 创建两个媒体源，命名为 "媒体-A" 和 "媒体-B"
# 若配置了 OBS_MEDIA_SOURCE_A/B，则启用双缓冲无缝切换；否则回退单源模式
MEDIA_SOURCE_A = os.environ.get("OBS_MEDIA_SOURCE_A", "媒体-A").strip() or "媒体-A"
MEDIA_SOURCE_B = os.environ.get("OBS_MEDIA_SOURCE_B", "媒体-B").strip() or "媒体-B"
VIP_TEXT_SOURCE = os.environ.get("OBS_VIP_TEXT_SOURCE", "vip_nickname").strip() or "vip_nickname"
PRODUCT_INFO_TEXT_SOURCE = (
    os.environ.get("OBS_PRODUCT_INFO_TEXT_SOURCE", "product_info").strip() or "product_info"
)
BGM_AUDIO_SOURCE = os.environ.get("OBS_BGM_AUDIO_SOURCE", "BGM音频").strip() or "BGM音频"
GENERAL_AUDIO_SOURCE = os.environ.get("OBS_GENERAL_AUDIO_SOURCE", "互动音频").strip() or "互动音频"

MEDIA_PLAY = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PLAY"
MEDIA_PAUSE = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PAUSE"
MEDIA_RESTART = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_RESTART"
MEDIA_ENDED = "OBS_MEDIA_STATE_ENDED"
MEDIA_PLAYING = "OBS_MEDIA_STATE_PLAYING"

_STREAM_READ_OPS = frozenset({
    "GetStreamStatus", "GetStreamServiceSettings",
})
_STREAM_WRITE_OPS = frozenset({"StartStream", "StopStream"})
_READONLY_OPS = frozenset({
    "GetVersion", "GetSceneList", "GetCurrentProgramScene",
    "GetSceneItemList", "GetSourceActive", "GetInputSettings",
    "GetMediaInputStatus", "GetInputVolume", "GetInputMute", "GetSourceFilterList",
    "GetVideoSettings", "GetSceneTransitionList",
}) | _STREAM_READ_OPS
_SCENE_WRITE_OPS = frozenset({
    "SetCurrentProgramScene", "SetSceneItemEnabled", "SetSceneItemIndex",
    "SetSceneItemTransform", "SetInputSettings",
})
_AI_MARK_OPS = frozenset({
    "SetAiLabelVisible", "WriteAiLabelMark",
})
_MEDIA_OPS = frozenset({
    "TriggerMediaInputAction", "SetMediaInputCursor", "SetInputVolume", "SetInputMute",
    "SetCurrentSceneTransition", "SetCurrentSceneTransitionDuration",
})
_FILTER_WRITE_OPS = frozenset({"CreateSourceFilter", "SetSourceFilterSettings"})
_RESTRICTED_DENY = _SCENE_WRITE_OPS | _AI_MARK_OPS | _MEDIA_OPS | _STREAM_WRITE_OPS | _FILTER_WRITE_OPS


class ObsUnavailable(RuntimeError):
    """OBS 未配置；不允许静默返回伪造的成功回执。"""


@dataclass(frozen=True)
class ObsReceipt:
    accepted: bool
    detail: str


# ---- 真实 v5 传输（obsws-python） -------------------------------------

# 只读操作白名单：这些操作可走缓存，不触发 backoff
_READONLY_CACHE_OPS = frozenset({
    "GetVersion", "GetSceneList", "GetCurrentProgramScene",
    "GetSceneItemList", "GetSourceActive", "GetInputSettings",
    "GetMediaInputStatus", "GetStreamStatus", "GetStreamServiceSettings",
    "GetOutputStatus", "GetVideoSettings", "GetInputList", "GetInputMute",
    "GetInputVolume", "GetInputAudioTracks", "GetInputAudioBalance",
    "GetInputAudioSyncOffset", "GetInputAudioMonitorType",
    "GetInputDeinterlaceMode", "GetInputDeinterlaceFieldOrder",
    "GetSceneItemEnabled", "GetSceneItemTransform", "GetSceneItemIndex",
    "GetSceneItemLocked", "GetSceneItemBlendMode", "GetSourceFilter",
    "GetSourceFilterList", "GetSourceFilterKindList", "GetSourceFilterDefaultSettings",
    "GetSourcePrivateSettings", "GetSourceScreenshot", "GetOutputSettings",
    "GetRecordDirectory", "GetReplayBufferStatus", "GetProfileList",
    "GetProfileParameter", "GetSceneCollectionList", "GetTransitionKindList",
    "GetSceneTransitionList", "GetCurrentSceneTransition", "GetCurrentSceneTransitionCursor",
    "GetSceneSceneTransitionOverride", "GetStats", "GetSpecialInputs",
    "GetPersistentData", "GetHotkeyList",
})

# 只读缓存 TTL（秒）：足够覆盖 supervisor 轮询间隔，避免 backoff 传播
_READ_CACHE_TTL = 1.0

# 操作白名单：这些操作永远不走缓存，直接直连 OBS
# 用于关键时序验证（如等待 PLAYING、音量回读、seek 验证）
_UNCACHED_OPS = frozenset({
    "GetMediaInputStatus",
    "GetInputVolume",
})


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._io_lock:
            return method(self, *args, **kwargs)
    return wrapped


class _V5:
    """由 ``obsws_python.ReqClient`` 支撑的 obs-websocket v5 客户端。

    只读操作走本地缓存（TTL 1s），写操作直连并保留指数退避。
    彻底隔离 backoff 对只读轮询的影响。
    """

    def __init__(self) -> None:
        self.host = os.environ.get("OBS_WS_HOST", "").strip()
        self.port = int(os.environ.get("OBS_WS_PORT", "4455") or 4455)
        self.password = os.environ.get("OBS_WS_PASSWORD", "").strip()
        self._io_lock = RLock()
        self._client: Any = None
        self._retry_after: float = 0.0
        self._failures: int = 0
        # 只读缓存：{op: (payload_key, expiry_ts, response_data)}
        self._read_cache: dict[str, tuple[str, float, dict[str, Any]]] = {}

    def enabled(self) -> bool:
        return bool(self.host)

    def _make_cache_key(self, op: str, payload: dict[str, Any] | None) -> str:
        if not payload:
            return op
        # 简单键：操作名 + 关键参数
        key_parts = [op]
        for k in ("sceneName", "inputName", "sourceName", "outputName"):
            if k in payload:
                key_parts.append(f"{k}={payload[k]}")
        return "|".join(key_parts)

    @_serialized
    def call(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """发送一条原始 v5 请求；返回最小的 ``requestStatus`` 字典。

        只读操作（_READONLY_CACHE_OPS）走缓存，命中直接返回。
        写操作**永远不受 backoff 限制**，始终尝试连接发送（用户动作不应被只读轮询的失败阻塞）。
        只有未命中缓存的只读操作才受 backoff 限制，避免连接风暴。
        关键时序操作（_UNCACHED_OPS）永远不走缓存，直接直连 OBS 获取实时状态。
        """
        now = time.monotonic()
        cache_key = self._make_cache_key(op, payload)
        is_readonly = op in _READONLY_CACHE_OPS
        is_uncached = op in _UNCACHED_OPS
        fresh_status = op == "GetStreamStatus"

        # 关键时序操作：永远不走缓存，直接直连
        if is_uncached:
            is_readonly = False  # 强制作为写操作处理，跳过缓存和 backoff

        # 只读：尝试缓存命中
        if is_readonly:
            cached = None if fresh_status else self._read_cache.get(cache_key)
            if cached and cached[1] > now:
                # 命中：返回缓存数据，构造成功响应
                return {"requestStatus": {"result": 100}, "responseData": cached[2]}
            # 未命中：检查 backoff（避免只读轮询连接风暴）
            if now < self._retry_after:
                return {"requestStatus": {
                    "result": 0, "comment": "OBS websocket unavailable; reconnect in backoff"}}

        # 写操作：完全跳过 backoff 检查，始终尝试发送

        try:
            if self._client is None:
                from obsws_python import ReqClient  # 惰性：仅在真实路径上导入

                self._client = ReqClient(host=self.host, port=self.port,
                                         password=self.password)
            # raw=True 返回响应数据字典本身；set/toggle 请求可能为空。
            response = self._client.send(op, payload or {}, raw=True)
        except OBSSDKRequestError as exc:
            # OBS rejected one request; its transport is still usable.
            return {"requestStatus": {"result": 0, "comment": f"{type(exc).__name__}: {exc}"}}
        except Exception as exc:
            # 死连接必须丢弃：否则 obsws-python 会复用已关闭的 socket，
            # 后续每个请求都稳定失败（WebSocketConnectionClosedException）。
            self._disconnect()
            self._failures += 1
            self._retry_after = now + min(2 ** min(self._failures, 5), 30)
            # 只读失败时，若有过期缓存则返回过期数据（stale-while-revalidate）
            if is_readonly:
                cached = None if fresh_status else self._read_cache.get(cache_key)
                if cached:
                    return {"requestStatus": {"result": 100}, "responseData": cached[2]}
            return {"requestStatus": {
                "result": 0, "comment": f"{type(exc).__name__}: {exc}"}}

        self._failures = 0
        self._retry_after = 0.0

        # 只读成功：更新缓存
        if is_readonly and not fresh_status and isinstance(response, dict):
            self._read_cache[cache_key] = (cache_key, now + _READ_CACHE_TTL, response)

        return {"requestStatus": {"result": 100},
                "responseData": response if isinstance(response, dict) else {}}

    @_serialized
    def invalidate_cache(self, op: str | None = None, payload: dict[str, Any] | None = None) -> None:
        """使缓存失效：写操作后调用，或显式刷新。"""
        if op is None:
            self._read_cache.clear()
        else:
            cache_key = self._make_cache_key(op, payload)
            self._read_cache.pop(cache_key, None)

    @_serialized
    def uncached_call(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """发送一条原始 v5 请求，**完全绕过缓存**，直连 OBS 获取实时状态。

        用于关键时序验证：等待 PLAYING、音量回读、seek 验证等。
        这保证读到的是 OBS 当前的真实状态，而非最多 1 秒前的缓存。
        """
        # 强制不使用缓存：直接调用内部发送逻辑
        try:
            if self._client is None:
                from obsws_python import ReqClient

                self._client = ReqClient(host=self.host, port=self.port,
                                         password=self.password)
            response = self._client.send(op, payload or {}, raw=True)
        except OBSSDKRequestError as exc:
            # OBS rejected one request; its transport is still usable.
            return {"requestStatus": {"result": 0, "comment": f"{type(exc).__name__}: {exc}"}}
        except Exception as exc:
            self._disconnect()
            self._failures += 1
            self._retry_after = time.monotonic() + min(2 ** min(self._failures, 5), 30)
            return {"requestStatus": {
                "result": 0, "comment": f"{type(exc).__name__}: {exc}"}}

        self._failures = 0
        self._retry_after = 0.0
        return {"requestStatus": {"result": 100},
                "responseData": response if isinstance(response, dict) else {}}

    def _disconnect(self) -> None:
        if self._client is not None:
            try:
                self._client.base_client.ws.close()
            except Exception:
                pass
            self._client = None

    @_serialized
    def close(self) -> None:
        self._disconnect()
        self._read_cache.clear()


_V5_CLIENT: _V5 | None = None
_V5_LOCK = RLock()


def _v5() -> _V5 | None:
    global _V5_CLIENT
    with _V5_LOCK:
        if _V5_CLIENT is None:
            client = _V5()
            if client.enabled():
                _V5_CLIENT = client
        return _V5_CLIENT


def reset_v5() -> None:
    """断开活动连接（测试 / 应用关闭时）。"""
    global _V5_CLIENT
    with _V5_LOCK:
        if _V5_CLIENT is not None:
            _V5_CLIENT.close()
        _V5_CLIENT = None


def _send(op: str, payload: dict[str, Any] | None, intent: str) -> ObsReceipt:
    client = _v5()
    if client is None:
        raise ObsUnavailable(
            "OBS_WS_HOST is not configured; refusing to record a fake "
            "accepted OBS receipt. Set OBS_WS_HOST (optionally OBS_WS_PORT / "
            "OBS_WS_PASSWORD) on the broadcast host."
        )
    try:
        data = client.call(op, payload)
        status = int(data.get("requestStatus", {}).get("result", 0))
        if status >= 100:
            # 写操作成功：使相关只读缓存失效
            if op not in _READONLY_CACHE_OPS:
                client.invalidate_cache()
            return ObsReceipt(True, f"{intent}: {op} -> ok")
        return ObsReceipt(False,
                          f"{intent}: {op} -> {data.get('requestStatus', {})}")
    except Exception as exc:
        return ObsReceipt(False,
                          f"{intent}: {op} failed: {type(exc).__name__}: {exc}")


# ---- 公开的权限分层客户端 ------------------------------------

class RestrictedObsClient:
    """白名单 = 只读探测。不切场景，不写 AI 标记。"""

    allowed_ops: frozenset[str] = _READONLY_OPS

    def call(self, op: str, payload: dict[str, Any] | None = None) -> ObsReceipt:
        if op in _RESTRICTED_DENY:
            raise PermissionError(f"restricted adapter forbids operation: {op}")
        if op not in self.allowed_ops:
            raise PermissionError(f"operation not on restricted whitelist: {op}")
        return _send(op, payload, "intent recorded")

    def query(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """只读查询：返回 v5 responseData，失败时抛出带上下文的异常。

        走缓存（TTL 1s），适用于监控、快照等非关键路径。
        """
        if op not in self.allowed_ops:
            raise PermissionError(f"operation not on restricted whitelist: {op}")
        client = _v5()
        if client is None:
            raise ObsUnavailable("OBS_WS_HOST is not configured; cannot query OBS state")
        data = client.call(op, payload)
        status = int(data.get("requestStatus", {}).get("result", 0))
        if status < 100:
            raise RuntimeError(f"{op} failed: {data.get('requestStatus', {})}")
        return dict(data.get("responseData") or {})

    def query_uncached(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """只读查询：**完全绕过缓存**，直连 OBS 获取实时状态。

        仅用于关键时序验证：等待 PLAYING、音量回读、seek 验证等。
        保证读到的是 OBS 当前的真实状态，而非最多 1 秒前的缓存。
        """
        if op not in self.allowed_ops:
            raise PermissionError(f"operation not on restricted whitelist: {op}")
        if op not in _UNCACHED_OPS:
            raise ValueError(f"{op} is not an uncached operation; use query() instead")
        client = _v5()
        if client is None:
            raise ObsUnavailable("OBS_WS_HOST is not configured; cannot query OBS state")
        data = client.uncached_call(op, payload)
        status = int(data.get("requestStatus", {}).get("result", 0))
        if status < 100:
            raise RuntimeError(f"{op} failed: {data.get('requestStatus', {})}")
        return dict(data.get("responseData") or {})

    def get_media_input_status(self, input_name: str = MEDIA_SOURCE) -> dict[str, Any]:
        """查询媒体输入状态：播放状态、当前文件路径、时长/进度等。"""
        return self.query("GetMediaInputStatus", {"inputName": input_name})

    def get_input_settings(self, input_name: str = MEDIA_SOURCE) -> dict[str, Any]:
        """查询输入源设置：包含当前加载的 local_file 路径。"""
        return self.query("GetInputSettings", {"inputName": input_name})

    def get_current_media_file(self, input_name: str = MEDIA_SOURCE) -> str | None:
        """获取 OBS 媒体源当前实际加载的文件路径；失败返回 None。"""
        try:
            settings = self.get_input_settings(input_name)
            input_settings = settings.get("inputSettings") or {}
            local_file = input_settings.get("local_file")
            return str(local_file) if local_file else None
        except (ObsUnavailable, OSError, RuntimeError, PermissionError):
            return None


class FullObsClient(RestrictedObsClient):
    """授权刹车路径：允许切场景 + AI 标记意图。"""

    allowed_ops: frozenset[str] = _READONLY_OPS | _RESTRICTED_DENY

    def call(self, op: str, payload: dict[str, Any] | None = None) -> ObsReceipt:
        if op not in self.allowed_ops:
            raise PermissionError(f"operation not on full whitelist: {op}")
        return _send(op, payload, "authorised intent")


# ---- 只读探测实例（供快照/监控使用）---------------------------------

_READ = RestrictedObsClient()


# ---- A/B 双缓冲导演器 ---------------------------------------------

_FADE_STEPS = 4
_DISSOLVE_FILTER = "LiveHub A/B Dissolve"
_DISSOLVE_KIND = "color_filter_v2"
_DISSOLVE_STEPS = 12
_DISSOLVE_SECONDS = 0.45
# 预热等待配置：增加超时和轮询频率，确保首帧就绪
_PREWARM_TIMEOUT = 1.0      # 预热最长等待 1000ms（从 500ms 增加）
_PREWARM_POLL_INTERVAL = 0.01  # 10ms 轮询间隔（从 20ms 减少）
_SWITCH_PLAY_TIMEOUT = 0.8   # 切换时等待新源 PLAYING 最长 800ms

# P2 新增：过渡效果类型
TRANSITION_TYPE_CROSSFADE = "crossfade"
TRANSITION_TYPE_CAMERA_SWITCH = "camera_switch"
TRANSITION_TYPE_CUT = "cut"

_TRANSITION_MAP: dict[str, str] = {
    "crossfade": "Fade",
    "fade": "Fade",
    "camera_switch": "Cut",
    "cut": "Cut",
    "slide": "Slide",
}
# OBS 内部跨语言转场类型 ID（解决中文版 OBS 转场名为「淡入淡出」「直接切换」导致的 code 600）
_TRANSITION_KIND_MAP: dict[str, str] = {
    "crossfade": "fade_transition",
    "fade": "fade_transition",
    "camera_switch": "cut_transition",
    "cut": "cut_transition",
    "slide": "slide_transition",
}


@dataclass
class ObsDirector:
    """A/B 双槽播放，带真实的 120ms 音频淡入淡出。

    切换前会先准备好两个槽位，使繁重工作（文件解码）
    发生在关键路径之外。所有调用都经过 ``FullObsClient``，
    从而保留权限划分和回执。未配置 OBS_WS_HOST 时，
    调用以 ObsUnavailable 明确失败。

    双缓冲模式：需在 OBS 创建两个媒体源（默认 "媒体-A"、"媒体-B"）。
    单缓冲回退：仅配置单一 MEDIA_SOURCE 时自动回退，功能受限。
    """

    client: FullObsClient = field(default_factory=FullObsClient)
    # 双槽位：配置了 OBS_MEDIA_SOURCE_A/B 时启用双缓冲
    slots: tuple[str, str] = field(default_factory=lambda: (MEDIA_SOURCE_A, MEDIA_SOURCE_B))
    # 单缓冲模式使用的媒体源名称（兼容旧配置 "媒体"）
    media_source: str = field(default=MEDIA_SOURCE)
    fade_ms: int = 120
    active: int = 0
    loaded: dict[int, str] = field(default_factory=lambda: {0: "", 1: ""})
    vip_text_source: str = field(default=VIP_TEXT_SOURCE)
    # P2 新增：过渡效果配置
    transition_type: str = TRANSITION_TYPE_CROSSFADE
    transition_duration_ms: int = 450
    # 管道 B 强制静音视频槽（独立音频轨接管声音）；False 仅用于兼容旧单声道测试
    video_muted: bool = True
    # 是否真正处于双缓冲模式（两个槽位名称不同且都在 OBS 中存在）
    dual_buffer: bool = field(default=False, init=False)
    # 惰性验证标记
    _validated: bool = field(default=False, init=False)
    # 校验通过的实际 OBS 场景名（默认回退 SCENE_AI_LIVE）
    _scene_name: str = field(default_factory=lambda: SCENE_AI_LIVE, init=False)

    def __post_init__(self) -> None:
        # 判断是否为真正的双缓冲：两个槽位名不同
        self.dual_buffer = (self.slots[0] != self.slots[1])
        # 强制在初始化时验证双缓冲源是否存在，失败则拒绝启动（fail-fast）
        # 这避免了静默回退单缓冲导致的隐性黑屏
        if self.dual_buffer:
            self._ensure_validated()

    def set_transition(self, transition_type: str, duration_ms: int) -> None:
        """动态设置过渡效果类型和时长

        Args:
            transition_type: "crossfade" | "camera_switch" | "cut"
            duration_ms: 过渡时长(毫秒)
        """
        self.transition_type = transition_type
        self.transition_duration_ms = duration_ms

    def _ensure_validated(self) -> None:
        """强制验证双缓冲源是否存在，启动时即验证，失败直接抛出异常。

        策略：先查当前节目场景 -> 再查 AI_LIVE/SAFE -> 最后全场景兜底。
        不再静默回退单缓冲，避免隐性黑屏。
        """
        if self._validated or not self.dual_buffer:
            return
        self._validated = True
        try:
            from .obs_client import _READ
            items = []
            validated_scene_name: str | None = None
            fallback_items: list[dict[str, Any]] = []
            fallback_scene_name: str | None = None
            checked_scenes = set()

            def _has_both_slots(scene_items_list: list[dict[str, Any]]) -> bool:
                names = {
                    item.get("sourceName")
                    for item in scene_items_list
                    if item.get("sourceName")
                }
                return self.slots[0] in names and self.slots[1] in names

            # 1. 优先查当前节目场景
            try:
                current_scene = _READ.query("GetCurrentProgramScene")
                current_scene_name = current_scene.get("currentProgramSceneName")
                if current_scene_name:
                    checked_scenes.add(current_scene_name)
                    scene_items = _READ.query("GetSceneItemList", {"sceneName": current_scene_name})
                    scene_items_list = scene_items.get("sceneItems", [])
                    if scene_items_list:
                        if _has_both_slots(scene_items_list):
                            items = scene_items_list
                            validated_scene_name = current_scene_name
                            print(f"[ObsDirector] 在当前节目场景 '{current_scene_name}' 中验证双缓冲源")
                        elif not fallback_items:
                            fallback_items = scene_items_list
                            fallback_scene_name = current_scene_name
            except Exception:
                pass

            # 2. 查配置的 AI_LIVE / SAFE 场景
            if not items:
                for scene_name in (SCENE_AI_LIVE, SCENE_SAFE):
                    if scene_name in checked_scenes:
                        continue
                    checked_scenes.add(scene_name)
                    try:
                        scene_items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
                        scene_items_list = scene_items.get("sceneItems", [])
                        if scene_items_list:
                            if _has_both_slots(scene_items_list):
                                items = scene_items_list
                                validated_scene_name = scene_name
                                print(f"[ObsDirector] 在配置场景 '{scene_name}' 中验证双缓冲源")
                                break
                            elif not fallback_items:
                                fallback_items = scene_items_list
                                fallback_scene_name = scene_name
                    except Exception:
                        continue

            # 3. 兜底：遍历所有场景查找包含两个源的场景
            if not items:
                try:
                    scene_list = _READ.query("GetSceneList")
                    all_scenes = scene_list.get("scenes", [])
                    for scene_info in all_scenes:
                        scene_name = scene_info.get("sceneName")
                        if not scene_name or scene_name in checked_scenes:
                            continue
                        try:
                            scene_items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
                            scene_items_list = scene_items.get("sceneItems", [])
                            if scene_items_list and _has_both_slots(scene_items_list):
                                items = scene_items_list
                                validated_scene_name = scene_name
                                print(f"[ObsDirector] 在场景 '{scene_name}' 中找到双缓冲源")
                                break
                        except Exception:
                            continue
                except Exception:
                    pass

            if not items and fallback_items:
                items = fallback_items
                validated_scene_name = fallback_scene_name

            if not items:
                raise ObsUnavailable(
                    f"双缓冲模式需要 OBS 场景中同时存在 '{self.slots[0]}' 和 '{self.slots[1]}' 两个媒体源。"
                    f"请在 OBS 中创建这两个源并添加到场景中，或检查环境变量 OBS_MEDIA_SOURCE_A/B 配置。"
                )

            source_names = {item.get("sourceName") for item in items if item.get("sourceName")}
            slot_a_exists = self.slots[0] in source_names
            slot_b_exists = self.slots[1] in source_names
            if not (slot_a_exists and slot_b_exists):
                missing = [s for s, ok in ((self.slots[0], slot_a_exists), (self.slots[1], slot_b_exists)) if not ok]
                raise ObsUnavailable(
                    f"双缓冲源缺失: {missing}。请在 OBS 场景中添加这两个媒体源。"
                )
            if validated_scene_name:
                self._scene_name = validated_scene_name
            print(f"[ObsDirector] 双缓冲验证通过: {self.slots[0]}, {self.slots[1]} (scene={self._scene_name})")
        except ObsUnavailable:
            raise
        except Exception as e:
            raise ObsUnavailable(f"双缓冲源验证失败: {e}") from e

    def set_slot_visible(self, source: str, visible: bool) -> ObsReceipt:
        """OBS WebSocket v5 visibility applies to a scene item, not the source."""
        scene_name = self._scene_name
        items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
        ids = [item.get("sceneItemId") for item in items.get("sceneItems", [])
               if item.get("sourceName") == source and type(item.get("sceneItemId")) is int]
        if len(ids) != 1:
            return ObsReceipt(False, f"Expected one OBS scene item for {source} in {scene_name}")
        return self.client.call("SetSceneItemEnabled", {
            "sceneName": scene_name, "sceneItemId": ids[0], "sceneItemEnabled": visible,
        })

    def ensure_on_air_visible(self) -> ObsReceipt:
        source = self.slots[self.active]
        scene_name = self._scene_name
        items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
        matching = [item for item in items.get("sceneItems", []) if item.get("sourceName") == source]
        if len(matching) != 1:
            return ObsReceipt(False, f"Expected one on-air item for {source} in {scene_name}")
        if matching[0].get("sceneItemEnabled") is True:
            return ObsReceipt(True, "On-air item remains visible")
        return self.set_slot_visible(source, True)

    def _dissolve_filter(self, source: str) -> dict[str, Any] | None:
        filters = _READ.query("GetSourceFilterList", {"sourceName": source})
        return next((f for f in filters.get("filters", [])
                     if f.get("filterName") == _DISSOLVE_FILTER), None)

    def _set_dissolve_opacity(self, source: str, opacity: float) -> ObsReceipt:
        return self.client.call("SetSourceFilterSettings", {
            "sourceName": source, "filterName": _DISSOLVE_FILTER,
            "filterSettings": {"opacity": opacity}, "overlay": True,
        })

    def reset_dissolve(self, source: str) -> ObsReceipt:
        """Reset a previously faded source before it becomes the incoming layer."""
        try:
            existing = self._dissolve_filter(source)
        except (ObsUnavailable, OSError, RuntimeError) as exc:
            return ObsReceipt(False, f"Cannot verify OBS fade filter: {exc}")
        if existing and existing.get("filterKind") == _DISSOLVE_KIND:
            if existing.get("filterSettings", {}).get("opacity", 1.0) != 1.0:
                return self._set_dissolve_opacity(source, 1.0)
        return ObsReceipt(True, "No opacity reset needed")

    def _dissolve_out(self, source: str) -> bool:
        """Reveal the already-playing full-opacity layer beneath the outgoing one.

        使用配置的 transition_duration_ms 和 transition_type。
        """
        try:
            existing = self._dissolve_filter(source)
            if not existing:
                created = self.client.call("CreateSourceFilter", {
                    "sourceName": source, "filterName": _DISSOLVE_FILTER,
                    "filterKind": _DISSOLVE_KIND, "filterSettings": {"opacity": 1.0},
                })
                if not created.accepted:
                    return False  # A safe hard cut is still available.
            elif existing.get("filterKind") != _DISSOLVE_KIND or not existing.get("filterEnabled"):
                return False  # Do not take over an unrelated or manually disabled filter.

            # P2: 使用可配置的过渡时长和类型
            dissolve_seconds = self.transition_duration_ms / 1000.0
            dissolve_steps = max(1, int(dissolve_seconds / 0.0375))  # 保持 ~37.5ms/步

            start = time.monotonic()
            for step in range(1, dissolve_steps):
                due = start + step * dissolve_seconds / dissolve_steps
                time.sleep(max(0.0, due - time.monotonic()))
                if not self._set_dissolve_opacity(source, 1.0 - step / dissolve_steps).accepted:
                    break  # Finish with a hard cut; the incoming source is already safe.
            due = start + dissolve_seconds
            time.sleep(max(0.0, due - time.monotonic()))
            return True
        except (ObsUnavailable, OSError, RuntimeError):
            return False

    def ensure_slot_fit_canvas(self, source: str) -> ObsReceipt:
        """将视频槽场景项锁定为画布边界框等比铺满（OBS_BOUNDS_SCALE_OUTER），
        解决不同分辨率切片（如 480x864 / 720x1280 / 768x1344）切换时缩在角落或溢出画布的问题。
        """
        try:
            video_settings = _READ.query("GetVideoSettings")
        except (ObsUnavailable, OSError, RuntimeError, PermissionError):
            return ObsReceipt(True, "canvas dimensions unavailable; skip transform")
        base_w = video_settings.get("baseWidth")
        base_h = video_settings.get("baseHeight")
        if not (isinstance(base_w, (int, float)) and isinstance(base_h, (int, float)) and base_w > 0 and base_h > 0):
            return ObsReceipt(True, "canvas dimensions unavailable; skip transform")

        scene_name = self._scene_name
        try:
            items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
        except (ObsUnavailable, OSError, RuntimeError, PermissionError) as exc:
            return ObsReceipt(False, f"Cannot query scene items for transform: {exc}")
        ids = [
            item.get("sceneItemId")
            for item in items.get("sceneItems", [])
            if item.get("sourceName") == source and type(item.get("sceneItemId")) is int
        ]
        if len(ids) != 1:
            return ObsReceipt(False, f"Expected one OBS scene item for {source} in {scene_name}")

        return self.client.call("SetSceneItemTransform", {
            "sceneName": scene_name,
            "sceneItemId": ids[0],
            "sceneItemTransform": {
                "positionX": 0.0,
                "positionY": 0.0,
                "alignment": 5,
                "rotation": 0.0,
                "boundsType": "OBS_BOUNDS_SCALE_OUTER",
                "boundsAlignment": 0,
                "boundsWidth": float(base_w),
                "boundsHeight": float(base_h),
                "cropLeft": 0,
                "cropRight": 0,
                "cropTop": 0,
                "cropBottom": 0,
            },
        })

    def _resolve_scene_transition(self, transition_type: str) -> tuple[str, bool]:
        """将语义转场名解析为 OBS 当前语言环境下实际存在的转场名及是否固定时长。"""
        mapped_name = _TRANSITION_MAP.get(transition_type, transition_type)
        desired_kind = _TRANSITION_KIND_MAP.get(transition_type)
        try:
            result = _READ.query("GetSceneTransitionList")
            transitions = result.get("transitions") if isinstance(result, dict) else None
        except (ObsUnavailable, OSError, RuntimeError, PermissionError):
            transitions = None

        if isinstance(transitions, list) and transitions:
            for item in transitions:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("transitionName") or "")
                if name in (transition_type, mapped_name):
                    return name, bool(item.get("transitionFixed", False))
            if desired_kind:
                for item in transitions:
                    if not isinstance(item, dict):
                        continue
                    if item.get("transitionKind") == desired_kind and item.get("transitionName"):
                        return str(item["transitionName"]), bool(item.get("transitionFixed", False))
        return mapped_name, False

    def _set_scene_transition(self, transition_type: str, duration_ms: int) -> ObsReceipt:
        """设置 OBS 场景过渡效果

        Args:
            transition_type: "crossfade" | "fade" | "camera_switch" | "cut" | "slide" | 其他转场名
            duration_ms: 过渡时长(毫秒)
        """
        obs_name, is_fixed = self._resolve_scene_transition(transition_type)
        receipt = self.client.call("SetCurrentSceneTransition", {
            "transitionName": obs_name,
        })
        if not receipt.accepted or is_fixed:
            return receipt
        clamped_ms = max(50, min(20000, int(duration_ms)))
        return self.client.call("SetCurrentSceneTransitionDuration", {
            "transitionDuration": clamped_ms,
        })

    def _keep_below(self, standby: str, on_air: str) -> ObsReceipt:
        """Keep the loading slot behind the on-air frame until handoff."""
        scene_name = self._scene_name
        items = _READ.query("GetSceneItemList", {"sceneName": scene_name})
        by_name = {item.get("sourceName"): item for item in items.get("sceneItems", [])}
        new = by_name.get(standby, {})
        old = by_name.get(on_air, {})
        new_index, old_index = new.get("sceneItemIndex"), old.get("sceneItemIndex")
        if not all(type(value) is int for value in (new.get("sceneItemId"), new_index, old_index)):
            return ObsReceipt(False, "OBS did not report both media scene item indices")
        if new_index < old_index:
            return ObsReceipt(True, "Standby is behind the on-air item")
        return self.client.call("SetSceneItemIndex", {
            "sceneName": scene_name,
            "sceneItemId": new["sceneItemId"],
            "sceneItemIndex": old_index,
        })

    def prepare(self, clip_path: str, loop: bool = False) -> ObsReceipt:
        """Load the next file into the hidden standby scene item."""
        if not self.dual_buffer:
            return self._prepare_single_buffer(clip_path)
        slot = self.standby()
        source = self.slots[slot]
        hidden = self.set_slot_visible(source, False)
        if not hidden.accepted:
            return hidden
        if self.video_muted:
            self._enforce_video_mute(source, verify=True)
        else:
            self._set_volume_with_retry(source, -60.0, verify=True)
        receipt = self.client.call("SetInputSettings", {
            "inputName": source,
            "inputSettings": {"local_file": clip_path, "looping": loop,
                              "clear_on_media_end": False, "close_when_inactive": False,
                              "restart_on_activate": False},
        })
        if receipt.accepted:
            self.loaded[slot] = clip_path
            self.ensure_slot_fit_canvas(source)
        return receipt

    def _prepare_single_buffer(self, clip_path: str) -> ObsReceipt:
        receipt = self.client.call("SetInputSettings", {
            "inputName": self.media_source,
            "inputSettings": {"local_file": clip_path, "looping": False, "clear_on_media_end": False},
        })
        if receipt.accepted:
            self.loaded[0] = clip_path
            self.ensure_slot_fit_canvas(self.media_source)
            if self.video_muted:
                self._enforce_video_mute(self.media_source, verify=False)
            else:
                # 单缓冲模式也显式设置音量归一化，避免素材间音量差异
                self.client.call("SetInputVolume", {"inputName": self.media_source, "inputVolumeDb": 0.0})
        return receipt

    def switch(
        self,
        clip_path: str,
        *,
        target_volume_db: float | None = None,
        old_volume_db: float | None = None,
    ) -> ObsReceipt:
        """切换到新切片。双缓冲：A/B 无缝交叉淡化；单缓冲：回退 RESTART。"""
        if self.dual_buffer:
            self._ensure_validated()
            if not self.dual_buffer:
                return self._switch_single_buffer(clip_path, target_volume_db=target_volume_db)
            return self._switch_dual_buffer(
                clip_path,
                target_volume_db=target_volume_db,
                old_volume_db=old_volume_db,
            )
        else:
            return self._switch_single_buffer(clip_path, target_volume_db=target_volume_db)

    def standby(self) -> int:
        return 1 - self.active

    def _crossfade_audio(
        self,
        old_slot: int,
        new_slot: int,
        *,
        old_start_db: float = 0.0,
        new_target_db: float = 0.0,
    ) -> None:
        """纯音频交叉淡化：旧槽 old_start_db→-60dB，新槽 -60dB→new_target_db，同步进行。

        视频已在调用前瞬时切换完成，此处仅处理音频平滑过渡。
        强制重置初始音量，防止上轮残留导致音量不一致。
        所有步骤均开启验证（容差 0.15dB@0dB, 0.3dB@-60dB），确保音量绝对准确，零音量跳变。
        120ms/4步=30ms/步，验证重试在 10ms 内完成，不影响实时性。
        关键：使用 uncached 回读，避免读到 1 秒前的缓存音量。
        """
        old_start = float(old_start_db)
        new_target = float(new_target_db)
        # 强制重置初始状态（防上轮被打断残留）— 关键节点，开启验证
        self._set_volume_with_retry(self.slots[old_slot], old_start, verify=True)
        self._set_volume_with_retry(self.slots[new_slot], -60.0, verify=True)

        step_ms = self.fade_ms / _FADE_STEPS
        for i in range(1, _FADE_STEPS + 1):
            t = i / _FADE_STEPS
            old_db = old_start + (-60.0 - old_start) * t
            new_db = -60.0 + (new_target - (-60.0)) * t
            # 所有步进开启验证，容差进一步收紧，确保音量平滑无跳变
            self._set_volume_with_retry(self.slots[old_slot], round(old_db, 2), verify=True)
            self._set_volume_with_retry(self.slots[new_slot], round(new_db, 2), verify=True)
            if _v5() is not None:
                time.sleep(step_ms / 1000.0)

        # 终态修正 — 关键节点，开启验证
        self._set_volume_with_retry(self.slots[old_slot], -60.0, verify=True)
        self._set_volume_with_retry(self.slots[new_slot], new_target, verify=True)

        # 最终兜底：再次验证新源音量确实为 new_target（防止 crossfade 被中断导致音量不准）
        # 使用 uncached 回读，保证读到实时音量
        try:
            status = self.client.query_uncached("GetInputVolume", {"inputName": self.slots[new_slot]})
            actual_db = status.get("inputVolumeDb")
            tol = 0.3 if abs(new_target + 60.0) < 1.0 else 0.15
            if actual_db is not None and abs(actual_db - new_target) > tol:
                print(
                    f"[ObsDirector] FINAL VOLUME FIX: new_slot target={new_target}dB, "
                    f"actual={actual_db}dB, forcing correction"
                )
                self._set_volume_with_retry(self.slots[new_slot], new_target, verify=True, max_retries=5)
        except Exception as e:
            print(f"[ObsDirector] Final volume verification failed: {e}")

    def _set_volume_with_retry(
        self,
        source_name: str,
        volume_db: float,
        max_retries: int = 3,
        verify: bool = True,
    ) -> bool:
        """设置音量并验证，失败重试。

        Args:
            source_name: OBS 输入源名称
            volume_db: 目标音量
            max_retries: 最大重试次数
            verify: 是否通过 GetInputVolume 回读验证（默认开启）

        Returns:
            是否成功设置
        """
        # 容差策略：目标音量接近 0dB 时用绝对容差 0.15dB；接近 -60dB 时放宽到 0.3dB
        # 进一步收紧容差，配合 uncached 回读，彻底消除音量不一致
        def _tolerance(target_db: float) -> float:
            if abs(target_db) < 1.0:  # 0dB 附近
                return 0.15
            if abs(target_db + 60.0) < 1.0:  # -60dB 附近
                return 0.3
            return 0.2  # 其他情况

        for attempt in range(max_retries):
            receipt = self.client.call("SetInputVolume", {
                "inputName": source_name,
                "inputVolumeDb": volume_db
            })
            if receipt.accepted:
                if verify:
                    try:
                        # 关键：使用 uncached 回读，避免读到 1 秒前的缓存音量
                        status = self.client.query_uncached("GetInputVolume", {"inputName": source_name})
                        actual_db = status.get("inputVolumeDb")
                        tol = _tolerance(volume_db)
                        if actual_db is not None and abs(actual_db - volume_db) > tol:
                            print(
                                f"[ObsDirector] Volume mismatch: target={volume_db}dB, "
                                f"actual={actual_db}dB (tol={tol}dB), retry {attempt+1}/{max_retries}"
                            )
                            if attempt < max_retries - 1:
                                time.sleep(0.01)
                                continue
                    except Exception as e:
                        print(f"[ObsDirector] GetInputVolume verify failed: {e}")
                return True
            if attempt < max_retries - 1:
                time.sleep(0.01)
        print(
            f"[ObsDirector] WARNING: SetInputVolume failed for {source_name} "
            f"to {volume_db}dB after {max_retries} attempts"
        )
        return False

    def _switch_dual_buffer(
        self,
        clip_path: str,
        *,
        target_volume_db: float | None = None,
        old_volume_db: float | None = None,
    ) -> ObsReceipt:
        """Restart the newly visible media input before retiring the previous one.

        P2: 使用配置的 transition_type 和 transition_duration_ms
        """
        eff_target = (
            float(target_volume_db)
            if target_volume_db is not None
            else (-60.0 if self.video_muted else 0.0)
        )
        eff_old = (
            float(old_volume_db)
            if old_volume_db is not None
            else (-60.0 if self.video_muted else 0.0)
        )
        both_muted = eff_target <= -59.5 and eff_old <= -59.5

        on_air = self.ensure_on_air_visible()
        if not on_air.accepted:
            return on_air
        slot = self.standby()
        if self.loaded.get(slot) != clip_path:
            prepared = self.prepare(clip_path)
            if not prepared.accepted:
                return prepared

        old = self.active
        old_source = self.slots[old]
        new_source = self.slots[slot]

        # P2: 设置 OBS 场景过渡效果（在切换前应用）
        self._set_scene_transition(self.transition_type, self.transition_duration_ms)

        reset = self.reset_dissolve(new_source)
        if not reset.accepted:
            return reset
        layered = self._keep_below(new_source, old_source)
        if not layered.accepted:
            return layered
        # 切换前强制把新源锁定到画布边界：场景集合恢复、手动调整或先前
        # SetSceneItemTransform 失败都可能留下 OBS_BOUNDS_NONE / 固定 scale，
        # 使竖屏素材只占画布一角（表现为推流画面非 9:16）。
        fitted = self.ensure_slot_fit_canvas(new_source)
        if not fitted.accepted:
            print(f"[ObsDirector] WARNING: fit canvas failed for {new_source}: {fitted.detail}")
        if self.video_muted or eff_target <= -59.5:
            self._enforce_video_mute(new_source, verify=True)
        else:
            self._set_volume_with_retry(new_source, -60.0, verify=True)
        shown = self.set_slot_visible(new_source, True)
        if not shown.accepted:
            return shown
        started = self.client.call("TriggerMediaInputAction", {
            "inputName": new_source, "mediaAction": MEDIA_RESTART,
        })
        if not started.accepted:
            self.set_slot_visible(new_source, False)
            return started
        deadline = time.monotonic() + _SWITCH_PLAY_TIMEOUT
        last_cursor = None
        while time.monotonic() < deadline:
            try:
                status = self.client.query_uncached("GetMediaInputStatus", {"inputName": new_source})
                cursor = status.get("mediaCursor")
                if status.get("mediaState") == MEDIA_PLAYING and type(cursor) is int and cursor >= 0:
                    if last_cursor is not None and cursor > last_cursor:
                        break
                    last_cursor = cursor
            except (ObsUnavailable, OSError, RuntimeError):
                pass
            time.sleep(_PREWARM_POLL_INTERVAL)
        else:
            self.set_slot_visible(new_source, False)
            return ObsReceipt(False, f"OBS media cursor did not advance: {new_source}")

        if both_muted:
            # 新旧视频均静音（-60dB）：完全跳过 _crossfade_audio()，省掉 24+ 次 WS 往返且绝不拉回 0dB
            if self.video_muted:
                self._enforce_video_mute(new_source, verify=False)
                self._enforce_video_mute(old_source, verify=False)
            else:
                self._set_volume_with_retry(new_source, eff_target, verify=False)
                self._set_volume_with_retry(old_source, eff_old, verify=False)
        else:
            # At EOF there is no outgoing audio to fade. Do not hold the old frame
            # while we send and read back multiple volume commands.
            try:
                old_state = self.client.query_uncached(
                    "GetMediaInputStatus", {"inputName": old_source}
                ).get("mediaState")
            except (ObsUnavailable, OSError, RuntimeError):
                old_state = None
            if old_state != MEDIA_ENDED:
                self._crossfade_audio(old, slot, old_start_db=eff_old, new_target_db=eff_target)
            else:
                if self.video_muted or eff_target <= -59.5:
                    self._enforce_video_mute(new_source, verify=False)
                else:
                    self._set_volume_with_retry(new_source, eff_target, verify=False)
        faded = self._dissolve_out(old_source)
        hidden = self.set_slot_visible(old_source, False)
        if not hidden.accepted:
            restored = self._set_dissolve_opacity(old_source, 1.0) if faded else ObsReceipt(True, "")
            if restored.accepted and self.set_slot_visible(old_source, True).accepted:
                self.set_slot_visible(new_source, False)
                if self.video_muted or eff_old <= -59.5:
                    self._enforce_video_mute(old_source, verify=False)
                else:
                    self._set_volume_with_retry(old_source, eff_old)
            return hidden
        # 旧槽隐藏后立刻下发 MEDIA_PAUSE，避免 A/B 双解码器长期并行占用 OBS CPU
        try:
            self.client.call("TriggerMediaInputAction", {
                "inputName": old_source, "mediaAction": MEDIA_PAUSE,
            })
        except (ObsUnavailable, OSError, RuntimeError):
            pass
        self.active = slot
        return ObsReceipt(True, f"A/B switch -> {new_source}")

    def _switch_single_buffer(
        self,
        clip_path: str,
        *,
        target_volume_db: float | None = None,
    ) -> ObsReceipt:
        """单缓冲回退：SetInputSettings + RESTART（会重建解码器，有黑帧风险）。

        修复：显式设置音量归一化，避免素材间音量差异。
        """
        eff_target = (
            float(target_volume_db)
            if target_volume_db is not None
            else (-60.0 if self.video_muted else 0.0)
        )
        receipt = self.client.call("SetInputSettings", {
            "inputName": self.media_source,
            "inputSettings": {"local_file": clip_path, "looping": False, "clear_on_media_end": False},
        })
        if not receipt.accepted:
            return receipt
        self.ensure_slot_fit_canvas(self.media_source)
        if self.video_muted or eff_target <= -59.5:
            self._enforce_video_mute(self.media_source, verify=False)
        else:
            # 单缓冲切换前显式设置目标音量，确保新片段以指定音量开始
            self.client.call("SetInputVolume", {"inputName": self.media_source, "inputVolumeDb": eff_target})
        action = self.client.call("TriggerMediaInputAction", {
            "inputName": self.media_source, "mediaAction": MEDIA_RESTART})
        if not action.accepted:
            return action
        return ObsReceipt(True,
                          f"single-buffer switch (RESTART) -> {self.media_source}")

    def _enforce_video_mute(self, source_name: str, *, verify: bool = False) -> None:
        """强制视频槽静音并压低音量至 -60.0 dB。"""
        self.client.call("SetInputMute", {"inputName": source_name, "inputMuted": True})
        self._set_volume_with_retry(source_name, -60.0, verify=verify)

    def _load_media_and_seek(
        self,
        source_name: str,
        file_path: str,
        *,
        muted: bool,
        volume_db: float,
        cursor_ms: int = 0,
        duration_ms: int = 0,
        looping: bool = False,
        sleep_fn: Callable[[float], None] | None = None,
        timeout_s: float = _SWITCH_PLAY_TIMEOUT,
        poll_interval_s: float = _PREWARM_POLL_INTERVAL,
    ) -> ObsReceipt:
        """加载媒体文件、设置静音/音量、重启并有界等待 PLAYING 后再 seek。"""
        sleep = sleep_fn if sleep_fn is not None else time.sleep
        settings_receipt = self.client.call("SetInputSettings", {
            "inputName": source_name,
            "inputSettings": {
                "local_file": file_path,
                "looping": bool(looping),
                "clear_on_media_end": False,
                "close_when_inactive": False,
                "restart_on_activate": False,
            },
        })
        if not settings_receipt.accepted:
            return settings_receipt

        mute_receipt = self.client.call("SetInputMute", {
            "inputName": source_name,
            "inputMuted": bool(muted),
        })
        if not mute_receipt.accepted:
            return mute_receipt

        vol_receipt = self.client.call("SetInputVolume", {
            "inputName": source_name,
            "inputVolumeDb": float(volume_db),
        })
        if not vol_receipt.accepted:
            return vol_receipt

        restart_receipt = self.client.call("TriggerMediaInputAction", {
            "inputName": source_name,
            "mediaAction": MEDIA_RESTART,
        })
        if not restart_receipt.accepted:
            return restart_receipt

        max_attempts = (
            max(1, int(round(timeout_s / poll_interval_s)) + 1)
            if poll_interval_s > 0
            else 1
        )
        deadline = time.monotonic() + max(0.0, timeout_s)
        playing = False
        for attempt in range(max_attempts):
            try:
                status = self.client.query_uncached("GetMediaInputStatus", {"inputName": source_name})
                if status.get("mediaState") == MEDIA_PLAYING:
                    playing = True
                    break
            except (ObsUnavailable, OSError, RuntimeError):
                pass
            if attempt >= max_attempts - 1 or time.monotonic() >= deadline:
                break
            sleep(poll_interval_s)

        if not playing:
            return ObsReceipt(False, f"OBS media did not reach PLAYING: {source_name}")

        if cursor_ms > 0:
            capped_cursor = (
                min(int(cursor_ms), max(0, int(duration_ms) - 250))
                if duration_ms > 0
                else int(cursor_ms)
            )
            cursor_receipt = self.client.call("SetMediaInputCursor", {
                "inputName": source_name,
                "mediaCursor": capped_cursor,
            })
            if not cursor_receipt.accepted:
                return cursor_receipt

        return ObsReceipt(True, f"media playing -> {source_name}")

    def load_and_play_audio(
        self,
        source_name: str,
        file_path: str,
        *,
        volume_db: float = 0.0,
        cursor_ms: int = 0,
        duration_ms: int = 0,
        looping: bool = False,
        sleep_fn: Callable[[float], None] | None = None,
        timeout_s: float = _SWITCH_PLAY_TIMEOUT,
        poll_interval_s: float = _PREWARM_POLL_INTERVAL,
    ) -> ObsReceipt:
        """在独立音频源加载并播放音频，必要时等待 PLAYING 后对齐游标。"""
        return self._load_media_and_seek(
            source_name,
            file_path,
            muted=False,
            volume_db=volume_db,
            cursor_ms=cursor_ms,
            duration_ms=duration_ms,
            looping=looping,
            sleep_fn=sleep_fn,
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
        )

    def load_video_and_seek(
        self,
        slot_or_source: int | str,
        file_path: str,
        *,
        cursor_ms: int = 0,
        duration_ms: int = 0,
        looping: bool = False,
        sleep_fn: Callable[[float], None] | None = None,
        timeout_s: float = _SWITCH_PLAY_TIMEOUT,
        poll_interval_s: float = _PREWARM_POLL_INTERVAL,
    ) -> ObsReceipt:
        """在视频槽加载视频并对齐游标，同时强制保持静音（-60.0 dB + mute）。"""
        if isinstance(slot_or_source, int) and not isinstance(slot_or_source, bool):
            if not (0 <= slot_or_source < len(self.slots)):
                raise ValueError(f"invalid video slot: {slot_or_source}")
            source_name = self.slots[slot_or_source]
        else:
            source_name = str(slot_or_source)

        receipt = self._load_media_and_seek(
            source_name,
            file_path,
            muted=True,
            volume_db=-60.0,
            cursor_ms=cursor_ms,
            duration_ms=duration_ms,
            looping=looping,
            sleep_fn=sleep_fn,
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
        )
        if receipt.accepted and source_name in self.slots:
            self.loaded[self.slots.index(source_name)] = file_path
        if receipt.accepted:
            self.ensure_slot_fit_canvas(source_name)
        return receipt

    def set_audio_volume(
        self,
        source_name: str,
        volume_db: float,
        *,
        fade_ms: int = 0,
        steps: int = _FADE_STEPS,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> ObsReceipt:
        """设置音频源音量（dB），fade_ms > 0 时分步插值平滑过渡。"""
        target_db = float(volume_db)
        if fade_ms <= 0:
            return self.client.call("SetInputVolume", {
                "inputName": source_name,
                "inputVolumeDb": target_db,
            })

        sleep = sleep_fn if sleep_fn is not None else time.sleep
        start_db = target_db
        try:
            status = self.client.query_uncached("GetInputVolume", {"inputName": source_name})
            actual_db = status.get("inputVolumeDb")
            if isinstance(actual_db, (int, float)) and not isinstance(actual_db, bool):
                start_db = float(actual_db)
        except (ObsUnavailable, OSError, RuntimeError, AttributeError):
            start_db = target_db

        step_count = max(1, int(steps))
        step_sleep_s = (fade_ms / 1000.0) / step_count
        for i in range(1, step_count + 1):
            if i == step_count:
                step_db = target_db
            else:
                t = i / step_count
                step_db = round(start_db + (target_db - start_db) * t, 2)
            receipt = self.client.call("SetInputVolume", {
                "inputName": source_name,
                "inputVolumeDb": step_db,
            })
            if not receipt.accepted:
                return receipt
            if i < step_count:
                sleep(step_sleep_s)

        return ObsReceipt(True, f"set_audio_volume: {source_name} -> {target_db}dB")

    def mute_audio_source(self, source_name: str, muted: bool) -> ObsReceipt:
        """静音或取消静音指定音频源。"""
        return self.client.call("SetInputMute", {
            "inputName": source_name,
            "inputMuted": bool(muted),
        })

    def switch_to_scene(self, scene: str) -> ObsReceipt:
        return self.client.call("SetCurrentProgramScene", {"sceneName": scene})

    def set_vip_nickname(self, nickname: str,
                         source: str | None = None) -> ObsReceipt:
        """VIP 入场：通过 OBS 文本输入源设置屏幕上的昵称。

        对文本源而言，``SetInputSettings.inputSettings.text`` 是
        自洽的字段（obsws-python 原样透传载荷）。
        """
        target = source or self.vip_text_source
        return self.client.call("SetInputSettings", {
            "inputName": target,
            "inputSettings": {"text": nickname},
        })

    def set_product_info_text(self, text: str,
                              source: str | None = None) -> ObsReceipt:
        """产品信息图层：与 VIP 昵称共用真实 SetInputSettings 文本载荷。"""
        target = source or PRODUCT_INFO_TEXT_SOURCE
        return self.client.call("SetInputSettings", {
            "inputName": target,
            "inputSettings": {"text": text},
        })


def set_product_info_text(text: str, source: str | None = None) -> ObsReceipt:
    """供 B 事件路径使用的轻量入口；不保留进程内状态。"""
    return ObsDirector().set_product_info_text(text, source)
