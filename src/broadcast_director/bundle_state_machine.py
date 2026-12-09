"""Bundle 状态机：管理单个 bundle 的完整生命周期

状态流转：
  IDLE → ENTERING (opening + music) → MAIN (事件驱动)
    → EXITING (ending) → TRANSITIONING → (下一 bundle ENTERING)
    ↘️ on_music_end → 冷场检测 → 可能切换
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from infra.timebase import wall_ms

from .bundle_playback_state import (
    BundleManifest as _BundleManifest,
)
from .bundle_playback_state import (
    BundlePhase as _BundlePhase,
)
from .bundle_playback_state import (
    BundlePlaybackState as _BundlePlaybackState,
)
from .bundle_playback_state import (
    ScheduleAction as _ScheduleAction,
)
from .bundle_playback_state import (
    load_bundle_manifest as _load_bundle_manifest,
)
from .selector import pick_next_bundle_cold

log = logging.getLogger(__name__)


class BundlePhase(Enum):
    IDLE = "idle"                    # 未激活
    ENTERING = "entering"            # 进入中：播放 opening + 启动 music
    MAIN = "main"                    # 主阶段：事件驱动选片
    EXITING = "exiting"              # 退出中：播放 ending
    TRANSITIONING = "transitioning"  # 切换过渡中


@dataclass
class BundleContext:
    bundle_version: str
    bundle_group: str
    bundle_group_code: str
    phase: BundlePhase = BundlePhase.IDLE
    current_clip_id: Optional[str] = None
    current_video_clip_id: Optional[str] = None
    current_music_clip_id: Optional[str] = None
    music_clip_id: Optional[str] = None
    opening_clip_id: Optional[str] = None
    ending_clip_id: Optional[str] = None
    main_special_clips: list[str] = field(default_factory=list)
    main_general_clips: list[str] = field(default_factory=list)
    supports_general_overlay: bool = False
    interruptible: bool = True  # bundle 级别默认允许打断
    # 冷场相关配置（从 manifest 读取）
    cold_scene_strategy: str = "round_robin"
    cold_scene_config: dict = field(default_factory=dict)
    cold_scene_trigger_ms: int = 5000
    music_duration_ms: int = 0


class BundleStateMachine:
    """单个 Bundle 的状态机"""

    def __init__(
        self,
        bundles_dir: Path,
        bundle_version: str,
        active_getter: Callable[[], dict | None],
        on_play_clip: Callable[[str, dict, str], None],
        on_music_end: Callable[[str], None],
        on_switch_complete: Callable[[str], None],
    ):
        self.bundles_dir = bundles_dir
        self.bundle_version = bundle_version
        self.active_getter = active_getter
        self.on_play_clip = on_play_clip          # 回调：播放视频 clip
        self.on_music_end = on_music_end          # 回调：音乐结束触发冷场检测
        self.on_switch_complete = on_switch_complete  # 回调：ending 播放完成，通知场景控制器切换
        self.context = self._load_context()
        self._ending_complete_callback: Optional[Callable] = None

        # 冷场运行时状态
        self._cold_scene_triggered: bool = False
        self._music_started_at: float = 0.0

    def _load_context(self) -> BundleContext:
        """从 manifest 解析 clip 分类"""
        manifest_path = self.bundles_dir / self.bundle_version / "manifest.json"
        if not manifest_path.exists():
            log.warning(f"Manifest not found: {manifest_path}")
            return BundleContext(
                bundle_version=self.bundle_version,
                bundle_group="unknown",
                bundle_group_code="unknown",
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        ctx = BundleContext(
            bundle_version=self.bundle_version,
            bundle_group=manifest.get("bundle_group", "unknown"),
            bundle_group_code=manifest.get("bundle_group_code", "unknown"),
            supports_general_overlay=manifest.get("supports_general_overlay", False),
            interruptible=manifest.get("interruptible", True),
            # 冷场相关配置
            cold_scene_strategy=manifest.get("cold_scene_strategy", "round_robin"),
            cold_scene_config=manifest.get("cold_scene_config", {}),
            cold_scene_trigger_ms=manifest.get("cold_scene_trigger_ms", 5000),
        )

        for clip in manifest.get("clips", []):
            clip_id = clip.get("clip_id")
            clip_type = clip.get("clip_type", "main")
            main_sub_type = clip.get("main_sub_type")

            if clip_type == "opening":
                ctx.opening_clip_id = clip_id
            elif clip_type == "ending":
                ctx.ending_clip_id = clip_id
            elif clip_type == "music":
                ctx.music_clip_id = clip_id
                ctx.music_duration_ms = clip.get("duration_ms", 0)
            elif clip_type == "main":
                if main_sub_type == "special":
                    ctx.main_special_clips.append(clip_id)
                elif main_sub_type == "general":
                    ctx.main_general_clips.append(clip_id)

        log.info(
            f"Bundle {self.bundle_version} loaded: "
            f"opening={ctx.opening_clip_id}, music={ctx.music_clip_id}, "
            f"ending={ctx.ending_clip_id}, special={len(ctx.main_special_clips)}, "
            f"general={len(ctx.main_general_clips)}, supports_overlay={ctx.supports_general_overlay}, "
            f"cold_scene_strategy={ctx.cold_scene_strategy}, cold_scene_trigger_ms={ctx.cold_scene_trigger_ms}"
        )
        return ctx

    def enter(self) -> None:
        """on_enter_bundle：播放 opening(静音) + 启动 music(有声，一次性)"""
        if self.context.phase != BundlePhase.IDLE:
            log.warning(f"Bundle {self.bundle_version} not in IDLE phase, current: {self.context.phase}")
            return

        self.context.phase = BundlePhase.ENTERING
        active = self.active_getter()

        # 1. 播放 opening clip (静音)
        if self.context.opening_clip_id:
            log.info(f"Bundle {self.bundle_version}: playing opening clip {self.context.opening_clip_id}")
            self.on_play_clip(
                self.context.opening_clip_id,
                active,
                f"enter-opening-{wall_ms()}",
                muted=True,
            )
            self.context.current_clip_id = self.context.opening_clip_id
            self.context.current_video_clip_id = self.context.opening_clip_id

        # 2. 启动 music clip (有声，looping=False)
        if self.context.music_clip_id:
            log.info(f"Bundle {self.bundle_version}: starting music clip {self.context.music_clip_id}")
            self.on_play_clip(
                self.context.music_clip_id,
                active,
                f"enter-music-{wall_ms()}",
                muted=False,
                is_music=True,
            )
            self.context.current_music_clip_id = self.context.music_clip_id
            # 记录音乐开始时间，用于冷场检测
            self._music_started_at = wall_ms()
            self._cold_scene_triggered = False

        self.context.phase = BundlePhase.MAIN
        log.info(f"Bundle {self.bundle_version}: entered MAIN phase")

    def handle_event(
        self,
        intent: str,
        trigger_phrase: str = "",
        product_id: str = "",
        selector_indexes: dict | None = None,
        cooldown: dict | None = None,
        recent: list | None = None,
    ) -> dict:
        """MAIN 阶段事件处理：三层兜底策略返回 clip 选择结果

        Returns:
            dict with keys:
                - "layer": 1, 2, or 3 (three-layer fallback)
                - "picks": list of clip_ids to play
                - "reason": string description
                - "duck_music": bool (whether to duck background music)
                - "general_audio_triggered": bool (whether general audio was triggered)
        """
        if self.context.phase != BundlePhase.MAIN:
            log.debug(f"Bundle {self.bundle_version} not in MAIN phase: {self.context.phase}")
            return {
                "layer": 0, "picks": [], "reason": "not_in_main_phase",
                "duck_music": False, "general_audio_triggered": False,
            }

        # 导入 selector 以避免循环导入
        from shared_core.dispatch_index import IndexError_

        from . import selector

        # 判断三层兜底层级
        # Layer 1: 当前 clip 可打断 + 有 main.general
        # Layer 2: 当前 clip 不可打断 / 无 main.general
        # Layer 3: 当前 clip 自然结束（current_clip_id 为空）

        current_clip_playing = self.context.current_clip_id
        has_main_general = self.has_main_general()
        is_interruptible = self.is_bundle_interruptible()
        current_clip_recent = bool(current_clip_playing and recent and current_clip_playing in recent)

        # 只有特定 intent 触发三层兜底
        general_audio_intents = {
            "gift_thanks", "follow_thanks", "user_enter",
            "user_like", "user_gift", "user_share", "user_follow",
        }

        if intent not in general_audio_intents:
            # 非 General Audio 触发事件：正常选择 main.special + main.general
            evt = {"intent": intent, "trigger_phrase": trigger_phrase, "product_id": product_id}
            try:
                picks, reason = selector.pick_composed_with_reason(
                    evt, selector_indexes, cooldown or {}, recent or [])
                return {
                    "layer": 1, "picks": picks,
                    "reason": reason or "normal_selection",
                    "duck_music": False, "general_audio_triggered": False,
                }
            except IndexError_ as e:
                return {
                    "layer": 1, "picks": [], "reason": str(e),
                    "duck_music": False, "general_audio_triggered": False,
                }

        # General Audio 触发事件：应用三层兜底
        if current_clip_recent:
            # 当前有 clip 正在播放
            if is_interruptible and has_main_general:
                # Layer 1: 当前 clip 可打断 + 有 main.general
                # 优先选择 main.general (ack role) clips
                evt = {"intent": intent, "trigger_phrase": trigger_phrase, "product_id": product_id}
                try:
                    picks, reason = selector.pick_composed_with_reason(
                        evt, selector_indexes, cooldown or {}, recent or [])
                    main_general_clips = self.get_main_general_clips()
                    if main_general_clips:
                        general_picks = [c for c in picks if c in main_general_clips]
                        other_picks = [c for c in picks if c not in main_general_clips]
                        picks = general_picks + other_picks
                    return {
                        "layer": 1, "picks": picks,
                        "reason": reason or "layer1_interruptible_general",
                        "duck_music": True, "general_audio_triggered": True,
                    }
                except IndexError_ as e:
                    return {
                        "layer": 1, "picks": [], "reason": str(e),
                        "duck_music": True, "general_audio_triggered": True,
                    }
            else:
                # Layer 2: 当前 clip 不可打断 / 无 main.general
                # 不切视频，仅播放 General Audio（由 GeneralAudioManager 处理）
                return {
                    "layer": 2, "picks": [],
                    "reason": "layer2_non_interruptible_or_no_general",
                    "duck_music": False, "general_audio_triggered": True,
                }
        else:
            # Layer 3: 当前 clip 自然结束（current_clip_id 为空或不在 recent 中）
            # 插入 main.general (若有) + 音乐鸭降 + General Audio
            evt = {"intent": intent, "trigger_phrase": trigger_phrase, "product_id": product_id}
            try:
                picks, reason = selector.pick_composed_with_reason(
                    evt, selector_indexes, cooldown or {}, recent or [])
                main_general_clips = self.get_main_general_clips()
                if main_general_clips:
                    general_picks = [c for c in picks if c in main_general_clips]
                    other_picks = [c for c in picks if c not in main_general_clips]
                    picks = general_picks + other_picks
                    return {
                        "layer": 3, "picks": picks,
                        "reason": reason or "layer3_natural_end",
                        "duck_music": True, "general_audio_triggered": True,
                    }
                else:
                    return {
                        "layer": 3, "picks": picks,
                        "reason": reason or "layer3_no_general",
                        "duck_music": False, "general_audio_triggered": True,
                    }
            except IndexError_ as e:
                return {
                    "layer": 3, "picks": [], "reason": str(e),
                    "duck_music": False, "general_audio_triggered": True,
                }

    def has_main_general(self) -> bool:
        """当前 bundle 是否有 main.general clip"""
        return len(self.context.main_general_clips) > 0

    def get_main_general_clips(self) -> list[str]:
        """获取 main.general clip 列表"""
        return self.context.main_general_clips.copy()

    def get_main_special_clips(self) -> list[str]:
        """获取 main.special clip 列表"""
        return self.context.main_special_clips.copy()

    def is_bundle_interruptible(self) -> bool:
        """bundle 级别是否允许打断"""
        return self.context.interruptible

    def request_switch(self) -> None:
        """request_switch：播放 ending(静音) → 等待结束 → 触发场景切换回调"""
        if self.context.phase in (BundlePhase.EXITING, BundlePhase.TRANSITIONING):
            log.warning(f"Bundle {self.bundle_version} already exiting/transitioning")
            return

        self.context.phase = BundlePhase.EXITING
        active = self.active_getter()

        if self.context.ending_clip_id:
            log.info(f"Bundle {self.bundle_version}: playing ending clip {self.context.ending_clip_id}")
            # 播放 ending clip (静音)，通过 watch_media 检测结束后回调
            self._ending_complete_callback = self._on_ending_complete
            self.on_play_clip(
                self.context.ending_clip_id,
                active,
                f"exit-ending-{wall_ms()}",
                muted=True,
            )
            self.context.current_clip_id = self.context.ending_clip_id
            self.context.current_video_clip_id = self.context.ending_clip_id
        else:
            # 无 ending 直接触发切换完成
            log.info(f"Bundle {self.bundle_version}: no ending clip, immediate switch complete")
            self._on_ending_complete()

    def _on_ending_complete(self) -> None:
        """ending 播放完成：先复位回 IDLE 保证可重入，再通知场景控制器切换到下一 bundle"""
        log.info(f"Bundle {self.bundle_version}: ending complete, notifying switch complete")
        self._ending_complete_callback = None
        self.context.current_clip_id = None
        self.context.current_video_clip_id = None
        self.context.current_music_clip_id = None
        self.context.phase = BundlePhase.IDLE
        self.on_switch_complete(self.bundle_version)

    def on_clip_ended(self, clip_id: str) -> None:
        """clip 播放结束回调（独立追踪视频与音乐通道）"""
        if self.context.current_clip_id == clip_id:
            self.context.current_clip_id = None
        if self.context.current_video_clip_id == clip_id:
            self.context.current_video_clip_id = None
        if self.context.current_music_clip_id == clip_id:
            self.context.current_music_clip_id = None

        # 如果是 ending clip 结束，触发切换完成（无论是否为 current_clip_id）
        if clip_id == self.context.ending_clip_id and self._ending_complete_callback:
            self._ending_complete_callback()

        # 如果是 music clip 结束，触发冷场检测（独立音乐通道，不受视频 current_clip_id 干扰）
        if clip_id == self.context.music_clip_id:
            log.info(f"Bundle {self.bundle_version}: music clip ended, triggering cold scene check")
            self.on_music_end(self.bundle_version)

    def on_music_ended(self) -> None:
        """音乐播完回调：触发冷场检测（由 on_clip_ended 调用）"""
        self.on_music_end(self.bundle_version)

    def check_cold_scene_trigger(self) -> bool:
        """检查冷场触发：音乐剩余 <= cold_scene_trigger_ms 且未触发过

        每帧/定时器调用。返回 True 表示应触发冷场切换。
        """
        if self._cold_scene_triggered:
            return False
        if self.context.phase != BundlePhase.MAIN:
            return False
        if not self.context.music_clip_id or self.context.music_duration_ms <= 0:
            return False

        elapsed_ms = wall_ms() - self._music_started_at
        remaining_ms = self.context.music_duration_ms - elapsed_ms

        if remaining_ms <= self.context.cold_scene_trigger_ms:
            self._cold_scene_triggered = True
            log.info(f"Bundle {self.bundle_version}: cold scene triggered, remaining_ms={remaining_ms}")
            return True

        return False

    def get_music_remaining_ms(self) -> int:
        """获取音乐剩余毫秒数（用于状态显示）"""
        if not self.context.music_clip_id or self.context.music_duration_ms <= 0:
            return 0
        elapsed_ms = wall_ms() - self._music_started_at
        remaining = self.context.music_duration_ms - elapsed_ms
        return max(0, int(remaining))

    def is_cold_scene_triggered(self) -> bool:
        """检查冷场是否已触发"""
        return self._cold_scene_triggered

    def get_current_phase(self) -> BundlePhase:
        return self.context.phase

    def get_context(self) -> BundleContext:
        return self.context


class SceneController:
    """场景控制器：管理场景内多个 bundle 的切换（使用新架构 BundlePlaybackState）"""

    def __init__(
        self,
        scene_key: str,
        bundles_dir: Path,
        bundle_groups: list[dict],  # [{"name": "...", "bundle_version": "..."}]
        active_getter: Callable[[], dict | None],
        on_action: Callable[[_ScheduleAction], None],
        on_music_end: Callable[[str], None] | None = None,
        on_scene_switch: Callable[[str], None] | None = None,
        on_bundle_activated: Optional[Callable[[str], None]] = None,
        scene_config: Any = None,
        require_all_roles: bool = True,
    ):
        self.scene_key = scene_key
        self.bundles_dir = bundles_dir
        self.bundle_groups = bundle_groups
        self.active_getter = active_getter
        self.on_action = on_action
        self.on_music_end = on_music_end
        self.on_scene_switch = on_scene_switch
        self.on_bundle_activated = on_bundle_activated
        self.scene_config = scene_config
        self.require_all_roles = require_all_roles
        self.cold_scene_trigger_ms: int = 30000
        self.cold_scene_min_interval_ms: int = 60000
        self.last_cold_switch_ms: int = 0
        self._lock = threading.RLock()

        # 新架构：使用 BundlePlaybackState
        self.machines: dict[str, _BundlePlaybackState] = {}
        self.current_machine: Optional[_BundlePlaybackState] = None
        self._init_machines()
        self.apply_scene_policy(scene_config)

    def apply_scene_policy(self, scene_config: Any) -> None:
        """把 config/scenes.json 的策略与阈值应用到所有状态机。

        scenes.json 是唯一来源；bundle manifest 的同名字段仅在配置缺失时回退，
        此处显式覆盖，避免 manifest 与场景配置各说一套。
        """
        with self._lock:
            self.scene_config = scene_config
            self.cold_scene_trigger_ms = int(getattr(
                scene_config, "cold_scene_trigger_ms", 30000) or 30000)
            self.cold_scene_min_interval_ms = int(getattr(
                scene_config, "cold_scene_min_interval_ms", 60000) or 60000)
            strategy = getattr(scene_config, "cold_scene_strategy", None) or "round_robin"
            config = getattr(scene_config, "cold_scene_config", None) or {}
            for machine in self.machines.values():
                machine.manifest.cold_scene_strategy = strategy
                machine.manifest.cold_scene_config = config
                machine.manifest.cold_scene_trigger_ms = self.cold_scene_trigger_ms

    def _init_machines(self) -> None:
        """初始化所有 bundle 的状态机"""
        for group in self.bundle_groups:
            version = group.get("bundle_version")
            if not version:
                continue
            # 从磁盘加载 manifest
            try:
                manifest = _load_bundle_manifest(self.bundles_dir, version)
                machine = _BundlePlaybackState(
                    bundles_dir=self.bundles_dir,
                    manifest=manifest,
                    active_getter=self.active_getter,
                    on_action=self._on_action_wrapper,
                    require_all_roles=self.require_all_roles,
                )
                self.machines[version] = machine
            except (FileNotFoundError, ValueError) as e:
                log.warning(f"Failed to load bundle {version}: {e}")

    def sync_bundle_groups(self, bundle_groups: list[dict]) -> None:
        """同步最新的 bundle_groups（素材导入后增量加载新 bundle，不打断当前播放）。"""
        with self._lock:
            self.bundle_groups = list(bundle_groups)
            for group in self.bundle_groups:
                version = group.get("bundle_version")
                if not version or version in self.machines:
                    continue
                try:
                    manifest = _load_bundle_manifest(self.bundles_dir, version)
                    machine = _BundlePlaybackState(
                        bundles_dir=self.bundles_dir,
                        manifest=manifest,
                        active_getter=self.active_getter,
                        on_action=self._on_action_wrapper,
                        require_all_roles=self.require_all_roles,
                    )
                    if self.scene_config is not None:
                        strategy = getattr(self.scene_config, "cold_scene_strategy", None) or "round_robin"
                        config = getattr(self.scene_config, "cold_scene_config", None) or {}
                        machine.manifest.cold_scene_strategy = strategy
                        machine.manifest.cold_scene_config = config
                        machine.manifest.cold_scene_trigger_ms = self.cold_scene_trigger_ms
                    self.machines[version] = machine
                except (FileNotFoundError, ValueError) as e:
                    log.warning(f"Failed to load newly imported bundle {version}: {e}")

    def _on_action_wrapper(self, action: _ScheduleAction) -> None:
        """包装动作回调，转发给外部处理"""
        self.on_action(action)

    def enter_initial_bundle(self) -> Optional[str]:
        """进入场景初始 bundle（第一个有版本的）"""
        with self._lock:
            for group in self.bundle_groups:
                version = group.get("bundle_version")
                if version and version in self.machines:
                    self.switch_to_bundle(version)
                    return version
            return None

    def switch_to_bundle(self, bundle_version: str, skip_ending: bool = False) -> bool:
        """切换到指定 bundle

        Args:
            bundle_version: 目标 bundle 版本
            skip_ending: 是否跳过 ending clip
                - False: 正常切换流程（通过 request_switch 发起 queue_ending，待 ending 结束后切场）
                - True: 直接激活（switch_bundle action 已由 request_switch 产生，此处仅执行激活）
        """
        with self._lock:
            if bundle_version not in self.machines:
                log.error(f"Bundle {bundle_version} not found in scene {self.scene_key}")
                return False

            target_machine = self.machines[bundle_version]

            if skip_ending:
                self._activate_new(bundle_version)
            else:
                if self.current_machine and (
                    self.current_machine != target_machine
                    or self.current_machine.phase == _BundlePhase.ENDING
                ):
                    cur_ver = self.current_machine.manifest.bundle_version
                    log.info(f"Scene {self.scene_key}: requesting exit from {cur_ver} -> {bundle_version}")
                    self.current_machine.request_switch(
                        bundle_version,
                        reason="cold",
                        transition="crossfade"
                    )
                else:
                    self._activate_new(bundle_version)

            return True

    def _activate_new(self, bundle_version: str) -> None:
        """激活新 bundle（切入新机前先将旧机复位到 IDLE，避免重入死锁）"""
        with self._lock:
            if bundle_version not in self.machines:
                log.error(f"Cannot activate unknown bundle: {bundle_version}")
                return

            if self.current_machine is not None:
                self.current_machine.reset_to_idle()

            self.current_machine = self.machines[bundle_version]
            log.info(f"Scene {self.scene_key}: activating bundle {bundle_version}")
            self.current_machine.on_enter_bundle()

            if self.on_bundle_activated:
                self.on_bundle_activated(bundle_version)

    def handle_user_event(
        self,
        event: dict,
        all_bundles: list[_BundlePlaybackState] | None = None,
        *,
        indexes: dict | None = None,
        cooldown: dict | None = None,
        recent: list | None = None,
    ) -> list[_ScheduleAction]:
        """处理用户事件：关键词切 bundle 或同 bundle intent 选片"""
        with self._lock:
            if not self.current_machine:
                return []
            bundles = all_bundles if all_bundles is not None else list(self.machines.values())
            return self.current_machine.on_user_event(
                event, bundles, indexes=indexes, cooldown=cooldown, recent=recent
            )

    def handle_global_event(self, event_type: str, count: int = 1) -> list[_ScheduleAction]:
        """处理全局事件：鸭降+播放音频，不改变 bundle 状态"""
        with self._lock:
            if not self.current_machine:
                return []
            return self.current_machine.on_global_event(event_type, count=count)

    def on_clip_finished(self, clip_id: str, clip_type: str = "") -> list[_ScheduleAction]:
        """按当前状态机 phase 与 clip_type 路由到 opening/main/ending 结束回调"""
        with self._lock:
            machine = self.current_machine
            if not machine:
                return []

            phase = machine.phase
            if phase == _BundlePhase.OPENING and (
                clip_type == "opening" or clip_id == machine.opening_clip_id
            ):
                return machine.on_opening_ended()
            if phase == _BundlePhase.MAIN_LOOP and (
                clip_type == "main" or clip_id in machine.main_clip_ids
            ):
                return machine.on_main_clip_ended()
            if phase == _BundlePhase.ENDING and (
                clip_type == "ending" or clip_id == machine.ending_clip_id
            ):
                return machine.on_ending_ended()
            return []

    def check_cold_scene(self, now_ms: int | None = None) -> list[_ScheduleAction]:
        """检查冷场触发：disabled 直接返回 []；成功切换后记录 last_cold_switch_ms"""
        with self._lock:
            if not self.current_machine:
                return []
            if self.current_machine.manifest.cold_scene_strategy == "disabled":
                return []

            current_ms = now_ms if now_ms is not None else wall_ms()

            def pick_next_bundle_fn() -> Optional[str]:
                return self._pick_next_bundle_cold(now_ms=current_ms)

            if self.current_machine.check_cold_scene_trigger(now_ms=current_ms):
                actions = self.current_machine.on_cold_scene_trigger(pick_next_bundle_fn)
                if actions:
                    self.last_cold_switch_ms = current_ms
                return actions
            return []

    def _pick_next_bundle_cold(self, now_ms: int | None = None) -> Optional[str]:
        """根据冷场策略选择下一 bundle"""
        if not self.current_machine:
            return None

        strategy = self.current_machine.manifest.cold_scene_strategy
        if strategy == "disabled":
            return None

        groups = [
            {
                "name": g.get("name"),
                "bundle_version": g.get("bundle_version"),
                "idle_enter": g.get("idle_enter", "fade"),
            }
            for g in self.bundle_groups
            if g.get("bundle_version") and g.get("bundle_version") in self.machines
        ]
        if len(groups) <= 1:
            return None

        current_version = self.current_machine.manifest.bundle_version
        config = self.current_machine.manifest.cold_scene_config

        next_bundle, _transition = pick_next_bundle_cold(
            current_version,
            groups,
            strategy,
            config,
            self.cold_scene_trigger_ms,
            self.cold_scene_min_interval_ms,
            last_cold_switch_ms=self.last_cold_switch_ms,
            now_ms=now_ms,
        )
        return next_bundle

    def get_current_bundle_version(self) -> Optional[str]:
        return self.current_machine.manifest.bundle_version if self.current_machine else None

    def get_current_machine(self) -> Optional[_BundlePlaybackState]:
        return self.current_machine

    def get_all_machines(self) -> list[_BundlePlaybackState]:
        return list(self.machines.values())

    def get_bundle_state_info(self) -> dict:
        """获取当前 bundle 的状态信息，用于状态显示"""
        if not self.current_machine:
            return {
                "bundle_version": None,
                "bundle_group": None,
                "bundle_group_code": None,
                "phase": "idle",
                "current_clip_id": None,
                "music_clip_id": None,
                "has_main_general": False,
                "is_interruptible": True,
                "cold_scene_strategy": "round_robin",
                "cold_scene_triggered": False,
                "cold_scene_trigger_ms": 5000,
                "music_remaining_ms": 0,
                "music_duration_ms": 0,
            }

        info = self.current_machine.get_state_info()
        return {
            "bundle_version": info["bundle_version"],
            "bundle_group": info["bundle_group"],
            "bundle_group_code": info["bundle_group_code"],
            "phase": info["phase"],
            "current_clip_id": info["current_clip_id"],
            "music_clip_id": info.get("music_clip_id"),
            "has_main_general": info["has_main_general"],
            "is_interruptible": info["is_interruptible"],
            "cold_scene_strategy": info["cold_scene_strategy"],
            "cold_scene_triggered": info["cold_scene_triggered"],
            "cold_scene_trigger_ms": self.current_machine.manifest.cold_scene_trigger_ms,
            "music_remaining_ms": info["music_remaining_ms"],
            "music_duration_ms": info["music_duration_ms"],
        }


# 兼容性导出：新架构的 BundlePlaybackState 等类


# 兼容性枚举：测试期望的 ScheduleActionType
class ScheduleActionType:
    DUCK_MUSIC = "duck_music"
    PLAY_GENERAL_AUDIO = "play_general_audio"
    RESTORE_MUSIC = "restore_music"
    SWITCH_BUNDLE = "switch_bundle"
    PLAY_CLIP = "play_clip"
    PLAY_MUSIC = "play_music"
    QUEUE_ENDING = "queue_ending"
    OBS_TRANSITION = "obs_transition"


# 兼容性包装器：适配测试期望的 API
class BundlePlaybackState:
    """测试兼容的 BundlePlaybackState 包装器"""

    def __init__(self, manifest_dict: dict):
        """从 dict 创建状态机（测试兼容 API）"""
        # 创建内部实现所需的参数
        from pathlib import Path
        bundles_dir = Path("/tmp/test_bundles")

        # 转换 dict 到 BundleManifest，补充缺失的必填 clip
        clips = list(manifest_dict.get("clips", []))
        clip_types = {c.get("clip_type") for c in clips}

        # 补充缺失的必填 clip
        if "opening" not in clip_types:
            clips.append({"clip_id": "default-opening", "clip_type": "opening"})
        if "music" not in clip_types:
            clips.append({"clip_id": "default-music", "clip_type": "music", "duration_ms": 180000})
        if "ending" not in clip_types:
            clips.append({"clip_id": "default-ending", "clip_type": "ending"})
        if not any(c.get("clip_type") == "main" for c in clips):
            clips.append({"clip_id": "default-main", "clip_type": "main"})

        manifest = _BundleManifest(
            bundle_version=manifest_dict.get("bundle_version", "test"),
            bundle_group=manifest_dict.get("bundle_group", "test"),
            bundle_group_code=manifest_dict.get("bundle_group_code", "test"),
            keywords=manifest_dict.get("keywords", []),
            interruptible=manifest_dict.get("interruptible", True),
            cold_scene_strategy=manifest_dict.get("cold_scene_strategy", "round_robin"),
            cold_scene_config=manifest_dict.get("cold_scene_config", {}),
            cold_scene_trigger_ms=manifest_dict.get("cold_scene_trigger_ms", 5000),
            clips=clips,
        )

        # 存储动作供测试检查
        self._actions: list = []

        def on_action(action):
            self._actions.append(action)

        def active_getter():
            return {"bundle_version": manifest.bundle_version}

        # 创建内部实现
        self._impl = _BundlePlaybackState(
            bundles_dir=bundles_dir,
            manifest=manifest,
            active_getter=active_getter,
            on_action=on_action,
        )

        # 暴露 phase 属性
        self.phase = self._impl.phase

    def on_enter_bundle(self) -> list:
        """进入 bundle"""
        self._actions.clear()
        result = self._impl.on_enter_bundle()
        self.phase = self._impl.phase
        return self._convert_actions(result)

    def on_global_event(self, event_type: str) -> list:
        """处理全局事件"""
        self._actions.clear()
        result = self._impl.on_global_event(event_type)
        self.phase = self._impl.phase
        return self._convert_actions(result)

    def _convert_actions(self, actions: list) -> list:
        """转换内部 ScheduleAction 为测试期望的格式"""
        converted = []
        for action in actions:
            # 创建兼容对象，action_type 需要有 .value 属性且能与字符串比较
            class ActionTypeEnum:
                def __init__(self, value: str):
                    self.value = value

                def __eq__(self, other):
                    if isinstance(other, str):
                        return self.value == other
                    if isinstance(other, ActionTypeEnum):
                        return self.value == other.value
                    return False

                def __hash__(self):
                    return hash(self.value)

            class CompatAction:
                def __init__(self, action_type: str, event_type: str = None):
                    self.action_type = ActionTypeEnum(action_type)
                    self.event_type = event_type

            converted.append(CompatAction(action.type, getattr(action, 'event_type', None)))
        return converted


# 导出供测试使用
# 注意：BundlePhase 使用本地定义的枚举（V1 架构），与 V2 的 _BundlePhase 不同
__all__ = [
    "BundlePlaybackState",
    "BundleManifest",
    "BundlePhase",
    "ScheduleAction",
    "ScheduleActionType",
    "load_bundle_manifest",
]

# 别名（V2 架构类型，供兼容性包装器使用）
BundleManifest = _BundleManifest
# BundlePhase 保持本地定义（V1: IDLE/ENTERING/MAIN/EXITING/TRANSITIONING）
# V2 使用 _BundlePhase (IDLE/OPENING/MAIN_LOOP/ENDING/TRANSITIONING)
ScheduleAction = _ScheduleAction
load_bundle_manifest = _load_bundle_manifest