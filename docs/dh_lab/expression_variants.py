#!/usr/bin/env python3
"""
表达变体生成器 —— 回答 Q1：内容系统生成切片时是否考虑语气/表情/动作？

结论：必须考虑，且只能在内容工厂阶段考虑。原因：
  - 语气由 TTS 决定（语速/音高/情感），渲染后改不了
  - 表情/动作由渲染模型决定（参考图/驱动参数），播出侧只有整段视频，无法单独改
  - 播出侧能做的只有"选哪一条"，所以工厂必须提前备好同一句话的多种表达

三维度不是笛卡尔积乱配，是按 intent 绑定的预设。乱配会出现"哭着笑"这种穿帮。

各后端支持能力（2026-11 官方资料核实，见 api_renderer.py 顶部注释来源）:
  后端           语气  表情  动作  备注
  Vidu S2        部分  参考图 是   参考图控表情/商品交互，音频控语气
  可灵 V3 Omni   部分  是    是   官方有动作控制 API
  HeyGen         是    是    是   API 有 emotion 参数
  CosyVoice2     是    -     -   中文情感/语速强，只管音频
  Ming-3.0-TTS   是    -     -   MIT，情绪标签 + 自然语言声音设计
  Wav2Lip/FlashHead -  -     -   只对口型，表情动作来自底图/底视频，不能单独生成

启动: python3 expression_variants.py
"""
import argparse
import json
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# 1. 表达预设矩阵：语气 x 表情 x 动作，按语义场景绑定
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExpressionPreset:
    tone: str
    expression: str
    action: str
    # TTS 参数（真实可传给 CosyVoice2 / Ming / HeyGen）
    speed: float = 1.0
    pitch: float = 0.0          # 半音偏移
    energy: float = 1.0         # 音量/情绪强度
    # 渲染参数（真实可传给对应后端）
    ref_expression: str = ""    # 参考图文件名，Vidu/可灵用
    motion_prompt: str = ""     # 动作描述，可灵/HeyGen 用


# key = (intent 意图, variant 变体序号)
EXPRESSIONS: Dict[tuple, ExpressionPreset] = {
    # 欢迎：三种热度，避免每条欢迎都一个样
    ("welcome", 0): ExpressionPreset("warm", "smile", "wave", 1.02, 1.0, 1.0,
                                     "ref_smile.png", "微笑挥手，身体微微前倾"),
    ("welcome", 1): ExpressionPreset("energetic", "excited", "wave", 1.15, 2.0, 1.25,
                                     "ref_excited.png", "笑容放大，双手挥动"),
    ("welcome", 2): ExpressionPreset("gentle", "smile", "nod", 0.96, -1.0, 0.9,
                                     "ref_gentle.png", "温和点头，语速放慢"),

    # 报价：重点在"认真 + 指向商品"，语气不能太嗨（可信度）
    ("price", 0): ExpressionPreset("neutral", "focused", "point", 0.98, 0.0, 1.0,
                                   "ref_focused.png", "看向商品并抬手指向"),
    ("price", 1): ExpressionPreset("urgent", "focused", "hold_product", 1.08, 1.0, 1.1,
                                   "ref_focused.png", "拿起商品展示给镜头"),

    # 感谢：礼物分档 —— 小额点头，大额兴奋鼓掌
    ("thanks", 0): ExpressionPreset("warm", "smile", "nod", 1.0, 0.5, 1.0,
                                    "ref_smile.png", "微笑点头致谢"),
    ("thanks", 1): ExpressionPreset("energetic", "excited", "clap", 1.18, 3.0, 1.3,
                                    "ref_excited.png", "兴奋鼓掌，身体前倾"),

    # 答疑：认真，偶尔调侃
    ("answer", 0): ExpressionPreset("neutral", "focused", "idle", 1.0, 0.0, 1.0,
                                    "ref_focused.png", "正视镜头，手部自然"),
    ("answer", 1): ExpressionPreset("teasing", "smile", "shrug", 1.05, 1.0, 1.05,
                                    "ref_smile.png", "轻微摊手，带笑"),

    # 冷场抛话题：放松、微笑
    ("topic", 0): ExpressionPreset("warm", "smile", "idle", 0.98, 0.0, 0.95,
                                   "ref_smile.png", "自然放松，轻微手势"),

    # 才艺/跳舞：动作由 kind 决定，表情跟着兴奋走
    ("dance", 0): ExpressionPreset("energetic", "excited", "dance_short", 1.1, 2.0, 1.2,
                                   "ref_excited.png", "短舞段，回到中性姿势收尾"),
}


# ---------------------------------------------------------------------------
# 2. 后端能力矩阵：不是所有维度都能在所有后端生成
# ---------------------------------------------------------------------------
BACKEND_CAPS: Dict[str, Dict[str, bool]] = {
    "vidu_api":     {"tone": True, "expression": True,  "action": True},
    "kling_api":    {"tone": True, "expression": True,  "action": True},
    "heygen_api":   {"tone": True, "expression": True,  "action": True},
    "local_4060":   {"tone": True, "expression": False, "action": False},
}


@dataclass
class VariantJob:
    """一个表达变体 = 工厂里的一条独立 ContentJob。"""
    job_id: str
    base_id: str                # 同一句话的基 ID
    variant_index: int
    tone: str
    expression: str
    action: str
    tts_params: Dict[str, float] = field(default_factory=dict)
    render_params: Dict[str, str] = field(default_factory=dict)
    backend_support: Dict[str, bool] = field(default_factory=dict)


def variants_for(base_id: str, intent: str, backend: str = "vidu_api",
                 max_variants: Optional[int] = None) -> List[VariantJob]:
    """按 intent 取预设变体；不支持的维度降级到最近可用值。"""
    presets = [(i, p) for (k, i), p in EXPRESSIONS.items() if k == intent]
    presets.sort(key=lambda x: x[0])
    if max_variants:
        presets = presets[:max_variants]

    caps = BACKEND_CAPS.get(backend, BACKEND_CAPS["local_4060"])
    out: List[VariantJob] = []
    for idx, p in presets:
        exp, action = p.expression, p.action
        if not caps["expression"]:
            exp = "neutral"     # Wav2Lip/FlashHead 只对口型，表情来自底图，不能生成
            action = "idle"     # 动作同理，只能靠底视频
        out.append(VariantJob(
            job_id=f"{base_id}_v{idx}",
            base_id=base_id,
            variant_index=idx,
            tone=p.tone,        # TTS 侧语气所有后端都能控（用不同音频）
            expression=exp,
            action=action,
            tts_params={"speed": p.speed, "pitch": p.pitch, "energy": p.energy},
            render_params={"ref_expression": p.ref_expression, "motion_prompt": p.motion_prompt},
            backend_support=dict(caps),
        ))
    return out


def auto_index_hint(intent: str, keywords: List[str]) -> str:
    """生成 response_key，播出系统导入时据此自动建调度索引。"""
    return f"{intent}:" + "|".join(sorted(set(keywords)))


def demo():
    print("=== 表达变体生成器 dry-run ===\n")
    print("1) 同一句话在 Vidu 后端生成 3 个欢迎变体：")
    for v in variants_for("welcome_001", "welcome", backend="vidu_api"):
        print(f"   {v.job_id:<18} 语气={v.tone:<9} 表情={v.expression:<9} "
              f"动作={v.action:<12} TTS={v.tts_params}")

    print("\n2) 同一批切到本地 4060：表情/动作被强制降级（模型不支持生成）：")
    for v in variants_for("welcome_001", "welcome", backend="local_4060"):
        print(f"   {v.job_id:<18} 语气={v.tone:<9} 表情={v.expression:<9} "
              f"动作={v.action:<12} TTS={v.tts_params}")

    print("\n3) 各 intent 的变体数量（内容工厂的切片预算）：")
    total = 0
    for intent in ["welcome", "price", "thanks", "answer", "topic", "dance"]:
        vs = variants_for("x", intent, backend="vidu_api")
        total += len(vs)
        print(f"   {intent:<9} {len(vs)} 个变体  -> {[v.job_id for v in vs]}")
    print(f"   合计 {total} 个表达变体覆盖 6 类意图")

    print("\n4) 自动调度索引提示：")
    print("   ", auto_index_hint("price", ["多少钱", "价格", "几块"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.parse_args()
    demo()
