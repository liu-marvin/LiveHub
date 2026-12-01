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
    SCENE_AI_LIVE,
    FullObsClient,
    ObsUnavailable,
    RestrictedObsClient,
)

LIVE = "live"
UNCONFIGURED = "unconfigured"
MEDIA_PLAY = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PLAY"
MAX_RESTART = 3
RESTART_COOLDOWN_MS = 3000
_READ = RestrictedObsClient()
_WRITE = FullObsClient()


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


_RUNTIME = StreamRuntime()
_SUPERVISOR_STOP = threading.Event()
_SUPERVISOR_THREAD: threading.Thread | None = None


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


def _redact(url: str) -> str:
    if not url:
        return ""
    if "://" in url:
        head, _, tail = url.partition("://")
        host = tail.split("/", 1)[0]
        return f"{head}://{host}/<redacted>"
    return "<redacted>"


def _stream_service() -> dict[str, Any]:
    """读取 OBS 实际配置的推流服务；未配置时返回空字典。"""
    if not os.environ.get("OBS_WS_HOST", "").strip():
        raise ObsUnavailable("OBS_WS_HOST is not configured; OBS push unavailable")
    data = _READ.query("GetStreamServiceSettings")
    settings = data.get("streamServiceSettings") or {}
    if not isinstance(settings, dict):
        return {}
    return settings


def _server_of(settings: dict[str, Any]) -> str:
    for key in ("server", "url", "rtmpUrl"):
        value = settings.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _require_stream_service() -> str:
    settings = _stream_service()
    server = _server_of(settings)
    if not server:
        raise ValueError(
            "OBS stream service is not configured; set RTMP server and key "
            "in OBS Settings > Stream before going LIVE")
    return server


def mode() -> str:
    """OBS 已配置推流服务即为 live；探测失败按 unconfigured 处理。"""
    try:
        return LIVE if _server_of(_stream_service()) else UNCONFIGURED
    except (ObsUnavailable, OSError, RuntimeError):
        return UNCONFIGURED


def configure(rtmp_url: str = "") -> dict[str, Any]:
    """确认 OBS 推流服务就绪。rtmp_url 仅保留契约，不再下发到进程。

    若调用方仍传入 rtmp_url，明确拒绝，避免静默忽略造成的假配置。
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
    """把切片写入 OBS 媒体源并启动 OBS 推流。"""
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

        settings = _WRITE.call("SetInputSettings", {
            "inputName": MEDIA_SOURCE,
            "inputSettings": {"local_file": str(path), "loop": True},
        })
        if not settings.accepted:
            _RUNTIME.last_error = settings.detail
            return {"accepted": False, "error": settings.detail}
        action = _WRITE.call("TriggerMediaInputAction", {
            "inputName": MEDIA_SOURCE, "mediaAction": MEDIA_PLAY,
        })
        if not action.accepted:
            _RUNTIME.last_error = action.detail
            return {"accepted": False, "error": action.detail}

        if not _obs_streaming() and not _start_streaming():
            return {"accepted": False, "error": _RUNTIME.last_error}
        if not _wait_streaming(True):
            _RUNTIME.last_error = "OBS did not enter streaming state after StartStream"
            return {"accepted": False, "error": _RUNTIME.last_error}
        scene = _WRITE.call("SetCurrentProgramScene",
                            {"sceneName": SCENE_AI_LIVE})
        if not scene.accepted:
            _RUNTIME.last_error = scene.detail
            return {"accepted": False, "error": scene.detail}

        _RUNTIME.streaming = True
        _RUNTIME.current_clip = clip_id
        _RUNTIME.last_clip_id = clip_id
        _RUNTIME.started_at_ms = wall_ms()
        _RUNTIME.last_error = ""
        _RUNTIME.rtmp_server_redacted = _redact(server)
        if not is_restart:
            _RUNTIME.restart_count = 0
        _RUNTIME.play_log.append(entry)
        return {"accepted": True, "played": 1, "clip_id": clip_id,
                "source": MEDIA_SOURCE, "scene": SCENE_AI_LIVE,
                "restart_count": _RUNTIME.restart_count,
                "rtmp_endpoint_redacted": _RUNTIME.rtmp_server_redacted}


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
        # 清除重启源与预算：手动 stop 是终态，supervise() 不应把它拉起。
        _RUNTIME.last_clip_id = ""
        _RUNTIME.restart_count = 0
        return {"stopped": stopped, "streaming": _RUNTIME.streaming}


def supervise(bundles_dir: Path, active_getter: Callable[[], dict | None]) -> None:
    """守护一次 tick：OBS 推流意外中断时有界重启。"""
    with _RUNTIME.lock:
        if mode() != LIVE or _obs_streaming() or not _RUNTIME.last_clip_id:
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
            while not _SUPERVISOR_STOP.wait(RESTART_COOLDOWN_MS / 1000.0):
                try:
                    supervise(Path(bundles_dir), active_getter)
                except Exception as exc:
                    with _RUNTIME.lock:
                        _RUNTIME.last_error = f"supervisor error: {exc}"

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
        return {
            "mode": LIVE if configured else UNCONFIGURED,
            "streaming": _obs_streaming(),
            "current_clip": _RUNTIME.current_clip,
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
        return _redact(_server_of(_stream_service()))
    except (ObsUnavailable, OSError, RuntimeError):
        return ""
