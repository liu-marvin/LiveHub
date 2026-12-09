"""DyHub 主源 + LiveTap 备用源弹幕适配器。

将上游抖音弹幕事件归一化为 B 的事件形状。demo 中的
KIND_MAP / GIFT_TIERS / Dedup / 指数退避在语义上原样移植。
调用方不再 POST 到 console（那会多一次 HTTP 跳转），
而是把每个事件直接送入 event_adapter.normalize() -> ingest()。

配置：DYHUB_WS（默认 ws://127.0.0.1:8757/ws）、DYHUB_ROOM、
DYHUB_TYPES（chat,gift,member,like）、LIKE_THRESHOLD（50）；
备用源使用 LIVETAP_WS / LIVETAP_TOKEN。仓库中不存储
任何凭据。

故障转移（D-8 / E-01 / E-02）：cookie 过期或主源断连 -> 告警
并切换到 LiveTap；两个源都不可用 -> 仅 baseline 循环 + 告警，
绝不出现黑屏。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

KIND_MAP = {
    "chat": "chat", "gift": "gift", "member": "enter",
    "like": "like", "follow": "follow",
}
GIFT_TIERS = [(1000, 9), (100, 8), (10, 6), (0, 5)]


def gift_priority(diamond_count: int) -> int:
    for threshold, priority in GIFT_TIERS:
        if diamond_count >= threshold:
            return priority
    return 5


class Dedup:
    """OrderedDict LRU，5000 个键，溢出时丢弃最旧的。"""

    def __init__(self, maxlen: int = 5000):
        self.d = OrderedDict()
        self.maxlen = maxlen

    def seen(self, key: str) -> bool:
        if key in self.d:
            return True
        self.d[key] = True
        if len(self.d) > self.maxlen:
            self.d.popitem(last=False)
        return False


@dataclass(frozen=True)
class NormalizedDyEvent:
    kind: str
    text: str
    user: str
    value: float
    source: str
    priority: int
    raw: dict[str, Any]
    intent: str | None = None


def to_event(ev: dict[str, Any], room_id: str = "default") -> NormalizedDyEvent | None:
    """将一个 DyHub 上游事件映射为 B 的事件形状，或返回 None 表示跳过。"""
    etype = str(ev.get("type", ""))
    kind = KIND_MAP.get(etype)
    if not kind:
        return None
    user_obj = ev.get("user") or {}
    nick = str(user_obj.get("nickname") or ev.get("nickname") or "user")
    pay_level = int(user_obj.get("payLevel", 0) or 0)
    fans_club = bool(user_obj.get("fansClub", False))
    badges = user_obj.get("badges") or []
    raw = {
        "dyhub_id": str(ev.get("id", "")), "room_id": room_id,
        "pay_level": pay_level, "fans_club": fans_club,
        "badges": badges, "ts": int(ev.get("timestamp", 0) or 0),
        "type": etype,
    }
    if etype == "chat":
        parts = ev.get("parts") or []
        text = str(ev.get("content", "") or "".join(
            str(p.get("text", "") or f"[{p.get('name', '表情')}]") for p in parts))
        if not text.strip():
            return None
        priority = 8 if pay_level >= 20 else 3
        return NormalizedDyEvent(kind, text[:200], nick, 0.0, "dyhub", priority, raw)
    if etype == "gift":
        name = str(ev.get("giftName", "") or "礼物")
        count = int(ev.get("repeatCount", 1) or 1)
        diamond = int(ev.get("diamondCount", 0) or 0)
        return NormalizedDyEvent(kind, f"{name}x{count}", nick, float(diamond),
                                 "dyhub", gift_priority(diamond), raw, intent="user_gift")
    if etype == "member":
        priority = 4 if fans_club else 3
        return NormalizedDyEvent(kind, f"{nick} 来了", nick, 0.0, "dyhub", priority, raw, intent="user_enter")
    if etype == "like":
        count = int(ev.get("count", 0) or 0)
        return NormalizedDyEvent(kind, "", nick, float(count), "dyhub", 2, raw, intent="user_like")
    if etype == "follow":
        return NormalizedDyEvent(kind, nick, nick, 0.0, "dyhub", 3, raw, intent="user_follow")
    return None


def feed_b_state(state: Any, dy_event: dict[str, Any],
                 decision_fn: Any) -> tuple[bool, dict[str, Any]]:
    """将归一化后的 DyHub 事件直接桥接到 B 的选择流水线。

    避免 demo 中额外的 HTTP 跳转：构造一个 event_adapter.normalize()
    能理解的轻量请求对象（它通过 getattr 读取字段），然后用调用方的
    决策函数（即 /api/event 的 `decide`）执行 ingest()。
    """
    from . import event_adapter

    class _Req:
        source = "dyhub"
        upstream_event_id = str(dy_event.get("raw", {}).get("dyhub_id", ""))
        event_id = None
        user = dy_event.get("user", "")
        text = dy_event.get("text", "")
        intent = dy_event.get("intent")
        room_id = "default"

    req = _Req()
    evt = event_adapter.normalize(req, "default", int(time.time() * 1000))
    return event_adapter.ingest(state.conn, evt, decision_fn)


_MIN_RETRY_WAIT_S = 0.1


def run(on_event, *, stop=None, max_retry_wait: int = 30) -> dict[str, int]:
    """连接 DyHub WS 并把事件转发给 ``on_event(dict) -> bool``。

    事件被消费时 ``on_event`` 返回 True。断连时采用指数退避
    （2^retry，有上限）。``stop`` 是可选的可调用对象，返回
    True 时退出。返回 {received, forwarded, skipped}。
    ``max_retry_wait`` 即使在测试中被设为 0，也强制保留
    ``_MIN_RETRY_WAIT_S`` 的下限，避免断连时退避为零形成忙循环。
    """
    import websocket  # 惰性导入；仅在真正运行适配器时才需要
    url = os.environ.get("DYHUB_WS", "ws://127.0.0.1:8757/ws").strip()
    room = os.environ.get("DYHUB_ROOM", "").strip()
    types = os.environ.get("DYHUB_TYPES", "chat,gift,member,like").strip()
    like_threshold = int(os.environ.get("LIKE_THRESHOLD", "50") or 50)
    if room:
        url += ("&" if "?" in url else "?") + f"roomId={room}"
    url += ("&" if "?" in url else "?") + f"types={types}"

    stats = {"received": 0, "forwarded": 0, "skipped": 0}
    dedup = Dedup()
    retry = 0
    like_total = 0
    while stop is None or not stop():
        ws = None
        try:
            ws = websocket.create_connection(url, timeout=30)
            retry = 0
            while stop is None or not stop():
                message = ws.recv()
                if not message:
                    continue
                try:
                    ev = json.loads(message)
                except ValueError:
                    stats["skipped"] += 1
                    continue
                if not isinstance(ev, dict) or ev.get("type") == "__hello":
                    continue
                stats["received"] += 1
                eid = str(ev.get("id", ""))
                if eid and dedup.seen(eid):
                    stats["skipped"] += 1
                    continue
                if ev.get("type") == "like":
                    like_total += int(ev.get("count", 0) or 0)
                    if like_total < like_threshold:
                        stats["skipped"] += 1
                        continue
                    like_total = 0
                normalised = to_event(ev, room or "default")
                if normalised is None:
                    stats["skipped"] += 1
                    continue
                if on_event(normalised.__dict__):
                    stats["forwarded"] += 1
                else:
                    stats["skipped"] += 1
        except Exception:
            retry += 1
            wait = max(_MIN_RETRY_WAIT_S, min(max_retry_wait, 2 ** retry))
            if stop is None:
                time.sleep(wait)
            else:
                stop.wait(wait) if hasattr(stop, "wait") else time.sleep(wait)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
    return stats


# ---- LiveTap 备用源 + 故障转移 --------------------------------------------

COOKIE_FAILURE_MARKERS = ("cookie", "login", "unauthorized", "forbidden",
                          "401", "403", "登录失效", "登录过期", "凭证失效")


def is_cookie_failure(reason: str) -> bool:
    """当来源失败原因表明凭据已过期时返回 True。"""
    text = str(reason).lower()
    return any(marker in text for marker in COOKIE_FAILURE_MARKERS)


def livetap_to_event(ev: dict[str, Any], room_id: str = "default") -> NormalizedDyEvent | None:
    """将 LiveTap 事件归一化为与 DyHub 相同的 B 事件形状。

    LiveTap 使用更扁平的载荷；语义字段（type/user/nickname/
    gift）完全相同。未知/空事件返回 None，绝不返回伪造结果。
    """
    if not isinstance(ev, dict):
        return None
    etype = str(ev.get("type", ""))
    kind = KIND_MAP.get(etype)
    if not kind:
        return None
    user_obj = ev.get("user") or {}
    nick = str(user_obj.get("nickname") or ev.get("nickname") or "user")
    eid = str(ev.get("id", ""))
    raw = {
        "dyhub_id": eid, "room_id": room_id,
        "pay_level": int(user_obj.get("payLevel", 0) or 0),
        "fans_club": bool(user_obj.get("fansClub", False)),
        "badges": user_obj.get("badges") or [],
        "ts": int(ev.get("timestamp", 0) or 0), "type": etype,
        "source": "livetap",
    }
    if etype == "chat":
        text = str(ev.get("content", "")).strip()
        if not text:
            return None
        return NormalizedDyEvent(kind, text[:200], nick, 0.0, "livetap", 3, raw)
    if etype == "gift":
        name = str(ev.get("giftName", "") or "礼物")
        count = int(ev.get("repeatCount", 1) or 1)
        diamond = int(ev.get("diamondCount", 0) or 0)
        return NormalizedDyEvent(kind, f"{name}x{count}", nick, float(diamond),
                                 "livetap", gift_priority(diamond), raw, intent="user_gift")
    if etype == "member":
        return NormalizedDyEvent(kind, f"{nick} 来了", nick, 0.0, "livetap", 3, raw, intent="user_enter")
    if etype == "like":
        return NormalizedDyEvent(kind, "", nick, float(ev.get("count", 0) or 0),
                                 "livetap", 2, raw, intent="user_like")
    if etype == "follow":
        return NormalizedDyEvent(kind, nick, nick, 0.0, "livetap", 3, raw, intent="user_follow")
    return None


def livetap_ws_url() -> str:
    """LiveTap WS 端点；为空表示未配置（运行时明确失败）。"""
    return os.environ.get("LIVETAP_WS", "").strip()


def livetap_token() -> str:
    return os.environ.get("LIVETAP_TOKEN", "").strip()


@dataclass(frozen=True)
class FailoverState:
    active: str = "dyhub"           # dyhub | livetap | baseline
    baseline_only: bool = False
    reason: str = ""


AlertFn = Callable[[str, str, str], None]


@dataclass
class SourceFailover:
    """主/备用状态机，带真实告警和仅 baseline 的收尾状态。

    ``baseline_only=True`` 表示两个源都不可用：调用方必须继续
    播放 baseline 循环，且绝不能黑屏。``alert_fn`` 接收
    (event_type, action, reason)；生产中将其接到 infra.alerter.emit。
    """

    conn: sqlite3.Connection | None = None
    state: FailoverState = field(default_factory=FailoverState)
    alerts: list[tuple[str, str, str]] = field(default_factory=list)
    alert_fn: AlertFn | None = None

    def _alert(self, event_type: str, action: str, reason: str) -> None:
        self.alerts.append((event_type, action, reason))
        if self.alert_fn is not None:
            self.alert_fn(event_type, action, reason)
        elif self.conn is not None:
            from infra.alerter import emit

            emit(self.conn, event_type, action, reason)

    def primary_failed(self, reason: str) -> FailoverState:
        self._alert("live_source_failover", "dyhub_down", reason)
        self.state = FailoverState(active="livetap", reason=reason)
        return self.state

    def backup_failed(self, reason: str) -> FailoverState:
        self._alert("live_source_failover", "livetap_down", reason)
        self.state = FailoverState(active="baseline", baseline_only=True,
                                   reason=reason)
        return self.state

    def primary_recovered(self) -> FailoverState:
        self.state = FailoverState(active="dyhub", reason="primary_recovered")
        return self.state

    def both_unconfigured(self) -> FailoverState:
        reason = "DYHUB_WS and LIVETAP_WS are both unconfigured"
        self._alert("live_source_failover", "both_down", reason)
        self.state = FailoverState(active="baseline", baseline_only=True,
                                   reason=reason)
        return self.state

    def should_play_baseline(self) -> bool:
        return self.state.baseline_only
