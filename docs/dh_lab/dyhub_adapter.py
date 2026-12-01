#!/usr/bin/env python3
"""
DyHub → 触发工作台 事件适配器。

DyHub 是抖音弹幕采集与分发中台（MIT，https://github.com/ymstar/dyhub），
把抖音私有 protobuf 归一化成 DanmakuEvent，通过 WS / SSE / Webhook 分发。
本适配器订阅 DyHub WS，把 DanmakuEvent 转成工作台 Event 并 POST 过去。

关键设计：
  - 只订阅 chat/gift/member/like，不订阅 room 统计（噪音）
  - dyhub 的礼物连击按 giftId + groupId 合并，取 repeatCount 增量
  - dyhub 事件带 user.payLevel / fansClub / badges，用于 VIP 优先级判定
  - 断线自动重连，指数退避；事件 id 去重防止重连后重复触发

前置：
  DyHub 已启动并连接直播间:
    curl -X POST http://localhost:8757/api/rooms/connect \
      -H 'Content-Type: application/json' -d '{"roomId":"你的直播间号"}'

用法：
  python3 dyhub_adapter.py \
    --dyhub-ws ws://127.0.0.1:8757/ws \
    --workbench http://127.0.0.1:8765 \
    --room 123456789
"""
import argparse
import json
import time
from collections import OrderedDict
from datetime import datetime

import requests
import websocket

# 事件类型映射：dyhub.type -> 工作台 kind
KIND_MAP = {
    "chat": "chat",
    "gift": "gift",
    "member": "enter",
    "like": "like",
    "follow": "follow",
}

# 礼物价值分档（diamondCount 抖音音浪，1 音浪 ≈ 0.1 元）
GIFT_TIERS = [
    (1000, 9),   # 100 元以上，抢占
    (100, 8),
    (10, 6),
    (0, 5),
]


class Dedup:
    def __init__(self, maxlen=5000):
        self.d = OrderedDict()
        self.maxlen = maxlen

    def seen(self, key):
        if key in self.d:
            return True
        self.d[key] = True
        if len(self.d) > self.maxlen:
            self.d.popitem(last=False)
        return False


def gift_priority(diamond_count):
    for threshold, p in GIFT_TIERS:
        if diamond_count >= threshold:
            return p
    return 5


def to_workbench_event(ev, room_id):
    """DanmakuEvent -> 工作台 /event payload"""
    t = ev.get("type")
    if t not in KIND_MAP:
        return None
    user = ev.get("user") or {}
    data = ev.get("data") or {}
    nickname = user.get("nickname", "")
    pay_level = user.get("payLevel", 0) or 0
    fans_club = user.get("fansClub") or {}

    if t == "chat":
        text = data.get("content", "")
        # 富文本表情：content 可能为空，用 parts 拼文本
        if not text and data.get("parts"):
            text = "".join(
                p.get("text", "") or f"[{p.get('name', '表情')}]"
                for p in data["parts"]
            )
        if not text.strip():
            return None
        priority = 8 if pay_level >= 20 else 3
        value = 0
    elif t == "gift":
        # 礼物连击：repeat_count 是累计值，工作台侧按 groupId 合并
        name = data.get("giftName", "礼物")
        count = data.get("repeatCount", 1) or 1
        diamond = data.get("diamondCount", 0) or 0
        text = f"{name}×{count}"
        priority = gift_priority(diamond)
        value = float(diamond)
    elif t == "member":
        text = f"{nickname} 进入直播间"
        priority = 3 if not fans_club else 4
        value = 0
    elif t == "like":
        # 点赞不要每条都触发，按累计量阈值在上游过滤
        text = "点赞"
        priority = 2
        value = float(data.get("count", 0) or 0)
    else:
        text = nickname
        priority = 3
        value = 0

    return {
        "kind": KIND_MAP[t],
        "text": text,
        "user": nickname or str(user.get("id", "anon")),
        "value": value,
        "source": "dyhub",
        "priority": priority,
        "raw": {
            "dyhub_id": ev.get("id"),
            "room_id": room_id,
            "pay_level": pay_level,
            "fans_club": fans_club.get("name", ""),
            "badges": user.get("badges", []),
            "ts": ev.get("ts"),
            "type": t,
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dyhub-ws", default="ws://127.0.0.1:8757/ws")
    ap.add_argument("--room", default="", help="只订阅该房间，留空订阅全部")
    ap.add_argument("--workbench", default="http://127.0.0.1:8765")
    ap.add_argument("--types", default="chat,gift,member,like")
    ap.add_argument("--like-threshold", type=int, default=50, help="点赞累计达到多少才转发")
    args = ap.parse_args()

    url = args.dyhub_ws + "?types=" + args.types
    if args.room:
        url += "&roomId=" + args.room

    dedup = Dedup()
    like_total = 0
    retry = 0
    stats = {"received": 0, "forwarded": 0, "skipped": 0}

    while True:
        try:
            print(f"[{datetime.now():%H:%M:%S}] 连接 DyHub: {url}")
            ws = websocket.create_connection(url, timeout=30)
            retry = 0
            while True:
                raw = ws.recv()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "__hello":
                    continue
                stats["received"] += 1
                eid = ev.get("id")
                if eid and dedup.seen(eid):
                    stats["skipped"] += 1
                    continue
                event = to_workbench_event(ev, args.room)
                if not event:
                    stats["skipped"] += 1
                    continue
                if event["kind"] == "like":
                    like_total += int(event["value"] or 0)
                    if like_total < args.like_threshold:
                        stats["skipped"] += 1
                        continue
                    like_total = 0
                try:
                    r = requests.post(
                        args.workbench.rstrip("/") + "/event",
                        json=event,
                        timeout=2,
                    )
                    if r.status_code == 200:
                        stats["forwarded"] += 1
                        m = r.json()
                        if m.get("matched_clip"):
                            print(
                                f"  → {m['matched_clip']}  "
                                f"[{event['kind']}] {event['text'][:24]}"
                            )
                except requests.RequestException as e:
                    print("  工作台不可达:", str(e)[:80])
                if stats["received"] % 200 == 0:
                    print("  统计:", stats)
            ws.close()
        except KeyboardInterrupt:
            print("\n退出。统计:", stats)
            break
        except Exception as e:
            retry += 1
            wait = min(30, 2 ** retry)
            print(f"连接断开 {str(e)[:100]}，{wait}s 后重连")
            time.sleep(wait)


if __name__ == "__main__":
    main()
