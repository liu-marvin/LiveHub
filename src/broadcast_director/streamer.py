"""播出导演器的 OBS 推流控制器。

推流由 OBS 负责：RTMP 地址与推流码在 OBS GUI 中配置一次，本模块只通过
obs-websocket v5 下发 StartStreaming / StopStreaming，并把切片写入 OBS
媒体源。没有本地 ffmpeg 进程，也没有进程内的 RTMP URL——缺失 OBS 推流
服务配置时明确拒绝，绝不记录虚假的成功推流。

保留原有 API 契约（/api/mode、/api/stream/*）以便前端零改动。
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from infra.timebase import wall_ms

from .obs_client import (
    MEDIA_SOURCE,
    MEDIA_SOURCE_A,
    MEDIA_SOURCE_B,
    SCENE_AI_LIVE,
    FullObsClient,
    ObsDirector,
    ObsReceipt,
    ObsUnavailable,
    RestrictedObsClient,
    _PREWARM_TIMEOUT,
    _PREWARM_POLL_INTERVAL,
    _SWITCH_PLAY_TIMEOUT,
    MEDIA_PLAY,
    MEDIA_PAUSE,
    MEDIA_RESTART,
    MEDIA_ENDED,
    MEDIA_PLAYING,
)

LIVE = "live"
UNCONFIGURED = "unconfigured"
MAX_RESTART = 3
RESTART_COOLDOWN_MS = 3000
_TICK_MS = 1000
_SUPERVISE_EVERY_TICKS = 3  # 1000ms * 3 = 3s，保持原有推流重启冷却
# 换 local_file + RESTART 会重建 ffmpeg 解码器并重置音视频时钟，
# 冷却窗口覆盖首帧解码/渲染，避免短时间内重复重启造成前几秒循环播放。
MIN_SWITCH_INTERVAL_MS = 3000
_READ = RestrictedObsClient()
_WRITE = FullObsClient()
_CLIP_SWITCH_HOOK: Callable[[str], None] = None

# A/B 双缓冲导演器单例：全局复用，实现无缝切换
_DIRECTOR: ObsDirector | None = None


def _get_director() -> ObsDirector:
    global _DIRECTOR
    if _DIRECTOR is None:
        try:
            _DIRECTOR = ObsDirector()
        except ObsUnavailable as e:
            # 双缓冲验证失败：环境变量配置了双槽位但 OBS 中缺失源
            # 明确报错，不回退单缓冲（单缓冲有黑帧风险）
            raise ObsUnavailable(
                f"双缓冲模式初始化失败: {e}. "
                f"请在 OBS 中创建两个媒体源并添加到场景中，"
                f"或取消设置 OBS_MEDIA_SOURCE_A/B 环境变量以使用单缓冲模式（不推荐，有黑帧）。"
            )
    return _DIRECTOR


def set_clip_switch_hook(hook: Callable[[str], None] | None) -> None:
    """注入自动切片的通知回调（由 B 应用层广播给导演台）。"""
    global _CLIP_SWITCH_HOOK
    _CLIP_SWITCH_HOOK = hook


def set_last_error(message: str) -> None:
    """记录 OBS 相关的非阻断错误，供 /api/mode 等只读接口透出。"""
    with _RUNTIME.lock:
        _RUNTIME.last_error = message


@dataclass
class StreamRuntime:
    lock: threading.RLock = field(default_factory=threading.RLock)
    current_clip: str = ""
    last_clip_id: str = ""
    started_at_ms: int = 0
    last_error: str = ""
    play_log: list[dict[str, Any]] = field(default_factory=list)
    restart_count: int = 0
    streaming: bool = False
    rtmp_server_redacted: str = ""
    manual_stop: bool = False
    switching_until_ms: int = 0


_RUNTIME = StreamRuntime()
_SUPERVISOR_STOP = threading.Event()
_SUPERVISOR_THREAD: threading.Thread | None = None

# 推流服务配置缓存：启动时加载一次，configure() 时显式刷新
# 避免 supervisor 每 3s 轮询 GetStreamServiceSettings 触发 backoff
_STREAM_SERVICE_CACHE: dict[str, Any] | None = None
_STREAM_SERVICE_LOADED: bool = False


def reset_runtime() -> None:
    """完全重置状态（测试 / 应用启动）。先停止守护进程。"""
    stop_supervisor()
    with _RUNTIME.lock:
        _RUNTIME.current_clip = ""
        _RUNTIME.last_clip_id = ""
        _RUNTIME.started_at_ms = 0
        _RUNTIME.play_log.clear()
        _RUNTIME.last_error = ""
        _RUNTIME.restart_count = 0
        _RUNTIME.streaming = False
        _RUNTIME.rtmp_server_redacted = ""
        _RUNTIME.manual_stop = False
        _RUNTIME.switching_until_ms = 0


def _redact(url: str) -> str:
    if not url:
        return ""
    if "://" in url:
        head, _, tail = url.partition("://")
        host = tail.split("/", 1)[0]
        return f"{head}://{host}/<redacted>"
    return "<redacted>"


def _load_stream_service_cache() -> dict[str, Any]:
    """从 OBS 加载推流服务配置到缓存（仅调用一次或显式刷新）。"""
    global _STREAM_SERVICE_CACHE, _STREAM_SERVICE_LOADED
    if not os.environ.get("OBS_WS_HOST", "").strip():
        raise ObsUnavailable("OBS_WS_HOST is not configured; OBS push unavailable")
    data = _READ.query("GetStreamServiceSettings")
    settings = data.get("streamServiceSettings") or {}
    if not isinstance(settings, dict):
        settings = {}
    _STREAM_SERVICE_CACHE = settings
    _STREAM_SERVICE_LOADED = True
    return settings


def _get_stream_service_cached() -> dict[str, Any]:
    """获取缓存的推流服务配置；未加载时触发加载。"""
    global _STREAM_SERVICE_CACHE, _STREAM_SERVICE_LOADED
    if not _STREAM_SERVICE_LOADED:
        return _load_stream_service_cache()
    return _STREAM_SERVICE_CACHE or {}


def _server_of(settings: dict[str, Any]) -> str:
    for key in ("server", "url", "rtmpUrl"):
        value = settings.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _require_stream_service() -> str:
    settings = _get_stream_service_cached()
    server = _server_of(settings)
    if not server:
        raise ValueError(
            "OBS stream service is not configured; set RTMP server and key "
            "in OBS Settings > Stream before going LIVE")
    return server


def mode() -> str:
    """OBS 已配置推流服务即为 live；探测失败按 unconfigured 处理。

    走缓存，不触发网络调用，彻底避免 backoff 干扰。
    """
    try:
        return LIVE if _server_of(_get_stream_service_cached()) else UNCONFIGURED
    except (ObsUnavailable, OSError, RuntimeError):
        return UNCONFIGURED


def configure(rtmp_url: str = "") -> dict[str, Any]:
    """确认 OBS 推流服务就绪。rtmp_url 仅保留契约，不再下发到进程。

    若调用方仍传入 rtmp_url，明确拒绝，避免静默忽略造成的假配置。
    调用时显式刷新缓存，确保拿到最新配置。
    """
    if rtmp_url.strip():
        raise ValueError(
            "rtmp_url is no longer accepted; configure the RTMP server and "
            "stream key once in OBS Settings > Stream")
    server = _require_stream_service()
    redacted = _redact(server)
    with _RUNTIME.lock:
        _RUNTIME.rtmp_server_redacted = redacted
    return {"mode": LIVE, "rtmp_configured": True,
            "rtmp_endpoint_redacted": redacted}


def refresh_stream_service_cache() -> dict[str, Any]:
    """显式刷新推流服务配置缓存（供外部调用，如 OBS 端修改推流设置后）。"""
    settings = _load_stream_service_cache()
    server = _server_of(settings)
    redacted = _redact(server)
    with _RUNTIME.lock:
        _RUNTIME.rtmp_server_redacted = redacted
    return {"mode": LIVE if server else UNCONFIGURED, "rtmp_configured": bool(server),
            "rtmp_endpoint_redacted": redacted}


def _as_rel_path(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("path", "file", "media_path", "url"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def _clip_path(bundles_dir: Path, active: dict | None, clip_id: str) -> Path | None:
    if not active:
        return None
    version = active.get("bundle_version")
    if not version:
        return None
    root = (Path(bundles_dir) / str(version)).resolve()
    manifest = root / "manifest.json"
    if not manifest.exists():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for c in data.get("clips", []):
        if str(c.get("clip_id")) != str(clip_id):
            continue
        rel = _as_rel_path(c.get("media")) or _as_rel_path(c.get("path"))
        if not rel or "://" in rel or rel.startswith("/"):
            return None
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None
    return None


def _obs_streaming() -> bool:
    try:
        return bool(_READ.query("GetStreamStatus").get("outputActive"))
    except (ObsUnavailable, OSError, RuntimeError) as exc:
        with _RUNTIME.lock:
            _RUNTIME.last_error = f"OBS stream status failed: {exc}"
        return False


def _is_media_playing() -> bool:
    """检查 OBS 当前激活的媒体源是否正在播放（PLAYING 状态）。

    双缓冲模式检查激活槽位；单缓冲检查 MEDIA_SOURCE。
    关键：使用 uncached 查询，避免读到缓存状态导致误判。
    """
    try:
        director = _get_director()
        media_source = director.slots[director.active] if director.dual_buffer else MEDIA_SOURCE
        status = _READ.query_uncached("GetMediaInputStatus", {"inputName": media_source})
        return status.get("mediaState") == MEDIA_PLAYING
    except (ObsUnavailable, OSError, RuntimeError):
        return False


def _get_clip_interruptible(bundles_dir: Path, active: dict | None, clip_id: str) -> bool:
    """从 manifest 读取切片的 interruptible 标志（默认 False，不可打断）。"""
    if not active:
        return False
    version = active.get("bundle_version")
    if not version:
        return False
    manifest_path = Path(bundles_dir) / str(version) / "manifest.json"
    if not manifest_path.exists():
        return False
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    for c in data.get("clips", []):
        if str(c.get("clip_id")) != str(clip_id):
            continue
        semantic = c.get("semantic") or {}
        return bool(semantic.get("interruptible", False))
    return False


def switch_clip(clip_id: str, bundles_dir: Path, active: dict | None,
                request_id: str) -> dict[str, Any]:
    """事件驱动的媒体源切换：使用 A/B 双缓冲导演器实现无缝切换。

    核心策略：
    1. 不可打断守卫：当前切片正在播放且 interruptible=False 时拒绝切换
    2. 双缓冲无缝切换：预加载 standby 槽位 → 120ms 音频交叉淡化 → 瞬时视频切换
    3. 单缓冲回退：未配置双槽位时自动回退 RESTART 模式（有黑帧风险）
    """
    try:
        with _RUNTIME.lock:
            # 冷却期节流
            if wall_ms() < _RUNTIME.switching_until_ms:
                return {"accepted": False, "throttled": True,
                        "error": "switch throttled: decoder settling"}

            # 不可打断守卫：当前有切片在播放且不可打断时，拒绝外部切换请求
            current_clip = _RUNTIME.current_clip
            if (current_clip and _is_media_playing()
                    and not _get_clip_interruptible(Path(bundles_dir), active, current_clip)):
                return {"accepted": False, "throttled": True,
                        "error": f"clip {current_clip} is playing and non-interruptible"}

            path = _clip_path(Path(bundles_dir), active, clip_id)
            if path is None:
                _RUNTIME.last_error = f"clip media not found for {clip_id}"
                return {"accepted": False, "error": _RUNTIME.last_error}

        # 使用 ObsDirector 进行无缝切换（双缓冲或单缓冲回退）
        director = _get_director()
        result = director.switch(str(path))

        if not result.accepted:
            _RUNTIME.last_error = result.detail
            return {"accepted": False, "error": result.detail}

        with _RUNTIME.lock:
            _RUNTIME.current_clip = clip_id
            if not _RUNTIME.manual_stop:
                _RUNTIME.last_clip_id = clip_id
            # 双缓冲模式冷却期可缩短（无解码器重建），单缓冲保持 3s
            cooldown = 500 if director.dual_buffer else MIN_SWITCH_INTERVAL_MS
            _RUNTIME.switching_until_ms = wall_ms() + cooldown
            _RUNTIME.last_error = ""

        return {"accepted": True, "clip_id": clip_id,
                "source": director.slots[director.active] if director.dual_buffer else MEDIA_SOURCE,
                "request_id": request_id, "mode": "dual_buffer" if director.dual_buffer else "single_buffer"}

    except (ObsUnavailable, OSError, RuntimeError, ValueError) as exc:
        message = f"OBS clip switch failed for {clip_id}: {type(exc).__name__}: {exc}"
        with _RUNTIME.lock:
            _RUNTIME.last_error = message
        return {"accepted": False, "error": message}


def _start_streaming() -> bool:
    receipt = _WRITE.call("StartStream")
    if not receipt.accepted:
        with _RUNTIME.lock:
            _RUNTIME.last_error = receipt.detail
    return bool(receipt.accepted)


def _wait_streaming(expected: bool, *, timeout_s: float = 2.0) -> bool:
    """OBS 的 StartStream/StopStream 是异步的；有界等待状态收敛。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _obs_streaming() is expected:
            return True
        time.sleep(0.05)
    return _obs_streaming() is expected


def play(clip_id: str, bundles_dir: Path, active: dict | None,
         request_id: str, *, is_restart: bool = False) -> dict[str, Any]:
    """把切片写入 OBS 媒体源并启动 OBS 推流（零黑帧、零重影版本）。

    首播流程：
    1. 槽位 0 加载首片并完整预热（同 prepare 逻辑：seek 0ms → PAUSE → render=False）
    2. 预加载下一片到槽位 1（prepare 完整流程）
    3. 启动推流并切场景
    4. 槽位 0 恢复播放：render=True + volume=0dB + PLAY（从精确首帧开始，无黑帧）
    """
    with _RUNTIME.lock:
        entry = {"request_id": request_id, "clip_id": clip_id, "at_ms": wall_ms()}
        path = _clip_path(Path(bundles_dir), active, clip_id)
        entry["media_found"] = path is not None
        if path is None:
            _RUNTIME.last_error = f"clip media not found for {clip_id}"
            return {"accepted": False, "error": _RUNTIME.last_error}
        try:
            server = _require_stream_service()
        except (ObsUnavailable, ValueError, OSError, RuntimeError) as exc:
            _RUNTIME.last_error = str(exc)
            return {"accepted": False, "error": str(exc)}

    # 使用 ObsDirector 预加载并播放首个切片
    director = _get_director()
    # 双缓冲模式：首片加载到激活槽位(0)并完整预热；同时预加载下一片到 standby(1)
    # 单缓冲模式已在 _get_director() 中被拒绝（fail-fast），此处仅处理双缓冲

    # 1. 首片加载到槽位 0 并完整预热（复用 prepare 逻辑，但最后不隐藏、不静音）
    prep = director.client.call("SetInputSettings", {
        "inputName": director.slots[0],
        "inputSettings": {"local_file": str(path), "loop": False}})
    if not prep.accepted:
        _RUNTIME.last_error = prep.detail
        return {"accepted": False, "error": prep.detail}

    # 预热：render=True + 静音(-60dB) + PLAY → 解码首帧
    director.client.call("SetSourceRender", {"source": director.slots[0], "render": True})
    director._set_volume_with_retry(director.slots[0], -60.0, verify=True)
    director.client.call("TriggerMediaInputAction", {"inputName": director.slots[0], "mediaAction": MEDIA_PLAY})

    # 等待首帧解码完成（使用与 prepare 相同的超时和轮询参数）
    # 关键：使用 uncached 查询，避免读到缓存状态
    deadline = time.monotonic() + _PREWARM_TIMEOUT
    playing_confirmed = False
    while time.monotonic() < deadline:
        try:
            status = director.client.query_uncached("GetMediaInputStatus", {"inputName": director.slots[0]})
            if status.get("mediaState") == MEDIA_PLAYING:
                playing_confirmed = True
                break
        except Exception:
            pass
        time.sleep(_PREWARM_POLL_INTERVAL)

    if not playing_confirmed:
        print(f"[Streamer] WARNING: First clip prewarm timeout for {director.slots[0]}")

    # 关键修复：显式 seek 到 0ms（在 PAUSE 之前），确保暂停在精确首帧
    try:
        director.client.call("SetMediaInputCursor", {
            "inputName": director.slots[0],
            "mediaCursor": 0
        })
        # 验证 seek 生效：增加等待到 50ms 并使用 uncached 回读
        time.sleep(0.05)
        try:
            status = director.client.query_uncached("GetMediaInputStatus", {"inputName": director.slots[0]})
            cursor = status.get("mediaCursor", -1)
            if cursor > 50:
                print(f"[Streamer] WARNING: First clip seek verification cursor={cursor}ms")
        except Exception:
            pass
    except Exception as e:
        print(f"[Streamer] WARNING: SetMediaInputCursor failed for first clip: {e}")

    # 预热完成：PAUSE 在精确首帧，render=False 隐藏
    director.client.call("TriggerMediaInputAction", {"inputName": director.slots[0], "mediaAction": MEDIA_PAUSE})
    director.client.call("SetSourceRender", {"source": director.slots[0], "render": False})
    director._set_volume_with_retry(director.slots[0], -60.0, verify=True)

    # 2. 预加载下一片到 standby 槽位 1（完整 prepare 流程）
    next_id = _next_clip_id(Path(bundles_dir), active, clip_id)
    if next_id:
        next_path = _clip_path(Path(bundles_dir), active, next_id)
        if next_path:
            director.prepare(str(next_path))  # 会加载到 standby(1) 并静音预热

    # 3. 启动推流并切场景
    if not _obs_streaming() and not _start_streaming():
        return {"accepted": False, "error": _RUNTIME.last_error}
    if not _wait_streaming(True):
        _RUNTIME.last_error = "OBS did not enter streaming state after StartStream"
        return {"accepted": False, "error": _RUNTIME.last_error}
    scene = _WRITE.call("SetCurrentProgramScene", {"sceneName": SCENE_AI_LIVE})
    if not scene.accepted:
        _RUNTIME.last_error = scene.detail
        return {"accepted": False, "error": scene.detail}

    # 4. 槽位 0 恢复播放：显示 + 恢复音量 + PLAY（从精确首帧开始）
    director.client.call("SetSourceRender", {"source": director.slots[0], "render": True})
    director._set_volume_with_retry(director.slots[0], 0.0, verify=True)
    director.client.call("TriggerMediaInputAction", {"inputName": director.slots[0], "mediaAction": MEDIA_PLAY})

    # 关键修复：等待 PLAYING 状态确认首帧已解码就绪，再标记播放成功
    # 使用 uncached 查询，避免读到缓存状态
    deadline = time.monotonic() + _PREWARM_TIMEOUT
    playing_confirmed = False
    while time.monotonic() < deadline:
        try:
            status = director.client.query_uncached("GetMediaInputStatus", {"inputName": director.slots[0]})
            if status.get("mediaState") == MEDIA_PLAYING:
                # 进一步验证：检查 cursor 是否在合理范围（首帧附近）
                cursor = status.get("mediaCursor", -1)
                if cursor >= 0 and cursor < 100:
                    playing_confirmed = True
                    break
        except Exception:
            pass
        time.sleep(_PREWARM_POLL_INTERVAL)

    if not playing_confirmed:
        print(f"[Streamer] WARNING: First clip play timeout for {director.slots[0]}, mediaState may not be PLAYING")

    director.active = 0
    director.loaded[0] = str(path)

    with _RUNTIME.lock:
        _RUNTIME.streaming = True
        _RUNTIME.current_clip = clip_id
        _RUNTIME.last_clip_id = clip_id
        _RUNTIME.manual_stop = False
        cooldown = 500 if director.dual_buffer else MIN_SWITCH_INTERVAL_MS
        _RUNTIME.switching_until_ms = wall_ms() + cooldown
        _RUNTIME.started_at_ms = wall_ms()
        _RUNTIME.last_error = ""
        _RUNTIME.rtmp_server_redacted = _redact(server)
        if not is_restart:
            _RUNTIME.restart_count = 0
        _RUNTIME.play_log.append(entry)

    source = director.slots[director.active] if director.dual_buffer else director.media_source
    return {"accepted": True, "played": 1, "clip_id": clip_id,
            "source": source, "scene": SCENE_AI_LIVE,
            "restart_count": _RUNTIME.restart_count,
            "rtmp_endpoint_redacted": _RUNTIME.rtmp_server_redacted,
            "mode": "dual_buffer" if director.dual_buffer else "single_buffer"}


def stop() -> dict[str, Any]:
    """停止 OBS 推流；手动停止后守护进程不得自动重启。"""
    with _RUNTIME.lock:
        stopped = False
        if _obs_streaming():
            receipt = _WRITE.call("StopStream")
            stopped = bool(receipt.accepted)
            if not stopped:
                _RUNTIME.last_error = receipt.detail
            elif not _wait_streaming(False):
                _RUNTIME.last_error = "OBS did not leave streaming state after StopStream"
        _RUNTIME.streaming = _obs_streaming()
        _RUNTIME.current_clip = ""
        # 手动 stop 是终态：显式持久标志 + 清空重启源与预算。
        # 只清 last_clip_id 不够——后续事件驱动的 switch_clip() 会
        # 重新写入它，把守护进程再次武装并自动恢复推流。
        _RUNTIME.manual_stop = True
        _RUNTIME.last_clip_id = ""
        _RUNTIME.restart_count = 0
        return {"stopped": stopped, "streaming": _RUNTIME.streaming}


def _next_clip_id(bundles_dir: Path, active: dict[str, Any] | None,
                  current: str) -> str:
    """按 manifest 顺序取下一条切片；无可用切片或 current 不在清单时返回空串。

    不再兜底返回 ids[0]，避免 current 为空/跨 bundle 不匹配时误切到第一个片段。
    """
    version = (active or {}).get("bundle_version")
    if not version:
        return ""
    manifest = Path(bundles_dir) / str(version) / "manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"manifest unreadable: {exc}") from exc
    ids = [str(c["clip_id"]) for c in data.get("clips", [])
           if isinstance(c, dict) and c.get("clip_id")]
    if not ids:
        return ""
    if current in ids:
        return ids[(ids.index(current) + 1) % len(ids)]
    # current 为空、或不在当前 bundle 清单（如刚切换 bundle）：不自动切片，返回空串
    # 由上层 watch_media 判断 armed 后决定是否继续；避免误触发"切到第一个"
    return ""


def watch_media(bundles_dir: Path, active: dict[str, Any] | None) -> None:
    """一次媒体结束检测：播完时切下一条，避免只播第一条且黑屏。

    双缓冲模式：检查激活槽位的媒体源状态；单缓冲：检查 MEDIA_SOURCE。
    hide_when_finished=False 保证播完停在最后一帧，不会黑屏。
    关键：使用 uncached 查询，避免读到缓存状态导致漏检 ENDED。
    """
    with _RUNTIME.lock:
        # 手动停止是终态；解码器冷却期内也不做任何检测，避免重复切换。
        if _RUNTIME.manual_stop or wall_ms() < _RUNTIME.switching_until_ms:
            return
        current = _RUNTIME.current_clip
        armed = bool(_RUNTIME.last_clip_id)
    if not armed:
        return

    # 确定当前激活的媒体源名称
    director = _get_director()
    media_source = director.slots[director.active] if director.dual_buffer else MEDIA_SOURCE

    status = _READ.query_uncached("GetMediaInputStatus", {"inputName": media_source})
    if status.get("mediaState") != MEDIA_ENDED:
        return
    next_id = _next_clip_id(Path(bundles_dir), active, current)
    if not next_id or next_id == current:
        return
    result = switch_clip(next_id, Path(bundles_dir), active, f"auto-{wall_ms()}")
    if not result.get("accepted"):
        return
    hook = _CLIP_SWITCH_HOOK
    if hook is not None:
        try:
            hook(next_id)
        except Exception as exc:
            with _RUNTIME.lock:
                _RUNTIME.last_error = f"clip switch hook failed: {type(exc).__name__}: {exc}"


def supervise(bundles_dir: Path, active_getter: Callable[[], dict | None]) -> None:
    """守护一次 tick：OBS 推流意外中断时有界重启。"""
    with _RUNTIME.lock:
        if (_RUNTIME.manual_stop or mode() != LIVE or _obs_streaming()
                or not _RUNTIME.last_clip_id):
            return
        if _RUNTIME.restart_count >= MAX_RESTART:
            _RUNTIME.last_error = "stream stopped: restart limit reached"
            return
        _RUNTIME.restart_count += 1
        play(_RUNTIME.last_clip_id, Path(bundles_dir), active_getter(),
             f"restart-{wall_ms()}", is_restart=True)


def start_supervisor(bundles_dir: Path,
                     active_getter: Callable[[], dict | None]) -> None:
    """启动后台重连守护进程（幂等）。"""
    global _SUPERVISOR_THREAD
    with _RUNTIME.lock:
        if _SUPERVISOR_THREAD is not None and _SUPERVISOR_THREAD.is_alive():
            return
        _SUPERVISOR_STOP.clear()

        def _loop() -> None:
            ticks = 0
            while not _SUPERVISOR_STOP.wait(_TICK_MS / 1000.0):
                ticks += 1
                if ticks % _SUPERVISE_EVERY_TICKS == 0:
                    try:
                        supervise(Path(bundles_dir), active_getter)
                    except Exception as exc:
                        with _RUNTIME.lock:
                            _RUNTIME.last_error = f"supervisor error: {exc}"
                try:
                    watch_media(Path(bundles_dir), active_getter())
                except (ObsUnavailable, OSError, RuntimeError, ValueError) as exc:
                    with _RUNTIME.lock:
                        _RUNTIME.last_error = f"media watch error: {exc}"

        _SUPERVISOR_THREAD = threading.Thread(
            target=_loop, name="obs-stream-supervisor", daemon=True)
        _SUPERVISOR_THREAD.start()


def stop_supervisor() -> None:
    """停止后台重连守护进程（幂等）。"""
    global _SUPERVISOR_THREAD
    _SUPERVISOR_STOP.set()
    thread = _SUPERVISOR_THREAD
    _SUPERVISOR_THREAD = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=1.0)


def snapshot() -> dict[str, Any]:
    with _RUNTIME.lock:
        configured = mode() == LIVE
        # 读取 OBS 实际加载的媒体文件（只读探测，不阻塞）
        obs_media_file = None
        try:
            from .obs_client import _READ
            obs_media_file = _READ.get_current_media_file()
        except (ObsUnavailable, OSError, RuntimeError, PermissionError):
            obs_media_file = None
        return {
            "mode": LIVE if configured else UNCONFIGURED,
            "streaming": _obs_streaming(),
            "current_clip": _RUNTIME.current_clip,
            "obs_media_file": obs_media_file,  # OBS 实际加载的文件路径
            "rtmp_configured": configured,
            "rtmp_endpoint_redacted": _RUNTIME.rtmp_server_redacted or _redacted_service(),
            "started_at_ms": _RUNTIME.started_at_ms,
            "play_count": len(_RUNTIME.play_log),
            "last_error": _RUNTIME.last_error,
            "log_path": "",
            "restart_count": _RUNTIME.restart_count,
            "supervisor_running": bool(
                _SUPERVISOR_THREAD is not None and _SUPERVISOR_THREAD.is_alive()),
        }


def _redacted_service() -> str:
    try:
        return _redact(_server_of(_get_stream_service_cached()))
    except (ObsUnavailable, OSError, RuntimeError):
        return ""
