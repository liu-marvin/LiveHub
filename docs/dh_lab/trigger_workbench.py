#!/usr/bin/env python3
"""
触发工作台 v0.1 —— 事件 → 规则 → 优先级队列 → OBS 切片播放。

在 Mac M3 上运行（不占 GPU），OBS 在 Windows 机上或本机均可。
设计要点:
  - 事件归一化：弹幕 / 礼物 / 进场 / 点赞 / 定时器 / 人工按钮统一成 Event
  - 规则匹配：关键词精确/正则 + 分类 + 优先级 + 冷却，规则外置为 rules.json
  - 调度：优先级队列，高优先级可抢占；冷却和去重防刷屏
  - 人工兜底：/skip /hold /resume /trigger 永远最高优先级
  - dry-run：不连 OBS 也能跑通全链路，先在 Mac 上验证逻辑

依赖:
  pip install fastapi uvicorn websocket-client
启动:
  python3 trigger_workbench.py --rules rules.json --manifest ../clips/index/manifest.json --dry-run
UI:   http://127.0.0.1:8765
"""
import argparse
import asyncio
import heapq
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
import uvicorn

# ---------------------------------------------------------------------------
# 事件模型
# ---------------------------------------------------------------------------


@dataclass(order=True)
class Event:
    priority: int
    ts: float = field(compare=False)
    eid: str = field(compare=False)
    kind: str = field(compare=False)  # chat | gift | enter | like | timer | manual
    user: str = field(compare=False)
    text: str = field(compare=False)
    value: float = field(compare=False)
    source: str = field(compare=False)
    raw: Dict[str, Any] = field(default_factory=dict, compare=False)

    @classmethod
    def make(cls, kind, text="", user="", value=0.0, source="", priority=3, raw=None):
        return cls(
            priority=priority,
            ts=time.time(),
            eid=uuid.uuid4().hex[:12],
            kind=kind,
            user=user,
            text=text,
            value=value,
            source=source,
            raw=raw or {},
        )


@dataclass
class Clip:
    id: str
    path: str
    duration: float
    category: str
    keywords: List[str] = field(default_factory=list)
    priority: int = 5
    cooldown: float = 30.0
    weight: float = 1.0
    enabled: bool = True


# ---------------------------------------------------------------------------
# OBS WebSocket v5 极简客户端
# ---------------------------------------------------------------------------


class ObsClient:
    def __init__(self, host="127.0.0.1", port=4455, password=""):
        self.url = f"ws://{host}:{port}"
        self.password = password
        self.ws = None
        self.req_id = 0

    def connect(self):
        import websocket  # lazy

        self.ws = websocket.create_connection(self.url, timeout=5)
        hello = json.loads(self.ws.recv())
        auth = None
        if hello.get("op") == 0 and "authentication" in (hello.get("d") or {}):
            import base64
            import hashlib

            a = hello["d"]["authentication"]
            secret = base64.b64encode(
                hashlib.sha256((self.password + a["salt"]).encode()).digest()
            ).decode()
            auth = base64.b64encode(
                hashlib.sha256((secret + a["challenge"]).encode()).digest()
            ).decode()
        ident = {"op": 1, "d": {"rpcVersion": 1}}
        if auth:
            ident["d"]["authentication"] = auth
        self.ws.send(json.dumps(ident))
        return self

    def call(self, request_type, data=None):
        if not self.ws:
            return None
        self.req_id += 1
        rid = self.req_id
        self.ws.send(
            json.dumps(
                {"op": 6, "d": {"requestType": request_type, "requestId": rid, "requestData": data or {}}}
            )
        )
        while True:
            msg = json.loads(self.ws.recv())
            d = msg.get("d") or {}
            if d.get("requestId") == rid:
                return d

    def play_clip(self, path, source="数字人切片", scene=None):
        # 先把媒体源文件换成目标切片
        self.call(
            "SetInputSettings",
            {"inputName": source, "inputSettings": {"local_file": str(path), "loop": False}},
        )
        self.call("PlayMediaSource", {"sourceName": source})
        if scene:
            self.call("SetCurrentProgramScene", {"sceneName": scene})

    def stop(self):
        if self.ws:
            self.ws.close()
            self.ws = None


# ---------------------------------------------------------------------------
# 调度器
# ---------------------------------------------------------------------------


class Scheduler:
    def __init__(self, rules, clips, obs, dry_run=True):
        self.rules = rules
        self.clips = {c["id"]: Clip(**c) for c in clips}
        self.obs = obs
        self.dry_run = dry_run
        self.queue: List[tuple] = []
        self.last_played: Dict[str, float] = {}
        self.last_user: Dict[str, float] = {}
        self.current: Optional[Dict[str, Any]] = None
        self.held = False
        self.current_started: float = 0.0     # 当前切片开始播放的单调时钟（用于判断播完）
        self.play_seq: int = 0               # 每次播放递增；前端据此识别"同一片的重播"
        self.baseline_enabled: bool = True   # 无事件时是否自动循环基线切片
        self.baseline_idx: int = -1          # 基线轮播游标
        self.history: List[Dict[str, Any]] = []
        self.subscribers: List[WebSocket] = []
        # 基线池：优先 category=="兜底"，没有就用全部启用切片（保证永不黑屏）
        pool = [c for c in self.clips.values() if c.enabled and c.category == "兜底"]
        self.baseline_pool: List[Clip] = pool or [c for c in self.clips.values() if c.enabled]

    def _emit_play(self, clip: Clip, trigger: Dict[str, Any]):
        """统一播放出口：OBS 调用 + 状态写入 + 广播。事件与基线共用。"""
        now = time.time()
        self.play_seq += 1
        self.current_started = now
        if self.dry_run:
            print(f"[DRY-RUN] 播放 {clip.id} <- {trigger['kind']}/{trigger['text'][:20]} (来自 {trigger['source']})")
        else:
            try:
                self.obs.play_clip(clip.path, scene=os.getenv("OBS_SCENE") or None)
            except Exception as e:
                print("OBS 调用失败:", e)
        self.last_played[clip.id] = now
        if trigger.get("user"):
            self.last_user[trigger["user"]] = now
        self.current = {
            "clip_id": clip.id,
            "path": clip.path,
            "duration": clip.duration,
            "trigger": trigger,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "seq": self.play_seq,
        }
        self.history.append(self.current)
        self.history = self.history[-100:]
        asyncio.create_task(self.broadcast({"type": "play", "data": self.current}))

    def _next_baseline(self) -> Optional[Clip]:
        """基线轮播：按 cursor 顺序取，跳过与刚播过的同 id。"""
        if not self.baseline_pool:
            return None
        n = len(self.baseline_pool)
        last_id = self.current.get("clip_id") if self.current else None
        for step in range(1, n + 1):
            idx = (self.baseline_idx + step) % n
            c = self.baseline_pool[idx]
            if c.id != last_id or n == 1:
                self.baseline_idx = idx
                return c
        return self.baseline_pool[0]

    def match(self, ev: Event) -> Optional[Clip]:
        """按规则表匹配，返回第一个命中的切片。"""
        for rule in sorted(self.rules, key=lambda r: -r.get("priority", 0)):
            if ev.kind not in rule.get("events", ["chat", "gift", "enter", "like", "timer", "manual"]):
                continue
            if rule.get("min_value", 0) > ev.value:
                continue
            mode = rule.get("mode", "contains")
            kws = rule.get("keywords", [])
            hit = False
            if not kws:
                hit = True
            elif mode == "exact":
                hit = ev.text.strip() in kws
            elif mode == "regex":
                hit = any(re.search(k, ev.text) for k in kws)
            else:
                hit = any(k in ev.text for k in kws)
            if not hit:
                continue
            clip = self.clips.get(rule.get("clip_id"))
            if clip and clip.enabled:
                return clip
        # 兜底：商品讲解类里按权重随机
        fallback = [c for c in self.clips.values() if c.enabled and c.category == "兜底"]
        if fallback and ev.kind in ("timer", "chat"):
            return max(fallback, key=lambda c: c.weight)
        return None

    def submit(self, ev: Event) -> Optional[Clip]:
        clip = self.match(ev)
        if not clip:
            return None
        now = time.time()
        # 用户级去重：同一个人 8 秒内只响应一次
        if ev.kind != "manual" and now - self.last_user.get(ev.user, 0) < 8:
            return None
        # 切片级冷却
        if now - self.last_played.get(clip.id, 0) < clip.cooldown and ev.kind != "manual":
            return None
        if ev.kind == "manual":
            # 人工最高优先级，直接抢占
            self.queue.clear()
        final_priority = max(ev.priority, clip.priority)
        heapq.heappush(
            self.queue,
            (-final_priority, now, ev, clip),
        )
        if len(self.queue) > 20:
            self.queue = heapq.nsmallest(20, self.queue, key=lambda x: (x[0], x[1]))
            heapq.heapify(self.queue)
        return clip

    def tick(self):
        """每 200ms：事件优先抢占；无事件且当前播完 → 自动续播基线，永不黑屏。"""
        if self.held:
            return
        now = time.time()
        cur = self.current
        current_done = cur is None or (now - self.current_started) >= cur.get("duration", 0)

        # 1) 事件优先：队首在冷却中则丢弃，继续找可播事件，避免队列卡死
        while self.queue:
            _, _, ev, clip = heapq.heappop(self.queue)
            if now - self.last_played.get(clip.id, 0) < clip.cooldown and ev.kind != "manual":
                continue
            self._emit_play(clip, {
                "kind": ev.kind, "text": ev.text, "user": ev.user,
                "source": ev.source, "priority": max(ev.priority, clip.priority),
            })
            return

        # 2) 无事件：当前播完就播下一条基线（循环永不停止）
        if self.baseline_enabled and current_done:
            clip = self._next_baseline()
            if clip:
                self._emit_play(clip, {
                    "kind": "baseline", "text": "自动续播", "user": "",
                    "source": "baseline", "priority": 1,
                })

    async def broadcast(self, msg):
        dead = []
        for ws in self.subscribers:
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.subscribers.remove(ws)

    def status(self):
        return {
            "current": self.current,
            "held": self.held,
            "queue_size": len(self.queue),
            "queue": [
                {"priority": -p, "kind": e.kind, "text": e.text[:30], "clip": c.id}
                for p, _, e, c in sorted(self.queue, key=lambda x: (x[0], x[1]))[:8]
            ],
            "clips": len(self.clips),
            "play_seq": self.play_seq,
            "baseline_enabled": self.baseline_enabled,
            "baseline_count": len(self.baseline_pool),
            "remaining": round(max(0.0, self.current.get("duration", 0) - (time.time() - self.current_started)), 2) if self.current else 0.0,
            "history": self.history[-10:],
        }


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------

app = FastAPI(title="数字人触发工作台")
SCHED: Optional[Scheduler] = None

UI = """<!doctype html><html><head><meta charset="utf-8"><title>触发工作台</title>
<style>
body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;background:#f7f8fa;color:#1f2329;margin:0;padding:24px}
h1{font-size:20px;margin:0 0 16px}.card{background:#fff;border:1px solid #e5e6eb;border-radius:10px;padding:16px;margin-bottom:16px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}button{border:1px solid #3370ff;background:#3370ff;color:#fff;border-radius:6px;padding:7px 14px;cursor:pointer}
button.sec{background:#fff;color:#3370ff}input{border:1px solid #dcdfe6;border-radius:6px;padding:7px 10px;width:260px}
pre{background:#1f2329;color:#d9d9d9;padding:14px;border-radius:8px;white-space:pre-wrap;font-size:12px;max-height:420px;overflow:auto}
.tag{display:inline-block;background:#e8f3ff;color:#3370ff;border-radius:4px;padding:2px 8px;margin-right:6px;font-size:12px}
</style></head><body>
<h1>数字人触发工作台 <span class="tag" id="mode"></span></h1>
<div class="card"><div class="row">
<input id="txt" placeholder="模拟一条弹幕，如：多少钱"><button onclick="send()">发送弹幕</button>
<button class="sec" onclick="hold()">暂停播放</button><button class="sec" onclick="resume()">恢复</button>
<button class="sec" onclick="skip()">跳过当前</button>
</div></div>
<div class="card"><b>当前状态</b><pre id="status">加载中…</pre></div>
<script>
const ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');
ws.onmessage=e=>{const m=JSON.parse(e.data);if(m.type==='status')draw(m.data)};
function draw(s){document.getElementById('status').textContent=JSON.stringify(s,null,2)}
async function send(){await fetch('/event',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'chat',text:document.getElementById('txt').value,user:'测试观众',source:'ui'})});refresh()}
async function hold(){await fetch('/hold',{method:'POST'});refresh()}
async function resume(){await fetch('/resume',{method:'POST'});refresh()}
async function skip(){await fetch('/skip',{method:'POST'});refresh()}
async function refresh(){const r=await fetch('/status');draw(await r.json())}
fetch('/status').then(r=>r.json()).then(s=>{draw(s);document.getElementById('mode').textContent=s.mode||''});
setInterval(refresh,2000);
</script></body></html>"""


@app.on_event("startup")
async def startup():
    global SCHED
    ap = app.state.args
    rules = json.loads(Path(ap.rules).read_text(encoding="utf-8")) if Path(ap.rules).exists() else []
    manifest = json.loads(Path(ap.manifest).read_text(encoding="utf-8")) if Path(ap.manifest).exists() else {}
    clips = manifest.get("clips", [])
    obs = None if ap.dry_run else ObsClient(ap.obs_host, ap.obs_port, ap.obs_password).connect()
    SCHED = Scheduler(rules, clips, obs, dry_run=ap.dry_run)
    app.state.sched = SCHED

    async def loop():
        while True:
            SCHED.tick()
            await asyncio.sleep(0.2)

    asyncio.create_task(loop())


@app.get("/", response_class=HTMLResponse)
async def index():
    return UI


@app.post("/event")
async def event(payload: dict):
    ev = Event.make(
        kind=payload.get("kind", "chat"),
        text=payload.get("text", ""),
        user=payload.get("user", ""),
        value=float(payload.get("value", 0)),
        source=payload.get("source", "api"),
        priority=int(payload.get("priority", 3)),
        raw=payload.get("raw", {}),
    )
    clip = SCHED.submit(ev)
    return {"accepted": True, "event_id": ev.eid, "matched_clip": clip.id if clip else None}


@app.post("/trigger/{clip_id}")
async def manual_trigger(clip_id: str):
    ev = Event.make(kind="manual", text=f"手动触发 {clip_id}", source="ui", priority=10, user="operator")
    ev.raw["clip_id"] = clip_id
    clip = SCHED.clips.get(clip_id)
    if clip:
        SCHED.queue.clear()
        heapq.heappush(SCHED.queue, (-10, time.time(), ev, clip))
    return {"ok": bool(clip)}


@app.post("/hold")
async def hold():
    SCHED.held = True
    return {"held": True}


@app.post("/resume")
async def resume():
    SCHED.held = False
    return {"held": False}


@app.post("/skip")
async def skip():
    SCHED.current = None
    return {"ok": True}


@app.get("/status")
async def status():
    s = SCHED.status()
    s["mode"] = "DRY-RUN" if SCHED.dry_run else "LIVE"
    return s


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    SCHED.subscribers.append(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in SCHED.subscribers:
            SCHED.subscribers.remove(ws)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", default="rules.json")
    ap.add_argument("--manifest", default="../clips/index/manifest.json")
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--live", action="store_true", help="真正连 OBS")
    ap.add_argument("--obs-host", default="127.0.0.1")
    ap.add_argument("--obs-port", type=int, default=4455)
    ap.add_argument("--obs-password", default="")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    if args.live:
        args.dry_run = False
    app.state.args = args
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
