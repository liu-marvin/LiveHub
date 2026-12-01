#!/usr/bin/env python3
"""
场景合成层 v0.1 —— 回答 Q4：场景如何变化、绿幕如何看不出合成、如何融入架构。

核心判断（来自 2026-11 的浏览器调研）:
  有两条路，别混着用:

  路线 A【烘焙进切片】—— 推荐，切片模式的主路
    在离线渲染时就让模型直接输出"人物+背景+商品"的完整画面。
    证据：Vidu S2 官方支持"参考图控制背景/服装/商品交互"，
    离线数字人 = 一张图 + 一段音频 → 带背景的成品视频。
    优点：零实时合成、零抠像穿帮、场景变化 = 换一套切片。
    缺点：场景切换以切片为单位，不能逐帧自由换。

  路线 B【OBS 绿幕叠加】—— 备用，只用于真人/实时源
    OBS Chroma Key 官方文档参数起点：
      Similarity 400 / Smoothness 80 / Spill Reduction 100 / Key Color Green
    优点：场景可任意切换，人物与背景解耦。
    缺点：发丝边缘、绿溢色、光照方位不一致、阴影缺失——四个穿帮点。
    证据：多个 2026 教程都指向同一组问题（边缘溢色 + 布光 + 光圈）。

  路线 C【AI 抠图预处理】—— 路线 B 的增强
    RMBG-2.0 / BiRefNet 做离线精细抠图，生成带 alpha 的 PNG 序列或 ProRes 4444，
    再进 OBS 叠加。比纯色度键边缘好，但要离线跑（4060 8G 可跑，慢）。

本模块做什么:
  1. 场景配置（scene registry）：每个场景声明背景、光照方向、色温、阴影、机位
  2. 合成路线选择器：按内容类型自动选 A/B/C
  3. 合成质检清单：Insertion 检查（穿帮点逐条验）
  4. 场景切换编排：避免"人在 A 场景、声音在 B 场景"的错配

启动: python3 scene_compositor.py
"""
import argparse
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Scene:
    scene_id: str
    background: str                  # 背景素材路径或生成提示词
    light_direction: str = "front_left"   # front_left | front_right | top | backlit
    color_temp_k: int = 5600
    has_shadow: bool = True
    camera_angle: str = "eye_level"
    palette: List[str] = field(default_factory=list)
    note: str = ""


@dataclass
class CompositePlan:
    clip_id: str
    route: str                       # baked | chroma | ai_matte
    scene: Scene
    layers: List[str] = field(default_factory=list)
    checks: List[str] = field(default_factory=list)


class SceneRegistry:
    def __init__(self):
        self.scenes: Dict[str, Scene] = {}

    def add(self, s: Scene):
        self.scenes[s.scene_id] = s

    def get(self, sid: str) -> Scene:
        if sid not in self.scenes:
            raise KeyError(f"未注册场景 {sid}")
        return self.scenes[sid]

    def compatibility(self, a: str, b: str) -> Dict[str, Any]:
        """两个场景能否直接切换而不穿帮。"""
        sa, sb = self.get(a), self.get(b)
        diffs = []
        if sa.light_direction != sb.light_direction:
            diffs.append(f"光照方向 {sa.light_direction} -> {sb.light_direction}")
        if abs(sa.color_temp_k - sb.color_temp_k) > 800:
            diffs.append(f"色温 {sa.color_temp_k}K -> {sb.color_temp_k}K")
        if sa.has_shadow != sb.has_shadow:
            diffs.append("阴影有无不一致")
        if sa.camera_angle != sb.camera_angle:
            diffs.append(f"机位 {sa.camera_angle} -> {sb.camera_angle}")
        return {"from": a, "to": b, "compatible": not diffs, "issues": diffs}


class Compositor:
    """按内容类型选合成路线。"""

    def __init__(self, registry: SceneRegistry):
        self.registry = registry

    def plan(self, clip_id: str, kind: str, scene_id: str) -> CompositePlan:
        scene = self.registry.get(scene_id)
        if kind in ("speech", "product", "dance", "song", "transition", "idle"):
            # 预渲染切片：场景直接烘进画面
            route = "baked"
            layers = [f"背景(已烘焙):{scene.background}", f"数字人切片:{clip_id}",
                      "商品贴片(可选)", "字幕", "AI 标识"]
            checks = self._baked_checks(scene)
        elif kind == "live_person":
            # 真人实时源：走绿幕
            route = "chroma"
            layers = [f"背景层:{scene.background}", "真人绿幕源(Chroma Key)",
                      "商品贴片", "字幕", "AI 标识"]
            checks = self._chroma_checks(scene)
        else:
            route = "ai_matte"
            layers = [f"背景层:{scene.background}", "AI 抠像切片(带 alpha)", "字幕", "AI 标识"]
            checks = self._chroma_checks(scene) + ["alpha 边缘无锯齿", "无绿边残留"]
        return CompositePlan(clip_id, route, scene, layers, checks)

    def _baked_checks(self, s: Scene):
        return [
            "背景与人物光照方向一致（渲染时已统一）",
            "阴影落在背景地面上（渲染时已生成）",
            "切换前后场景 ID 相同，或在过场片里换场景",
            "AI 标识层常驻显示",
        ]

    def _chroma_checks(self, s: Scene):
        return [
            "绿布平整无褶皱、不反光（RGB 约 0A9A38）",
            "人物距绿幕 ≥1.5m，避免绿光反射到身上",
            f"主光方向与目标场景一致：{s.light_direction}",
            "侧后方 45° 加发灯，分离人物与背景边缘",
            "OBS 参数起点：Similarity 400 / Smoothness 80 / Spill Reduction 100",
            "检查发丝/肩部无绿边（Spill Reduction 调高）",
            "人物与背景有接触阴影，否则像贴纸",
            f"色温匹配目标场景 {s.color_temp_k}K",
        ]


def demo():
    reg = SceneRegistry()
    reg.add(Scene("studio_a", "深色渐变直播间", "front_left", 5600, True, "eye_level",
                  ["深灰", "暖光"], "默认带货场景"))
    reg.add(Scene("studio_b", "货架实景", "front_right", 4800, True, "eye_level",
                  ["木色", "暖黄"], "切换会穿帮：光向+色温都变"))
    reg.add(Scene("dance_stage", "舞台聚光", "top", 6500, False, "low_angle",
                  ["黑", "紫"], "才艺场景"))

    comp = Compositor(reg)
    print("=== 合成路线自动选择 ===")
    for cid, kind, sid in [
        ("price_001", "product", "studio_a"),
        ("dance_001", "dance", "dance_stage"),
        ("live_cam", "live_person", "studio_a"),
        ("weird", "mystery", "studio_a"),
    ]:
        p = comp.plan(cid, kind, sid)
        print(f"  {cid:<12} {kind:<12} -> route={p.route}")

    print("\n=== 场景切换兼容性 ===")
    for a, b in [("studio_a", "studio_a"), ("studio_a", "studio_b"), ("studio_a", "dance_stage")]:
        r = reg.compatibility(a, b)
        print(f"  {a} -> {b}: compatible={r['compatible']} issues={r['issues']}")

    print("\n=== 绿幕方案质检清单（真人源才需要）===")
    p = comp.plan("live_cam", "live_person", "studio_a")
    for i, c in enumerate(p.checks, 1):
        print(f"  {i}. {c}")

    print("\n=== 架构落点 ===")
    print("  SceneRegistry + 场景元数据放进 ContentContract.semantic.scene")
    print("  调度器切场景前先查 compatibility()，不兼容则强制播 transition 过场片")
    print("  推荐：切片全部走 baked 路线，绿幕只留给真人接管时的备用源")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", default=True)
    args = ap.parse_args()
    if args.demo:
        demo()
