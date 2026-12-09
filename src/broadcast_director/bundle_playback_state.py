"""Bundle 级播放状态机：管理单个 bundle 的完整生命周期

状态流转：
  IDLE → ENTERING (opening + music) → MAIN_LOOP (主片段轮播)
    → EXITING (ending) → TRANSITIONING → (下一 bundle ENTERING)
    ↘️ on_music_end → 冷场检测（音乐剩余阈值触发）→ 可能切换
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Literal, Optional


class BundlePhase(Enum):
    IDLE = "idle"                      # 未激活
    OPENING = "opening"                # 播放开场 clip + 启动音乐
    MAIN_LOOP = "main_loop"            # 主循环：主片段轮播
    ENDING = "ending"                  # 播放退场 clip
    TRANSITIONING = "transitioning"    # 切换过渡中


@dataclass
class ScheduleAction:
    """调度动作：供推流层消费"""
    type: Literal[
        "play_clip", "play_music", "queue_ending", "duck_music",
        "restore_music", "play_general_audio", "obs_transition", "switch_bundle",
    ]
    clip_id: Optional[str] = None
    muted: bool = False
    is_music: bool = False
    loop: bool = False
    fade_in: bool = False
    fade_out: bool = False
    transition: str = "crossfade"      # crossfade | cut | camera_switch
    target_bundle: Optional[str] = None
    duck_db: float = -12.0
    event_type: Optional[str] = None   # for general_audio
    count: int = 1                     # 本次事件增量（点赞数/礼物数，默认 1）
    request_id: Optional[str] = None   # 事件级 request_id，executor 发帧时透传


@dataclass
class BundleManifest:
    """Bundle 清单数据结构"""
    bundle_version: str
    bundle_group: str
    bundle_group_code: str
    keywords: list[str] = field(default_factory=list)
    interruptible: bool = True
    cold_scene_strategy: str = "round_robin"
    cold_scene_config: dict = field(default_factory=dict)
    cold_scene_trigger_ms: int = 5000
    clips: list[dict] = field(default_factory=list)


class BundlePlaybackState:
    """单个 Bundle 的播放状态机

    核心职责：
    1. 管理 bundle 生命周期：enter → opening+music → main_loop → ending+transition → next
    2. 主片段轮播策略：完全随机 + 按 manifest 顺序循环
    3. 冷场提前触发：音乐剩余 cold_scene_trigger_ms 时检测
    4. 事件调度：关键词匹配 bundle.keywords，包含即切换
    5. 全局音频鸭降：仅音量控制，不改变视频流
    """

    def __init__(
        self,
        bundles_dir: Path,
        manifest: BundleManifest,
        active_getter: Callable[[], dict | None],
        on_action: Callable[[ScheduleAction], None],
        require_all_roles: bool = True,
    ):
        self.bundles_dir = bundles_dir
        self.manifest = manifest
        self.active_getter = active_getter
        self.on_action = on_action  # 统一动作分发回调
        self.require_all_roles = require_all_roles

        # 运行时状态
        self.phase = BundlePhase.IDLE
        self.music_clip_id: Optional[str] = None
        self.music_duration_ms: int = 0
        self.music_started_at: float = 0.0
        self.opening_clip_id: Optional[str] = None
        self.ending_clip_id: Optional[str] = None
        self.main_clip_ids: list[str] = []  # clip_type=main 的所有视频（manifest 顺序）
        self.main_playback_mode: str = "random"  # "random" | "sequential"
        self.main_playback_index: int = 0
        self.cold_scene_triggered: bool = False
        self.current_clip_id: Optional[str] = None
        self._last_clip_end_time: float = 0.0
        self._pending_switch_target: Optional[str] = None
        self._pending_transition: str = "crossfade"

        self._parse_manifest()

    def _parse_manifest(self) -> None:
        """从 manifest 解析 clip 分类"""
        for clip in self.manifest.clips:
            clip_id = clip.get("clip_id")
            clip_type = clip.get("clip_type", "main")
            clip_phase = clip.get("clip_phase", clip_type)

            if clip_type == "opening" or clip_phase == "opening":
                self.opening_clip_id = clip_id
            elif clip_type == "ending" or clip_phase == "ending":
                self.ending_clip_id = clip_id
            elif clip_type == "music" or clip_phase == "music":
                self.music_clip_id = clip_id
                self.music_duration_ms = clip.get("duration_ms", 0)
            elif clip_type == "main" or clip_phase == "main":
                self.main_clip_ids.append(clip_id)

        # 验证必填项
        if self.require_all_roles:
            if not self.music_clip_id:
                raise ValueError(f"Bundle {self.manifest.bundle_version} missing music clip")
            if not self.opening_clip_id:
                raise ValueError(f"Bundle {self.manifest.bundle_version} missing opening clip")
            if not self.ending_clip_id:
                raise ValueError(f"Bundle {self.manifest.bundle_version} missing ending clip")
            if not self.main_clip_ids:
                raise ValueError(f"Bundle {self.manifest.bundle_version} missing main clips")
        else:
            if not self.main_clip_ids and not self.opening_clip_id:
                raise ValueError(
                    f"Bundle {self.manifest.bundle_version} missing main or opening clips"
                )

    def on_enter_bundle(self) -> list[ScheduleAction]:
        """进入 bundle：停留在 OPENING，播放 opening(静音) + 启动 music(有声，一次性)。
        若无 opening clip，则直接流转到 on_opening_ended() 进入 MAIN_LOOP。
        """
        if self.phase != BundlePhase.IDLE:
            return []

        self.phase = BundlePhase.OPENING
        self.cold_scene_triggered = False
        self.main_playback_index = 0
        self._pending_switch_target = None
        self._pending_transition = "crossfade"
        actions: list[ScheduleAction] = []

        # 1. 播放 opening clip (静音)
        if self.opening_clip_id:
            actions.append(ScheduleAction(
                type="play_clip",
                clip_id=self.opening_clip_id,
                muted=True,
            ))
            self.current_clip_id = self.opening_clip_id

        # 2. 启动 music clip (有声，一次性，不循环)
        if self.music_clip_id:
            actions.append(ScheduleAction(
                type="play_music",
                clip_id=self.music_clip_id,
                muted=False,
                loop=False,
                fade_in=False,
            ))
            self.music_started_at = time.time() * 1000  # ms

        # 分发动作到回调
        for action in actions:
            self.on_action(action)

        # 无 opening 时直接流转到 MAIN_LOOP 并起播首个 main
        if not self.opening_clip_id:
            actions.extend(self.on_opening_ended())

        return actions

    def on_opening_ended(self) -> list[ScheduleAction]:
        """opening 播放结束：OPENING → MAIN_LOOP，选取首个 main 片段"""
        if self.phase != BundlePhase.OPENING:
            return []

        self.phase = BundlePhase.MAIN_LOOP
        next_clip = self.get_next_main_clip()
        if not next_clip:
            return []

        self.current_clip_id = next_clip
        action = ScheduleAction(
            type="play_clip",
            clip_id=next_clip,
            muted=True,
        )
        self.on_action(action)
        return [action]

    def check_cold_scene_trigger(self, now_ms: float | None = None) -> bool:
        """检查冷场触发（纯判断，不修改状态）：音乐剩余 <= cold_scene_trigger_ms 且未触发过"""
        if self.cold_scene_triggered:
            return False
        if self.phase != BundlePhase.MAIN_LOOP:
            return False
        if not self.music_clip_id or self.music_duration_ms <= 0:
            return False

        now = (time.time() * 1000) if now_ms is None else float(now_ms)
        elapsed_ms = now - self.music_started_at
        remaining_ms = self.music_duration_ms - elapsed_ms
        return remaining_ms <= self.manifest.cold_scene_trigger_ms

    def on_cold_scene_trigger(self, pick_next_bundle_fn: Callable[[], Optional[str]]) -> list[ScheduleAction]:
        """冷场触发：仅当拿到有效目标并真正发起切换后才置 cold_scene_triggered=True"""
        if self.phase != BundlePhase.MAIN_LOOP or self.cold_scene_triggered:
            return []
        next_bundle = pick_next_bundle_fn()
        if not next_bundle:
            return []
        actions = self.request_switch(next_bundle, reason="cold", transition="crossfade")
        if actions:
            self.cold_scene_triggered = True
        # request_switch 已统一分发动作，此处不得再分发，否则同一 action 执行两次
        return actions

    def _is_current_clip_interruptible(self) -> bool:
        """判断当前正在播放的切片是否允许打断（优先读顶层，兼容回退 semantic，默认 True）"""
        if not self.current_clip_id:
            return True
        for clip in self.manifest.clips:
            if clip.get("clip_id") == self.current_clip_id:
                if "interruptible" in clip and clip["interruptible"] is not None:
                    return bool(clip["interruptible"])
                semantic = clip.get("semantic") or {}
                if isinstance(semantic, dict) and "interruptible" in semantic and semantic["interruptible"] is not None:
                    return bool(semantic["interruptible"])
                return True
        return True

    def on_user_event(
        self,
        event: dict,
        all_bundles: list[BundlePlaybackState],
        *,
        indexes: dict | None = None,
        cooldown: dict | None = None,
        recent: list | None = None,
    ) -> list[ScheduleAction]:
        """用户事件处理（仅 MAIN_LOOP 生效）：
        优先级 1：关键词匹配其他 interruptible=True bundle → 发起切 bundle
        优先级 2：存在 intent/trigger_phrase/product_id 且当前切片可打断 → 同 bundle 内选 main 切片
        """
        if self.phase == BundlePhase.ENDING:
            # ENDING 期间不打断正在播放的退场片；若命中其他可打断 bundle 关键词则更新待切目标
            event_text = event.get("text", "")
            if event_text:
                for bundle in all_bundles:
                    if bundle is self:
                        continue
                    if not bundle.manifest.interruptible:
                        continue
                    if not bundle.manifest.keywords:
                        continue
                    for kw in bundle.manifest.keywords:
                        if kw and kw in event_text:
                            return self.request_switch(
                                bundle.manifest.bundle_version,
                                reason="event",
                                transition="crossfade",
                            )
            return []
        if self.phase != BundlePhase.MAIN_LOOP:
            return []

        event_text = event.get("text", "")
        if event_text:
            for bundle in all_bundles:
                if bundle is self:
                    continue
                if not bundle.manifest.interruptible:
                    continue
                if not bundle.manifest.keywords:
                    continue

                for kw in bundle.manifest.keywords:
                    if kw and kw in event_text:
                        return self.request_switch(
                            bundle.manifest.bundle_version,
                            reason="event",
                            transition="crossfade",
                        )

        has_intent_signal = any(
            bool(event.get(k)) for k in ("intent", "trigger_phrase", "product_id")
        )
        if has_intent_signal and indexes is not None and self._is_current_clip_interruptible():
            from shared_core.dispatch_index import IndexError_

            from . import selector

            try:
                picks, _reason = selector.pick_composed_with_reason(
                    event, indexes, cooldown or {}, recent or []
                )
            except IndexError_:
                picks = []

            main_set = set(self.main_clip_ids)
            picked = next((cid for cid in picks if cid in main_set), None)
            if picked:
                self.current_clip_id = picked
                action = ScheduleAction(
                    type="play_clip",
                    clip_id=picked,
                    muted=True,
                )
                self.on_action(action)
                return [action]

        return []

    def on_global_event(self, event_type: str, count: int = 1) -> list[ScheduleAction]:
        """全局事件处理：仅在 OPENING / MAIN_LOOP 活跃态下产出单个 play_general_audio 动作。

        鸭降在播放动作内部完成，音量恢复由 MEDIA_ENDED 触发，因此不再额外
        派发 duck_music / restore_music，避免重复鸭降与恢复。
        不改变 phase，不切换视频。

        Args:
            event_type: "user_enter" | "user_follow" | "user_like" | "user_gift" | "user_share"
            count: 本次事件增量（用于点赞/礼物累计阈值判断，默认 1）

        Returns:
            仅含一个 play_general_audio 的动作列表；非活跃/退场/转场态返回空列表
        """
        if self.phase not in (BundlePhase.OPENING, BundlePhase.MAIN_LOOP):
            return []
        action = ScheduleAction(
            type="play_general_audio",
            event_type=event_type,
            count=max(1, int(count)),
        )
        self.on_action(action)
        return [action]

    def request_switch(self, target_bundle: str, reason: str, transition: str) -> list[ScheduleAction]:
        """请求切换：interruptible 校验 -> phase=ENDING -> 有 ending 仅发 queue_ending，否则直接 on_ending_ended。

        若当前已处于 ENDING 阶段，暂存最新目标（_pending_switch_target / _pending_transition），
        不打断正在播放的 ending，待 ending 播完时无缝衔接到最新目标 bundle。
        """
        if not self.manifest.interruptible and reason == "event":
            return []  # 事件驱动切换被拦截
        if self.phase == BundlePhase.ENDING:
            if target_bundle:
                self._pending_switch_target = target_bundle
                if transition:
                    self._pending_transition = transition
            return []
        if self.phase == BundlePhase.TRANSITIONING:
            return []

        self.phase = BundlePhase.ENDING
        self._pending_switch_target = target_bundle
        self._pending_transition = transition

        if self.ending_clip_id:
            self.current_clip_id = self.ending_clip_id
            actions = [ScheduleAction(
                type="queue_ending",
                clip_id=self.ending_clip_id,
                muted=True,
            )]
            for action in actions:
                self.on_action(action)
            return actions

        return self.on_ending_ended()

    def on_ending_ended(self) -> list[ScheduleAction]:
        """ending 播放结束：ENDING → TRANSITIONING，按序发 obs_transition + switch_bundle"""
        if self.phase != BundlePhase.ENDING:
            return []

        self.phase = BundlePhase.TRANSITIONING
        transition = self._pending_transition or "crossfade"
        target_bundle = self._pending_switch_target
        actions = [
            ScheduleAction(
                type="obs_transition",
                transition=transition,
                fade_out=True,
            ),
            ScheduleAction(
                type="switch_bundle",
                target_bundle=target_bundle,
                transition=transition,
            ),
        ]
        for action in actions:
            self.on_action(action)
        return actions

    def reset_to_idle(self) -> None:
        """切离旧 bundle 时复位状态，确保再次切回不死锁"""
        self.phase = BundlePhase.IDLE
        self.current_clip_id = None
        self.cold_scene_triggered = False
        self._pending_switch_target = None
        self._pending_transition = "crossfade"
        self.music_started_at = 0.0

    def get_next_main_clip(self) -> Optional[str]:
        """获取下一个主片段：random 模式在 main>1 时避免连续重复；sequential 顺序循环"""
        if not self.main_clip_ids:
            return None

        if self.main_playback_mode == "random":
            candidates = self.main_clip_ids
            if len(candidates) > 1 and self.current_clip_id in candidates:
                candidates = [c for c in candidates if c != self.current_clip_id]
            return random.choice(candidates)
        else:  # sequential
            clip = self.main_clip_ids[self.main_playback_index]
            self.main_playback_index = (self.main_playback_index + 1) % len(self.main_clip_ids)
            return clip

    def on_main_clip_ended(self) -> list[ScheduleAction]:
        """主片段播放结束：仅 MAIN_LOOP 生效，自动播放下一个"""
        if self.phase != BundlePhase.MAIN_LOOP:
            return []
        self._last_clip_end_time = time.time() * 1000
        next_clip = self.get_next_main_clip()
        if next_clip:
            self.current_clip_id = next_clip
            actions = [ScheduleAction(
                type="play_clip",
                clip_id=next_clip,
                muted=True,
            )]
            for action in actions:
                self.on_action(action)
            return actions
        return []

    def on_music_ended(self) -> bool:
        """音乐播放结束回调：标记冷场已触发（如果尚未触发）"""
        # 如果冷场检测已提前触发，这里不再重复
        if not self.cold_scene_triggered:
            self.cold_scene_triggered = True
            return True  # 需要冷场处理
        return False

    def get_music_remaining_ms(self) -> int:
        """获取音乐剩余毫秒数（用于状态显示）"""
        if not self.music_clip_id or self.music_duration_ms <= 0:
            return 0
        elapsed_ms = (time.time() * 1000) - self.music_started_at
        remaining = self.music_duration_ms - elapsed_ms
        return max(0, int(remaining))

    def get_state_info(self) -> dict:
        """获取当前状态信息（用于导演台显示）"""
        return {
            "bundle_version": self.manifest.bundle_version,
            "bundle_group": self.manifest.bundle_group,
            "bundle_group_code": self.manifest.bundle_group_code,
            "phase": self.phase.value,
            "music_remaining_ms": self.get_music_remaining_ms(),
            "music_duration_ms": self.music_duration_ms,
            "current_clip_id": self.current_clip_id,
            "has_main_general": False,  # 简化：不再区分 special/general
            "is_interruptible": self.manifest.interruptible,
            "cold_scene_strategy": self.manifest.cold_scene_strategy,
            "cold_scene_triggered": self.cold_scene_triggered,
        }


def load_bundle_manifest(bundles_dir: Path, bundle_version: str) -> BundleManifest:
    """从磁盘加载 bundle manifest"""
    manifest_path = bundles_dir / bundle_version / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    data = json.loads(manifest_path.read_text(encoding="utf-8"))

    # 兼容旧字段名
    keywords = data.get("keywords", [])
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split(",") if k.strip()]

    return BundleManifest(
        bundle_version=data.get("bundle_version", bundle_version),
        bundle_group=data.get("bundle_group", "unknown"),
        bundle_group_code=data.get("bundle_group_code", "unknown"),
        keywords=keywords,
        interruptible=data.get("interruptible", True),
        cold_scene_strategy=data.get("cold_scene_strategy", "round_robin"),
        cold_scene_config=data.get("cold_scene_config", {}),
        cold_scene_trigger_ms=data.get("cold_scene_trigger_ms", 5000),
        clips=data.get("clips", []),
    )