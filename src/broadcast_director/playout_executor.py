"""执行层核心：PlayoutExecutor、PlayoutClock 与 ObsPipeWorker。

职责边界：
- 维护内存 PlayoutSnapshot（视频轨、音频轨、合规态、唯一权威 obs_pipe_state）。
- 无条件驱动管道 A（WsHub 镜像广播）与有界异步驱动管道 B（ObsPipeWorker -> streamer）。
- 严守 G3 静态守卫：严禁以任何形式（含 TYPE_CHECKING 与局部 import）导入
  bundle_state_machine、bundle_playback_state、api 或 state，仅通过 Protocol 解耦。
- 严格遵守全局唯一锁序：
  SceneController._lock -> PlayoutExecutor._lock -> 释放全部锁后再投递 WsHub 与 ObsPipeWorker。
"""
from __future__ import annotations

import inspect
import json
import logging
import random
import threading
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from infra.timebase import wall_ms

from . import media_probe

log = logging.getLogger(__name__)

_DEFAULT_VIDEO_DURATION_MS = 8000
_DEFAULT_BGM_DURATION_MS = 180000
_DEFAULT_GENERAL_AUDIO_DURATION_MS = 4000
_DUCK_DB = -12.0
_SUPPORTED_AUDIO_SUFFIXES = (".mp3", ".wav", ".aac", ".m4a", ".ogg")

ObsPipeState = Literal["OBS_OFF", "OBS_SYNCING", "OBS_STREAMING"]


class SchedulerPort(Protocol):
    """调度器解耦协议（避免反向导入 bundle_state_machine）。"""

    last_cold_switch_ms: int

    def on_clip_finished(self, clip_id: str, clip_type: str = "") -> list[Any]: ...
    def check_cold_scene(self, now_ms: int | None = None) -> list[Any]: ...
    def switch_to_bundle(self, bundle_version: str, skip_ending: bool = False) -> bool: ...
    def get_bundle_state_info(self) -> dict[str, Any]: ...
    def get_current_machine(self) -> Any: ...
    def get_current_bundle_version(self) -> str | None: ...


class WsHubPort(Protocol):
    """WebSocket 广播器协议（避免反向导入 api）。"""

    def publish(self, kind: str, data: dict[str, Any]) -> None: ...


class ObsPipeAdapter(Protocol):
    """OBS 管道 B 适配器协议（默认对接 streamer）。"""

    def switch_clip(
        self,
        clip_id: str,
        bundles_dir: Path,
        active: dict[str, Any] | None,
        request_id: str,
        *,
        muted: bool = False,
        is_music: bool = False,
    ) -> dict[str, Any]: ...

    def play_music_clip(
        self,
        clip_id: str,
        bundles_dir: Path,
        active: dict[str, Any] | None,
        request_id: str | None = None,
        *,
        loop: bool = False,
        fade_in: bool = False,
    ) -> dict[str, Any]: ...

    def play_general_audio(
        self,
        event_type: str,
        bundles_dir: Path | None = None,
        active: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]: ...

    def duck_music(self, duration_ms: int = 120) -> bool: ...
    def restore_music(self, duration_ms: int = 120) -> bool: ...
    def snapshot(self) -> dict[str, Any]: ...


@dataclass
class VideoTrackState:
    bundle_version: str
    clip_id: str
    clip_type: Literal["opening", "main", "ending"]
    media_url: str
    started_at_ms: int
    duration_ms: int
    cursor_ms: int = 0
    paused: bool = False

    def to_ws_dict(self) -> dict[str, Any]:
        return {
            "bundle_version": self.bundle_version,
            "clip_id": self.clip_id,
            "clip_type": self.clip_type,
            "url": self.media_url,
            "cursor_ms": self.cursor_ms,
            "duration_ms": self.duration_ms,
        }


@dataclass
class AudioTrackState:
    bgm_bundle_version: str | None = None
    bgm_clip_id: str | None = None
    bgm_url: str | None = None
    started_at_ms: int = 0
    duration_ms: int = 0
    audio_cursor_ms: int = 0
    bgm_ended: bool = False
    duck_db: float = 0.0
    general_audio_event: str | None = None
    general_audio_url: str | None = None
    general_audio_ends_at_ms: int = 0

    def to_ws_dict(self) -> dict[str, Any] | None:
        if not self.bgm_clip_id and not self.bgm_url and not self.general_audio_event:
            return None
        return {
            "bgm_clip_id": self.bgm_clip_id,
            "bundle_version": self.bgm_bundle_version,
            "url": self.bgm_url,
            "audio_cursor_ms": self.audio_cursor_ms,
            "duration_ms": self.duration_ms,
            "duck_db": self.duck_db,
            "bgm_ended": self.bgm_ended,
            "general_audio_event": self.general_audio_event,
            "general_audio_url": self.general_audio_url,
        }


@dataclass
class PlayoutSnapshot:
    scene: str = ""
    bundle_version: str | None = None
    phase: str = "idle"
    compliance_state: str = "AI_LIVE"
    obs_pipe_state: ObsPipeState = "OBS_OFF"
    obs_pipe_enabled: bool = False
    video: VideoTrackState | None = None
    audio: AudioTrackState = field(default_factory=AudioTrackState)
    paused_at_ms: int | None = None
    seq: int = 0

    def to_ws_status_dict(
        self,
        *,
        ready: bool = True,
        streaming_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snap = streaming_snapshot or {}
        video_dict = self.video.to_ws_dict() if self.video is not None else None
        audio_dict = self.audio.to_ws_dict()
        return {
            "ready": ready,
            "streaming": bool(snap.get("streaming", False)) or self.obs_pipe_enabled,
            "obs_pipe_enabled": self.obs_pipe_enabled,
            "obs_pipe_state": self.obs_pipe_state,
            "mode": snap.get("mode", "unconfigured"),
            "scene": self.scene,
            "bundle_version": self.bundle_version,
            "phase": self.phase,
            "compliance_state": self.compliance_state,
            "current_clip": self.video.clip_id if self.video is not None else None,
            "media_cursor_ms": self.video.cursor_ms if self.video is not None else 0,
            "bgm_clip_id": self.audio.bgm_clip_id,
            "audio_cursor_ms": self.audio.audio_cursor_ms,
            "video": video_dict,
            "audio": audio_dict,
            "rtmp_endpoint_redacted": snap.get("rtmp_endpoint_redacted"),
            "started_at_ms": snap.get("started_at_ms"),
            "restart_count": int(snap.get("restart_count", 0) or 0),
            "seq": self.seq,
        }


@dataclass(frozen=True)
class GeneralAudioCandidate:
    """通用互动音频候选条目（含 manifest.json 中的冷却与累计配置）。"""

    path: Path
    duration_ms: int
    bundle_version: str = ""
    clip_id: str = ""
    cooldown_s: int = 0
    accumulated_likes: int = 0
    accumulated_gifts: int = 0


def _non_neg_int(val: Any) -> int:
    if val in (None, "") or isinstance(val, bool):
        return 0
    try:
        return max(0, int(float(val)))
    except (TypeError, ValueError):
        return 0


def resolve_general_audio_candidates(
    event_type: str,
    bundles_dir: Path | None,
    policy: dict[str, Any] | None = None,
    general_audio_dir: Path | None = None,
) -> list[GeneralAudioCandidate]:
    """按统一优先级收集该事件下的全部通用互动音频候选及其 manifest 配置。

    优先级：
    1. general_audio_dir / policy["general_audio_dir"] 下的 {event_type}.{ext}；
    2. bundles_dir/v-general-*/manifest.json 中 trigger_type == event_type
       或 clip_id == f"general-{event_type}"（支持同一事件多条话术变体）；
    3. policy["general_audio_map"][event_type] 显式路径。
    """
    etype = (event_type or "").strip()
    if not etype:
        return []

    pol = policy or {}
    candidate_dirs: list[Path] = []
    if general_audio_dir is not None:
        candidate_dirs.append(Path(general_audio_dir))
    pol_dir = pol.get("general_audio_dir")
    if pol_dir:
        candidate_dirs.append(Path(str(pol_dir)))

    for base_dir in candidate_dirs:
        if base_dir.is_dir():
            for ext in _SUPPORTED_AUDIO_SUFFIXES:
                cand = base_dir / f"{etype}{ext}"
                if cand.is_file():
                    dur = media_probe.probe_duration_ms(
                        cand, default_ms=_DEFAULT_GENERAL_AUDIO_DURATION_MS
                    )
                    return [GeneralAudioCandidate(path=cand, duration_ms=dur, clip_id=f"general-{etype}")]

    bundle_candidates: list[GeneralAudioCandidate] = []
    if bundles_dir is not None and Path(bundles_dir).is_dir():
        b_root = Path(bundles_dir)
        for b_dir in sorted(b_root.glob("v-general-*")):
            m_path = b_dir / "manifest.json"
            if not m_path.is_file():
                continue
            try:
                manifest = json.loads(m_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            b_ver = str(manifest.get("bundle_version") or b_dir.name)
            for clip in manifest.get("clips") or []:
                if not isinstance(clip, dict):
                    continue
                cid = str(clip.get("clip_id") or "")
                trig = str(clip.get("trigger_type") or "")
                if trig == etype or cid == f"general-{etype}":
                    rel = str(
                        clip.get("media_path")
                        or clip.get("media")
                        or clip.get("file_path")
                        or clip.get("path")
                        or ""
                    ).strip()
                    if not rel:
                        continue
                    cand = (b_dir / rel).resolve()
                    if cand.is_file():
                        dur = media_probe.probe_duration_ms(
                            cand,
                            metadata=clip,
                            default_ms=_DEFAULT_GENERAL_AUDIO_DURATION_MS,
                        )
                        bundle_candidates.append(GeneralAudioCandidate(
                            path=cand,
                            duration_ms=dur,
                            bundle_version=b_ver,
                            clip_id=cid or f"general-{etype}",
                            cooldown_s=_non_neg_int(clip.get("cooldown")),
                            accumulated_likes=_non_neg_int(clip.get("accumulated_likes")),
                            accumulated_gifts=_non_neg_int(clip.get("accumulated_gifts")),
                        ))
    if bundle_candidates:
        return bundle_candidates

    explicit_map = pol.get("general_audio_map")
    if isinstance(explicit_map, dict):
        mapped = explicit_map.get(etype)
        if mapped:
            cand = Path(str(mapped))
            if cand.is_file():
                dur = media_probe.probe_duration_ms(
                    cand, default_ms=_DEFAULT_GENERAL_AUDIO_DURATION_MS
                )
                return [GeneralAudioCandidate(path=cand, duration_ms=dur, clip_id=f"general-{etype}")]

    return []


def resolve_general_audio_asset(
    event_type: str,
    bundles_dir: Path | None,
    policy: dict[str, Any] | None = None,
    general_audio_dir: Path | None = None,
) -> tuple[Path | None, int]:
    """按统一优先级解析通用互动音频资产路径与真实毫秒时长。"""
    candidates = resolve_general_audio_candidates(
        event_type,
        bundles_dir,
        policy=policy,
        general_audio_dir=general_audio_dir,
    )
    if not candidates:
        return None, 0
    first = candidates[0]
    return first.path, first.duration_ms


def list_general_audio_events(
    bundles_dir: Path | None,
    policy: dict[str, Any] | None = None,
    general_audio_dir: Path | None = None,
) -> list[str]:
    """列出当前环境可用的通用互动音频事件名。"""
    events: set[str] = set()
    pol = policy or {}
    for d in (general_audio_dir, pol.get("general_audio_dir")):
        if not d:
            continue
        base_dir = Path(str(d))
        if base_dir.is_dir():
            for p in base_dir.iterdir():
                if p.is_file() and p.suffix.lower() in _SUPPORTED_AUDIO_SUFFIXES:
                    events.add(p.stem)
    if bundles_dir is not None and Path(bundles_dir).is_dir():
        for b_dir in sorted(Path(bundles_dir).glob("v-general-*")):
            m_path = b_dir / "manifest.json"
            if not m_path.is_file():
                continue
            try:
                manifest = json.loads(m_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for clip in manifest.get("clips") or []:
                if not isinstance(clip, dict):
                    continue
                trig = str(clip.get("trigger_type") or "").strip()
                if trig:
                    events.add(trig)
    explicit_map = pol.get("general_audio_map")
    if isinstance(explicit_map, dict):
        for k, v in explicit_map.items():
            if v and Path(str(v)).is_file():
                events.add(str(k))
    return sorted(events)


@dataclass
class _ObsPipeTask:
    kind: Literal["video", "audio", "general_audio", "duck", "restore", "transition", "sync"]
    fn: Callable[[], Any]
    force_sync: bool = False
    request_id: str = ""


class ObsPipeWorker:
    """有界单消费者异步队列：将管道 B（OBS）与时钟/WS 广播完全解耦。"""

    def __init__(
        self,
        *,
        is_pipe_streaming: Callable[[], bool],
        on_error: Callable[[str, str], None] | None = None,
        maxsize: int = 32,
    ) -> None:
        self._is_pipe_streaming = is_pipe_streaming
        self._on_error = on_error
        self._maxsize = max(1, int(maxsize))
        self._queue: deque[_ObsPipeTask] = deque()
        self._cond = threading.Condition()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="obs-pipe-worker", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()

    def join(self, timeout: float = 1.0) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def pending_count(self) -> int:
        with self._cond:
            return len(self._queue)

    def enqueue(self, task: _ObsPipeTask) -> bool:
        if self._stop_event.is_set():
            return False
        with self._cond:
            if len(self._queue) >= self._maxsize:
                # 队列满：优先丢弃最旧的未执行视频任务，保留最新视频与全部有序音频任务
                dropped = False
                for idx, item in enumerate(self._queue):
                    if item.kind == "video":
                        del self._queue[idx]
                        dropped = True
                        break
                if not dropped:
                    if task.kind == "video":
                        return False
                    self._queue.popleft()
            self._queue.append(task)
            self._cond.notify()
            return True

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            task: _ObsPipeTask | None = None
            with self._cond:
                while not self._queue and not self._stop_event.is_set():
                    self._cond.wait(timeout=0.2)
                if self._stop_event.is_set():
                    break
                if self._queue:
                    task = self._queue.popleft()
            if task is None:
                continue
            if not task.force_sync and not self._is_pipe_streaming():
                continue
            try:
                res = task.fn()
                if isinstance(res, dict) and res.get("accepted") is False:
                    err_msg = str(
                        res.get("error") or res.get("reason") or f"{task.kind} rejected"
                    )
                    log.warning("ObsPipeWorker task %s rejected: %s", task.kind, err_msg)
                    if self._on_error is not None:
                        try:
                            self._on_error(task.request_id, err_msg)
                        except Exception:
                            pass
            except Exception as exc:
                log.warning("ObsPipeWorker task %s failed: %s", task.kind, exc)
                if self._on_error is not None:
                    try:
                        self._on_error(task.request_id, str(exc))
                    except Exception:
                        pass


class PlayoutExecutor:
    """执行层核心：维护 PlayoutSnapshot，统一投递管道 A（WsHub）与管道 B（ObsPipeWorker）。"""

    def __init__(
        self,
        *,
        bundles_dir: Path,
        policy: dict[str, Any] | None = None,
        ws_hub: WsHubPort | None = None,
        obs_adapter: ObsPipeAdapter | None = None,
        active_getter: Callable[[], dict[str, Any] | None] | None = None,
        general_audio_dir: Path | None = None,
        clock_fn: Callable[[], int] = wall_ms,
        on_pipe_state_change: Callable[[ObsPipeState], None] | None = None,
        worker_maxsize: int = 32,
    ) -> None:
        self._lock = threading.RLock()
        self._bundles_dir = Path(bundles_dir)
        self._policy = dict(policy or {})
        self._ws_hub = ws_hub
        self._obs_adapter = obs_adapter
        self._active_getter = active_getter
        self._general_audio_dir = general_audio_dir
        self._clock_fn = clock_fn
        self._on_pipe_state_change = on_pipe_state_change

        self._snapshot = PlayoutSnapshot()
        self._scheduler: SchedulerPort | None = None
        self._ready_getter: Callable[[], bool] = lambda: True

        self._video_seq: int = 0
        self._finished_video_seq: int = -1
        self._last_1s_tick_ms: int = self._clock_fn()
        self._manifest_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._suppress_local = threading.local()
        self._general_last_played_ms: dict[str, int] = {}
        self._general_accumulated: dict[str, int] = {}
        self._general_last_clip_id: dict[str, str] = {}

        self._worker = ObsPipeWorker(
            is_pipe_streaming=self.is_obs_streaming,
            on_error=self._emit_worker_error,
            maxsize=worker_maxsize,
        )

    def bind_scheduler(self, scheduler: SchedulerPort | None) -> None:
        with self._lock:
            self._scheduler = scheduler

    def set_ws_hub(self, ws_hub: WsHubPort | None) -> None:
        with self._lock:
            self._ws_hub = ws_hub

    def set_ready_getter(self, ready_getter: Callable[[], bool]) -> None:
        with self._lock:
            self._ready_getter = ready_getter

    def set_scene(self, scene: str) -> None:
        with self._lock:
            self._snapshot.scene = scene

    def start_worker(self) -> None:
        self._worker.start()

    def stop_worker(self, timeout: float = 1.0) -> None:
        self._worker.stop()
        self._worker.join(timeout=timeout)

    def is_obs_streaming(self) -> bool:
        with self._lock:
            return self._snapshot.obs_pipe_state == "OBS_STREAMING"

    @contextmanager
    def suppress_action_callback(self):
        """在调用返回 list[ScheduleAction] 的调度器方法时抑制重复 on_action 执行。"""
        depth = getattr(self._suppress_local, "depth", 0)
        self._suppress_local.depth = depth + 1
        try:
            yield
        finally:
            self._suppress_local.depth = depth

    def is_action_callback_suppressed(self) -> bool:
        return getattr(self._suppress_local, "depth", 0) > 0

    def snapshot(self) -> PlayoutSnapshot:
        with self._lock:
            snap = self._snapshot
            video_copy = (
                VideoTrackState(
                    bundle_version=snap.video.bundle_version,
                    clip_id=snap.video.clip_id,
                    clip_type=snap.video.clip_type,
                    media_url=snap.video.media_url,
                    started_at_ms=snap.video.started_at_ms,
                    duration_ms=snap.video.duration_ms,
                    cursor_ms=snap.video.cursor_ms,
                    paused=snap.video.paused,
                )
                if snap.video is not None
                else None
            )
            audio_copy = AudioTrackState(
                bgm_bundle_version=snap.audio.bgm_bundle_version,
                bgm_clip_id=snap.audio.bgm_clip_id,
                bgm_url=snap.audio.bgm_url,
                started_at_ms=snap.audio.started_at_ms,
                duration_ms=snap.audio.duration_ms,
                audio_cursor_ms=snap.audio.audio_cursor_ms,
                bgm_ended=snap.audio.bgm_ended,
                duck_db=snap.audio.duck_db,
                general_audio_event=snap.audio.general_audio_event,
                general_audio_url=snap.audio.general_audio_url,
                general_audio_ends_at_ms=snap.audio.general_audio_ends_at_ms,
            )
            return PlayoutSnapshot(
                scene=snap.scene,
                bundle_version=snap.bundle_version,
                phase=snap.phase,
                compliance_state=snap.compliance_state,
                obs_pipe_state=snap.obs_pipe_state,
                obs_pipe_enabled=snap.obs_pipe_enabled,
                video=video_copy,
                audio=audio_copy,
                paused_at_ms=snap.paused_at_ms,
                seq=snap.seq,
            )

    def build_ws_status_payload(self, *, ready: bool | None = None) -> dict[str, Any]:
        snap = self.snapshot()
        obs_snap: dict[str, Any] = {}
        if self._obs_adapter is not None:
            try:
                obs_snap = self._obs_adapter.snapshot()
            except Exception:
                obs_snap = {}
        is_ready = self._ready_getter() if ready is None else ready
        return snap.to_ws_status_dict(ready=is_ready, streaming_snapshot=obs_snap)

    def publish_status(self, *, ready: bool | None = None) -> None:
        hub = self._ws_hub
        if hub is None:
            return
        payload = self.build_ws_status_payload(ready=ready)
        hub.publish("status", payload)

    # ---- 管道 B 闸门方法 ----

    def try_begin_obs_sync(self) -> tuple[bool, str]:
        with self._lock:
            if self._snapshot.compliance_state != "AI_LIVE":
                return False, "compliance_not_ai_live"
            if self._snapshot.obs_pipe_state != "OBS_OFF":
                return False, f"obs_pipe_busy:{self._snapshot.obs_pipe_state}"
            if self._snapshot.video is None:
                return False, "no_active_video"
            self._snapshot.obs_pipe_state = "OBS_SYNCING"
            self._snapshot.obs_pipe_enabled = False
            cb = self._on_pipe_state_change
        if cb is not None:
            cb("OBS_SYNCING")
        return True, "ok"

    def commit_obs_streaming(self) -> None:
        with self._lock:
            self._snapshot.obs_pipe_state = "OBS_STREAMING"
            self._snapshot.obs_pipe_enabled = True
            self._snapshot.seq += 1
            cb = self._on_pipe_state_change
        if cb is not None:
            cb("OBS_STREAMING")
        self.publish_status()

    def rollback_obs_sync(self) -> None:
        with self._lock:
            self._snapshot.obs_pipe_state = "OBS_OFF"
            self._snapshot.obs_pipe_enabled = False
            self._snapshot.seq += 1
            cb = self._on_pipe_state_change
        if cb is not None:
            cb("OBS_OFF")
        self.publish_status()

    def disable_obs_pipe(self) -> None:
        with self._lock:
            self._snapshot.obs_pipe_state = "OBS_OFF"
            self._snapshot.obs_pipe_enabled = False
            self._snapshot.seq += 1
            cb = self._on_pipe_state_change
        if cb is not None:
            cb("OBS_OFF")
        self.publish_status()

    # ---- 合规暂停与恢复漂移补偿 ----

    def on_paused(self, compliance_state: str = "SAFE", now_ms: int | None = None) -> None:
        now = self._clock_fn() if now_ms is None else int(now_ms)
        with self._lock:
            self._snapshot.compliance_state = compliance_state
            if self._snapshot.paused_at_ms is None:
                self._snapshot.paused_at_ms = now
            if self._snapshot.video is not None:
                self._snapshot.video.paused = True
            self._snapshot.seq += 1
        self.publish_status()

    def on_recovered(
        self,
        now_ms: int | None = None,
        *,
        scheduler: SchedulerPort | None = None,
    ) -> int:
        now = self._clock_fn() if now_ms is None else int(now_ms)
        sched = scheduler if scheduler is not None else self._scheduler

        # 严格遵守锁序：SceneController._lock -> PlayoutExecutor._lock
        machine = sched.get_current_machine() if sched is not None else None
        paused_delta = 0
        need_obs_sync = False

        with self._lock:
            paused_at = self._snapshot.paused_at_ms
            if paused_at is not None:
                paused_delta = max(0, now - paused_at)
            self._snapshot.paused_at_ms = None
            self._snapshot.compliance_state = "AI_LIVE"

            if self._snapshot.video is not None:
                self._snapshot.video.paused = False
                if paused_delta > 0:
                    self._snapshot.video.started_at_ms += paused_delta
                    self._snapshot.video.cursor_ms = min(
                        self._snapshot.video.duration_ms,
                        max(0, now - self._snapshot.video.started_at_ms),
                    )
            if self._snapshot.audio.bgm_clip_id and paused_delta > 0:
                self._snapshot.audio.started_at_ms += paused_delta
                self._snapshot.audio.audio_cursor_ms = min(
                    self._snapshot.audio.duration_ms,
                    max(0, now - self._snapshot.audio.started_at_ms),
                )
            if self._snapshot.audio.general_audio_event is not None and paused_delta > 0:
                self._snapshot.audio.general_audio_ends_at_ms += paused_delta

            self._snapshot.seq += 1
            need_obs_sync = self._snapshot.obs_pipe_state == "OBS_STREAMING"

        if paused_delta > 0 and sched is not None:
            sched_lock = getattr(sched, "_lock", None)
            if sched_lock is not None:
                with sched_lock:
                    if getattr(sched, "last_cold_switch_ms", 0) > 0:
                        sched.last_cold_switch_ms += paused_delta
                    if machine is not None and getattr(machine, "music_started_at", 0.0) > 0:
                        machine.music_started_at += float(paused_delta)
            else:
                if getattr(sched, "last_cold_switch_ms", 0) > 0:
                    sched.last_cold_switch_ms += paused_delta
                if machine is not None and getattr(machine, "music_started_at", 0.0) > 0:
                    machine.music_started_at += float(paused_delta)

        self.publish_status()
        if need_obs_sync and self._obs_adapter is not None:
            self._enqueue_obs_resync(request_id=f"recover-{now}")
        return paused_delta

    # ---- 动作执行 ----

    def execute_actions(
        self,
        actions: Sequence[Any],
        *,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for action in actions:
            results.append(self.execute_action(action, request_id=request_id))
        return results

    def execute_action(
        self,
        action: Any,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        action_type = getattr(action, "type", "")
        req_id = (
            request_id
            or getattr(action, "request_id", None)
            or f"auto-{self._clock_fn()}"
        )
        now = self._clock_fn()

        sched = self._scheduler
        machine = sched.get_current_machine() if sched is not None else None
        bundle_info = sched.get_bundle_state_info() if sched is not None else {}
        bundle_version = (
            bundle_info.get("bundle_version")
            or ((self._active_getter() or {}).get("bundle_version") if self._active_getter else None)
            or ""
        )
        phase_val = str(bundle_info.get("phase") or "main_loop")

        if action_type == "queue_ending":
            reason = "ending"
        elif action_type == "play_music":
            reason = "music"
        elif phase_val in ("opening", "ending"):
            reason = phase_val
        else:
            reason = "main_loop"

        if action_type in ("play_clip", "queue_ending"):
            clip_id = str(getattr(action, "clip_id", "") or "")
            if not clip_id:
                return {"accepted": False, "action_type": action_type, "error": "missing clip_id"}

            clip_type = self._resolve_clip_type(
                bundle_version, clip_id, action_type=action_type, phase_val=phase_val
            )
            duration_ms = self._resolve_clip_duration_ms(
                bundle_version,
                clip_id,
                default_ms=self._default_video_duration_ms(),
            )
            media_url = f"/api/preview/{bundle_version}/{clip_id}" if bundle_version else f"/api/preview/{clip_id}"

            with self._lock:
                self._snapshot.bundle_version = bundle_version or self._snapshot.bundle_version
                self._snapshot.phase = phase_val
                self._snapshot.video = VideoTrackState(
                    bundle_version=bundle_version,
                    clip_id=clip_id,
                    clip_type=clip_type,
                    media_url=media_url,
                    started_at_ms=now,
                    duration_ms=duration_ms,
                    cursor_ms=0,
                    paused=self._snapshot.compliance_state != "AI_LIVE",
                )
                self._snapshot.seq += 1
                seq = self._snapshot.seq
                self._video_seq += 1
                self._finished_video_seq = -1

            if machine is not None:
                machine.current_clip_id = clip_id

            self._publish_ws("video_play", {
                "bundle_version": bundle_version,
                "clip_id": clip_id,
                "clip_type": clip_type,
                "url": media_url,
                "cursor_ms": 0,
                "duration_ms": duration_ms,
                "muted": True,
                "reason": reason,
                "event_id": req_id,
                "seq": seq,
            })

            if self._obs_adapter is not None:
                active_snap = self._active_getter() if self._active_getter else (
                    {"bundle_version": bundle_version} if bundle_version else None
                )
                self._worker.enqueue(_ObsPipeTask(
                    kind="video",
                    request_id=req_id,
                    fn=lambda: self._obs_adapter.switch_clip(
                        clip_id,
                        self._bundles_dir,
                        active_snap,
                        req_id,
                        muted=bool(getattr(action, "muted", True)),
                        is_music=False,
                    ),
                ))

            return {
                "accepted": True,
                "action_type": action_type,
                "clip_id": clip_id,
                "clip_type": clip_type,
                "duration_ms": duration_ms,
                "seq": seq,
            }

        if action_type == "play_music":
            clip_id = str(getattr(action, "clip_id", "") or "")
            if not clip_id:
                return {"accepted": False, "action_type": action_type, "error": "missing clip_id"}

            duration_ms = self._resolve_clip_duration_ms(
                bundle_version,
                clip_id,
                default_ms=_DEFAULT_BGM_DURATION_MS,
            )
            bgm_url = f"/api/preview/{bundle_version}/{clip_id}" if bundle_version else f"/api/preview/{clip_id}"
            loop_flag = bool(getattr(action, "loop", False))
            fade_in = bool(getattr(action, "fade_in", False))

            with self._lock:
                self._snapshot.bundle_version = bundle_version or self._snapshot.bundle_version
                self._snapshot.audio.bgm_bundle_version = bundle_version
                self._snapshot.audio.bgm_clip_id = clip_id
                self._snapshot.audio.bgm_url = bgm_url
                self._snapshot.audio.started_at_ms = now
                self._snapshot.audio.duration_ms = duration_ms
                self._snapshot.audio.audio_cursor_ms = 0
                self._snapshot.audio.bgm_ended = False
                self._snapshot.audio.duck_db = (
                    0.0 if self._snapshot.audio.general_audio_event is None else _DUCK_DB
                )
                self._snapshot.seq += 1
                seq = self._snapshot.seq
                duck_db = self._snapshot.audio.duck_db

            self._publish_ws("audio_play", {
                "bundle_version": bundle_version,
                "clip_id": clip_id,
                "url": bgm_url,
                "audio_cursor_ms": 0,
                "duration_ms": duration_ms,
                "loop": loop_flag,
                "fade_in": fade_in,
                "duck_db": duck_db,
                "reason": reason,
                "event_id": req_id,
                "seq": seq,
            })

            if self._obs_adapter is not None:
                active_snap = self._active_getter() if self._active_getter else (
                    {"bundle_version": bundle_version} if bundle_version else None
                )
                self._worker.enqueue(_ObsPipeTask(
                    kind="audio",
                    request_id=req_id,
                    fn=lambda: self._obs_adapter.play_music_clip(
                        clip_id,
                        self._bundles_dir,
                        active_snap,
                        req_id,
                        loop=loop_flag,
                        fade_in=fade_in,
                    ),
                ))

            return {
                "accepted": True,
                "action_type": action_type,
                "clip_id": clip_id,
                "duration_ms": duration_ms,
                "seq": seq,
            }

        if action_type == "play_general_audio":
            event_type = str(getattr(action, "event_type", "") or "").strip()
            event_count = max(1, _non_neg_int(getattr(action, "count", 1)))
            candidates = resolve_general_audio_candidates(
                event_type,
                self._bundles_dir,
                policy=self._policy,
                general_audio_dir=self._general_audio_dir,
            )
            if not candidates:
                # 缺失资产：绝不设 duck_db = -12.0，防止卡在鸭降态
                return {
                    "accepted": False,
                    "action_type": action_type,
                    "event_type": event_type,
                    "error": "general audio asset not found",
                }

            cooldown_s = max((c.cooldown_s for c in candidates), default=0)
            cooldown_ms = cooldown_s * 1000
            if event_type == "user_like":
                threshold = max((c.accumulated_likes for c in candidates), default=0)
            elif event_type == "user_gift":
                threshold = max((c.accumulated_gifts for c in candidates), default=0)
            else:
                threshold = 0

            with self._lock:
                # 1. 累计计数：即使当前正在播放其他音频也正常计入，避免丢统计
                if threshold > 0:
                    acc = self._general_accumulated.get(event_type, 0) + event_count
                    self._general_accumulated[event_type] = acc
                    if acc < threshold:
                        return {
                            "accepted": False,
                            "action_type": action_type,
                            "event_type": event_type,
                            "skipped": "accumulation_not_reached",
                            "accumulated": acc,
                            "threshold": threshold,
                        }

                # 2. 播中防打断：正在播放中的互动音频绝不能被新事件掐断
                if (
                    self._snapshot.audio.general_audio_event is not None
                    and self._snapshot.audio.general_audio_ends_at_ms > now
                ):
                    return {
                        "accepted": False,
                        "action_type": action_type,
                        "event_type": event_type,
                        "skipped": "general_audio_playing",
                        "playing_event": self._snapshot.audio.general_audio_event,
                    }

                # 3. 冷却时间校验（按 manifest.json 配置的 cooldown 秒数）
                last_played = self._general_last_played_ms.get(event_type)
                if cooldown_ms > 0 and last_played is not None and (now - last_played) < cooldown_ms:
                    return {
                        "accepted": False,
                        "action_type": action_type,
                        "event_type": event_type,
                        "skipped": "cooldown_active",
                        "remaining_ms": cooldown_ms - (now - last_played),
                    }

                # 4. 多话术防连播挑选
                last_cid = self._general_last_clip_id.get(event_type, "")
                pool = [c for c in candidates if c.clip_id != last_cid] if len(candidates) > 1 else candidates
                chosen = random.choice(pool or candidates)

                gen_duration_ms = chosen.duration_ms
                if len(candidates) > 1 and chosen.bundle_version and chosen.clip_id:
                    gen_url = f"/api/preview/{chosen.bundle_version}/{chosen.clip_id}"
                else:
                    gen_url = f"/api/preview/general/{event_type}"

                self._general_last_played_ms[event_type] = now
                if threshold > 0:
                    self._general_accumulated[event_type] = 0
                self._general_last_clip_id[event_type] = chosen.clip_id

                self._snapshot.audio.duck_db = _DUCK_DB
                self._snapshot.audio.general_audio_event = event_type
                self._snapshot.audio.general_audio_url = gen_url
                self._snapshot.audio.general_audio_ends_at_ms = now + gen_duration_ms
                self._snapshot.seq += 1
                seq = self._snapshot.seq

            self._publish_ws("general_audio", {
                "event_type": event_type,
                "clip_id": chosen.clip_id,
                "url": gen_url,
                "duration_ms": gen_duration_ms,
                "duck_db": _DUCK_DB,
                "event_id": req_id,
                "seq": seq,
            })

            if self._obs_adapter is not None:
                active_snap = self._active_getter() if self._active_getter else None
                adapter_fn = self._obs_adapter.play_general_audio
                try:
                    params = inspect.signature(adapter_fn).parameters
                    supports_audio_path = "audio_path" in params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                    )
                except (TypeError, ValueError):
                    supports_audio_path = False
                if supports_audio_path:
                    chosen_path = chosen.path
                    self._worker.enqueue(_ObsPipeTask(
                        kind="general_audio",
                        request_id=req_id,
                        fn=lambda: adapter_fn(
                            event_type,
                            self._bundles_dir,
                            active_snap,
                            req_id,
                            audio_path=chosen_path,
                        ),
                    ))
                else:
                    self._worker.enqueue(_ObsPipeTask(
                        kind="general_audio",
                        request_id=req_id,
                        fn=lambda: adapter_fn(
                            event_type,
                            self._bundles_dir,
                            active_snap,
                            req_id,
                        ),
                    ))

            return {
                "accepted": True,
                "action_type": action_type,
                "event_type": event_type,
                "clip_id": chosen.clip_id,
                "duration_ms": gen_duration_ms,
                "seq": seq,
            }

        if action_type == "duck_music":
            with self._lock:
                self._snapshot.audio.duck_db = _DUCK_DB
                self._snapshot.seq += 1
                seq = self._snapshot.seq
            self._publish_ws("audio_duck", {
                "target": "bgm",
                "duck_db": _DUCK_DB,
                "fade_ms": 120,
                "seq": seq,
            })
            if self._obs_adapter is not None:
                self._worker.enqueue(_ObsPipeTask(
                    kind="duck",
                    request_id=req_id,
                    fn=lambda: self._obs_adapter.duck_music(120),
                ))
            return {"accepted": True, "action_type": action_type, "seq": seq}

        if action_type == "restore_music":
            with self._lock:
                self._snapshot.audio.duck_db = 0.0
                self._snapshot.audio.general_audio_event = None
                self._snapshot.audio.general_audio_url = None
                self._snapshot.audio.general_audio_ends_at_ms = 0
                self._snapshot.seq += 1
                seq = self._snapshot.seq
            self._publish_ws("audio_restore", {
                "target": "bgm",
                "duck_db": 0.0,
                "fade_ms": 120,
                "seq": seq,
            })
            if self._obs_adapter is not None:
                self._worker.enqueue(_ObsPipeTask(
                    kind="restore",
                    request_id=req_id,
                    fn=lambda: self._obs_adapter.restore_music(120),
                ))
            return {"accepted": True, "action_type": action_type, "seq": seq}

        if action_type == "obs_transition":
            transition = str(getattr(action, "transition", "crossfade") or "crossfade")
            fade_out = bool(getattr(action, "fade_out", False))
            duration_ms = int(getattr(action, "duration_ms", 500) or 500)
            seq: int | None = None
            if fade_out:
                with self._lock:
                    self._snapshot.audio.duck_db = -60.0
                    self._snapshot.seq += 1
                    seq = self._snapshot.seq
                self._publish_ws("audio_duck", {
                    "target": "bgm",
                    "duck_db": -60.0,
                    "fade_ms": duration_ms,
                    "seq": seq,
                })
            apply_fn = getattr(self._obs_adapter, "apply_transition", None)
            if callable(apply_fn):
                self._worker.enqueue(_ObsPipeTask(
                    kind="transition",
                    request_id=req_id,
                    fn=lambda: apply_fn(
                        transition,
                        duration_ms=duration_ms,
                        fade_out=fade_out,
                    ),
                ))
            res: dict[str, Any] = {
                "accepted": True,
                "action_type": action_type,
                "transition": transition,
                "fade_out": fade_out,
                "duration_ms": duration_ms,
            }
            if seq is not None:
                res["seq"] = seq
            return res

        if action_type == "switch_bundle":
            target_bundle = str(getattr(action, "target_bundle", "") or "")
            if sched is None or not target_bundle:
                return {"accepted": False, "action_type": action_type, "error": "missing scheduler or target_bundle"}
            ok = bool(sched.switch_to_bundle(target_bundle, skip_ending=True))
            return {"accepted": ok, "action_type": action_type, "target_bundle": target_bundle}

        self._publish_ws("alert", {
            "kind": "unknown_action",
            "request_id": req_id,
            "action_type": action_type,
        })
        return {"accepted": False, "action_type": action_type, "error": f"unknown action type: {action_type}"}

    # ---- PlayoutClock Tick 引擎 ----

    def tick(self, now_ms: int | None = None) -> None:
        now = self._clock_fn() if now_ms is None else int(now_ms)
        sched = self._scheduler

        need_status = False
        restore_seq: int | None = None
        finished_clip: tuple[str, str] | None = None
        compliance_paused = False

        with self._lock:
            snap = self._snapshot
            if snap.compliance_state != "AI_LIVE":
                compliance_paused = True
                if snap.paused_at_ms is None:
                    snap.paused_at_ms = now
                if snap.video is not None:
                    snap.video.paused = True
                if self._last_1s_tick_ms == 0 or now - self._last_1s_tick_ms >= 1000:
                    self._last_1s_tick_ms = now
                    need_status = True
            else:
                # 1. 更新视频游标与检查到期
                if snap.video is not None:
                    snap.video.paused = False
                    dur = snap.video.duration_ms
                    if dur <= 0:
                        dur = self._default_video_duration_ms()
                        snap.video.duration_ms = dur
                    elapsed = max(0, now - snap.video.started_at_ms)
                    snap.video.cursor_ms = min(dur, elapsed)
                    if elapsed >= dur and self._finished_video_seq != self._video_seq:
                        self._finished_video_seq = self._video_seq
                        finished_clip = (snap.video.clip_id, snap.video.clip_type)

                # 2. 更新 BGM 游标与封顶
                if snap.audio.bgm_clip_id:
                    if snap.audio.duration_ms <= 0:
                        snap.audio.duration_ms = _DEFAULT_BGM_DURATION_MS
                    bgm_elapsed = max(0, now - snap.audio.started_at_ms)
                    if bgm_elapsed >= snap.audio.duration_ms:
                        snap.audio.audio_cursor_ms = snap.audio.duration_ms
                        snap.audio.bgm_ended = True
                    else:
                        snap.audio.audio_cursor_ms = bgm_elapsed

                # 3. 通用互动音频到期自动恢复
                if (
                    snap.audio.general_audio_event is not None
                    and snap.audio.general_audio_ends_at_ms > 0
                    and now >= snap.audio.general_audio_ends_at_ms
                ):
                    snap.audio.general_audio_event = None
                    snap.audio.general_audio_url = None
                    snap.audio.general_audio_ends_at_ms = 0
                    snap.audio.duck_db = 0.0
                    snap.seq += 1
                    restore_seq = snap.seq

                # 4. 1s 常驻节拍
                if self._last_1s_tick_ms == 0 or now - self._last_1s_tick_ms >= 1000:
                    self._last_1s_tick_ms = now
                    need_status = True

        # 已完全释放 PlayoutExecutor._lock，按全局锁序执行外部回调与广播
        if restore_seq is not None:
            self._publish_ws("audio_restore", {
                "target": "bgm",
                "duck_db": 0.0,
                "fade_ms": 120,
                "seq": restore_seq,
            })
            if self._obs_adapter is not None:
                self._worker.enqueue(_ObsPipeTask(
                    kind="restore",
                    request_id=f"auto-restore-{now}",
                    fn=lambda: self._obs_adapter.restore_music(120),
                ))

        if compliance_paused:
            if need_status:
                self.publish_status()
            return

        if finished_clip is not None and sched is not None:
            clip_id, clip_type = finished_clip
            with self.suppress_action_callback():
                actions = sched.on_clip_finished(clip_id, clip_type)
            if actions:
                self.execute_actions(actions, request_id=f"clip-end-{clip_id}-{now}")

        if need_status:
            if sched is not None:
                with self.suppress_action_callback():
                    cold_actions = sched.check_cold_scene(now_ms=now)
                if cold_actions:
                    self.execute_actions(cold_actions, request_id=f"cold-{now}")
            self._sync_scheduler_view()
            self.publish_status()

    # ---- 内部辅助 ----

    def _sync_scheduler_view(self) -> None:
        sched = self._scheduler
        if sched is None:
            return
        info = sched.get_bundle_state_info()
        with self._lock:
            if info.get("bundle_version"):
                self._snapshot.bundle_version = str(info["bundle_version"])
            if info.get("phase"):
                self._snapshot.phase = str(info["phase"])

    def _publish_ws(self, kind: str, data: dict[str, Any]) -> None:
        hub = self._ws_hub
        if hub is not None:
            hub.publish(kind, data)

    def _emit_worker_error(self, request_id: str, error: str) -> None:
        self._publish_ws("alert", {
            "kind": "obs_worker_error",
            "request_id": request_id,
            "error": error,
        })

    def _enqueue_obs_resync(self, request_id: str) -> None:
        adapter = self._obs_adapter
        if adapter is None:
            return
        sync_fn = getattr(adapter, "sync_from_snapshot", None)
        if callable(sync_fn):
            snap = self.snapshot()
            self._worker.enqueue(_ObsPipeTask(
                kind="sync",
                force_sync=True,
                request_id=request_id,
                fn=lambda: sync_fn(snap, self._bundles_dir, request_id),
            ))
            return
        # 兼容尚未升级的 T6 streamer：恢复静音状态
        self._worker.enqueue(_ObsPipeTask(
            kind="restore",
            force_sync=True,
            request_id=request_id,
            fn=lambda: adapter.restore_music(120),
        ))

    def _default_video_duration_ms(self) -> int:
        val = self._policy.get("clip_duration_s", 8)
        try:
            sec = float(val)
        except (TypeError, ValueError):
            sec = 8.0
        ms = int(round(sec * 1000))
        return ms if ms > 0 else _DEFAULT_VIDEO_DURATION_MS

    def _load_bundle_clips_meta(self, bundle_version: str) -> dict[str, dict[str, Any]]:
        if not bundle_version:
            return {}
        cached = self._manifest_cache.get(bundle_version)
        if cached is not None:
            return cached
        m_path = self._bundles_dir / bundle_version / "manifest.json"
        if not m_path.is_file():
            return {}
        try:
            manifest = json.loads(m_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        meta: dict[str, dict[str, Any]] = {}
        for clip in manifest.get("clips") or []:
            if isinstance(clip, dict) and clip.get("clip_id"):
                meta[str(clip["clip_id"])] = clip
        self._manifest_cache[bundle_version] = meta
        return meta

    def _resolve_clip_type(
        self,
        bundle_version: str,
        clip_id: str,
        *,
        action_type: str,
        phase_val: str,
    ) -> Literal["opening", "main", "ending"]:
        if action_type == "queue_ending":
            return "ending"
        meta = self._load_bundle_clips_meta(bundle_version).get(clip_id, {})
        raw_type = str(meta.get("clip_type") or "").strip().lower()
        if raw_type in ("opening", "main", "ending"):
            return raw_type  # type: ignore[return-value]
        if phase_val == "opening":
            return "opening"
        if phase_val == "ending":
            return "ending"
        return "main"

    def _resolve_clip_duration_ms(
        self,
        bundle_version: str,
        clip_id: str,
        *,
        default_ms: int,
    ) -> int:
        meta = self._load_bundle_clips_meta(bundle_version).get(clip_id, {})
        raw = meta.get("duration_ms")
        try:
            ms = int(raw or 0)
        except (TypeError, ValueError):
            ms = 0
        if ms > 0:
            return ms

        rel = str(
            meta.get("media_path")
            or meta.get("file_path")
            or meta.get("path")
            or ""
        ).strip()
        if rel and bundle_version:
            clip_path = (self._bundles_dir / bundle_version / rel).resolve()
            probed = media_probe.probe_duration_ms(
                clip_path, metadata=meta, default_ms=default_ms
            )
            if probed > 0:
                return probed
        return default_ms


class PlayoutClock:
    """0.1s Tick 后台驱动时钟。"""

    def __init__(
        self,
        executor: PlayoutExecutor,
        *,
        tick_interval_s: float = 0.1,
    ) -> None:
        self._executor = executor
        self._tick_interval_s = max(0.01, float(tick_interval_s))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="playout-clock", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def join(self, timeout: float = 1.0) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def _run(self) -> None:
        while not self._stop_event.wait(self._tick_interval_s):
            try:
                self._executor.tick()
            except Exception as exc:
                log.debug("PlayoutClock tick error: %s", exc)
