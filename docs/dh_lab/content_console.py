#!/usr/bin/env python3
"""
内容工厂 Web 控制台 —— 回答 Q2：两套系统都该有 Web 界面。

把 content_factory 的八级流水线做成可操作的看板：
  - Job 看板：八级状态分布、每条 job 的阶段/错误/质检报告
  - 批量提交：输入话术模板 + 变量槽，一次投 N 条
  - 合规拦截：被广告法/长度规则拦下的 job 与原因
  - 一键打包：把 PUBLISHED 的合同打成资源包（接 resource_bundle）

启动: python3 content_console.py --out /tmp/dh_factory
浏览器打开 http://127.0.0.1:8767
"""
import argparse
import json
import os
import shutil
import tempfile
import time
from typing import Dict, List, Optional

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from content_factory import ContentFactory, FactoryConfig, Stage, ORDER
from content_contract import ContentContract, MediaSpec, SemanticSpec
from resource_bundle import BundleBuilder

app = FastAPI(title="内容工厂控制台")
FACTORY: Optional[ContentFactory] = None
CFG: Optional[FactoryConfig] = None
EVENTS: List[str] = []

UI = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>内容工厂控制台</title>
<style>
:root{--bg:#f7f8fa;--card:#fff;--line:#e5e6eb;--text:#1f2329;--sub:#646a73;--blue:#3370ff;--green:#0f9d58;--red:#f53f3f;--amber:#ff7d00}
*{box-sizing:border-box}body{font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;background:var(--bg);color:var(--text);margin:0;padding:20px;font-size:13px}
h1{font-size:19px;margin:0 0 4px}h2{font-size:14px;margin:0 0 12px;font-weight:500}
.muted{color:var(--sub);font-size:12px}.grid{display:grid;grid-template-columns:1fr 1.3fr;gap:16px;max-width:1280px;margin:0 auto}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:16px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
button{border:1px solid var(--blue);background:var(--blue);color:#fff;border-radius:6px;padding:7px 13px;cursor:pointer;font-size:13px}
button.sec{background:#fff;color:var(--blue)}button:disabled{opacity:.5}
input,select,textarea{border:1px solid var(--line);border-radius:6px;padding:7px 9px;font-size:13px;background:#fff;color:var(--text);font-family:inherit}
textarea{width:100%;min-height:56px;resize:vertical}
.pipe{display:flex;gap:4px;flex-wrap:wrap;margin-top:8px}
.step{background:#f2f3f5;border-radius:6px;padding:6px 9px;font-size:11px;min-width:62px;text-align:center}
.step.done{background:#e8f3ff;color:var(--blue)}.step.cur{background:#fff3e0;color:var(--amber);border:1px solid var(--amber)}
table{width:100%;border-collapse:collapse;font-size:12px}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}th{color:var(--sub);font-weight:500}
.tag{display:inline-block;border-radius:4px;padding:2px 7px;font-size:11px}.t-ok{background:#e8ffea;color:var(--green)}.t-fail{background:#ffece8;color:var(--red)}
.bar{height:8px;background:#f2f3f5;border-radius:4px;overflow:hidden}.bar>i{display:block;height:100%;background:var(--blue)}
.log{background:#1f2329;color:#d9d9d9;border-radius:8px;padding:12px;height:150px;overflow:auto;font-size:12px;line-height:1.7;font-family:ui-monospace,Menlo,monospace}
</style></head><body>
<h1>内容工厂控制台</h1>
<div class="muted">离线制片厂 · 八级流水线 · Mac 上跑，GPU 只在渲染阶段需要</div>
<div class="grid" style="margin-top:16px">
  <div>
    <div class="card"><h2>流水线进度</h2><div id="pipe" class="pipe"></div><div id="summary" class="muted" style="margin-top:10px"></div></div>
    <div class="card"><h2>批量提交话术</h2>
      <textarea id="tpl">欢迎来到直播间，来看{product}，只要{price}，{feature}，想要的扣一</textarea>
      <div class="row" style="margin-top:8px">
        <input type="text" id="vars" value="product=保温杯,price=39块9,feature=24小时保温" style="flex:1">
      </div>
      <div class="row" style="margin-top:8px">
        <select id="kind"><option value="product">product</option><option value="speech">speech</option><option value="welcome">welcome</option></select>
        <input type="text" id="n" value="10" style="width:60px"><span class="muted">条</span>
        <button onclick="submitBatch()">投料并跑完</button>
      </div>
    </div>
    <div class="card"><h2>合规拦截</h2><div id="blocked" class="muted">无</div></div>
    <div class="card"><h2>一键打包资源包</h2>
      <div class="row"><button class="sec" onclick="bundle()">打包 PUBLISHED 切片</button><span id="bundleResult" class="muted"></span></div>
    </div>
  </div>
  <div>
    <div class="card"><h2>Job 看板 <span id="jc" class="muted"></span></h2>
      <table><thead><tr><th>Job</th><th>阶段</th><th>类型</th><th>说明</th></tr></thead><tbody id="jobs"></tbody></table>
    </div>
    <div class="card"><h2>运行日志</h2><div class="log" id="log"></div></div>
  </div>
</div>
<script>
const STAGES=['draft','scripted','tts_done','rendered','normalized','composed','qc_passed','published'];
function log(t){const d=document.createElement('div');d.textContent=new Date().toLocaleTimeString('zh-CN')+' '+t;const el=document.getElementById('log');el.appendChild(d);el.scrollTop=el.scrollHeight}
async function draw(){
  const s=await (await fetch('/status')).json();
  document.getElementById('jc').textContent='共 '+s.total+' 条';
  const pipe=document.getElementById('pipe');pipe.innerHTML='';
  STAGES.forEach((st,i)=>{const d=document.createElement('div');d.className='step'+(s.by_stage[st]?' done':'');d.innerHTML=st+'<br><b>'+(s.by_stage[st]||0)+'</b>';pipe.appendChild(d)});
  document.getElementById('summary').textContent='已发布 '+(s.by_stage.published||0)+' · 失败 '+(s.by_stage.failed||0)+' · 总计 '+s.total;
  const jt=document.getElementById('jobs');jt.innerHTML='';
  s.jobs.slice(0,30).forEach(j=>{const tr=document.createElement('tr');
    const cls=j.stage==='published'?'t-ok':(j.stage==='failed'?'t-fail':'');
    tr.innerHTML='<td>'+j.job_id+'</td><td><span class="tag '+cls+'">'+j.stage+'</span></td><td>'+j.kind+'</td><td>'+(j.error||'—')+'</td>';jt.appendChild(tr)});
  const bl=document.getElementById('blocked');bl.innerHTML='';
  s.blocked.forEach(b=>{const d=document.createElement('div');d.innerHTML='<span class="tag t-fail">'+b.job_id+'</span> '+b.error;bl.appendChild(d)});
  if(!s.blocked.length)bl.textContent='无';
}
async function submitBatch(){
  const vars={};document.getElementById('vars').value.split(',').forEach(x=>{const kv=x.split('=');if(kv.length===2)vars[kv[0].trim()]=kv[1].trim()});
  const p={tpl:document.getElementById('tpl').value,vars:vars,kind:document.getElementById('kind').value,n:parseInt(document.getElementById('n').value)||10};
  log('投料 '+p.n+' 条，8 级流水线运行中…');
  const r=await(await fetch('/batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)})).json();
  log('完成：'+JSON.stringify(r.summary));draw();
}
async function bundle(){
  const r=await(await fetch('/bundle',{method:'POST'})).json();
  document.getElementById('bundleResult').textContent=r.ok?('已打包 '+r.clip_count+' 条 → '+r.bundle_id):r.error;
  log('资源包：'+JSON.stringify(r));
}
draw();setInterval(draw,3000);
</script></body></html>"""


def fake_synth(text, path):
    with open(path, "wb") as f:
        f.write(b"RIFF-fake-wav")


def fake_render(job):
    return os.path.join(CFG.out_dir, f"{job.job_id}.mp4")


def jobs_to_contracts() -> List[ContentContract]:
    """把 PUBLISHED 的 job 翻译成合同，供打包。"""
    out = []
    for j in FACTORY.jobs.values():
        if j.stage != Stage.PUBLISHED:
            continue
        out.append(ContentContract(
            media=MediaSpec(path=j.final_video_path or os.path.join(CFG.out_dir, f"{j.job_id}.mp4"),
                            duration=5.0),
            semantic=SemanticSpec(clip_id=j.job_id, kind=j.kind, transcript=j.script,
                                  scene=j.scene, in_seam=0.4, out_seam=0.4,
                                  tone=j.tone, expression=j.expression, action=j.action,
                                  response_key=j.response_key),
            produced_by="content_factory", license="待登记",
        ))
    return out


@app.on_event("startup")
async def startup():
    global FACTORY, CFG
    ap = app.state.args
    CFG = FactoryConfig(out_dir=ap.out, compose_mode="alpha")
    FACTORY = ContentFactory(CFG, log=lambda s: EVENTS.append(s))


@app.get("/", response_class=HTMLResponse)
async def index():
    return UI


@app.get("/status")
async def status():
    s = FACTORY.summary()
    jobs = []
    for j in FACTORY.jobs.values():
        jobs.append({"job_id": j.job_id, "stage": j.stage.value, "kind": j.kind,
                     "error": j.error, "script": j.script[:60]})
    blocked = [{"job_id": j.job_id, "error": j.error}
               for j in FACTORY.jobs.values() if j.stage == Stage.FAILED]
    s["jobs"] = jobs
    s["blocked"] = blocked
    return s


@app.post("/batch")
async def batch(payload: dict):
    tpl = payload.get("tpl", "欢迎来到直播间，来看{product}，只要{price}，{feature}，想要的扣一")
    variables = payload.get("vars", {})
    kind = payload.get("kind", "product")
    n = int(payload.get("n", 10))
    for i in range(n):
        FACTORY.add(f"job_{int(time.time())}_{i:02d}", tpl, dict(variables), kind=kind)
    summary = FACTORY.run_all(synth_fn=fake_synth, render_fn=fake_render)
    return {"ok": True, "summary": summary}


@app.post("/bundle")
async def bundle():
    contracts = jobs_to_contracts()
    if not contracts:
        return {"ok": False, "error": "没有 PUBLISHED 切片可打包"}
    # dry-run 下合同指向的 mp4 不存在，校验器会跳过；这里用临时演示包路径
    root = os.path.join(CFG.out_dir, "bundles")
    b = BundleBuilder(contracts, root, produced_by="content_console")
    # 造占位 mp4 让 CHECKSUMS 完整
    for c in contracts:
        p = c.media.path
        if not os.path.exists(p) and not p.startswith("/clips/"):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(b"fake-mp4")
    bundle_root = b.build()
    return {"ok": True, "bundle_id": b.bundle_id,
            "clip_count": len(contracts), "path": bundle_root}


def main():
    ap = argparse.ArgumentParser(description="内容工厂 Web 控制台")
    ap.add_argument("--out", default="/tmp/dh_content_console")
    ap.add_argument("--port", type=int, default=8767)
    a = ap.parse_args()
    app.state.args = a
    import uvicorn
    print(f"内容工厂控制台: http://127.0.0.1:{a.port}")
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
