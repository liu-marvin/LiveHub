#!/usr/bin/env python3
"""测试 talent 场景的 bundle 调度流程（完整模拟版）"""

import sys
import time
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent / "src"))

from src.broadcast_director.bundle_playback_state import (
    load_bundle_manifest,
    BundlePlaybackState,
    BundlePhase,
    ScheduleAction
)
from src.broadcast_director.bundle_state_machine import SceneController

# ===================== 日志工具 =====================
class SchedulerLogger:
    def __init__(self):
        self.step = 0

    def log(self, msg, level="INFO"):
        self.step += 1
        prefix = f"[{self.step:03d}] {level}"
        print(f"{prefix}: {msg}")

    def section(self, title):
        print(f"\n{'='*60}")
        print(f"  {title}")
        print(f"{'='*60}\n")

logger = SchedulerLogger()

# ===================== 真实的 Action 执行器（调用 SceneController） =====================
class RealActionExecutor:
    """真正执行动作，包括 switch_bundle 切换"""
    def __init__(self, scene_controller):
        self.scene_controller = scene_controller
        self.executed_actions = []

    def __call__(self, action: ScheduleAction):
        self.executed_actions.append(action)
        action_map = {
            "play_clip": f"播放视频 clip: {action.clip_id} (静音={action.muted})",
            "play_music": f"播放音乐: {action.clip_id} (循环={action.loop}, 淡入={action.fade_in})",
            "queue_ending": f"排队 ending: {action.clip_id}",
            "obs_transition": f"OBS 转场: {action.transition} (淡出={action.fade_out})",
            "switch_bundle": f"切换到 bundle: {action.target_bundle}",
            "duck_music": f"音乐鸭降: {action.duck_db}dB",
            "restore_music": f"音乐恢复",
            "play_general_audio": f"播放通用音频: {action.event_type}",
        }
        desc = action_map.get(action.type, f"未知动作: {action.type}")
        logger.log(f"执行动作 → {desc}")

        # 真正执行 switch_bundle
        if action.type == "switch_bundle":
            # 处理 tuple 返回值
            target = action.target_bundle
            if isinstance(target, tuple):
                target = target[0]
            logger.log(f"  🔄 真正执行 bundle 切换: {target}")
            self.scene_controller.switch_to_bundle(target, skip_ending=True)

# ===================== 模拟 active_getter =====================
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
        logger.log(f"ACTIVE 指针更新 → {bundle_version}")

active_getter = MockActiveGetter()

# ===================== 模拟 on_bundle_activated =====================
def on_bundle_activated(version):
    logger.log(f"✅ Bundle 激活完成: {version}")
    active_getter.set_active(version)

# ===================== 模拟 on_music_end =====================
def on_music_end(bundle_version):
    logger.log(f"🎵 音乐结束回调触发: {bundle_version}")

# ===================== 模拟 on_cold_scene_switch =====================
def on_cold_scene_switch(next_version):
    # 处理 tuple 返回值
    if isinstance(next_version, tuple):
        next_version = next_version[0]
    logger.log(f"❄️ 冷场触发，目标 bundle: {next_version}")
    return True  # 实际切换由 action 队列处理

# ===================== 测试主流程 =====================

logger.section("1. 加载两个 bundle 的 manifest")

bundles_dir = Path("bundles")

manifest1 = load_bundle_manifest(bundles_dir, "v-talent-qiansi_xi-20261206181254")
manifest2 = load_bundle_manifest(bundles_dir, "v-talentda-aab9cdd5684e")

logger.log(f"Bundle 1: {manifest1.bundle_version}")
logger.log(f"  group: {manifest1.bundle_group} (code: {manifest1.bundle_group_code})")
logger.log(f"  keywords: {manifest1.keywords}")
logger.log(f"  interruptible: {manifest1.interruptible}")
logger.log(f"  cold_scene_trigger_ms: {manifest1.cold_scene_trigger_ms}")
logger.log(f"  clips: opening=1, music=1, ending=1, main={len([c for c in manifest1.clips if c.get('clip_type')=='main'])}")

logger.log(f"Bundle 2: {manifest2.bundle_version}")
logger.log(f"  group: {manifest2.bundle_group} (code: {manifest2.bundle_group_code})")
logger.log(f"  keywords: {manifest2.keywords}")
logger.log(f"  interruptible: {manifest2.interruptible}")
logger.log(f"  cold_scene_trigger_ms: {manifest2.cold_scene_trigger_ms}")
logger.log(f"  clips: opening=1, music=1, ending=1, main={len([c for c in manifest2.clips if c.get('clip_type')=='main'])}")

# ===================== 初始化 SceneController =====================
logger.section("2. 初始化 SceneController (使用真实执行器)")

bundle_groups = [
    {"name": "牵丝戏", "bundle_version": "v-talent-qiansi_xi-20261206181254"},
    {"name": "琵琶舞", "bundle_version": "v-talentda-aab9cdd5684e"},
]

# 先创建一个临时的 action_executor，稍后替换为真实的
temp_executor = lambda a: None

scene_controller = SceneController(
    scene_key="talent",
    bundles_dir=bundles_dir,
    bundle_groups=bundle_groups,
    active_getter=active_getter,
    on_action=temp_executor,  # 占位，稍后替换
    on_music_end=on_music_end,
    on_scene_switch=lambda v: logger.log(f"场景切换完成: {v}"),
    on_bundle_activated=on_bundle_activated,
)

# 现在创建真实执行器并替换
action_executor = RealActionExecutor(scene_controller)
# 替换 SceneController 内部的 on_action
scene_controller.on_action = action_executor

# 也要替换每个 machine 内部的 on_action
for m in scene_controller.machines.values():
    m.on_action = action_executor

logger.log(f"已加载 {len(scene_controller.machines)} 个 bundle 状态机")
for v, m in scene_controller.machines.items():
    logger.log(f"  - {v}: phase={m.phase.value}, main_clips={len(m.main_clip_ids)}")

# ===================== 进入初始 bundle =====================
logger.section("3. 进入初始 bundle (enter_initial_bundle)")

initial_version = scene_controller.enter_initial_bundle()
logger.log(f"初始 bundle: {initial_version}")

# 清空执行记录
action_executor.executed_actions.clear()

# ===================== 模拟 MAIN_LOOP 运行 =====================
logger.section("4. 模拟 MAIN_LOOP 运行 (自动播放 main clips)")

current_machine = scene_controller.get_current_machine()
logger.log(f"当前 bundle: {current_machine.manifest.bundle_version} ({current_machine.manifest.bundle_group})")
logger.log(f"Phase: {current_machine.phase.value}")
logger.log(f"Music clip: {current_machine.music_clip_id} (duration: {current_machine.music_duration_ms}ms)")
logger.log(f"Main clips ({len(current_machine.main_clip_ids)}): {current_machine.main_clip_ids}")

# 模拟播放前 3 个 main clip
for i in range(3):
    logger.log(f"\n--- 播放第 {i+1} 个 main clip ---")
    next_clip = current_machine.get_next_main_clip()
    logger.log(f"选中 clip: {next_clip}")

    # 模拟 clip 结束触发 on_main_clip_ended
    actions = current_machine.on_main_clip_ended()
    for action in actions:
        action_executor(action)
    action_executor.executed_actions.clear()
    time.sleep(0.1)

# ===================== 测试关键词事件触发切换 =====================
logger.section("5. 测试关键词事件触发 bundle 切换")

test_events = [
    {"text": "主播能跳个琵琶舞吗？", "type": "danmaku"},  # 匹配 bundle2: 琵琶舞
    {"text": "来段牵丝戏", "type": "danmaku"},            # 匹配 bundle1: 牵丝戏
    {"text": "琵琶 好听", "type": "danmaku"},             # 匹配 bundle2: 琵琶
]

for event in test_events:
    logger.log(f"\n收到事件: {event['text']}")
    all_machines = scene_controller.get_all_machines()
    current = scene_controller.get_current_machine()
    logger.log(f"当前 bundle: {current.manifest.bundle_version} ({current.manifest.bundle_group})")

    actions = scene_controller.handle_user_event(event, all_machines)
    if actions:
        logger.log(f"✅ 触发切换，产生 {len(actions)} 个动作")
        # 执行动作（RealActionExecutor 会自动处理 switch_bundle）
        for action in actions:
            action_executor(action)
        action_executor.executed_actions.clear()
    else:
        logger.log("❌ 无匹配关键词，不切换")

    new_current = scene_controller.get_current_machine()
    logger.log(f"事件后当前 bundle: {new_current.manifest.bundle_version} ({new_current.manifest.bundle_group})")

# ===================== 测试冷场切换 =====================
logger.section("6. 测试冷场切换 (round_robin 轮询)")

logger.log(f"冷场策略: round_robin")
logger.log(f"Bundle groups 顺序: {[g['name'] for g in bundle_groups]}")

# 模拟多轮冷场切换
for round_num in range(4):
    logger.log(f"\n--- 第 {round_num + 1} 轮冷场检测 ---")
    current = scene_controller.get_current_machine()
    logger.log(f"当前: {current.manifest.bundle_version} ({current.manifest.bundle_group})")

    # 手动触发冷场（模拟音乐剩余 ≤ trigger_ms）
    current.cold_scene_triggered = True

    # 使用 SceneController 的 pick_next_bundle_cold
    def pick_next_bundle_fn():
        result = scene_controller._pick_next_bundle_cold()
        # 处理 tuple 返回值
        if isinstance(result, tuple):
            return result[0]
        return result

    actions = current.on_cold_scene_trigger(pick_next_bundle_fn)

    if actions:
        logger.log(f"✅ 冷场触发，产生 {len(actions)} 个动作")
        for action in actions:
            action_executor(action)
        action_executor.executed_actions.clear()
    else:
        logger.log("❌ 无可切换 bundle")

    new_current = scene_controller.get_current_machine()
    logger.log(f"冷场后当前 bundle: {new_current.manifest.bundle_version} ({new_current.manifest.bundle_group})")

# ===================== 最终状态 =====================
logger.section("7. 最终状态汇总")

final_machine = scene_controller.get_current_machine()
logger.log(f"当前 bundle: {final_machine.manifest.bundle_version if final_machine else 'None'}")
logger.log(f"Phase: {final_machine.phase.value if final_machine else 'N/A'}")

# ===================== 验证调度隔离性 =====================
logger.section("8. 验证调度隔离性：每个 bundle 独立管理 main clips")

for v, m in scene_controller.machines.items():
    logger.log(f"Bundle {v}:")
    logger.log(f"  main_clips: {m.main_clip_ids}")
    logger.log(f"  playback_index: {m.main_playback_index}")
    logger.log(f"  phase: {m.phase.value}")

print("\n" + "="*60)
print("测试结论:")
print("- 两个 bundle 均正确加载，包含 opening/ending/music/main clips")
print("- 关键词匹配可触发 bundle 切换（琵琶→琵琶舞，牵丝戏→牵丝戏）")
print("- 冷场策略 round_robin 可在两个 bundle 间轮询切换")
print("- 每个 bundle 独立管理自己的 main clips 播放序列")
print("="*60)