#!/usr/bin/env python3
"""
播出导演 Web 控制台 —— 回答 Q1：播出系统有无播放预览与事件测试？

原 trigger_workbench.py 只有一个输入框 + 状态 JSON，缺两样东西：
  1) 播放预览：看不到 A/B 缓冲槽、当前切片、OBS 场景图层、AI 标识状态
  2) 事件测试：只能一条条发弹幕，没法批量模拟/压测/预设场景

本模块在 Scheduler 之上加一层控制台，不重写调度内核：
  - 播放预览区：当前切片 + A/B 槽状态 + 队列 + AI 标识常驻灯
  - 事件测试台：单条注入 + 批量压测 + 预设场景（大礼物/刷屏/冷场）
  - 人工接管：一键 hold/resume/切真人（合规硬状态）
  - 实时日志：WebSocket 推 play 事件

启动:
  python3 broadcast_console.py --rules rules.json --manifest ../clips/index/manifest.json
  python3 broadcast_console.py --live --obs-password xxx     # 真连 OBS
浏览器打开 http://127.0.0.1:8766
"""
import argparse
import asyncio
import heapq
import json
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from trigger_workbench import Scheduler, Event, ObsClient, Clip

app = FastAPI(title="播出导演控制台")
SCHED: Optional[Scheduler] = None

UI = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>播出导演控制台</title>
<style>
:root{--bg:#f7f8fa;--card:#fff;--line:#e5e6eb;--text:#1f2329;--sub:#646a73;--blue:#3370ff;--green:#0f9d58;--red:#f53f3f;--amber:#ff7d00}
*{box-sizing:border-box}body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;background:var(--bg);color:var(--text);margin:0;padding:20px;font-size:13px}
h1{font-size:19px;margin:0 0 4px}h2{font-size:14px;margin:0 0 12px;font-weight:500}
.muted{color:var(--sub);font-size:12px}.grid{display:grid;grid-template-columns:1.35fr 1fr;gap:16px;max-width:1280px;margin:0 auto}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:16px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.spread{justify-content:space-between}
button{border:1px solid var(--blue);background:var(--blue);color:#fff;border-radius:6px;padding:7px 13px;cursor:pointer;font-size:13px}
button.sec{background:#fff;color:var(--blue)}button.danger{background:var(--red);border-color:var(--red)}
button.ok{background:var(--green);border-color:var(--green)}button:disabled{opacity:.5;cursor:not-allowed}
input,select{border:1px solid var(--line);border-radius:6px;padding:7px 9px;font-size:13px;background:#fff;color:var(--text)}
input[type=text]{width:180px}
.stage{background:#1f2329;color:#e8e8e8;border-radius:10px;padding:22px;position:relative;min-height:200px;display:flex;flex-direction:column;justify-content:center;align-items:center}
.stage .now{font-size:18px;font-weight:500}.stage .sub{color:#a9adb8;margin-top:8px;font-size:12px;text-align:center}
.badge{display:inline-block;border-radius:4px;padding:2px 8px;font-size:11px;margin:2px}
.b-on{background:#0b3d24;color:#6ee7a8;border:1px solid #1d9e75}.b-off{background:#3a2222;color:#f7a8a8;border:1px solid #a32d2d}
.b-info{background:#102a43;color:#9ecbff;border:1px solid #185fa5}
.slots{display:flex;gap:10px;margin-top:14px}.slot{flex:1;background:#2a2e37;border:1px solid #3a3f4a;border-radius:8px;padding:10px;font-size:12px}
.slot b{color:#9ecbff;font-weight:500}.slot.active{border-color:#0f9d58;background:#123326}
.log{background:#1f2329;color:#d9d9d9;border-radius:8px;padding:12px;height:190px;overflow:auto;font-size:12px;line-height:1.7;font-family:ui-monospace,Menlo,monospace}
.log .t{color:#7d8590}.log .c{color:#6ee7a8}
table{width:100%;border-collapse:collapse;font-size:12px}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}th{color:var(--sub);font-weight:500}
.tag{display:inline-block;background:#e8f3ff;color:var(--blue);border-radius:4px;padding:2px 7px;font-size:11px;margin-right:5px}
.tag.hot{background:#ffece8;color:var(--red)}
.monitor{background:#000;border-radius:10px;position:relative;aspect-ratio:9/16;width:236px;margin:0 auto;overflow:hidden}
.monitor video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:0;transition:opacity .12s linear;background:#000}
.monitor video.active{opacity:1}
.wm{position:absolute;left:8px;top:8px;background:rgba(0,0,0,.66);color:#fff;font-size:10px;padding:4px 7px;border-radius:4px;pointer-events:none;z-index:5}
.clipTag{position:absolute;right:8px;top:8px;background:rgba(51,112,255,.85);color:#fff;font-size:10px;padding:4px 7px;border-radius:4px;pointer-events:none;z-index:5}
.mask{position:absolute;inset:0;display:none;align-items:center;justify-content:center;flex-direction:column;background:rgba(12,13,16,.9);color:#fff;z-index:6;text-align:center;padding:16px}
.mask.show{display:flex}
.mask .big{font-size:15px;font-weight:500}.mask .small{color:#a9adb8;font-size:11px;margin-top:8px;line-height:1.7}
.ctl{display:flex;gap:7px;align-items:center;margin-top:10px;flex-wrap:wrap}
.ctl button{padding:5px 9px;font-size:12px}
.ctl input[type=range]{flex:1;min-width:90px;accent-color:var(--blue);height:4px}
</style></head><body>
<h1>播出导演控制台 <span id="mode" class="tag"></span><span id="clock" class="muted" style="margin-left:8px"></span></h1>
<div class="muted">Mac 本机纯 CPU 调度 · 播放预览 + 事件测试 + 人工接管（合规硬状态）</div>
<div class="grid" style="margin-top:16px">

  <div>
    <div class="card">
      <h2>播放预览</h2>
      <div class="monitor" id="monitor">
        <video id="vA" playsinline muted preload="auto"></video>
        <video id="vB" playsinline muted preload="auto"></video>
        <div class="wm">AI 数字人 · 人工智能生成</div>
        <div class="clipTag" id="clipTag">待机</div>
        <div class="mask show" id="idleMask"><div class="big">待机 · 等待事件</div><div class="small">在事件测试台发送弹幕<br>或调用 POST /event</div></div>
        <div class="mask" id="holdMask"><div class="big">播出已暂停</div><div class="small">人工 hold · 预览同步暂停</div></div>
        <div class="mask" id="takeoverMask"><div class="big">真人接管中</div><div class="small">合规硬状态<br>AI 切片已停止播出</div></div>
        <div class="mask" id="errMask"><div class="big">视频加载失败</div><div class="small" id="errText">检查 manifest 中的 path</div></div>
      </div>
      <div class="ctl">
        <button class="sec" id="btnPlay" onclick="togglePlay()">暂停预览</button>
        <button class="sec" id="btnMute" data-muted="1" onclick="toggleMute()">取消静音</button>
        <input type="range" id="seek" min="0" max="1000" value="0" oninput="doSeek(this.value)">
        <span class="muted" id="timeLabel">0:00 / 0:00</span>
        <button class="sec" onclick="fullscreen()">全屏</button>
      </div>
      <div style="margin-top:10px;font-size:13px" id="nowClip">— 待机 —</div>
      <div class="muted" style="margin-top:4px;font-size:12px" id="nowTrig">尚未播放任何切片</div>
      <div class="slots">
        <div class="slot" id="slotA"><b>槽 A</b><div class="muted" style="color:#9ecbff">空闲</div></div>
        <div class="slot" id="slotB"><b>槽 B</b><div class="muted" style="color:#9ecbff">空闲</div></div>
      </div>
      <div class="row" style="margin-top:12px">
        <span id="aiLabel" class="badge b-on">AI 标识 · 常驻 z=5</span>
        <span id="humanBtn" class="badge b-off">真人接管 · 待命</span>
        <span id="held" class="badge b-off">播出中</span>
      </div>
    </div>

    <div class="card">
      <h2>事件测试台</h2>
      <div class="row">
        <select id="kind">
          <option value="chat">弹幕 chat</option>
          <option value="gift">礼物 gift</option>
          <option value="enter">进场 enter</option>
          <option value="like">点赞 like</option>
        </select>
        <input type="text" id="text" placeholder="弹幕内容，如：多少钱" value="多少钱">
        <input type="text" id="user" placeholder="观众" value="测试观众A">
        <input type="text" id="value" placeholder="礼物钻石数" value="0" style="width:90px">
        <button onclick="sendOne()">发送</button>
      </div>
      <div class="row" style="margin-top:10px">
        <span class="muted">预设场景：</span>
        <button class="sec" onclick="preset('price')">价格咨询</button>
        <button class="sec" onclick="preset('bigift')">大额礼物</button>
        <button class="sec" onclick="preset('spam')">刷屏压测(20条)</button>
        <button class="sec" onclick="preset('idle')">冷场触发</button>
      </div>
      <div class="row" style="margin-top:10px">
        <span class="muted" id="testResult">—</span>
      </div>
    </div>

    <div class="card">
      <h2>人工接管（合规硬状态）</h2>
      <div class="row">
        <button class="danger" onclick="hold()">暂停播出</button>
        <button class="ok" onclick="resume()">恢复播出</button>
        <button class="danger" onclick="takeover()">切真人接管</button>
        <button class="sec" onclick="skip()">跳过当前</button>
        <button class="sec" id="baselineBtn" onclick="toggleBaseline()">基线循环 · 开</button>
      </div>
      <div class="muted" style="margin-top:8px">任意状态下 1 秒内生效；AI 标识不可被调度器隐藏。<br>基线循环 = 无交互事件时自动轮播兜底切片，保证直播永不黑屏。</div>
    </div>
  </div>

  <div>
    <div class="card">
      <h2>实时日志 <span class="muted" id="qsize"></span></h2>
      <div class="log" id="log"></div>
    </div>
    <div class="card">
      <h2>调度队列（按优先级）</h2>
      <table><thead><tr><th>优先级</th><th>类型</th><th>内容</th><th>目标切片</th></tr></thead>
      <tbody id="queue"><tr><td colspan="4" class="muted">队列为空</td></tr></tbody></table>
    </div>
    <div class="card">
      <h2>最近播出</h2>
      <table><thead><tr><th>时间</th><th>切片</th><th>触发</th></tr></thead>
      <tbody id="history"></tbody></table>
    </div>
  </div>
</div>

<script>
/* ---- 真实视频监视器：双 video 轮替，切换只换可见性，不换 DOM ---- */
const vA=document.getElementById('vA'),vB=document.getElementById('vB');
// 最后一道兜底：任何原因导致当前 video ended 且下一条还没到 → 立即从头重播，绝不出现死画面
[vA,vB].forEach(v=>v.addEventListener('ended',()=>{
  if(v.classList.contains('active')&&!userPaused&&
     !document.getElementById('takeoverMask').classList.contains('show')&&
     !document.getElementById('holdMask').classList.contains('show')){
    v.currentTime=0;v.play().catch(()=>{});
  }
}));
let active=vA,inactive=vB,lastClip='',lastUrl='',lastSeq=0,userPaused=false;
const KIND={baseline:'基线循环',chat:'弹幕',gift:'礼物',enter:'进场',like:'点赞',timer:'定时',manual:'人工'};
function fmt(t){if(!isFinite(t))return '0:00';t=Math.floor(t);return Math.floor(t/60)+':'+String(t%60).padStart(2,'0')}
function showMask(id,on){document.getElementById(id).classList.toggle('show',!!on)}
function masks(s){
  const tk=!!s.human_takeover,hd=!!s.held,has=!!s.current;
  showMask('takeoverMask',tk);showMask('holdMask',hd&&!tk);
  showMask('idleMask',!has&&!hd&&!tk&&!lastClip);
  if(tk||hd){active.pause()}
  else if(!userPaused&&active.src&&!active.ended){active.play().catch(()=>{})}
}
function updateSlots(){
  const a=active===vA?'A':'B';
  const act='<b>槽 '+a+' · 播放中</b><div style="color:#6ee7a8">'+(lastClip||'—')+' · '+fmt(active.duration)+'</div>';
  const idle='<b>槽 '+(a==='A'?'B':'A')+' · 预载就绪</b><div style="color:#9ecbff">下一条切换时复用</div>';
  const sa=document.getElementById('slotA'),sb=document.getElementById('slotB');
  if(a==='A'){sa.className='slot active';sa.innerHTML=act;sb.className='slot';sb.innerHTML=idle}
  else{sb.className='slot active';sb.innerHTML=act;sa.className='slot';sa.innerHTML=idle}
}
function switchTo(id,seq){
  if(!id)return;
  // seq 是播放序号：同一条切片循环重播也要重新加载，不能按 clip_id 去重
  if(seq!==undefined&&seq!==null){if(seq<=lastSeq)return;lastSeq=seq}
  else if(id===lastClip)return;
  lastClip=id;showMask('idleMask',false);showMask('errMask',false);
  const url='/preview/'+encodeURIComponent(id)+'?seq='+(seq||Date.now());
  lastUrl=url;
  const next=inactive,prev=active;
  next.muted=document.getElementById('btnMute').dataset.muted!=='0';
  next.src=url;next.load();
  let settled=false;
  const commit=()=>{if(settled)return;settled=true;
    next.play().catch(()=>{});
    next.classList.add('active');prev.classList.remove('active');
    active=next;inactive=prev;userPaused=false;
    document.getElementById('btnPlay').textContent='暂停预览';
    document.getElementById('clipTag').textContent=id+(seq?' #'+seq:'');
    updateSlots();
  };
  next.addEventListener('canplay',commit,{once:true});
  next.addEventListener('error',()=>{if(settled)return;settled=true;
    document.getElementById('errText').textContent='切片 '+id+' 文件不存在或编码不支持';
    showMask('errMask',true);
  },{once:true});
  setTimeout(commit,1200);
}
function togglePlay(){
  if(active.paused){active.play().catch(()=>{});userPaused=false;document.getElementById('btnPlay').textContent='暂停预览'}
  else{active.pause();userPaused=true;document.getElementById('btnPlay').textContent='继续预览'}
}
function toggleMute(){
  const b=document.getElementById('btnMute');const m=b.dataset.muted!=='0';
  vA.muted=m;vB.muted=m;b.dataset.muted=m?'0':'1';b.textContent=m?'取消静音':'静音中';
}
function doSeek(v){if(active.duration)active.currentTime=active.duration*(+v/1000)}
function fullscreen(){const m=document.getElementById('monitor');if(m.requestFullscreen)m.requestFullscreen()}
setInterval(()=>{const v=active;
  document.getElementById('seek').value=v.duration?Math.round(v.currentTime/v.duration*1000):0;
  document.getElementById('timeLabel').textContent=fmt(v.currentTime)+' / '+fmt(v.duration);
},250);

const ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');
function log(txt,cls){const d=document.createElement('div');d.innerHTML='<span class="t">'+new Date().toLocaleTimeString('zh-CN')+'</span> '+txt;
  if(cls)d.className=cls;const el=document.getElementById('log');el.appendChild(d);el.scrollTop=el.scrollHeight;
  while(el.childNodes.length>120)el.removeChild(el.firstChild)}
ws.onmessage=e=>{const m=JSON.parse(e.data);
  if(m.type==='play'){const c=m.data;const k=KIND[c.trigger.kind]||c.trigger.kind;
    log('▶ 播放 <span class="c">'+c.clip_id+'</span> ← '+k+'/'+c.trigger.text,'c');
    document.getElementById('nowClip').textContent=c.clip_id;
    document.getElementById('nowTrig').textContent=k+' · '+c.trigger.text+' · 来自 '+c.trigger.source+' · '+c.started_at;
    switchTo(c.clip_id,c.seq);
  }
  if(m.type==='log')log(m.data.text);
};
ws.onopen=()=>log('控制台已连接');
function draw(s){
  if(s.now_playing&&s.now_playing.seq&&s.now_playing.seq!==lastSeq)switchTo(s.now_playing.clip_id,s.now_playing.seq);
  if(s.current){
    document.getElementById('nowClip').textContent=s.current.clip_id;
    document.getElementById('nowTrig').textContent=(KIND[s.current.trigger.kind]||s.current.trigger.kind)+' · '+s.current.trigger.text+' · 来自 '+s.current.trigger.source+' · '+s.current.started_at;
  }
  document.getElementById('baselineBtn').textContent=s.baseline_enabled?'基线循环 · 开':'基线循环 · 关';
  masks(s);
  document.getElementById('mode').textContent=s.mode||'';
  document.getElementById('qsize').textContent='队列 '+s.queue_size;
  document.getElementById('held').textContent=s.held?'已暂停':'播出中';
  document.getElementById('held').className='badge '+(s.held?'b-off':'b-on');
  document.getElementById('humanBtn').textContent=s.human_takeover?'真人接管中 · '+s.human_takeover:'真人接管 · 待命';
  document.getElementById('humanBtn').className='badge '+(s.human_takeover?'b-on':'b-off');
  const q=document.getElementById('queue');q.innerHTML='';
  if(!s.queue.length)q.innerHTML='<tr><td colspan="4" class="muted">队列为空</td></tr>';
  s.queue.forEach(x=>{const tr=document.createElement('tr');tr.innerHTML='<td>'+x.priority+'</td><td>'+x.kind+'</td><td>'+x.text+'</td><td><span class="tag">'+x.clip+'</span></td>';q.appendChild(tr)});
  const h=document.getElementById('history');h.innerHTML='';
  (s.history||[]).slice().reverse().slice(0,6).forEach(x=>{const tr=document.createElement('tr');tr.innerHTML='<td>'+x.started_at.slice(11)+'</td><td>'+x.clip_id+'</td><td>'+x.trigger.kind+'</td>';h.appendChild(tr)});
}
async function refresh(){const r=await fetch('/status');draw(await r.json())}
async function sendOne(){
  const p={kind:document.getElementById('kind').value,text:document.getElementById('text').value,
    user:document.getElementById('user').value,value:parseFloat(document.getElementById('value').value)||0,source:'console'};
  const r=await fetch('/event',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});
  const j=await r.json();document.getElementById('testResult').textContent=j.matched_clip?('命中 → '+j.matched_clip+'（已入队）'):'未命中规则 / 被去重闸拦截';refresh();
}
async function preset(k){
  const map={
    price:{kind:'chat',text:'多少钱',user:'问价观众'},
    bigift:{kind:'gift',text:'嘉年华',value:3000,user:'VIP大哥'},
    idle:{kind:'timer',text:'冷场',user:''},
    spam:{kind:'spam',text:'刷屏',user:'水军'}
  };
  const r=await fetch('/test/preset',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:k})});
  const j=await r.json();document.getElementById('testResult').textContent=j.detail;refresh();
}
async function hold(){await fetch('/hold',{method:'POST'});log('⏸ 人工暂停');refresh()}
async function resume(){await fetch('/resume',{method:'POST'});log('▶ 恢复播出');refresh()}
async function takeover(){await fetch('/takeover',{method:'POST'});log('● 切真人接管（合规硬状态）');refresh()}
async function skip(){await fetch('/skip',{method:'POST'});refresh()}
async function toggleBaseline(){
  const r=await fetch('/baseline/toggle',{method:'POST'});const j=await r.json();
  log(j.enabled?'▶ 基线循环已开启（无事件自动轮播）':'⏸ 基线循环已关闭（冗余兜底：video ended 自动重播当前片）');
  refresh();
}
setInterval(refresh,1500);refresh();
setInterval(()=>document.getElementById('clock').textContent=new Date().toLocaleTimeString('zh-CN'),1000);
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
    SCHED.human_takeover = ""   # 控制台扩展字段
    app.state.sched = SCHED

    async def loop():
        while True:
            SCHED.tick()
            await asyncio.sleep(0.2)
    asyncio.create_task(loop())


@app.get("/", response_class=HTMLResponse)
async def index():
    return UI


@app.get("/preview/{clip_id}")
async def preview_clip(clip_id: str):
    """真实视频预览流：只暴露 manifest 登记的切片路径，FileResponse 原生支持 Range。"""
    clip = SCHED.clips.get(clip_id)
    if not clip:
        return JSONResponse({"error": "unknown clip", "clip_id": clip_id}, status_code=404)
    p = Path(clip.path)
    if not p.is_file():
        return JSONResponse({"error": "file missing", "path": clip.path}, status_code=404)
    return FileResponse(str(p), media_type="video/mp4", filename=f"{clip_id}.mp4")


@app.get("/status")
async def status():
    s = SCHED.status()
    s["mode"] = "DRY-RUN" if SCHED.dry_run else "LIVE"
    s["human_takeover"] = getattr(SCHED, "human_takeover", "")
    cur = s.get("current")
    s["now_playing"] = None
    if cur:
        s["now_playing"] = {
            "clip_id": cur["clip_id"],
            "url": f"/preview/{cur['clip_id']}",
            "duration": cur["duration"],
            "seq": cur.get("seq", 0),
            "kind": cur.get("trigger", {}).get("kind", ""),
            "remaining": s.get("remaining", 0),
            "file_exists": Path(cur["path"]).is_file(),
            "path": cur["path"],
        }
    return s


@app.post("/event")
async def event(payload: dict):
    ev = Event.make(kind=payload.get("kind", "chat"), text=payload.get("text", ""),
                    user=payload.get("user", ""), value=float(payload.get("value", 0)),
                    source=payload.get("source", "console"), priority=int(payload.get("priority", 3)),
                    raw=payload.get("raw", {}))
    clip = SCHED.submit(ev)
    return {"accepted": True, "event_id": ev.eid, "matched_clip": clip.id if clip else None}


@app.post("/test/preset")
async def test_preset(payload: dict):
    """预设测试场景：价格/大礼物/冷场/刷屏压测。"""
    name = payload.get("name", "")
    if name == "spam":
        users = [f"水军{i}" for i in range(20)]
        n = 0
        for u in users:
            ev = Event.make("chat", "刷屏水贴", u, source="stress")
            if SCHED.submit(ev):
                n += 1
        return {"detail": f"注入 20 条刷屏，通过去重闸入队 {n} 条（验证防刷屏三闸）"}
    if name == "bigift":
        ev = Event.make("gift", "嘉年华", "VIP大哥", value=3000, source="console")
        c = SCHED.submit(ev)
        return {"detail": f"大额礼物已注入，命中 {c.id if c else '无'}（高优先级抢占）"}
    if name == "price":
        ev = Event.make("chat", "多少钱", "问价观众", source="console")
        c = SCHED.submit(ev)
        return {"detail": f"价格咨询已注入，命中 {c.id if c else '无'}"}
    if name == "idle":
        ev = Event.make("timer", "冷场抛话题", "", source="console")
        c = SCHED.submit(ev)
        return {"detail": f"冷场事件已注入，命中 {c.id if c else '无（走兜底切片）'}"}
    return {"detail": "未知场景"}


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
    SCHED.current_started = 0.0   # 让 tick 立即续播下一条，不等待
    return {"ok": True}


@app.post("/baseline/toggle")
async def toggle_baseline():
    """基线循环开关：关闭后无事件时停在末帧（仅用于测试对比，生产必须开）。"""
    SCHED.baseline_enabled = not SCHED.baseline_enabled
    return {"enabled": SCHED.baseline_enabled}


@app.post("/takeover")
async def takeover():
    """真人接管：清队列 + held，1 秒内生效。合规硬状态。"""
    SCHED.queue.clear()
    SCHED.held = True
    SCHED.human_takeover = "已激活"
    return {"ok": True, "human_takeover": True}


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
    ap = argparse.ArgumentParser(description="播出导演 Web 控制台")
    ap.add_argument("--rules", default="rules.json")
    ap.add_argument("--manifest", default="../clips/index/manifest.json")
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--live", action="store_true", help="真连 OBS")
    ap.add_argument("--obs-host", default="127.0.0.1")
    ap.add_argument("--obs-port", type=int, default=4455)
    ap.add_argument("--obs-password", default="")
    ap.add_argument("--port", type=int, default=8766)
    a = ap.parse_args()
    if a.live:
        a.dry_run = False
    app.state.args = a
    import uvicorn
    print(f"播出导演控制台: http://127.0.0.1:{a.port}  ({'LIVE' if a.live else 'DRY-RUN'})")
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
