"""真实感策略（P3，移植自 dh_lab context_policy.py 93-270）。

选择性响应、高斯延迟抖动、组合片段、重复提问改写
以及关键词意图推断。会话内存是一个内存中的
OrderedDict，以调用方提供的（已脱敏的）user hash 为键；
每个用户容量有界，最近片段 deque 也有界。无外部依赖、
无模型调用、无 I/O。
"""
from __future__ import annotations

import random
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any

RESPONSE_RATE = {
    "chat": 0.22, "gift": 0.85, "enter": 0.12, "like": 0.05,
    "timer": 1.00, "manual": 1.00, "follow": 0.35,
}
DELAY_PROFILE = {
    "price": (0.8, 0.3), "buy": (1.0, 0.4), "faq": (2.2, 0.9),
    "welcome": (0.5, 0.2), "thanks": (0.9, 0.3), "smalltalk": (1.8, 0.7),
    "unknown": (2.8, 1.2),
}
MAX_SWITCH_PER_MIN = 12
_MAX_USERS = 512
_ASK_CAP = 10
_RECENT_CAP = 6
_RESPONSE_CAP = 20
_REPEAT_WINDOW_S = 120.0


@dataclass
class Decision:
    accept: bool
    reason: str
    delay_ms: int = 0
    clip_ids: list[str] = field(default_factory=list)
    emotion: int = 1
    note: str = ""


class RealismPolicy:
    """纯决策层：输入事件 + 片段清单行 -> Decision。

    片段行是带有 ``id``（片段 id）、``intent`` 和 ``role`` 键的 dict。
    调用方在其预算内通过 scheduler 播放 ``decision.clip_ids``。
    """

    def __init__(self, clips: list[dict[str, Any]], seed: int | None = None):
        self.clips = clips
        self.rng = random.Random(seed)
        self._users: OrderedDict[str, dict[str, deque]] = OrderedDict()
        self._recent: deque[str] = deque(maxlen=_RECENT_CAP)
        self._responses: deque[float] = deque(maxlen=_RESPONSE_CAP)
        self.by_intent: dict[str, list[dict]] = {}
        self.by_role: dict[tuple[str, str], list[dict]] = {}
        for c in clips:
            intent = str(c.get("intent", "unknown"))
            role = str(c.get("role", "single"))
            self.by_intent.setdefault(intent, []).append(c)
            self.by_role.setdefault((intent, role), []).append(c)

    def decide(self, event: dict[str, Any], now: float | None = None) -> Decision:
        now = now if now is not None else time.time()
        kind = str(event.get("kind", "chat"))
        text = str(event.get("text", "") or "")
        value = float(event.get("value", 0) or 0)
        user = str(event.get("user_hash", "") or "")

        if kind == "manual":
            clip = str(event.get("clip_id", "") or "")
            return Decision(True, "manual", 0, [clip] if clip else [])

        intent = _infer_intent(kind, text)
        rate = RESPONSE_RATE.get(kind, 0.2)
        if intent == "unknown" and kind == "chat":
            rate *= 0.25
        if kind == "gift" and value >= 100:
            rate = 1.0
        pay_level = int((event.get("raw") or {}).get("pay_level", 0) or 0)
        if pay_level >= 20:
            rate = min(1.0, rate * 1.8)
        if self.rng.random() > rate:
            return Decision(False, "sampled_out", 0, [], 1, f"rate={rate:.3f}")

        recent_responses = [t for t in self._responses if now - t <= 60]
        if len(recent_responses) >= MAX_SWITCH_PER_MIN:
            return Decision(False, "rate_cap", 0, [], 1, "switch cap 12/min")

        repeated = self._asked_recently(user, intent, now)
        emotion = 2 if kind == "gift" and value >= 100 else 1
        if repeated:
            clip_ids = self._pick_repeat(intent)
        else:
            clip_ids = self._pick_composed(intent, emotion)
        if not clip_ids:
            clip_ids = self._pick_any("unknown", "single") or self._pick_any("idle", "single")
        if not clip_ids:
            return Decision(False, "no_clip", 0, [], emotion)

        mu, sigma = DELAY_PROFILE.get(intent, DELAY_PROFILE["unknown"])
        if repeated:
            mu += 0.6
        delay = max(0.15, self.rng.gauss(mu, sigma))

        self._recent.extend(clip_ids)
        self._responses.append(now)
        if user:
            q = self._users.setdefault(user, {"asks": deque(maxlen=_ASK_CAP)})
            q["asks"].append((intent, now))
            self._users.move_to_end(user)
            while len(self._users) > _MAX_USERS:
                self._users.popitem(last=False)
        if intent in ("price", "buy", "faq", "product"):
            self._topic = intent
            self._topic_set_at = now
        return Decision(True, "accepted", int(delay * 1000), clip_ids, emotion)

    def _asked_recently(self, user: str, intent: str, now: float) -> bool:
        q = (self._users.get(user) or {}).get("asks", ())
        return any(i == intent and now - t < _REPEAT_WINDOW_S for i, t in q)

    def _fresh(self, pool: list[dict], n: int = 1) -> list[dict]:
        if not pool:
            return []
        candidates = [c for c in pool if str(c.get("id")) not in self._recent] or list(pool)
        self.rng.shuffle(candidates)
        return candidates[:n]

    def _pick_any(self, intent: str, role: str) -> list[str]:
        return [str(c["id"]) for c in self._fresh(self.by_role.get((intent, role), []))]

    def _pick_composed(self, intent: str, emotion: int) -> list[str]:
        ack = self._fresh(self.by_role.get((intent, "ack"), []))
        core = self._fresh(self.by_role.get((intent, "core"), []))
        tail = self._fresh(self.by_role.get((intent, "tail"), []))
        parts: list[str] = []
        if core:
            parts.append(str(core[0]["id"]))
        elif ack:
            parts.append(str(ack[0]["id"]))
        else:
            pool = self._fresh(self.by_intent.get(intent, []))
            return [str(pool[0]["id"])] if pool else []
        if ack and self.rng.random() < 0.65:
            parts.insert(0, str(ack[0]["id"]))
        if tail and self.rng.random() < 0.45:
            parts.append(str(tail[0]["id"]))
        if emotion >= 2:
            excited = [c for c in self.by_role.get(("thanks", "tail"), [])
                       if str(c.get("id")) not in parts]
            e = self._fresh(excited)
            if e:
                parts.append(str(e[0]["id"]))
        return list(dict.fromkeys(parts))

    def _pick_repeat(self, intent: str) -> list[str]:
        pool = self.by_role.get((intent, "repeat"), [])
        if not pool:
            return self._pick_composed(intent, 1)
        picked = self._fresh(pool)
        return [str(picked[0]["id"])] if picked else []


def _infer_intent(kind: str, text: str) -> str:
    if kind == "gift":
        return "thanks"
    if kind == "enter":
        return "welcome"
    if kind == "like":
        return "smalltalk"
    if kind == "timer":
        return "product"
    t = str(text).lower()
    if any(k in t for k in ("多少", "价格", "几块", "贵", "便宜", "优惠")):
        return "price"
    if any(k in t for k in ("怎么买", "链接", "下单", "小黄车", "拍")):
        return "buy"
    if any(k in t for k in ("退货", "发货", "质保", "售后", "几天到", "坏了")):
        return "faq"
    if any(k in t for k in ("你好", "欢迎", "来了")):
        return "welcome"
    return "unknown"
