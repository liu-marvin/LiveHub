"""Bundle 状态机：管理单个 bundle 的完整生命周期

状态流转：
  IDLE → ENTERING (opening + music) → MAIN (事件驱动)
    → EXITING (ending) → TRANSITIONING → (下一 bundle ENTERING)
    ↘️ on_music_end → 冷场检测 → 可能切换
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, Any

from infra.timebase import wall_ms

from .streamer import switch_clip, _RUNTIME, _get_director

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
    music_clip_id: Optional[str] = None
    opening_clip_id: Optional[str] = None
    ending_clip_id: Optional[str] = None
    main_special_clips: list[str] = field(default_factory=list)
    main_general_clips: list[str] = field(default_factory=list)
    supports_general_overlay: bool = False
    interruptible: bool = True  # bundle 级别默认允许打断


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
            elif clip_type == "main":
                if main_sub_type == "special":
                    ctx.main_special_clips.append(clip_id)
                elif main_sub_type == "general":
                    ctx.main_general_clips.append(clip_id)

        log.info(
            f"Bundle {self.bundle_version} loaded: "
            f"opening={ctx.opening_clip_id}, music={ctx.music_clip_id}, "
            f"ending={ctx.ending_clip_id}, special={len(ctx.main_special_clips)}, "
            f"general={len(ctx.main_general_clips)}, supports_overlay={ctx.supports_general_overlay}"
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
            return {"layer": 0, "picks": [], "reason": "not_in_main_phase", "duck_music": False, "general_audio_triggered": False}

        # 导入 selector 以避免循环导入
        from . import selector
        from shared_core.dispatch_index import IndexError_

        # 判断三层兜底层级
        # Layer 1: 当前 clip 可打断 + 有 main.general
        # Layer 2: 当前 clip 不可打断 / 无 main.general
        # Layer 3: 当前 clip 自然结束（current_clip_id 为空）

        current_clip_playing = self.context.current_clip_id
        has_main_general = self.has_main_general()
        is_interruptible = self.is_bundle_interruptible()
        current_clip_recent = bool(current_clip_playing and recent and current_clip_playing in recent)

        # 只有特定 intent 触发三层兜底
        general_audio_intents = {"gift_thanks", "follow_thanks", "user_enter", "user_like", "user_gift", "user_share", "user_follow"}

        if intent not in general_audio_intents:
            # 非 General Audio 触发事件：正常选择 main.special + main.general
            evt = {"intent": intent, "trigger_phrase": trigger_phrase, "product_id": product_id}
            try:
                picks, reason = selector.pick_composed_with_reason(
                    evt, selector_indexes, cooldown or {}, recent or [])
                return {"layer": 1, "picks": picks, "reason": reason or "normal_selection", "duck_music": False, "general_audio_triggered": False}
            except IndexError_ as e:
                return {"layer": 1, "picks": [], "reason": str(e), "duck_music": False, "general_audio_triggered": False}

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
                    return {"layer": 1, "picks": picks, "reason": reason or "layer1_interruptible_general", "duck_music": True, "general_audio_triggered": True}
                except IndexError_ as e:
                    return {"layer": 1, "picks": [], "reason": str(e), "duck_music": True, "general_audio_triggered": True}
            else:
                # Layer 2: 当前 clip 不可打断 / 无 main.general
                # 不切视频，仅播放 General Audio（由 GeneralAudioManager 处理）
                return {"layer": 2, "picks": [], "reason": "layer2_non_interruptible_or_no_general", "duck_music": False, "general_audio_triggered": True}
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
                    return {"layer": 3, "picks": picks, "reason": reason or "layer3_natural_end", "duck_music": True, "general_audio_triggered": True}
                else:
                    return {"layer": 3, "picks": picks, "reason": reason or "layer3_no_general", "duck_music": False, "general_audio_triggered": True}
            except IndexError_ as e:
                return {"layer": 3, "picks": [], "reason": str(e), "duck_music": False, "general_audio_triggered": True}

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
        else:
            # 无 ending 直接触发切换完成
            log.info(f"Bundle {self.bundle_version}: no ending clip, immediate switch complete")
            self._on_ending_complete()

    def _on_ending_complete(self) -> None:
        """ending 播放完成：通知场景控制器切换到下一 bundle"""
        log.info(f"Bundle {self.bundle_version}: ending complete, notifying switch complete")
        self.context.phase = BundlePhase.TRANSITIONING
        self._ending_complete_callback = None
        self.on_switch_complete(self.bundle_version)

    def on_clip_ended(self, clip_id: str) -> None:
        """clip 播放结束回调（由 watch_media 调用）"""
        # 如果是当前正在播放的 clip 结束，清除 current_clip_id
        if self.context.current_clip_id == clip_id:
            self.context.current_clip_id = None

        # 如果是 ending clip 结束，触发切换完成（无论是否为 current_clip_id）
        if clip_id == self.context.ending_clip_id and self._ending_complete_callback:
            self._ending_complete_callback()

        # 如果是 music clip 结束，触发冷场检测（无论是否为 current_clip_id）
        if clip_id == self.context.music_clip_id:
            log.info(f"Bundle {self.bundle_version}: music clip ended, triggering cold scene check")
            self.on_music_end(self.bundle_version)

    def on_music_ended(self) -> None:
        """音乐播完回调：触发冷场检测（由 on_clip_ended 调用）"""
        self.on_music_end(self.bundle_version)

    def get_current_phase(self) -> BundlePhase:
        return self.context.phase

    def get_context(self) -> BundleContext:
        return self.context


class SceneController:
    """场景控制器：管理场景内多个 bundle 的切换"""

    def __init__(
        self,
        scene_key: str,
        bundles_dir: Path,
        bundle_groups: list[dict],  # [{"name": "...", "bundle_version": "..."}]
        active_getter: Callable[[], dict | None],
        on_play_clip: Callable[[str, dict, str, bool, bool], None],
        on_music_end: Callable[[str], None],
        on_scene_switch: Callable[[str], None],
        on_bundle_activated: Optional[Callable[[str], None]] = None,
    ):
        self.scene_key = scene_key
        self.bundles_dir = bundles_dir
        self.bundle_groups = bundle_groups
        self.active_getter = active_getter
        self.on_play_clip = on_play_clip
        self.on_music_end = on_music_end
        self.on_scene_switch = on_scene_switch
        self.on_bundle_activated = on_bundle_activated

        self.machines: dict[str, BundleStateMachine] = {}
        self.current_machine: Optional[BundleStateMachine] = None
        self._init_machines()

    def _init_machines(self) -> None:
        """初始化所有 bundle 的状态机"""
        for group in self.bundle_groups:
            version = group.get("bundle_version")
            if not version:
                continue
            machine = BundleStateMachine(
                bundles_dir=self.bundles_dir,
                bundle_version=version,
                active_getter=self.active_getter,
                on_play_clip=self._on_play_clip_wrapper,
                on_music_end=self._on_music_end_wrapper,
                on_switch_complete=self._on_switch_complete_wrapper,
            )
            self.machines[version] = machine

    def _on_play_clip_wrapper(
        self,
        clip_id: str,
        active: dict,
        request_id: str,
        muted: bool = False,
        is_music: bool = False,
    ) -> None:
        """包装播放回调，传递音频参数"""
        # 这里需要扩展 switch_clip 支持 muted/is_music 参数
        # 暂时直接调用，后续在 streamer.py 中处理
        self.on_play_clip(clip_id, active, request_id)

    def _on_music_end_wrapper(self, bundle_version: str) -> None:
        """音乐结束包装：记录当前 machine 并触发冷场检测"""
        if bundle_version in self.machines:
            self.current_machine = self.machines[bundle_version]
        self.on_music_end(bundle_version)

    def _on_switch_complete_wrapper(self, from_version: str) -> None:
        """切换完成：由场景控制器决定下一步"""
        log.info(f"Scene {self.scene_key}: bundle {from_version} switch complete")
        # 场景切换由外部调用 switch_to_bundle 触发
        # 这里只通知上层
        self.on_scene_switch(from_version)

    def enter_initial_bundle(self) -> Optional[str]:
        """进入场景初始 bundle（第一个有版本的）"""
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
            skip_ending: 是否跳过 ending clip（用于场景切换等不需要过渡的情况）
        """
        if bundle_version not in self.machines:
            log.error(f"Bundle {bundle_version} not found in scene {self.scene_key}")
            return False

        target_machine = self.machines[bundle_version]

        # 如果有当前 machine，请求退出
        if self.current_machine and self.current_machine != target_machine:
            log.info(f"Scene {self.scene_key}: requesting exit from {self.current_machine.bundle_version}")
            # 保存原有的 on_switch_complete 回调，并在激活新 bundle 后调用
            original_on_switch_complete = self.current_machine.on_switch_complete
            self.current_machine.on_switch_complete = lambda v: (
                self._activate_new(bundle_version),
                original_on_switch_complete(v) if original_on_switch_complete else None
            )
            if skip_ending:
                # 跳过 ending clip，直接触发切换完成
                self.current_machine._on_ending_complete()
            else:
                self.current_machine.request_switch()
        else:
            self._activate_new(bundle_version)

        return True

    def _activate_new(self, bundle_version: str) -> None:
        """激活新 bundle"""
        if bundle_version not in self.machines:
            log.error(f"Cannot activate unknown bundle: {bundle_version}")
            return

        self.current_machine = self.machines[bundle_version]
        log.info(f"Scene {self.scene_key}: activating bundle {bundle_version}")
        self.current_machine.enter()

        # 通知 bundle 已激活，更新外部状态
        if self.on_bundle_activated:
            self.on_bundle_activated(bundle_version)

    def handle_event(
        self,
        intent: str,
        trigger_phrase: str = "",
        product_id: str = "",
    ) -> Optional[str]:
        """处理事件：委托给当前 bundle 的状态机"""
        if not self.current_machine:
            return None
        return self.current_machine.handle_event(intent, trigger_phrase, product_id)

    def get_current_bundle_version(self) -> Optional[str]:
        return self.current_machine.bundle_version if self.current_machine else None

    def get_current_machine(self) -> Optional[BundleStateMachine]:
        return self.current_machine

    def has_main_general(self) -> bool:
        return self.current_machine.has_main_general() if self.current_machine else False

    def get_main_general_clips(self) -> list[str]:
        return self.current_machine.get_main_general_clips() if self.current_machine else []

    def is_current_interruptible(self) -> bool:
        return self.current_machine.is_bundle_interruptible() if self.current_machine else True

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
            }

        ctx = self.current_machine.get_context()
        return {
            "bundle_version": ctx.bundle_version,
            "bundle_group": ctx.bundle_group,
            "bundle_group_code": ctx.bundle_group_code,
            "phase": ctx.phase.value,
            "current_clip_id": ctx.current_clip_id,
            "music_clip_id": ctx.music_clip_id,
            "has_main_general": ctx.main_general_clips and len(ctx.main_general_clips) > 0,
            "is_interruptible": ctx.interruptible,
        }