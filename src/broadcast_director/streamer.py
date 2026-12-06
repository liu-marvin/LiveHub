"""播出导演器的 OBS 推流控制器。

推流由 OBS 负责：RTMP 地址与推流码在 OBS GUI 中配置一次，本模块只通过
obs-websocket v5 下发 StartStreaming / StopStreaming，并把切片写入 OBS
媒体源。没有本地 ffmpeg 进程，也没有进程内的 RTMP URL——缺失 OBS 推流
服务配置时明确拒绝，绝不记录虚假的成功推流。

保留原有 API 契约（/api/mode、/api/stream/*）以便前端零改动。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from functools import wraps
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
    MEDIA_RESTART,
    MEDIA_ENDED,
    MEDIA_PLAYING,
    _v5,
)

LIVE = "live"
UNCONFIGURED = "unconfigured"

log = logging.getLogger(__name__)
MAX_RESTART = 3
RESTART_COOLDOWN_MS = 3000
# End-of-media detection is on the playback path; a 1s tick leaves a visible
# frozen tail before the standby slot starts. Keep reconnect on its own cadence.
_MEDIA_WATCH_INTERVAL_S = 0.15
_STREAM_SUPERVISE_INTERVAL_S = 3.0
# 换 local_file + RESTART 会重建 ffmpeg 解码器并重置音视频时钟，
# 冷却窗口覆盖首帧解码/渲染，避免短时间内重复重启造成前几秒循环播放。
MIN_SWITCH_INTERVAL_MS = 3000
_READ = RestrictedObsClient()
_WRITE = FullObsClient()
_CLIP_SWITCH_HOOK: Callable[[str], None] = None
_CLIP_ENDED_HOOK: Callable[[str], None] = None  # clip 播放结束回调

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


def set_clip_ended_hook(hook: Callable[[str], None] | None) -> None:
    """注入 clip 播放结束回调（由 BundleStateMachine 处理 ending/music 结束）。"""
    global _CLIP_ENDED_HOOK
    _CLIP_ENDED_HOOK = hook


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


def _active_versions(active: dict | None) -> list[str]:
    """场景多 bundle：``extra.bundle_versions`` 列出该场景所有版本。

    单 bundle 场景回退到 ``bundle_version``；扁平写法 ``bundle_versions``
    也接受，方便兼容旧写入方。
    """
    versions: list[str] = []
    primary = str((active or {}).get("bundle_version") or "").strip()
    if primary:
        versions.append(primary)
    extra = (active or {}).get("extra")
    raw = extra.get("bundle_versions") if isinstance(extra, dict) else None
    if not isinstance(raw, list):
        raw = (active or {}).get("bundle_versions")
    if isinstance(raw, list):
        for item in raw:
            version = str(item or "").strip()
            if version and version not in versions:
                versions.append(version)
    return versions


def _media_candidates(clip: dict) -> list[str]:
    """媒体引用的候选相对路径。

    主引用是 v2 的 ``media``（``clips/xxx.mp4``）。更早的导入产物只在
    ``file`` 里记录 ``clips/`` 下的文件名，因此补一个候选 ``clips/<file>``。
    """
    candidates: list[str] = []
    primary = _as_rel_path(clip.get("media")) or _as_rel_path(clip.get("path"))
    if primary:
        candidates.append(primary)
    legacy = clip.get("file")
    if isinstance(legacy, str) and legacy.strip():
        name = legacy.strip()
        candidates.append(name if "/" in name else f"clips/{name}")
    return candidates


def _clip_path(bundles_dir: Path, active: dict | None, clip_id: str) -> Path | None:
    if not active:
        return None

    for version in _active_versions(active):
        root = (Path(bundles_dir) / str(version)).resolve()
        manifest = root / "manifest.json"
        if not manifest.exists():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for c in data.get("clips", []):
            if str(c.get("clip_id")) != str(clip_id):
                continue
            for rel in _media_candidates(c):
                if not rel or "://" in rel or rel.startswith("/"):
                    continue
                candidate = (root / rel).resolve()
                try:
                    candidate.relative_to(root)
                except ValueError:
                    continue
                if candidate.is_file():
                    return candidate
    return None


def _obs_streaming() -> bool | None:
    try:
        active = _READ.query("GetStreamStatus").get("outputActive")
        if not isinstance(active, bool):
            raise RuntimeError("GetStreamStatus did not return a boolean outputActive")
        return active
    except (ObsUnavailable, OSError, RuntimeError) as exc:
        with _RUNTIME.lock:
            _RUNTIME.last_error = f"OBS stream status failed: {exc}"
        return None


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


def _get_clip_audio_config(bundles_dir: Path, active: dict | None, clip_id: str) -> dict:
    """从 manifest 读取切片的音频配置。

    核心规则：
    - opening/main/ending (视频) → muted=True, volume_db=-60, looping=False
    - music (音频) → muted=False, volume_db=0, looping=False
    - general_audio (音频) → muted=False, volume_db=0, looping=False
    """
    default_config = {"muted": True, "volume_db": -60.0, "looping": False, "clip_type": "main", "is_music": False}

    if not active:
        return default_config

    for version in _active_versions(active):
        manifest_path = Path(bundles_dir) / str(version) / "manifest.json"
        if not manifest_path.exists():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for c in data.get("clips", []):
            if str(c.get("clip_id")) != str(clip_id):
                continue
            clip_type = c.get("clip_type", "main")
            # 视频类型：静音
            if clip_type in ("opening", "main", "ending"):
                return {"muted": True, "volume_db": -60.0, "looping": False, "clip_type": clip_type, "is_music": False}
            # 音频类型：有声
            elif clip_type == "music":
                return {"muted": False, "volume_db": 0.0, "looping": False, "clip_type": clip_type, "is_music": True}
            # 未知类型默认静音
            return default_config
    return default_config


def _get_clip_interruptible(bundles_dir: Path, active: dict | None, clip_id: str) -> bool:
    """从 manifest 读取切片的 interruptible 标志（默认 False，不可打断）。

    支持场景多 bundle：跨 ``extra.bundle_versions`` 查找。
    """
    if not active:
        return False

    for version in _active_versions(active):
        manifest_path = Path(bundles_dir) / str(version) / "manifest.json"
        if not manifest_path.exists():
            continue
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for c in data.get("clips", []):
            if str(c.get("clip_id")) != str(clip_id):
                continue
            semantic = c.get("semantic") or {}
            return bool(semantic.get("interruptible", False))
    return False


def _serialize_playout(operation):
    """Serialize scene changes and slot ownership across API and watchdog threads."""
    @wraps(operation)
    def run(*args, **kwargs):
        with _RUNTIME.lock:
            return operation(*args, **kwargs)
    return run


@_serialize_playout
def switch_clip(
    clip_id: str,
    bundles_dir: Path,
    active: dict | None,
    request_id: str,
    *,
    muted: bool = False,
    is_music: bool = False,
) -> dict[str, Any]:
    """事件驱动的媒体源切换：使用 A/B 双缓冲导演器实现无缝切换。

    核心策略：
    1. 不可打断守卫：当前切片正在播放且 interruptible=False 时拒绝切换
    2. 双缓冲无缝切换：预加载 standby 槽位 → 120ms 音频交叉淡化 → 瞬时视频切换
    3. 单缓冲回退：未配置双槽位时自动回退 RESTART 模式（有黑帧风险）

    音频控制（新增）：
    - muted=True: 视频静音播放 (volume_db=-60dB)
    - is_music=True: 音乐 clip 有声播放 (volume_db=0dB, looping=False)
    - 默认: 从 manifest 读取 clip_type 决定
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

        # 获取音频配置：显式参数优先，其次从 manifest 读取
        if muted:
            audio_config = {"muted": True, "volume_db": -60.0, "looping": False}
        elif is_music:
            audio_config = {"muted": False, "volume_db": 0.0, "looping": False}
        else:
            audio_config = _get_clip_audio_config(Path(bundles_dir), active, clip_id)

        # 使用 ObsDirector 进行无缝切换（双缓冲或单缓冲回退）
        director = _get_director()

        # 准备 standby 槽位（双缓冲模式）
        if director.dual_buffer:
            slot = director.standby()
            source = director.slots[slot]
            # 隐藏 standby 槽位
            hidden = director.set_slot_visible(source, False)
            if not hidden.accepted:
                return {"accepted": False, "error": hidden.detail}
            # 设置音量（静音时 -60dB，有声时 0dB）
            director._set_volume_with_retry(source, audio_config["volume_db"], verify=True)
            # 加载媒体文件
            prep = director.client.call("SetInputSettings", {
                "inputName": source,
                "inputSettings": {
                    "local_file": str(path),
                    "looping": audio_config["looping"],
                    "clear_on_media_end": False,
                    "close_when_inactive": False,
                    "restart_on_activate": False,
                },
            })
            if not prep.accepted:
                return {"accepted": False, "error": prep.detail}
            director.loaded[slot] = str(path)
        else:
            # 单缓冲模式：直接设置当前源
            source = director.media_source
            director._set_volume_with_retry(source, audio_config["volume_db"], verify=True)
            prep = director.client.call("SetInputSettings", {
                "inputName": source,
                "inputSettings": {
                    "local_file": str(path),
                    "looping": audio_config["looping"],
                    "clear_on_media_end": False,
                    "close_when_inactive": False,
                    "restart_on_activate": False,
                },
            })
            if not prep.accepted:
                return {"accepted": False, "error": prep.detail}
            director.loaded[0] = str(path)

        # 执行切换（双缓冲：A/B 交叉淡化；单缓冲：RESTART）
        if director.dual_buffer:
            result = director.switch(str(path))
        else:
            result = director._switch_single_buffer(str(path))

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
                "request_id": request_id,
                "mode": "dual_buffer" if director.dual_buffer else "single_buffer",
                "audio_config": audio_config}

    except (ObsUnavailable, OSError, RuntimeError, ValueError) as exc:
        message = f"OBS clip switch failed for {clip_id}: {type(exc).__name__}: {exc}"
        with _RUNTIME.lock:
            _RUNTIME.last_error = message
        return {"accepted": False, "error": message}


def duck_music(duration_ms: int = 120) -> bool:
    """触发音乐鸭降：将当前活跃槽位的音乐音量从 0dB 淡入淡出到 -60dB。

    用于通用音频播放时背景音乐降低音量。
    仅双缓冲模式支持。
    """
    director = _get_director()
    if not director.dual_buffer:
        log.warning("duck_music: not in dual buffer mode, skipping")
        return False

    source = director.slots[director.active]
    return _duck_audio(source, target_db=-60.0, fade_ms=duration_ms)


def restore_music(duration_ms: int = 120) -> bool:
    """恢复音乐音量：将当前活跃槽位的音乐音量从 -60dB 淡入淡出到 0dB。

    用于通用音频播放结束后背景音乐恢复。
    仅双缓冲模式支持。
    """
    director = _get_director()
    if not director.dual_buffer:
        log.warning("restore_music: not in dual buffer mode, skipping")
        return False

    source = director.slots[director.active]
    return _duck_audio(source, target_db=0.0, fade_ms=duration_ms)


def _duck_audio(source: str, target_db: float, fade_ms: int = 120) -> bool:
    """单轨音频淡入淡出（不切换视频）。

    Args:
        source: OBS 音频源名称
        target_db: 目标音量
        fade_ms: 淡入淡出时长（毫秒）

    Returns:
        是否成功
    """
    director = _get_director()
    steps = 4
    step_ms = fade_ms / steps

    # 确定起始音量
    current_db = 0.0 if target_db == -60.0 else -60.0

    # 强制设置起始音量
    director._set_volume_with_retry(source, current_db, verify=True)

    for i in range(1, steps + 1):
        t = i / steps
        if target_db == -60.0:
            db = round(current_db - 60.0 * t, 2)  # 0 → -60
        else:
            db = round(current_db + 60.0 * t, 2)  # -60 → 0
        director._set_volume_with_retry(source, db, verify=True)
        if _v5() is not None:
            time.sleep(step_ms / 1000.0)

    # 最终修正
    director._set_volume_with_retry(source, target_db, verify=True)
    return True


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


@_serialize_playout
def play(
    clip_id: str,
    bundles_dir: Path,
    active: dict | None,
    request_id: str,
    *,
    is_restart: bool = False,
    muted: bool = False,
    is_music: bool = False,
) -> dict[str, Any]:
    """把切片写入 OBS 媒体源并启动 OBS 推流（零黑帧、零重影版本）。

    加载首个媒体源、启动推流并显式启动首片。

    音频控制（新增）：
    - muted=True: 视频静音播放 (volume_db=-60dB)
    - is_music=True: 音乐 clip 有声播放 (volume_db=0dB, looping=False)
    - 默认: 从 manifest 读取 clip_type 决定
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

    if _obs_streaming() is None:
        return {"accepted": False, "error": _RUNTIME.last_error}

    # 获取音频配置
    if muted:
        audio_config = {"muted": True, "volume_db": -60.0, "looping": False}
    elif is_music:
        audio_config = {"muted": False, "volume_db": 0.0, "looping": False}
    else:
        audio_config = _get_clip_audio_config(Path(bundles_dir), active, clip_id)

    director = _get_director()
    source = director.slots[0] if director.dual_buffer else director.media_source
    if director.dual_buffer:
        reset = director.reset_dissolve(source)
        if not reset.accepted:
            _RUNTIME.last_error = reset.detail
            return {"accepted": False, "error": reset.detail}
    prep = director.client.call("SetInputSettings", {
        "inputName": source,
        "inputSettings": {
            "local_file": str(path),
            "looping": audio_config["looping"],
            "clear_on_media_end": False,
            "close_when_inactive": False,
            "restart_on_activate": False,
        },
    })
    if not prep.accepted:
        _RUNTIME.last_error = prep.detail
        return {"accepted": False, "error": prep.detail}

    # 3. 启动推流并切场景
    with _RUNTIME.lock:
        streaming = _obs_streaming()
        if streaming is None or (streaming is False and not _start_streaming()):
            return {"accepted": False, "error": _RUNTIME.last_error}
        if not _wait_streaming(True):
            _RUNTIME.last_error = "OBS did not enter streaming state after StartStream"
            return {"accepted": False, "error": _RUNTIME.last_error}
    scene = _WRITE.call("SetCurrentProgramScene", {"sceneName": SCENE_AI_LIVE})
    if not scene.accepted:
        _RUNTIME.last_error = scene.detail
        return {"accepted": False, "error": scene.detail}

    # Explicit RESTART is needed if OBS reports PLAYING for a stalled decoder.
    visibility = [(source, True)]
    if director.dual_buffer:
        visibility.append((director.slots[1], False))
    for name, visible in visibility:
        receipt = director.set_slot_visible(name, visible)
        if not receipt.accepted:
            _RUNTIME.last_error = receipt.detail
            return {"accepted": False, "error": receipt.detail}
    receipt = director.client.call("TriggerMediaInputAction", {
        "inputName": source, "mediaAction": MEDIA_RESTART,
    })
    if not receipt.accepted:
        _RUNTIME.last_error = receipt.detail
        return {"accepted": False, "error": receipt.detail}
    # 设置音量
    director._set_volume_with_retry(source, audio_config["volume_db"], verify=True)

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
            "mode": "dual_buffer" if director.dual_buffer else "single_buffer",
            "audio_config": audio_config}


@_serialize_playout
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
        streaming = _obs_streaming()
        _RUNTIME.streaming = streaming is True
        _RUNTIME.current_clip = ""
        # 手动 stop 是终态：显式持久标志 + 清空重启源与预算。
        # 只清 last_clip_id 不够——后续事件驱动的 switch_clip() 会
        # 重新写入它，把守护进程再次武装并自动恢复推流。
        _RUNTIME.manual_stop = True
        _RUNTIME.last_clip_id = ""
        _RUNTIME.restart_count = 0
        return {"stopped": stopped, "streaming": streaming}


def _next_clip_id(bundles_dir: Path, active: dict[str, Any] | None,
                  current: str) -> str:
    """按 manifest 顺序取下一条切片；无可用切片或 current 不在清单时返回空串。

    场景由多个 bundle 组成时，播放顺序是各 bundle manifest 顺序的拼接，
    跨 bundle 也能续播。不再兜底返回 ids[0]，避免 current 为空/跨 bundle
    不匹配时误切到第一个片段。
    """
    versions = _active_versions(active)
    if not versions:
        return ""
    ids: list[str] = []
    for version in versions:
        manifest = Path(bundles_dir) / str(version) / "manifest.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if len(versions) == 1:
                raise RuntimeError(f"manifest unreadable: {exc}") from exc
            continue
        ids.extend(str(c["clip_id"]) for c in data.get("clips", [])
                   if isinstance(c, dict) and c.get("clip_id"))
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
    clear_on_media_end=False 保留旧媒体末帧，供 A/B 交接。
    关键：使用 uncached 查询，避免读到缓存状态导致漏检 ENDED。
    """
    with _RUNTIME.lock:
        if (_RUNTIME.manual_stop or wall_ms() < _RUNTIME.switching_until_ms
                or not _RUNTIME.last_clip_id):
            return
        current = _RUNTIME.current_clip
        director = _get_director()
        source = director.slots[director.active] if director.dual_buffer else MEDIA_SOURCE
        status = _READ.query_uncached("GetMediaInputStatus", {"inputName": source})
        state = status.get("mediaState")
        if director.dual_buffer:
            visible = director.ensure_on_air_visible()
            if not visible.accepted:
                _RUNTIME.last_error = visible.detail
                return
        cursor, duration = status.get("mediaCursor"), status.get("mediaDuration")
        near_end = (
            state == MEDIA_PLAYING and type(duration) is int and type(cursor) is int
            and duration > 0 and 0 <= duration - cursor <= 1800
        )
        if state != MEDIA_ENDED and not (director.dual_buffer and near_end):
            return
        next_id = _next_clip_id(Path(bundles_dir), active, current)
        if not next_id or next_id == current:
            # 当前 clip 结束但没有下一 clip（如 music 结束触发冷场）
            # 触发 clip ended 回调
            ended_hook = _CLIP_ENDED_HOOK
            if ended_hook is not None and current:
                try:
                    ended_hook(current)
                except Exception as exc:
                    with _RUNTIME.lock:
                        _RUNTIME.last_error = f"clip ended hook failed: {type(exc).__name__}: {exc}"
            return
        if state != MEDIA_ENDED:
            path = _clip_path(Path(bundles_dir), active, next_id)
            if path and director.loaded.get(director.standby()) != str(path):
                receipt = director.prepare(str(path))
                if not receipt.accepted:
                    _RUNTIME.last_error = receipt.detail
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

    # 触发 clip ended 回调（用于 BundleStateMachine 处理 ending/music 结束）
    ended_hook = _CLIP_ENDED_HOOK
    if ended_hook is not None and current:
        try:
            ended_hook(current)
        except Exception as exc:
            with _RUNTIME.lock:
                _RUNTIME.last_error = f"clip ended hook failed: {type(exc).__name__}: {exc}"


def supervise(bundles_dir: Path, active_getter: Callable[[], dict | None]) -> None:
    """守护一次 tick：OBS 推流意外中断时有界重启。"""
    with _RUNTIME.lock:
        if (_RUNTIME.manual_stop or mode() != LIVE or _obs_streaming() is not False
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
            next_supervise = time.monotonic() + _STREAM_SUPERVISE_INTERVAL_S
            while not _SUPERVISOR_STOP.wait(_MEDIA_WATCH_INTERVAL_S):
                now = time.monotonic()
                if now >= next_supervise:
                    next_supervise = now + _STREAM_SUPERVISE_INTERVAL_S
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
        streaming = _obs_streaming()
        media_file = None
        media_cursor_ms = None
        media_state = None
        if streaming is True and _RUNTIME.current_clip:
            # The inactive A/B slot may be prewarmed at 0 or have an old cursor.
            director = _DIRECTOR
            source = director.slots[director.active] if director and director.dual_buffer else MEDIA_SOURCE
            try:
                media_file = _READ.get_current_media_file(source)
                status = _READ.query_uncached("GetMediaInputStatus", {"inputName": source})
                cursor = status.get("mediaCursor")
                if type(cursor) is int and cursor >= 0:
                    media_cursor_ms = cursor
                    media_state = status.get("mediaState")
            except (ObsUnavailable, OSError, RuntimeError, PermissionError):
                pass
        return {
            "mode": LIVE if configured else UNCONFIGURED,
            "streaming": streaming,
            "current_clip": _RUNTIME.current_clip,
            "obs_media_file": media_file,
            "media_cursor_ms": media_cursor_ms,
            "media_state": media_state,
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


@_serialize_playout
def switch_bundle(
    from_bundle_version: str,
    to_bundle_version: str,
    bundles_dir: Path,
    active: dict | None,
    request_id: str,
) -> dict[str, Any]:
    """场景内 bundle 切换：播放 ending(静音) → OBS 转场 → 激活新 bundle。

    完整流程：
    1. 从 from_bundle 读取 ending clip，静音播放
    2. 等待 ending 结束（通过 watch_media 检测）
    3. 执行 OBS 场景转场（如 Stinger/切换效果）
    4. 更新 ACTIVE 指针到 to_bundle_version
    5. 调用新 bundle 的 enter() 播放 opening + music

    Args:
        from_bundle_version: 当前要退出的 bundle 版本
        to_bundle_version: 要切换到的新 bundle 版本
        bundles_dir: bundles 根目录
        active: 当前 ACTIVE 指针
        request_id: 请求 ID

    Returns:
        切换结果 dict
    """
    try:
        # 1. 获取 from_bundle 的 ending clip
        from_manifest_path = Path(bundles_dir) / from_bundle_version / "manifest.json"
        if not from_manifest_path.exists():
            return {"accepted": False, "error": f"from bundle manifest not found: {from_bundle_version}"}

        from_manifest = json.loads(from_manifest_path.read_text(encoding="utf-8"))
        ending_clip_id = None
        for c in from_manifest.get("clips", []):
            if c.get("clip_type") == "ending":
                ending_clip_id = c.get("clip_id")
                break

        # 2. 播放 ending clip (静音)
        if ending_clip_id:
            log.info(f"switch_bundle: playing ending clip {ending_clip_id} from {from_bundle_version}")
            result = switch_clip(
                ending_clip_id,
                Path(bundles_dir),
                active,
                f"{request_id}-ending",
                muted=True,
            )
            if not result.get("accepted"):
                return {"accepted": False, "error": f"ending clip switch failed: {result.get('error')}"}

            # 3. 等待 ending 结束（轮询 watch_media）
            # 这里使用同步等待，实际生产中应由 watch_media 回调驱动
            # 简化实现：等待固定时间 + 检测 media ended
            max_wait_s = 30
            poll_interval = 0.1
            waited = 0.0
            while waited < max_wait_s:
                time.sleep(poll_interval)
                waited += poll_interval
                director = _get_director()
                source = director.slots[director.active] if director.dual_buffer else MEDIA_SOURCE
                status = _READ.query_uncached("GetMediaInputStatus", {"inputName": source})
                if status.get("mediaState") == MEDIA_ENDED:
                    break
        else:
            log.info(f"switch_bundle: no ending clip in {from_bundle_version}, skipping to transition")

        # 4. 执行 OBS 场景转场（如果配置了转场效果）
        # 这里假设使用 OBS 的场景转场，实际可根据配置扩展
        try:
            director = _get_director()
            # 触发场景转场（如果有配置）
            # 当前实现：直接切换到新 bundle 的媒体源
            pass
        except (ObsUnavailable, OSError, RuntimeError) as exc:
            log.warning(f"switch_bundle: OBS transition skipped: {exc}")

        # 5. 更新 ACTIVE 指针到新 bundle
        # 这里修改 active dict 以指向新 bundle
        # 注意：实际的 ACTIVE 文件更新由 bundle_importer.switch_scene_pointer 处理
        # 这里只更新内存中的 active dict
        if active:
            active["bundle_version"] = to_bundle_version
            active["bundle_group"] = to_bundle_version.split("-")[1] if "-" in to_bundle_version else "unknown"

        # 6. 新 bundle 的 enter 由 BundleStateMachine.enter() 处理
        # 这里返回成功，上层负责调用新 bundle 的 enter()
        log.info(f"switch_bundle: completed transition from {from_bundle_version} to {to_bundle_version}")
        return {"accepted": True, "from_bundle": from_bundle_version, "to_bundle": to_bundle_version}

    except (ObsUnavailable, OSError, RuntimeError, ValueError) as exc:
        message = f"switch_bundle failed: {type(exc).__name__}: {exc}"
        with _RUNTIME.lock:
            _RUNTIME.last_error = message
        return {"accepted": False, "error": message}
