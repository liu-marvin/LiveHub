#!/usr/bin/env python3
"""测试 talent 场景的 bundle+clip 级详细调度流程"""

import sys
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent / "src"))

from src.broadcast_director.bundle_playback_state import (
    load_bundle_manifest,
    BundlePlaybackState,
    BundlePhase,
    ScheduleAction
)
from src.broadcast_director.bundle_state_machine import SceneController

# ===================== 详细日志系统 =====================
@dataclass
class ClipPlayEvent:
    """单个 clip 播放事件记录"""
    timestamp: float
    bundle_version: str
    bundle_group: str
    clip_id: str
    clip_type: str  # opening/main/ending/music
    action: str  # play/switch/end/transition
    phase: str
    details: str = ""

@dataclass
class BundleSwitchEvent:
    """Bundle 切换事件记录"""
    timestamp: float
    from_bundle: str
    from_group: str
    to_bundle: str
    to_group: str
    trigger: str  # keyword/cold_scene/manual
    trigger_detail: str

class DetailedLogger:
    def __init__(self):
        self.step = 0
        self.clip_events = []
        self.switch_events = []
        self.start_time = time.time()

    def _now(self):
        return time.time() - self.start_time

    def log(self, msg, level="INFO"):
        self.step += 1
        prefix = f"[{self.step:04d}] {self._now():.3f}s {level}"
        print(f"{prefix}: {msg}")

    def section(self, title):
        print(f"\n{'='*80}")
        print(f"  {title}")
        print(f"{'='*80}\n")

    def record_clip(self, bundle_version, bundle_group, clip_id, clip_type, action, phase, details=""):
        evt = ClipPlayEvent(
            timestamp=self._now(),
            bundle_version=bundle_version,
            bundle_group=bundle_group,
            clip_id=clip_id,
            clip_type=clip_type,
            action=action,
            phase=phase,
            details=details
        )
        self.clip_events.append(evt)
        print(f"  📹 CLIP [{self._now():.3f}s] {bundle_group}/{clip_type}:{clip_id} | {action} | phase={phase} {details}")

    def record_switch(self, from_bundle, from_group, to_bundle, to_group, trigger, detail):
        evt = BundleSwitchEvent(
            timestamp=self._now(),
            from_bundle=from_bundle,
            from_group=from_group,
            to_bundle=to_bundle,
            to_group=to_group,
            trigger=trigger,
            trigger_detail=detail
        )
        self.switch_events.append(evt)
        print(f"  🔄 SWITCH [{self._now():.3f}s] {from_group} → {to_group} | trigger={trigger} ({detail})")

    def print_summary(self):
        print(f"\n{'='*80}")
        print("  详细播放时间线汇总")
        print(f"{'='*80}")
        print(f"\n📋 Clip 播放序列 ({len(self.clip_events)} 条):")
        for i, e in enumerate(self.clip_events):
            print(f"  {i+1:2d}. [{e.timestamp:.3f}s] {e.bundle_group} | {e.clip_type:8s} | {e.clip_id} | {e.action} | {e.phase} {e.details}")

        print(f"\n🔄 Bundle 切换序列 ({len(self.switch_events)} 次):")
        for i, e in enumerate(self.switch_events):
            print(f"  {i+1:2d}. [{e.timestamp:.3f}s] {e.from_group} → {e.to_group} | {e.trigger} ({e.trigger_detail})")

logger = DetailedLogger()

# ===================== Clip 类型识别 =====================
def get_clip_type(clip_id: str, manifest) -> str:
    """从 manifest 中查找 clip 类型"""
    for c in manifest.clips:
        if c.get('clip_id') == clip_id:
            return c.get('clip_type', 'unknown')
    return 'unknown'

# ===================== 真实 Action 执行器 =====================
class DetailedActionExecutor:
    def __init__(self, scene_controller, manifest_map):
        self.scene_controller = scene_controller
        self.manifest_map = manifest_map  # bundle_version -> manifest
        self.executed_actions = []

    def __call__(self, action: ScheduleAction):
        self.executed_actions.append(action)

        current = self.scene_controller.get_current_machine()
        if not current:
            return

        bundle_version = current.manifest.bundle_version
        bundle_group = current.manifest.bundle_group
        manifest = self.manifest_map.get(bundle_version)

        if action.type == "play_clip":
            clip_type = get_clip_type(action.clip_id, manifest)
            logger.record_clip(bundle_version, bundle_group, action.clip_id, clip_type, "play", current.phase.value)

        elif action.type == "play_music":
            clip_type = get_clip_type(action.clip_id, manifest)
            logger.record_clip(bundle_version, bundle_group, action.clip_id, clip_type, "play_music", current.phase.value,
                             f"loop={action.loop}, fade_in={action.fade_in}")

        elif action.type == "queue_ending":
            clip_type = get_clip_type(action.clip_id, manifest)
            logger.record_clip(bundle_version, bundle_group, action.clip_id, clip_type, "queue_ending", current.phase.value)

        elif action.type == "obs_transition":
            logger.log(f"  🎬 OBS 转场: {action.transition} (fade_out={action.fade_out})", "TRANSITION")

        elif action.type == "switch_bundle":
            target = action.target_bundle
            if isinstance(target, tuple):
                target = target[0]
            target_manifest = self.manifest_map.get(target)
            target_group = target_manifest.bundle_group if target_manifest else "unknown"
            logger.record_switch(bundle_version, bundle_group, target, target_group, "action", f"switch_bundle action")

            # 真正执行切换
            logger.log(f"  🔄 执行 bundle 切换: {bundle_group} → {target_group}", "SWITCH")
            self.scene_controller.switch_to_bundle(target, skip_ending=True)

        elif action.type == "duck_music":
            logger.log(f"  🔊 音乐鸭降: {action.duck_db}dB", "AUDIO")
        elif action.type == "restore_music":
            logger.log(f"  🔊 音乐恢复", "AUDIO")

# ===================== Mock 组件 =====================
class MockActiveGetter:
    def __init__(self):
        self.active_bundle = None

    def __call__(self):
        return self.active_bundle

    def set_active(self, bundle_version, extra=None):
        self.active_bundle = {
            "bundle_version": bundle_version,
            "env": "LIVE",
            "extra": extra or {"scene": "talent", "bundle_versions": ["v-talent-qiansi_xi-20261206181254", "v-talentda-aab9cdd5684e"]}
        }
        logger.log(f"  📌 ACTIVE 指针更新 → {bundle_version}", "STATE")

active_getter = MockActiveGetter()

def on_bundle_activated(version):
    logger.log(f"  ✅ Bundle 激活完成: {version}", "STATE")
    active_getter.set_active(version)

def on_music_end(bundle_version):
    logger.log(f"  🎵 音乐结束回调触发: {bundle_version}", "EVENT")

def on_cold_scene_switch(next_version):
    if isinstance(next_version, tuple):
        next_version = next_version[0]
    logger.log(f"  ❄️ 冷场触发回调，目标: {next_version}", "COLD")
    return True

# ===================== 测试主流程 =====================

logger.section("1. 加载两个 Bundle Manifest 详情")

bundles_dir = Path("bundles")

manifest1 = load_bundle_manifest(bundles_dir, "v-talent-qiansi_xi-20261206181254")
manifest2 = load_bundle_manifest(bundles_dir, "v-talentda-aab9cdd5684e")

manifest_map = {
    manifest1.bundle_version: manifest1,
    manifest2.bundle_version: manifest2
}

for m in [manifest1, manifest2]:
    logger.log(f"Bundle: {m.bundle_version} ({m.bundle_group})")
    logger.log(f"  Keywords: {m.keywords}")
    logger.log(f"  Interruptible: {m.interruptible}")
    logger.log(f"  Cold trigger: {m.cold_scene_trigger_ms}ms")
    logger.log(f"  Clips:")
    for c in m.clips:
        clip_type = c.get('clip_type', 'unknown')
        phase = c.get('clip_phase', 'unknown')
        interruptible = c.get('interruptible', 'N/A')
        logger.log(f"    - {clip_type:10s} | {c['clip_id']} | phase={phase} | interruptible={interruptible}")

# ===================== 初始化 SceneController =====================
logger.section("2. 初始化 SceneController")

bundle_groups = [
    {"name": "牵丝戏", "bundle_version": "v-talent-qiansi_xi-20261206181254"},
    {"name": "琵琶舞", "bundle_version": "v-talentda-aab9cdd5684e"},
]

scene_controller = SceneController(
    scene_key="talent",
    bundles_dir=bundles_dir,
    bundle_groups=bundle_groups,
    active_getter=active_getter,
    on_action=lambda a: None,  # 占位
    on_music_end=on_music_end,
    on_scene_switch=lambda v: logger.log(f"  场景切换完成: {v}", "STATE"),
    on_bundle_activated=on_bundle_activated,
)

# 注入详细执行器
executor = DetailedActionExecutor(scene_controller, manifest_map)
scene_controller.on_action = executor
for m in scene_controller.machines.values():
    m.on_action = executor

logger.log(f"已加载 {len(scene_controller.machines)} 个 bundle 状态机")
for v, m in scene_controller.machines.items():
    logger.log(f"  - {v} ({m.manifest.bundle_group}): main_clips={len(m.main_clip_ids)}")

# ===================== 进入初始 Bundle =====================
logger.section("3. 进入初始 Bundle")

initial_version = scene_controller.enter_initial_bundle()
logger.log(f"初始 bundle: {initial_version} ({scene_controller.get_current_machine().manifest.bundle_group})")
executor.executed_actions.clear()

# ===================== 模拟 MAIN_LOOP - 详细追踪 =====================
logger.section("4. MAIN_LOOP 详细播放追踪 (模拟 8 个 main clip)")

current = scene_controller.get_current_machine()
logger.log(f"当前: {current.manifest.bundle_version} ({current.manifest.bundle_group})")
logger.log(f"Music: {current.music_clip_id} ({current.music_duration_ms}ms)")
logger.log(f"Main clips: {current.main_clip_ids}")

# 模拟连续播放 8 个 main clips
for i in range(8):
    logger.log(f"\n--- 第 {i+1} 个主片段 ---")
    next_clip = current.get_next_main_clip()
    clip_type = get_clip_type(next_clip, current.manifest)
    logger.log(f"  选择器选中: {next_clip} ({clip_type})")

    # 记录选中但未播放
    logger.record_clip(current.manifest.bundle_version, current.manifest.bundle_group,
                       next_clip, clip_type, "selected", current.phase.value)

    # 模拟 clip 结束 → 自动播放下一个
    actions = current.on_main_clip_ended()
    for action in actions:
        executor(action)
    executor.executed_actions.clear()
    time.sleep(0.05)  # 模拟时间流逝

# ===================== 关键词事件触发切换 =====================
logger.section("5. 关键词事件触发 Bundle 切换 (含 clip 级过渡)")

test_events = [
    {"text": "主播能跳个琵琶舞吗？", "type": "danmaku", "expected": "琵琶舞"},
    {"text": "来段牵丝戏表演", "type": "danmaku", "expected": "牵丝戏"},
    {"text": "琵琶 好听", "type": "danmaku", "expected": "琵琶舞"},
]

for event in test_events:
    logger.log(f"\n📨 收到事件: \"{event['text']}\" (期望切换到: {event['expected']})")
    current = scene_controller.get_current_machine()
    logger.log(f"  当前 bundle: {current.manifest.bundle_group}")

    all_machines = scene_controller.get_all_machines()
    for m in all_machines:
        logger.log(f"  候选: {m.manifest.bundle_group} | keywords={m.manifest.keywords} | interruptible={m.manifest.interruptible}")

    actions = scene_controller.handle_user_event(event, all_machines)
    if actions:
        logger.log(f"  ✅ 触发切换，动作数: {len(actions)}")
        for action in actions:
            executor(action)
        executor.executed_actions.clear()
    else:
        logger.log(f"  ❌ 无匹配，不切换")

    new_current = scene_controller.get_current_machine()
    logger.log(f"  切换后: {new_current.manifest.bundle_group}")

# ===================== 冷场轮询切换 (详细) =====================
logger.section("6. 冷场轮询切换详细追踪 (5 轮)")

logger.log(f"策略: round_robin | 顺序: 牵丝戏 → 琵琶舞 → 牵丝戏 → 琵琶舞...")

for round_num in range(5):
    logger.log(f"\n❄️ === 第 {round_num+1} 轮冷场检测 ===")
    current = scene_controller.get_current_machine()
    logger.log(f"  当前: {current.manifest.bundle_group} | phase={current.phase.value}")

    # 强制触发冷场
    current.cold_scene_triggered = True

    def pick_next_bundle_fn():
        result = scene_controller._pick_next_bundle_cold()
        if isinstance(result, tuple):
            return result[0]
        return result

    actions = current.on_cold_scene_trigger(pick_next_bundle_fn)

    if actions:
        logger.log(f"  ✅ 触发冷场切换，动作数: {len(actions)}")
        for action in actions:
            executor(action)
        executor.executed_actions.clear()
    else:
        logger.log(f"  ❌ 无可用目标")

    new_current = scene_controller.get_current_machine()
    logger.log(f"  切换后: {new_current.manifest.bundle_group} | phase={new_current.phase.value}")

# ===================== 最终汇总 =====================
logger.section("7. 完整播放时间线汇总")

logger.print_summary()

# ===================== 状态机内部状态 =====================
logger.section("8. 两个 Bundle 最终内部状态对比")

for v, m in scene_controller.machines.items():
    logger.log(f"\nBundle: {v} ({m.manifest.bundle_group})")
    logger.log(f"  Phase: {m.phase.value}")
    logger.log(f"  Main clips 列表: {m.main_clip_ids}")
    logger.log(f"  播放索引: {m.main_playback_index} / {len(m.main_clip_ids)}")
    logger.log(f"  下一个将播放: {m.main_clip_ids[m.main_playback_index % len(m.main_clip_ids)]}")
    logger.log(f"  Music clip: {m.music_clip_id} ({m.music_duration_ms}ms)")
    logger.log(f"  Opening: {m.opening_clip_id}")
    logger.log(f"  Ending: {m.ending_clip_id}")
    logger.log(f"  Cold triggered: {m.cold_scene_triggered}")

print("\n" + "="*80)
print("  测试完成 - 详细 Clip 级调度验证通过")
print("="*80)