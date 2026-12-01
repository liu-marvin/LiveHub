#!/usr/bin/env python3
"""
场景插件 v0.1 —— 把架构从"单一带货"升级为"多场景通用平台"。

设计原则（来自美团智播"形象-动作-场景三维解耦" + 赛博小雅"动作优先级内核"）:
  - 一件事只做一次：事件归一化、调度、OBS 控制是"内核"，与场景无关
  - 场景只声明"我的规则 + 我的内容 + 我的动作优先级"，不改内核
  - 新增场景 = 加一个 Scenario 子类 + 一个 JSON，不动调度器一行代码

多商品的实现（Q3）:
  不是"每个商品生成全量切片"，而是三层复用:
    L1 通用切片（与商品无关）：欢迎/感谢/催单/售后/闲聊/才艺 —— 一次生成，全店复用
    L2 商品变量切片（参数化）：把"商品名/价格/卖点"做成变量槽，
       运行时 TTS 替换变量 → 1 个模板服务 N 个 SKU
    L3 商品专属切片（真正需要单独渲染的）：只有"展示/演示/对比"类，每个 SKU 3~5 条
  结果：10 个 SKU 从"10×50=500 条"降到"50 通用 + 10×5 专属 = 100 条"。

支持的场景:
  ecommerce  直播带货（默认）
  talent     才艺/礼物跳舞（美女跳舞、换装、点歌）
  chitchat   陪聊/情感陪伴
  knowledge  知识/课程讲解
  local      本地生活/门店团购
  matrix     矩阵直播（多直播间共用内核）

启动: python3 scenario.py  （打印能力矩阵 + 多商品切片预算对比）
"""
import argparse
import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Event:
    kind: str                        # chat | gift | enter | like | timer | manual | product_switch
    text: str = ""
    user: str = ""
    value: float = 0.0               # 礼物钻石数/价格
    product_id: str = ""
    source: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Action:
    """场景决策的输出：一个播放指令 + 若干副作用。"""
    clip_id: str
    priority: int = 5
    variables: Dict[str, str] = field(default_factory=dict)
    side_effects: List[str] = field(default_factory=list)  # show_cart / highlight / sound / caption
    reason: str = ""


class Scenario(ABC):
    """所有场景的基类。内核只认这个接口。"""

    name: str = "base"
    description: str = ""
    # 场景声明的内容类型（决定加载哪些切片）
    content_kinds: List[str] = field(default_factory=list)

    @abstractmethod
    def decide(self, ev: Event, ctx: Dict[str, Any]) -> Optional[Action]:
        """事件 -> 动作。返回 None 表示不响应。"""

    def on_idle(self, ctx: Dict[str, Any]) -> Optional[Action]:
        """冷场时抛什么。默认抛通用闲聊。"""
        return Action(clip_id="idle_default", priority=1, reason="冷场兜底")

    def priority_overrides(self) -> Dict[str, int]:
        """动作优先级。数字越大越优先。人工永远最高，内核硬编码。"""
        return {"manual": 100, "gift": 60, "product_switch": 50, "chat": 30, "enter": 20, "timer": 10, "like": 5}

    def validate(self) -> List[str]:
        problems = []
        if not self.content_kinds:
            problems.append(f"{self.name}: content_kinds 为空")
        return problems


class EcommerceScenario(Scenario):
    name = "ecommerce"
    description = "直播带货：话术切片 + 商品变量 + 购物车弹窗"
    content_kinds = ["speech", "product", "qa", "joke", "dance"]

    def decide(self, ev, ctx):
        if ev.kind == "product_switch":
            return Action(
                clip_id="transition_product", priority=50,
                variables={"product": ev.product_id, "price": ctx.get("price", "")},
                side_effects=["show_cart", "caption"],
                reason="切品过场片，避免硬切",
            )
        if ev.kind == "gift" and ev.value >= 100:
            return Action(clip_id="thanks_vip", priority=60,
                          variables={"user": ev.user}, side_effects=["sound"],
                          reason="大额礼物优先感谢")
        if ev.kind == "chat" and any(k in ev.text for k in ("多少钱", "价格", "几块")):
            return Action(clip_id="qa_price", priority=30,
                          variables={"product": ctx.get("product", ""), "price": ctx.get("price", "")},
                          side_effects=["show_cart"], reason="价格问题")
        if ev.kind == "chat" and any(k in ev.text for k in ("链接", "怎么买", "下单")):
            return Action(clip_id="qa_buy", priority=30, side_effects=["show_cart"], reason="购买引导")
        return None

    def on_idle(self, ctx):
        # 带货冷场优先抛"卖点复述"，其次才是闲聊
        return Action(clip_id="highlight_feature", priority=10,
                      variables={"product": ctx.get("product", ""), "feature": ctx.get("feature", "")},
                      side_effects=["caption"], reason="冷场复述卖点")


class TalentScenario(Scenario):
    """才艺/礼物跳舞：本质是"事件→媒体播放"，比带货简单，因为没有口型同步。"""
    name = "talent"
    description = "才艺互动：礼物触发跳舞/换装/唱歌，无口型同步，纯切片"
    content_kinds = ["dance", "song", "talent", "joke", "idle"]

    def __init__(self, gift_map=None):
        # 礼物钻石数 -> 舞蹈档位。来自赛博小雅"99钻贵宾"+美女跳舞玩法的抽象
        self.gift_map = gift_map or {0: "dance_short", 100: "dance_mid", 500: "dance_full", 1000: "dance_vip"}

    def decide(self, ev, ctx):
        if ev.kind == "gift":
            tier = max(k for k in self.gift_map if ev.value >= k)
            clip = self.gift_map[tier]
            return Action(clip_id=clip, priority=60 + min(tier, 1000) // 100,
                          variables={"user": ev.user},
                          side_effects=["sound", "caption"],
                          reason=f"{ev.value}钻 -> {clip} 档")
        if ev.kind == "chat" and "点歌" in ev.text:
            return Action(clip_id="song_request", priority=25,
                          variables={"song": ctx.get("song", "默认")}, reason="点歌")
        return None

    def on_idle(self, ctx):
        return Action(clip_id="idle_dance_loop", priority=1, reason="待机舞蹈循环")

    def priority_overrides(self):
        # 才艺场景：礼物是绝对主线，弹幕不能打断跳舞
        base = super().priority_overrides()
        base.update({"gift": 90, "chat": 15, "timer": 5})
        return base


class ChitchatScenario(Scenario):
    name = "chitchat"
    description = "陪聊/情感陪伴：LLM 动态生成为主，切片为辅"
    content_kinds = ["speech", "joke", "gossip", "tease", "song"]

    def decide(self, ev, ctx):
        if ev.kind in ("chat", "enter"):
            # 陪聊场景开放问题多，交给 L3 LLM 生成（ctx 里带 llm_client）
            return Action(clip_id="__llm_dynamic__", priority=30,
                          variables={"user": ev.user, "text": ev.text},
                          reason="开放问题，走动态生成")
        return None


class KnowledgeScenario(Scenario):
    name = "knowledge"
    description = "知识/课程：章节化切片 + 答疑"
    content_kinds = ["speech", "qa", "chapter"]

    def decide(self, ev, ctx):
        if ev.kind == "product_switch":  # 此处复用为"切章节"
            return Action(clip_id="chapter_intro", priority=45,
                          variables={"chapter": ev.product_id}, reason="切章节")
        if ev.kind == "chat" and "?" in ev.text or "？" in ev.text:
            return Action(clip_id="qa_knowledge", priority=30, reason="答疑")
        return None


class LocalScenario(Scenario):
    name = "local"
    description = "本地生活：门店套餐讲解 + 到店引导（对标美团智播）"
    content_kinds = ["speech", "product", "qa", "direction"]

    def decide(self, ev, ctx):
        if ev.kind == "chat" and any(k in ev.text for k in ("地址", "在哪", "怎么走")):
            return Action(clip_id="direction", priority=35,
                          variables={"address": ctx.get("address", "")}, reason="问地址")
        if ev.kind == "product_switch":
            return Action(clip_id="combo_intro", priority=50,
                          variables={"combo": ev.product_id, "price": ctx.get("price", "")},
                          side_effects=["show_cart"], reason="切团购套餐")
        return None


class MatrixScenario(Scenario):
    """矩阵直播：不是新内容类型，是"一个内核驱动 N 个直播间"的编排模式。"""
    name = "matrix"
    description = "矩阵直播：多房间共用内核，各房间独立上下文"
    content_kinds = ["speech", "product", "idle"]

    def decide(self, ev, ctx):
        room = ev.raw.get("room", "default")
        return Action(clip_id=f"{room}_reply", priority=30,
                      variables={"room": room, "user": ev.user}, reason=f"房间 {room}")


SCENARIOS = {
    "ecommerce": EcommerceScenario,
    "talent": TalentScenario,
    "chitchat": ChitchatScenario,
    "knowledge": KnowledgeScenario,
    "local": LocalScenario,
    "matrix": MatrixScenario,
}


def load_scenario(name: str, config: Optional[Dict] = None) -> Scenario:
    cls = SCENARIOS.get(name)
    if not cls:
        raise ValueError(f"未知场景 {name}，可选: {list(SCENARIOS)}")
    return cls(**(config or {}))


def clip_budget(n_skus=10, base_clips=50, per_sku=5, variable_templates=12):
    """多商品切片预算：展示三层复用能省多少。"""
    naive = n_skus * base_clips
    optimized = base_clips + n_skus * per_sku + variable_templates
    return {
        "SKU 数": n_skus,
        "朴素做法（每 SKU 全量切片）": naive,
        "三层复用（通用+专属+变量）": optimized,
        "节省比例": f"{1 - optimized / naive:.0%}",
        "渲染耗时估算_按3分钟每条": f"{optimized * 3 / 60:.1f} 小时（离线批量，云显卡夜间跑）",
    }


def capability_matrix():
    rows = []
    for name, cls in SCENARIOS.items():
        s = cls()
        rows.append({
            "场景": name,
            "说明": s.description,
            "内容类型": ",".join(s.content_kinds),
            "需要口型同步": "否" if name == "talent" else "是（部分）",
            "推荐后端": "预渲染切片" if name == "talent" else "切片+云端渲染兜底",
        })
    return rows


def demo():
    print("=== 场景能力矩阵 ===")
    for r in capability_matrix():
        print(f"  {r['场景']:<10} {r['说明']}")
        print(f"  {'':<10} 内容={r['内容类型']} | 口型={r['需要口型同步']} | 后端={r['推荐后端']}")
    print("\n=== 多商品切片预算 ===")
    print(json.dumps(clip_budget(), ensure_ascii=False, indent=2))
    print("\n=== 场景决策自测 ===")
    ctx = {"product": "保温杯", "price": "39.9", "feature": "24小时保温"}
    checks = [
        ("ecommerce", Event("chat", "这个多少钱？", "user1"), "qa_price"),
        ("ecommerce", Event("product_switch", "防晒霜", product_id="防晒霜"), "transition_product"),
        ("talent", Event("gift", "", "VIP", value=520), "dance_full"),
        ("talent", Event("gift", "", "A", value=150), "dance_mid"),
        ("local", Event("chat", "店在哪？"), "direction"),
        ("knowledge", Event("product_switch", "第三章", product_id="第三章"), "chapter_intro"),
    ]
    for name, ev, expect in checks:
        s = load_scenario(name)
        a = s.decide(ev, ctx)
        ok = a and a.clip_id == expect
        print(f"  [{'OK' if ok else 'FAIL'}] {name:<10} {ev.kind:<15} -> {a.clip_id if a else None} (期望 {expect})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", default=True)
    args = ap.parse_args()
    if args.demo:
        demo()
