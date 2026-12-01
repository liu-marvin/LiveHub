#!/usr/bin/env python3
"""
无缝切片播放器 v0.1 —— 解决"切片切换卡顿/生硬"问题。

核心思路（四层防御，从便宜到昂贵）:
  1. 预加载（preload）：提前把下一条切片塞进"待命源"，切换时只是切换可见源，
     不是"改文件+重新解码"，这消除了 200~800ms 的黑帧/首帧抖动。
  2. 行为衔接（behavior seam）：切片统一从"中性待机姿势"起、收在"中性待机姿势"，
     任意两条拼接都不会跳动作。这是最有效、零成本的一招（内容侧规范）。
  3. 转场遮蔽（stinger / Luma 淡入）：切换瞬间用 150~300ms 的转场或短交叉淡化，
     把 1~2 帧的不连续藏在动效里。注意 stinger 对视频格式敏感，见文档。
  4. 动态兜底（dynamic bridge）：只有需要"实时回答问题"时，才走渲染层生成一段
     动态桥接片，播完再回到切片库。这条链路慢，是最后手段。

调度器调用协议:
  player.prepare(clip)  -> 预加载待命（可提前 1~2 条）
  player.play(clip)     -> 无缝切换（要求已 prepare）
  player.tick()         -> 检查当前片是否播完，播完切到下一条/待机循环

依赖: obs-websocket v5 (pip install websocket-client)
启动: python3 seamless_player.py --dry-run
"""
import argparse
import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Clip:
    id: str
    path: str
    duration: float
    kind: str = "speech"          # speech | dance | song | joke | idle
    # 行为衔接锚点：切片首尾 Must 是中性待机姿势（秒）
    in_seam: float = 0.0
    out_seam: float = 0.0
    transition: str = "auto"      # auto | cut | fade | stinger
    meta: Dict[str, Any] = field(default_factory=dict)


class ObsBridge:
    """OBS 客户端接口，与 trigger_workbench.ObsClient 协议一致。dry-run 时打印。"""

    def __init__(self, dry_run=True, client=None):
        self.dry_run = dry_run
        self.client = client

    def call(self, req, data=None):
        if self.dry_run:
            return None
        return self.client.call(req, data) if self.client else None

    def set_input(self, source: str, path: str, loop: bool = False):
        self.call(
            "SetInputSettings",
            {
                "inputName": source,
                "inputSettings": {"local_file": path, "loop": loop},
            },
        )

    # obs-websocket v5 正确请求名（此前误用 v4 的 PlayMediaSource/PauseMediaSource，
    # 以及不存在的 SetSceneTransitionDuration；已按官方 protocol.md 修正）
    PLAY = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PLAY"
    PAUSE = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PAUSE"
    RESTART = "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_RESTART"

    def play(self, source: str):
        self.call("TriggerMediaInputAction", {"inputName": source, "action": self.PLAY})

    def pause(self, source: str):
        self.call("TriggerMediaInputAction", {"inputName": source, "action": self.PAUSE})

    def restart(self, source: str):
        self.call("TriggerMediaInputAction", {"inputName": source, "action": self.RESTART})

    def set_visibility(self, source: str, visible: bool):
        self.call("SetSourceRender", {"source": source, "render": visible})

    def set_transition(self, name: str, duration_ms: int):
        self.call("SetCurrentSceneTransition", {"transitionName": name})
        self.call("SetCurrentSceneTransitionDuration", {"transitionDuration": duration_ms})

    def set_volume_db(self, source: str, db: float):
        """音频淡入淡出：用 SetInputVolume 逐帧调 dB，避免爆音。"""
        self.call("SetInputVolume", {"inputName": source, "volumeDb": round(db, 2)})


class SeamlessPlayer:
    """双缓冲无缝播放器。两个媒体源 A/B 交替：播 A 时预载 B，播 B 时预载 A。"""

    def __init__(
        self,
        obs: ObsBridge,
        slots: tuple = ("切片源A", "切片源B"),
        transition_ms: int = 220,
        dry_run: bool = True,
    ):
        self.obs = obs
        self.slots = slots
        self.transition_ms = transition_ms
        self.dry_run = dry_run
        self.active_slot = 0
        self.loaded: Dict[int, Optional[Clip]] = {0: None, 1: None}
        self.current: Optional[Clip] = None
        self.started_at = 0.0
        self.idle_library: List[Clip] = []
        self.timeline: List[Dict[str, Any]] = []

    def _standby_slot(self) -> int:
        return 1 - self.active_slot

    def prepare(self, clip: Clip, loop: bool = False):
        """把 clip 预加载进待命槽。这是"提前做重活"的关键步骤。"""
        slot = self._standby_slot()
        self.obs.set_input(self.slots[slot], clip.path, loop=loop)
        self.loaded[slot] = clip
        self._log("prepare", slot, clip.id, note="预加载完成，未播出")
        return slot

    def play(self, clip: Clip, force_prepare: bool = False):
        """无缝切换：若目标片已在待命槽则直接切；否则先 prepare 再切。"""
        standby = self._standby_slot()
        if self.loaded[standby] is None or self.loaded[standby].id != clip.id or force_prepare:
            self.prepare(clip)
        # 转场遮蔽：淡入/动态转场，覆盖切换瞬间的不连续
        trans = clip.transition
        if trans == "fade":
            self.obs.set_transition("Fade", self.transition_ms)
        elif trans == "stinger":
            self.obs.set_transition("Stinger", self.transition_ms)
        # 切换可见源：此时文件已解码好，只是切换渲染，几乎零延迟
        self.obs.set_visibility(self.slots[self.active_slot], False)
        self.obs.play(self.slots[standby])
        self.obs.set_visibility(self.slots[standby], True)
        self.active_slot = standby
        self.current = clip
        self.started_at = time.time()
        self._log("switch", self.active_slot, clip.id, note=f"转场={trans}")
        return clip

    def tick(self, now: Optional[float] = None, next_clip: Optional[Clip] = None):
        """当前片播完 -> 播下一片或待机循环。返回是否发生了切换。"""
        now = now or time.time()
        if not self.current:
            return False
        remain = self.started_at + self.current.duration - now
        if remain > 0:
            return False
        target = next_clip
        if target is None and self.idle_library:
            target = self.idle_library[int(now) % len(self.idle_library)]
        if target is None:
            return False
        self.play(target)
        return True

    def _log(self, action, slot, clip_id, note=""):
        rec = {
            "t": round(time.time() % 100000, 3),
            "action": action,
            "slot": self.slots[slot],
            "clip": clip_id,
            "note": note,
        }
        self.timeline.append(rec)
        if self.dry_run:
            print(f"[{rec['t']:>10}] {action:<8} slot={rec['slot']} clip={clip_id} {note}")


# ---------------------------------------------------------------------------
# 内容侧规范检查器：在切片入库前拦截"会穿帮"的切片
# ---------------------------------------------------------------------------


def validate_seam(clip: Clip, min_seam=0.35) -> List[str]:
    """返回切片的行为衔接问题。规范不达标 → 拒绝入库或重渲染。"""
    problems = []
    if clip.out_seam < min_seam:
        problems.append(
            f"{clip.id}: 结尾中性姿势仅 {clip.out_seam}s < {min_seam}s，"
            "切换时有概率跳动作"
        )
    if clip.in_seam < min_seam:
        problems.append(
            f"{clip.id}: 开头中性姿势仅 {clip.in_seam}s < {min_seam}s，"
            "上一条切进来会突兀"
        )
    if clip.duration <= 0:
        problems.append(f"{clip.id}: duration 非法")
    return problems


def load_manifest(path: str) -> List[Clip]:
    data = json.load(open(path, encoding="utf-8"))
    clips = data["clips"] if isinstance(data, dict) else data
    return [Clip(**{k: v for k, v in c.items() if k in Clip.__dataclass_fields__}) for c in clips]


def demo():
    obs = ObsBridge(dry_run=True)
    player = SeamlessPlayer(obs, dry_run=True)
    player.idle_library = [
        Clip("idle_breath", "/clips/idle_breath.mp4", 12.0, "idle", 0.5, 0.5, "fade"),
        Clip("idle_smile", "/clips/idle_smile.mp4", 12.0, "idle", 0.5, 0.5, "fade"),
    ]
    a = Clip("price_001", "/clips/price_001.mp4", 5.0, "speech", 0.4, 0.4, "fade")
    b = Clip("dance_gift", "/clips/dance_gift.mp4", 15.0, "dance", 0.5, 0.5, "cut")
    c = Clip("joke_002", "/clips/joke_002.mp4", 8.0, "joke", 0.4, 0.4, "fade")
    print("--- 预加载 A，切换 ---")
    player.prepare(a)
    player.play(a)
    print("--- A 播放中，提前预加载 B（关键：不打断当前画面）---")
    player.prepare(b)
    print("--- 切换到 B：待命槽已就绪，只做可见性切换 ---")
    player.play(b)
    print("--- B 播放中，预加载 C ---")
    player.prepare(c)
    player.play(c)
    print("\n--- 中性姿势规范检查 ---")
    bad = Clip("bad_clip", "/x.mp4", 4.0, "speech", 0.0, 0.1)
    print(validate_seam(bad) or "全部通过")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--manifest", help="真实 manifest.json；给出则做规范检查")
    args = ap.parse_args()
    if args.manifest:
        for c in load_manifest(args.manifest):
            for p in validate_seam(c):
                print("WARN", p)
    else:
        demo()
