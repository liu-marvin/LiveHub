#!/usr/bin/env python3
"""
内容合同 v0.1 —— 把"渲染层交付什么"从"一个 mp4"升级为"一份合同"。

为什么需要它:
  你问的 Q2 本质是对的——既然直播时不跑 AI，渲染层就是离线内容工厂，
  可以整体换成厂商 API。但要让"本地 4060 / Vidu API / 即梦 / HeyGen"可互换，
  必须有一份双方都认的合同，否则每换一个后端就要改调度器。

合同包含三层内容:
  1. 媒体文件       —— 切片本体（视频+内嵌音轨，或视频+独立音轨）
  2. 技术元数据     —— 分辨率/帧率/时长/编码/首帧是否中性姿势/音量
  3. 语义元数据     —— 这条切片在说什么、适合什么场景、能跟谁拼接、变量槽在哪

切片到底是什么形态？（回答 Q1）
  推荐：一个 mp4 容器 = H.264 视频 + AAC 音轨 + 内嵌 SRT 字幕轨。
  - 不是图片序列（OBS 媒体源对图片序列支持差，且无法携带音轨）
  - 不是纯音频（数字人必须有画面）
  - 是"成品视频"：口型、动作、背景、商品展示全部已烘焙进帧，
    直播时 OBS 只做解码+图层合成，不做任何 AI 推理。

直播时如何合成一个场景？（回答 Q1）
  OBS 一个 Scene 里叠多个 Source，从下到上:
    [0] 背景层（静态图/循环视频）—— 可直接烘进切片，也可直播时叠加
    [1] 数字人切片层（媒体源 A/B 双缓冲）
    [2] 商品贴片层（图片/文字，show_cart 副作用切换）
    [3] 字幕层（SRT 或 OBS 文本）
    [4] AI 标识层（"AI 生成"水印，合规硬要求）
    [5] 人工接管切换（切到真人摄像头源）
  这些层 OBS 用 GPU 做合成（或 Mac 用 Media Engine），不吃 AI 推理显卡。

启动: python3 content_contract.py
"""
import argparse
import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class MediaSpec:
    path: str
    codec: str = "h264"
    audio_codec: str = "aac"
    width: int = 720
    height: int = 1280
    fps: int = 25
    duration: float = 0.0
    size_bytes: int = 0
    sha256: str = ""


@dataclass
class SemanticSpec:
    clip_id: str
    kind: str = "speech"          # speech | dance | song | joke | product | transition | idle
    transcript: str = ""          # 这条切片说了什么
    scene: str = "default"        # 场景 ID，决定背景层
    product_ids: List[str] = field(default_factory=list)
    # 衔接锚点：中性姿势长度，>=0.35s 才能和别的切片无缝拼
    in_seam: float = 0.0
    out_seam: float = 0.0
    # 变量槽：渲染时哪些词可以被替换
    variables: Dict[str, str] = field(default_factory=dict)
    # 能跟谁拼接（行为连续性白名单）
    can_follow: List[str] = field(default_factory=list)
    # 表达三维度：语气/表情/动作 —— 内容工厂必须在渲染时确定，播出侧只读取
    tone: str = "neutral"        # neutral|warm|energetic|urgent|gentle|teasing
    expression: str = "smile"    # neutral|smile|excited|focused|surprised|caring
    action: str = "idle"         # idle|wave|point|nod|hold_product|clap|dance_short|dance_mid|dance_long
    response_key: str = ""       # 该切片可响应的事件键，播出侧据此自动建索引


@dataclass
class ContentContract:
    version: str = "1.0"
    media: MediaSpec = field(default_factory=MediaSpec)
    semantic: SemanticSpec = field(default_factory=SemanticSpec)
    produced_by: str = ""         # local_4060 / vidu_api / kling_api / heygen_api
    produced_at: str = ""
    license: str = ""             # 权重/素材授权，商用必填
    ai_label_required: bool = True  # 合规：AI 生成标识

    def to_json(self):
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


class ContractValidator:
    """合同校验器：渲染层交付的东西不合格，拒绝入库。"""

    MIN_SEAM = 0.35
    MIN_FPS = 24

    def validate(self, c: ContentContract) -> List[str]:
        errs = []
        s, m = c.semantic, c.media
        if not m.path:
            errs.append("缺少媒体文件路径")
        if not os.path.exists(m.path) and not m.path.startswith(("http://", "https://", "/clips/")):
            errs.append(f"媒体文件不存在: {m.path}")
        if m.fps < self.MIN_FPS:
            errs.append(f"帧率 {m.fps} < {self.MIN_FPS}，切换会掉帧")
        if s.in_seam < self.MIN_SEAM:
            errs.append(f"{s.clip_id} 开头中性姿势 {s.in_seam}s < {self.MIN_SEAM}s")
        if s.out_seam < self.MIN_SEAM:
            errs.append(f"{s.clip_id} 结尾中性姿势 {s.out_seam}s < {self.MIN_SEAM}s")
        if s.kind in ("speech", "product") and not s.transcript:
            errs.append(f"{s.clip_id} 口播类切片缺少 transcript，无法做字幕和去重")
        if not c.produced_by:
            errs.append("缺少 produced_by，无法追溯渲染来源")
        if not c.license:
            errs.append("缺少 license，商用有授权风险")
        if c.ai_label_required is False:
            errs.append("AI 标识不可关闭（合规硬要求）")
        return errs

    def can_concat(self, a: ContentContract, b: ContentContract) -> bool:
        """两条切片能否无缝拼接：画面规格一致 + 前一条收在中性姿势。"""
        same_spec = (
            a.media.width == b.media.width
            and a.media.height == b.media.height
            and a.media.fps == b.media.fps
            and a.media.codec == b.media.codec
        )
        seam_ok = a.semantic.out_seam >= self.MIN_SEAM and b.semantic.in_seam >= self.MIN_SEAM
        same_scene = a.semantic.scene == b.semantic.scene
        whitelist = not b.semantic.can_follow or a.semantic.clip_id in b.semantic.can_follow
        return same_spec and seam_ok and same_scene and whitelist


def demo():
    v = ContractValidator()
    good = ContentContract(
        media=MediaSpec("/clips/price_001.mp4", duration=5.2, size_bytes=1_200_000, sha256="a1b2c3"),
        semantic=SemanticSpec(
            "price_001", "product", "这款保温杯今天39块9", "studio_a",
            ["SKU001"], 0.45, 0.5, {"price": "39.9"},
        ),
        produced_by="vidu_api",
        produced_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        license="Vidu 商用授权 / 形象本人授权",
    )
    print("=== 合格合同 ===")
    print(good.to_json())
    print("校验结果:", v.validate(good) or "通过")

    print("\n=== 不合格合同（故意埋 5 个错）===")
    bad = ContentContract(
        media=MediaSpec("", fps=12),
        semantic=SemanticSpec("bad_001", "speech", "", "studio_a", [], 0.0, 0.1),
        produced_by="",
        license="",
    )
    for e in v.validate(bad):
        print("  ERR", e)

    print("\n=== 拼接兼容性 ===")
    nxt = ContentContract(
        media=MediaSpec("/clips/thanks_001.mp4", fps=25),
        semantic=SemanticSpec("thanks_001", "speech", "谢谢", "studio_a", [], 0.4, 0.4),
        produced_by="local_4060", license="自研",
    )
    print(f"  price_001 -> thanks_001 : {v.can_concat(good, nxt)}")
    nxt.semantic.scene = "studio_b"
    print(f"  换场景后是否兼容         : {v.can_concat(good, nxt)}  <- 场景不同不能硬拼")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", default=True)
    args = ap.parse_args()
    if args.demo:
        demo()
