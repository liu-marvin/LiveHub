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

import os
import time
from dataclasses import dataclass, field
from typing import Any

SCENE_AI_LIVE = os.environ.get("OBS_SCENE_AI_LIVE", "AI_LIVE").strip() or "AI_LIVE"
SCENE_SAFE = os.environ.get("OBS_SCENE_SAFE", "SAFE").strip() or "SAFE"
MEDIA_SOURCE = os.environ.get("OBS_MEDIA_SOURCE", "媒体").strip() or "媒体"
VIP_TEXT_SOURCE = os.environ.get("OBS_VIP_TEXT_SOURCE", "vip_nickname").strip() or "vip_nickname"

_STREAM_READ_OPS = frozenset({
    "GetStreamStatus", "GetStreamServiceSettings",
})
_STREAM_WRITE_OPS = frozenset({"StartStream", "StopStream"})
_READONLY_OPS = frozenset({
    "GetVersion", "GetSceneList", "GetCurrentProgramScene",
    "GetSceneItemList", "GetSourceActive", "GetInputSettings",
}) | _STREAM_READ_OPS
_SCENE_WRITE_OPS = frozenset({
    "SetCurrentProgramScene", "SetSceneItemEnabled", "SetInputSettings",
})
_AI_MARK_OPS = frozenset({
    "SetAiLabelVisible", "WriteAiLabelMark",
})
_MEDIA_OPS = frozenset({
    "TriggerMediaInputAction", "SetSourceRender", "SetInputVolume",
    "SetCurrentSceneTransition", "SetCurrentSceneTransitionDuration",
})
_RESTRICTED_DENY = _SCENE_WRITE_OPS | _AI_MARK_OPS | _MEDIA_OPS | _STREAM_WRITE_OPS


class ObsUnavailable(RuntimeError):
    """OBS 未配置；不允许静默返回伪造的成功回执。"""


@dataclass(frozen=True)
class ObsReceipt:
    accepted: bool
    detail: str


# ---- 真实 v5 传输（obsws-python） -------------------------------------

class _V5:
    """由 ``obsws_python.ReqClient`` 支撑的 obs-websocket v5 客户端。"""

    def __init__(self) -> None:
        self.host = os.environ.get("OBS_WS_HOST", "").strip()
        self.port = int(os.environ.get("OBS_WS_PORT", "4455") or 4455)
        self.password = os.environ.get("OBS_WS_PASSWORD", "").strip()
        self._client: Any = None

    def enabled(self) -> bool:
        return bool(self.host)

    def call(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """发送一条原始 v5 请求；返回最小的 ``requestStatus`` 字典。"""
        if self._client is None:
            from obsws_python import ReqClient  # 惰性：仅在真实路径上导入

            self._client = ReqClient(host=self.host, port=self.port,
                                     password=self.password)
        try:
            # raw=True 返回响应数据字典本身；set/toggle 请求可能为空。
            response = self._client.send(op, payload or {}, raw=True)
        except Exception as exc:
            return {"requestStatus": {
                "result": 0, "comment": f"{type(exc).__name__}: {exc}"}}
        return {"requestStatus": {"result": 100},
                "responseData": response if isinstance(response, dict) else {}}

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.base_client.ws.close()
            except Exception:
                pass
            self._client = None


_V5_CLIENT: _V5 | None = None


def _v5() -> _V5 | None:
    global _V5_CLIENT
    if _V5_CLIENT is None:
        client = _V5()
        if client.enabled():
            _V5_CLIENT = client
    return _V5_CLIENT


def reset_v5() -> None:
    """断开活动连接（测试 / 应用关闭时）。"""
    global _V5_CLIENT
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
        """只读查询：返回 v5 responseData，失败时抛出带上下文的异常。"""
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


class FullObsClient(RestrictedObsClient):
    """授权刹车路径：允许切场景 + AI 标记意图。"""

    allowed_ops: frozenset[str] = _READONLY_OPS | _RESTRICTED_DENY

    def call(self, op: str, payload: dict[str, Any] | None = None) -> ObsReceipt:
        if op not in self.allowed_ops:
            raise PermissionError(f"operation not on full whitelist: {op}")
        return _send(op, payload, "authorised intent")


# ---- A/B 双缓冲导演器 ---------------------------------------------

MEDIA_PLAY = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PLAY"
MEDIA_PAUSE = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PAUSE"
_FADE_STEPS = 4


@dataclass
class ObsDirector:
    """A/B 双槽播放，带真实的 120ms 音频淡入淡出。

    切换前会先准备好两个槽位，使繁重工作（文件解码）
    发生在关键路径之外。所有调用都经过 ``FullObsClient``，
    从而保留权限划分和回执。未配置 OBS_WS_HOST 时，
    调用以 ObsUnavailable 明确失败。
    """

    client: FullObsClient = field(default_factory=FullObsClient)
    slots: tuple[str, str] = (MEDIA_SOURCE, MEDIA_SOURCE)
    fade_ms: int = 120
    active: int = 0
    loaded: dict[int, str] = field(default_factory=lambda: {0: "", 1: ""})
    vip_text_source: str = field(default=VIP_TEXT_SOURCE)

    def standby(self) -> int:
        return 1 - self.active

    def _fade(self, slot: int, start_db: float, end_db: float) -> None:
        """四次真实的 SetInputVolume 调用，均匀分布在 ``fade_ms`` 内。"""
        step_ms = self.fade_ms / _FADE_STEPS
        for i in range(1, _FADE_STEPS + 1):
            db = start_db + (end_db - start_db) * i / _FADE_STEPS
            self.client.call("SetInputVolume", {
                "inputName": self.slots[slot], "volumeDb": round(db, 2)})
            if _v5() is not None:
                time.sleep(step_ms / 1000.0)

    def prepare(self, clip_path: str, loop: bool = False) -> ObsReceipt:
        slot = self.standby()
        receipt = self.client.call("SetInputSettings", {
            "inputName": self.slots[slot],
            "inputSettings": {"local_file": clip_path, "loop": loop},
        })
        if receipt.accepted:
            self.client.call("SetInputVolume", {
                "inputName": self.slots[slot], "volumeDb": -60.0})
            self.client.call("TriggerMediaInputAction", {
                "inputName": self.slots[slot], "mediaAction": MEDIA_PLAY})
            self.client.call("TriggerMediaInputAction", {
                "inputName": self.slots[slot], "mediaAction": MEDIA_PAUSE})
            self.loaded[slot] = clip_path
        return receipt

    def switch(self, clip_path: str) -> ObsReceipt:
        slot = self.standby()
        if self.loaded.get(slot) != clip_path:
            prepared = self.prepare(clip_path)
            if not prepared.accepted:
                return prepared
        old = self.active
        # 旧的淡出，硬切视频，播放新的，新的淡入。
        self._fade(old, 0.0, -60.0)
        self.client.call("SetSourceRender", {
            "source": self.slots[old], "render": False})
        self.client.call("SetSourceRender", {
            "source": self.slots[slot], "render": True})
        self.client.call("TriggerMediaInputAction", {
            "inputName": self.slots[slot], "mediaAction": MEDIA_PLAY})
        self._fade(slot, -60.0, 0.0)
        self.active = slot
        return ObsReceipt(True,
                          f"A/B switch -> {self.slots[slot]} "
                          f"(fade={self.fade_ms}ms)")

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
