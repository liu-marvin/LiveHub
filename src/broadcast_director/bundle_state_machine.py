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
    ) -> Optional[str]:
        """MAIN 阶段事件处理：返回要播放的 clip_id 或 None

        这里只负责选择 clip，实际播放由调度层处理。
        返回选中的 clip_id，供上层调用 switch_clip。
        """
        if self.context.phase != BundlePhase.MAIN:
            log.debug(f"Bundle {self.bundle_version} not in MAIN phase: {self.context.phase}")
            return None

        # 这里集成三层兜底的 clip 选择逻辑
        # 实际选择由 selector.pick_composed_with_reason 完成
        # 这里只返回选中的 clip_id 类型标识
        return None  # 由上层 decide() 处理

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
        if self.context.current_clip_id == clip_id:
            self.context.current_clip_id = None

            # 如果是 ending clip 结束，触发切换完成
            if clip_id == self.context.ending_clip_id and self._ending_complete_callback:
                self._ending_complete_callback()

            # 如果是 music clip 结束，触发冷场检测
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
    ):
        self.scene_key = scene_key
        self.bundles_dir = bundles_dir
        self.bundle_groups = bundle_groups
        self.active_getter = active_getter
        self.on_play_clip = on_play_clip
        self.on_music_end = on_music_end
        self.on_scene_switch = on_scene_switch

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

    def switch_to_bundle(self, bundle_version: str) -> bool:
        """切换到指定 bundle"""
        if bundle_version not in self.machines:
            log.error(f"Bundle {bundle_version} not found in scene {self.scene_key}")
            return False

        target_machine = self.machines[bundle_version]

        # 如果有当前 machine，请求退出
        if self.current_machine and self.current_machine != target_machine:
            log.info(f"Scene {self.scene_key}: requesting exit from {self.current_machine.bundle_version}")
            self.current_machine.on_switch_complete = lambda v: self._activate_new(bundle_version)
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