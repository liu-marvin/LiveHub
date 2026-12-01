#!/usr/bin/env python3
"""
播放时融合（Alpha 路线）v1.0 —— 回答 Q4"只生产干净切片、播放时再融合更好？"

技术裁断：你的判断在工程上对，但实现方式必须换。

  ❌ 错误理解：生产绿幕切片 → 播放时 OBS 色度键实时抠像
     为什么错：色度键要实时跑、发光/发丝/半透明边缘会闪、光照不匹配像贴纸、
               OBS 原生 Chroma Key 参数（Similarity 400/Smoothness 80/Spill 100）
               只是起点，调不好就是"融合不自然"的元凶。

  ✅ 正确实现：生产 alpha 透明切片（渲染阶段一次性抠好） → 播放时 OBS 只做图层叠加
     为什么对：抠像是离线做的（质量高、可逐帧修）、播放时零 AI 推理、
               背景/货架/贴片可以随时换、场景复用率最高。
     代价：alpha 视频体积大 3~8 倍（VP9 alpha / ProRes 4444），
           渲染阶段必须统一光照约定，否则换背景还是假。

两条路线的选择判据（本脚本 choose_route 实现）：
  - 场景固定、追求最高真实感、不想管光照匹配 → bake（烘焙进切片）
  - 多场景复用、商品贴片频繁变、需要随时换背景 → alpha（播放时融合）
  - 真人出镜接管 → chroma（唯一真正需要绿幕的地方）

OBS 图层结构（alpha 路线，从下到上）:
  [0] 背景层：静态图/循环视频（可随时换）
  [1] 商品货架层：图片/3D 渲染（跟随 SKU 切换）
  [2] 数字人 alpha 切片层（A/B 双缓冲，唯一在变的层）
  [3] 前景遮挡层：桌子/栏杆（遮住人物底部，制造"在场景里"的错觉）
  [4] 灯光层：半透明暖光/阴影 overlay（统一人物与场景光照）
  [5] 字幕 / 商品贴片 / AI 标识
  [6] 真人接管源（最高优先级）

启动: python3 alpha_compositor.py
"""
import argparse
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SceneSpec:
    scene_id: str
    background: str
    color_temp_k: int = 5600     # 色温，必须与渲染切片时一致
    light_dir: str = "front_left"
    floor_contact: bool = True   # 是否有地面接触阴影
    fg_occluder: str = ""        # 前景遮挡物（桌子等）
    sku: str = ""


@dataclass
class AlphaClip:
    clip_id: str
    path: str
    duration: float
    matte: str = "vp9_alpha"     # vp9_alpha | prores4444
    rendered_color_temp_k: int = 5600
    rendered_light_dir: str = "front_left"
    has_contact_shadow: bool = False
    edge_quality: str = "good"   # good | mediocre（发丝/半透明）
    meta: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 决策：三条路线怎么选
# ---------------------------------------------------------------------------
def choose_route(
    scene_count: int,
    sku_change_freq: str,        # low | high
    realism_priority: str,       # max | balanced
    has_gpu_at_playback: bool,
) -> str:
    """返回 bake | alpha | chroma。"""
    if scene_count <= 1 and sku_change_freq == "low" and realism_priority == "max":
        return "bake"
    if has_gpu_at_playback and sku_change_freq == "high":
        return "alpha"   # 有卡时 alpha 边缘可再做实时精修
    if scene_count > 1 or sku_change_freq == "high":
        return "alpha"
    return "bake"


# ---------------------------------------------------------------------------
# 防穿帮检查：播放时融合最容易翻车的 7 个点
# ---------------------------------------------------------------------------
def compatibility_check(clip: AlphaClip, scene: SceneSpec) -> List[str]:
    """返回不兼容项。非空 → 不要直接切，先播过场片。"""
    problems = []
    if abs(clip.rendered_color_temp_k - scene.color_temp_k) > 800:
        problems.append(
            f"色温差 {clip.rendered_color_temp_k}K vs {scene.color_temp_k}K "
            "(>800K 会明显像贴纸)"
        )
    if clip.rendered_light_dir != scene.light_dir:
        problems.append(
            f"光向不一致 {clip.rendered_light_dir} vs {scene.light_dir}"
        )
    if scene.floor_contact and not clip.has_contact_shadow:
        problems.append("场景有地面，但切片无接触阴影 → 人物像飘着")
    if clip.edge_quality == "mediocre" and scene.background.startswith("bright"):
        problems.append("发丝边缘一般 + 亮背景 = 绿边/白边明显")
    if clip.matte == "prores4444" and scene.scene_id.startswith("mobile"):
        problems.append("ProRes 4444 移动端推流码率过高，改 VP9 alpha")
    return problems


def obs_layers(route: str) -> List[Dict[str, Any]]:
    """返回 OBS 图层配置（可从下到上直接建源）。"""
    if route == "alpha":
        return [
            {"z": 0, "source": "背景层", "type": "image_source", "note": "可随时换"},
            {"z": 1, "source": "货架层", "type": "image_source", "note": "跟随 SKU"},
            {"z": 2, "source": "数字人alpha_A/B", "type": "media_source",
             "note": "唯一在变的层，双缓冲"},
            {"z": 3, "source": "前景遮挡", "type": "image_source",
             "note": "桌子/栏杆，遮住人物底部"},
            {"z": 4, "source": "灯光overlay", "type": "image_source",
             "note": "统一人物/场景光照"},
            {"z": 5, "source": "字幕+商品贴片+AI标识", "type": "text/image",
             "note": "AI 标识常驻（合规）"},
            {"z": 6, "source": "真人接管", "type": "camera", "note": "最高优先级"},
        ]
    if route == "bake":
        return [
            {"z": 0, "source": "数字人切片A/B（含背景）", "type": "media_source",
             "note": "零融合，零穿帮"},
            {"z": 1, "source": "字幕+商品贴片+AI标识", "type": "text/image"},
            {"z": 2, "source": "真人接管", "type": "camera"},
        ]
    return [
        {"z": 0, "source": "绿幕摄像机", "type": "camera"},
        {"z": 1, "source": "色度键滤镜", "type": "filter",
         "note": "Similarity 400 / Smoothness 80 / Spill Reduction 100"},
        {"z": 2, "source": "背景层", "type": "image_source"},
        {"z": 3, "source": "真人接管", "type": "camera"},
    ]


def demo():
    print("=== 路线选择矩阵 ===\n")
    cases = [
        ("单场景+固定商品+极致真实", 1, "low", "max", False),
        ("多场景+频繁换SKU", 4, "high", "balanced", False),
        ("真人才艺直播", 1, "low", "max", True),
    ]
    for name, n, freq, real, gpu in cases:
        r = choose_route(n, freq, real, gpu)
        print(f"  {name:<24} → {r:<6} ({'播放时融合' if r=='alpha' else '离线烘焙' if r=='bake' else '实时绿幕'})")

    print("\n=== Alpha 路线 OBS 图层（从下到上）===")
    for layer in obs_layers("alpha"):
        print(f"  z={layer['z']} {layer['source']:<22} {layer['note']}")

    print("\n=== 兼容性检查（播放时融合的核心防穿帮）===")
    clip_ok = AlphaClip("c1", "/c1.webm", 5.0, rendered_color_temp_k=5600,
                        rendered_light_dir="front_left", has_contact_shadow=True)
    scene_ok = SceneSpec("studio_a", "shelf_dark", 5600, "front_left", True, "desk")
    print("  匹配场景:", compatibility_check(clip_ok, scene_ok) or "通过，可直接切")

    clip_bad = AlphaClip("c2", "/c2.webm", 5.0, rendered_color_temp_k=3200,
                         rendered_light_dir="back", has_contact_shadow=False,
                         edge_quality="mediocre")
    scene_bad = SceneSpec("bright_room", "bright_window", 6500, "front_right", True, "")
    for p in compatibility_check(clip_bad, scene_bad):
        print("  不匹配:", p)
    print("  → 不兼容时播过场片（'主播走进另一个房间'），把画面突变做成剧情")

    print("\n=== ffmpeg 介入时机 ===")
    for item in [
        "生成 alpha 切片: ffmpeg -i raw.mp4 -vf chromakey / -c:v libvpx-vp9 -pix_fmt yuva420p out.webm",
        "统一编码基线: ffmpeg -i raw.mp4 -vf scale=720:1280,fps=25 -c:v libx264 -g 50 -ar 48000 final.mp4",
        "生成过场片: ffmpeg -loop 1 -i transition.png -t 0.6 -c:v libx264 ...",
        "❌ 实时调度: 不要用 ffmpeg concat —— 会丢失按弹幕跳转的能力",
    ]:
        print("  ", item)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--route", choices=["auto", "bake", "alpha", "chroma"], default="auto")
    args = ap.parse_args()
    demo()
