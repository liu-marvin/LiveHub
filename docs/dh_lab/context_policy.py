#!/usr/bin/env python3
"""
真实感策略引擎 —— 让切片库看起来像"在听、在想、记得住"，而不是点播机。

设计前提：真实感不来自切片数量，来自【调度策略】。
人类主播的四个特征：会忽略、会犹豫、有记忆、会重复但换说法。
机器主播的四个破绽：秒回、全答、无记忆、原话复读。

本模块实现：
  1. 选择性回应       —— 只回应一部分弹幕，其余静默（最重要的一条）
  2. 响应延迟抖动     —— 不同意图不同延迟分布，避免秒回
  3. 同义池轮换       —— 同一意图 N 个变体，排除最近用过的
  4. 组合式切片       —— 引子 + 主体 + 收尾 运行时组合，n×m×k 种表达
  5. 用户记忆         —— 同一用户重复提问走不同分支
  6. 话题状态         —— 当前话题约束主体切片，避免生硬跳转
  7. 速率上限         —— 每分钟最多切几次，防刷屏
  8. 冷场主动抛话     —— 长时间无互动时主动起话题

接入方式：在 trigger_workbench.py 的 Scheduler.submit() 之前调用 policy.decide(ev)。

manifest.json 里切片需要新增字段（见文档）：
  intent       意图：price / buy / faq / welcome / thanks / idle / topic
  role         角色：ack(引子) / core(主体) / tail(收尾) / single(独立)
  emotion      情绪：0 平淡 / 1 正常 / 2 兴奋
  topic        话题标签：price / product / service / smalltalk
"""
import random
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class SessionMemory:
    """直播间会话记忆。生产环境建议换成 Redis，本地开发内存即可。"""
    user_asks: Dict[str, deque] = field(default_factory=dict)
    recent_clips: deque = field(default_factory=lambda: deque(maxlen=6))
    topic: str = "smalltalk"
    topic_set_at: float = field(default_factory=time.time)
    last_response_at: float = field(default_factory=time.time)
    last_event_at: float = field(default_factory=time.time)
    response_times: deque = field(default_factory=lambda: deque(maxlen=20))

    def mark_ask(self, user: str, intent: str):
        q = self.user_asks.setdefault(user, deque(maxlen=10))
        q.append((intent, time.time()))

    def asked_recently(self, user: str, intent: str, window: float = 120) -> bool:
        q = self.user_asks.get(user, deque())
        return any(i == intent and time.time() - t < window for i, t in q)


# 响应概率：真人不会每条弹幕都回
RESPONSE_RATE = {
    "chat": 0.22,
    "gift": 0.85,
    "enter": 0.12,
    "like": 0.05,
    "timer": 1.00,
    "manual": 1.00,
    "follow": 0.35,
}

# 响应延迟（秒）：均值、标准差。价格秒回，复杂问题要"想一下"
DELAY_PROFILE = {
    "price":   (0.8, 0.3),
    "buy":     (1.0, 0.4),
    "faq":     (2.2, 0.9),
    "welcome": (0.5, 0.2),
    "thanks":  (0.9, 0.3),
    "smalltalk": (1.8, 0.7),
    "unknown": (2.8, 1.2),   # 没听懂，真人会停顿
}

# 每分钟最多切换次数（防机器人感）
MAX_SWITCH_PER_MIN = 12

# 冷场阈值：多少秒无事件就主动抛话题
IDLE_THRESHOLD_SEC = 45


@dataclass
class Decision:
    accept: bool
    reason: str
    delay_ms: int = 0
    clip_ids: List[str] = field(default_factory=list)  # 组合式：多个 id 顺序播放
    emotion: int = 1
    note: str = ""


class RealismPolicy:
    def __init__(self, clips: List[Dict[str, Any]], seed=None):
        self.clips = clips
        self.mem = SessionMemory()
        self.rng = random.Random(seed)
        self.by_intent: Dict[str, List[Dict]] = {}
        self.by_role: Dict[Tuple[str, str], List[Dict]] = {}
        for c in clips:
            intent = c.get("intent", "unknown")
            role = c.get("role", "single")
            self.by_intent.setdefault(intent, []).append(c)
            self.by_role.setdefault((intent, role), []).append(c)

    # ---------- 核心决策 ----------
    def decide(self, ev: Dict[str, Any]) -> Decision:
        now = time.time()
        self.mem.last_event_at = now
        kind = ev.get("kind", "chat")
        text = ev.get("text", "")
        user = ev.get("user", "")
        intent = self._infer_intent(kind, text)

        # 人工永远通过
        if kind == "manual":
            return Decision(True, "manual", 0, [ev.get("clip_id", "")], 1)

        # 1. 选择性回应：大部分弹幕应该被忽略
        rate = RESPONSE_RATE.get(kind, 0.2)
        # 听不懂的无意义弹幕：真人也会略过
        if intent == "unknown" and kind == "chat":
            rate *= 0.25
        # 大额礼物提高回应率
        if kind == "gift" and ev.get("value", 0) >= 100:
            rate = 1.0
        # 老粉丝/高等级用户略微提高
        raw = ev.get("raw", {})
        if (raw.get("pay_level", 0) or 0) >= 20:
            rate = min(1.0, rate * 1.8)
        if self.rng.random() > rate:
            return Decision(False, f"选择性忽略 (rate={rate:.2f})")

        # 2. 速率上限
        recent = [t for t in self.mem.response_times if now - t < 60]
        if len(recent) >= MAX_SWITCH_PER_MIN:
            return Decision(False, f"速率上限 {MAX_SWITCH_PER_MIN}/min")

        # 3. 用户记忆：同一人重复问同一意图 → 走"重复回答"分支
        repeated = self.mem.asked_recently(user, intent)
        if user:
            self.mem.mark_ask(user, intent)

        # 4. 选切片
        emotion = 2 if kind == "gift" and ev.get("value", 0) >= 100 else 1
        if repeated:
            clip_ids = self._pick_repeat(intent)
            note = "同一用户重复提问，换说法"
        else:
            clip_ids = self._pick_composed(intent, emotion)
            note = "组合式回应"

        if not clip_ids:
            # 没准备好 → 真人会含糊过去，不硬答
            clip_ids = self._pick_any("unknown", "single") or self._pick_any("idle", "single")
            note = "无合适切片，用不完美兜底"

        # 5. 延迟抖动
        mu, sigma = DELAY_PROFILE.get(intent, DELAY_PROFILE["unknown"])
        if repeated:
            mu += 0.6
        delay = max(0.15, self.rng.gauss(mu, sigma))

        # 6. 更新状态
        self.mem.recent_clips.extend(clip_ids)
        self.mem.response_times.append(now)
        self.mem.last_response_at = now
        if intent in ("price", "buy", "faq", "product"):
            self.mem.topic = intent
            self.mem.topic_set_at = now

        return Decision(
            True, "accepted",
            delay_ms=int(delay * 1000),
            clip_ids=clip_ids,
            emotion=emotion,
            note=note,
        )

    def should_break_silence(self) -> Optional[List[str]]:
        """冷场时主动抛话题。由后台循环每 5 秒调用一次。"""
        now = time.time()
        if now - self.mem.last_event_at < IDLE_THRESHOLD_SEC:
            return None
        if now - self.mem.last_response_at < 20:
            return None
        ids = self._pick_any("idle", "single")
        if ids:
            self.mem.last_response_at = now
            self.mem.recent_clips.extend(ids)
            self.mem.response_times.append(now)
        return ids

    # ---------- 切片选择 ----------
    def _fresh(self, pool: List[Dict], n=1) -> List[Dict]:
        """从池子里挑最近没用过的。"""
        if not pool:
            return []
        candidates = [c for c in pool if c["id"] not in self.mem.recent_clips]
        if not candidates:
            candidates = pool
        self.rng.shuffle(candidates)
        return candidates[:n]

    def _pick_any(self, intent: str, role: str) -> List[str]:
        pool = self.by_role.get((intent, role), [])
        return [c["id"] for c in self._fresh(pool)]

    def _pick_composed(self, intent: str, emotion: int) -> List[str]:
        """组合式：引子(ack) + 主体(core) + 可选收尾(tail)。
        10 个引子 × 8 个主体 × 6 个收尾 = 480 种表达，只需 24 个切片。
        """
        parts = []
        ack = self._fresh(self.by_role.get((intent, "ack"), []))
        core = self._fresh(self.by_role.get((intent, "core"), []))
        tail = self._fresh(self.by_role.get((intent, "tail"), []))

        if core:
            parts.append(core[0]["id"])
        elif ack:
            # 没有主体切片时退化为单条
            parts.append(ack[0]["id"])
        else:
            pool = self.by_intent.get(intent, [])
            picked = self._fresh(pool)
            return [picked[0]["id"]] if picked else []

        # 引子和收尾按概率添加，制造变化
        if ack and self.rng.random() < 0.65:
            parts.insert(0, ack[0]["id"])
        if tail and self.rng.random() < 0.45:
            parts.append(tail[0]["id"])

        # 情绪加成：高价值礼物追加兴奋收尾（排除已选，防止同一条播两遍）
        if emotion >= 2:
            excited = [c for c in self.by_role.get(("thanks", "tail"), [])
                       if c["id"] not in parts]
            e = self._fresh(excited)
            if e:
                parts.append(e[0]["id"])
        # 最后一道保险：组合内不允许重复
        return list(dict.fromkeys(parts))

    def _pick_repeat(self, intent: str) -> List[str]:
        """重复提问：换成"重复回答"话术，而非原样复读。"""
        pool = self.by_role.get((intent, "repeat"), [])
        if not pool:
            return self._pick_composed(intent, 1)
        return [self._fresh(pool)[0]["id"]]

    # ---------- 意图识别 ----------
    def _infer_intent(self, kind: str, text: str) -> str:
        if kind == "gift":
            return "thanks"
        if kind == "enter":
            return "welcome"
        if kind == "like":
            return "smalltalk"
        if kind == "timer":
            return "product"
        t = text.lower()
        if any(k in t for k in ["多少", "价格", "几块", "贵", "便宜", "优惠"]):
            return "price"
        if any(k in t for k in ["怎么买", "链接", "下单", "小黄车", "拍"]):
            return "buy"
        if any(k in t for k in ["退货", "发货", "质保", "售后", "几天到", "坏了"]):
            return "faq"
        if any(k in t for k in ["你好", "欢迎", "来了"]):
            return "welcome"
        return "unknown"


def demo():
    clips = [
        {"id": "price_core_1", "intent": "price", "role": "core", "text": "今天直播间89块"},
        {"id": "price_core_2", "intent": "price", "role": "core", "text": "标价129直播间89"},
        {"id": "price_ack_1", "intent": "price", "role": "ack", "text": "这个问题问得好"},
        {"id": "price_ack_2", "intent": "price", "role": "ack", "text": "刚看到有宝宝问价格"},
        {"id": "price_tail_1", "intent": "price", "role": "tail", "text": "还有疑问打在公屏上"},
        {"id": "price_repeat_1", "intent": "price", "role": "repeat", "text": "我再说一次哈是89"},
        {"id": "thanks_core_1", "intent": "thanks", "role": "core", "text": "谢谢老板的礼物"},
        {"id": "thanks_tail_1", "intent": "thanks", "role": "tail", "text": "谢谢大家支持"},
        {"id": "idle_single_1", "intent": "idle", "role": "single", "text": "想看什么打公屏我给你们讲"},
    ]
    p = RealismPolicy(clips, seed=42)
    events = [
        {"kind": "chat", "text": "多少钱", "user": "A", "value": 0},
        {"kind": "chat", "text": "多少钱", "user": "A", "value": 0},
        {"kind": "chat", "text": "怎么买", "user": "B", "value": 0},
        {"kind": "gift", "text": "火箭×1", "user": "C", "value": 500, "raw": {"pay_level": 25}},
        {"kind": "chat", "text": "晚上好", "user": "D", "value": 0},
        {"kind": "chat", "text": "asdfgh", "user": "E", "value": 0},
    ]
    print("=== 真实感策略演示（选择性回应 + 延迟 + 组合）===")
    accepted = 0
    for ev in events:
        d = p.decide(ev)
        flag = "播放" if d.accept else "忽略"
        print(f"[{flag}] {ev['kind']:6s} {ev['text'][:12]:12s} | {d.reason}")
        if d.accept:
            accepted += 1
            print(f"        延迟 {d.delay_ms}ms → {d.clip_ids} | {d.note}")
    print(f"\n6 条事件只回应 {accepted} 条 —— 真人主播不会每条都回")
    print("冷场检测:", p.should_break_silence())


if __name__ == "__main__":
    demo()
