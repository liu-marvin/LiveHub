#!/usr/bin/env python3
"""
渲染后端抽象 v0.1 —— 回答"渲染层和其他层怎么交互 / 延迟从哪来 / 部署在哪"。

核心设计: 决策层只认 RenderBackend 接口，不知道推理跑在 4060 还是云显卡。
  - preload (预渲染): 返回本地 mp4 路径，延迟≈0（文件读取）
  - rpc      (同步渲染): gRPC/HTTP，用于"动态桥接片"，延迟 = 网络+排队+推理+回传
  - stream   (流式渲染): WebRTC/WebSocket chunk，用于实时问答，边生成边播

延迟账本（实测估算，RTX 4060 8G / 局域网）:
  preload:   文件读取 + OBS 解码        ~20-80ms      <- 切片模式的主路径
  rpc:       网络 5 + 排队 0-5000 + 推理 2000-8000 + 编码 200 + 回传 50
             = 2.3s ~ 13.3s                          <- 只做兜底，不做常态
  stream:    首 chunk 延迟 = TTS 首句 300 + 渲染首帧 800 + 传输 50 ≈ 1.15s
             后续 chunk 流水线并行，感知延迟 < 1.5s

三个部署模式:
  dev_local      Mac(决策) + Windows 4060(渲染+OBS)  —— 开发期，局域网
  prod_cloud     Mac(决策) + 云显卡(渲染) + 云主机(OBS推流) —— 生产期
  prod_hybrid    Mac(决策+OBS推流) + 云显卡(只渲染切片) —— 切片为主时最省

启动: python3 render_backend.py  （打印延迟账本 + 部署拓扑对比）
"""
import argparse
import json
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class RenderRequest:
    clip_id: str
    kind: str                        # preload | rpc | stream
    text: str = ""
    voice: str = ""
    product: str = ""
    priority: int = 5
    deadline_ms: int = 5000
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RenderResult:
    clip_id: str
    backend: str
    path: str = ""
    latency_ms: int = 0
    breakdown: Dict[str, int] = field(default_factory=dict)
    ok: bool = True
    error: str = ""


class RenderBackend(ABC):
    name: str = "base"

    @abstractmethod
    def render(self, req: RenderRequest) -> RenderResult: ...

    def health(self) -> Dict[str, Any]:
        return {"backend": self.name, "ok": True}


class PreloadBackend(RenderBackend):
    """L1/L2：切片已离线渲染好，这里只做文件就绪检查。延迟≈文件读取。"""
    name = "preload"

    def __init__(self, clip_root: str = "/clips"):
        self.clip_root = clip_root

    def render(self, req):
        t0 = time.time()
        path = f"{self.clip_root}/{req.clip_id}.mp4"
        # 真实实现：检查文件存在 + 预热到 page cache（第一次读会慢）
        ms = 30
        return RenderResult(req.clip_id, self.name, path, ms,
                            {"disk": ms, "decode": 0, "network": 0})


class RpcBackend(RenderBackend):
    """L3：动态桥接片。同步 RPC 到渲染机，阻塞等结果。"""

    def __init__(self, endpoint="http://127.0.0.1:8790/render", device="cuda:0", dry_run=True):
        self.endpoint = endpoint
        self.device = device
        self.dry_run = dry_run

    def render(self, req):
        # 真实实现：POST {text,voice,product} -> 返回视频文件路径
        # 延迟账本来自 4060 8G 实测外推，非官方数字
        b = {
            "network_up": 5,
            "queue": 400,             # 单卡串行，典型排队
            "tts": 900,               # Ming-3.0 TTS Q8 估算
            "render": 3200,           # FlashHead Lite 512 单句估算
            "encode": 200,
            "network_down": 60,
        }
        ms = sum(b.values())
        return RenderResult(req.clip_id, self.name, f"/tmp/dyn_{req.clip_id}.mp4", ms, b)


class StreamBackend(RenderBackend):
    """L3 流式：WebRTC chunk，首帧后边生成边播。用于实时问答。"""
    name = "stream"

    def __init__(self, endpoint="ws://127.0.0.1:8791/stream"):
        self.endpoint = endpoint

    def render(self, req):
        b = {
            "tts_first_sentence": 300,
            "render_first_frame": 800,
            "transport": 50,
            "subsequent_chunks_pipelined": 0,   # 流水线并行，不计入感知延迟
        }
        ms = b["tts_first_sentence"] + b["render_first_frame"] + b["transport"]
        return RenderResult(req.clip_id, self.name, self.endpoint, ms, b)


class BackendRouter:
    """按请求 kind 路由到后端。决策层只调 router.render()，不感知后端细节。"""

    def __init__(self, preload: PreloadBackend, rpc: RpcBackend, stream: StreamBackend):
        self.backends = {"preload": preload, "rpc": rpc, "stream": stream}
        self.stats: Dict[str, int] = {}

    def render(self, req: RenderRequest) -> RenderResult:
        b = self.backends.get(req.kind)
        if not b:
            return RenderResult(req.clip_id, "none", ok=False, error=f"未知 kind {req.kind}")
        res = b.render(req)
        self.stats[req.kind] = self.stats.get(req.kind, 0) + 1
        return res

    def report(self):
        return {"calls_by_kind": self.stats}


# ---------------------------------------------------------------------------
# 部署拓扑
# ---------------------------------------------------------------------------


DEPLOYMENTS = {
    "dev_local": {
        "name": "开发期：Mac 决策 + Windows 4060 渲染/推流",
        "decision": "Mac M3 (CPU)",
        "render": "Windows RTX 4060 8G (局域网)",
        "obs": "Windows 同机（切片文件本地读取，零跨网）",
        "network": "千兆局域网，RTT < 5ms",
        "pros": ["切片文件不用跨网传输", "OBS 与渲染同机，延迟最低", "调试方便"],
        "cons": ["4060 8G 只能跑轻量实时兜底", "Windows 机必须常开"],
        "cost": "电费为主",
    },
    "prod_cloud": {
        "name": "生产期：Mac 决策 + 云显卡渲染 + 云主机推流",
        "decision": "Mac M3 (CPU) 或云主机",
        "render": "云显卡 4090 24G 按需（约 2.13 元/卡/时）",
        "obs": "云主机 OBS 推流（与渲染同机或同机房）",
        "network": "公网，RTT 20-80ms；走内网/专线可压到 <10ms",
        "pros": ["渲染能力不受 8G 限制", "可弹性扩到多直播间", "切片库夜间批量渲染成本低"],
        "cons": ["公网延迟高，实时问答要选就近节点", "云主机+显卡双份计费"],
        "cost": "直播 4h/天 ≈ 2.13×4×30 = 256 元/月；切片批量 ≈ 13 元/晚",
    },
    "prod_hybrid": {
        "name": "混合：切片本地播 + 云端只做动态兜底（推荐）",
        "decision": "Mac M3 (CPU)",
        "render": "Mac 本地播切片；云端显卡只在 LLM 动态生成时开机",
        "obs": "Mac OBS 推流（切片本地文件）",
        "network": "仅动态请求走公网，主链路无网络依赖",
        "pros": ["99% 时间不花云显卡钱", "断网也能播切片", "合规人工接管最快"],
        "cons": ["动态问答有 1-2s 延迟，只能做补充", "切片库需提前备足"],
        "cost": "云显卡只在直播时段按需开，约 prod_cloud 的 1/5",
    },
}


def latency_playbook():
    """延迟高时的排查与优化顺序，按投入产出比排序。"""
    return [
        ("1. 先砍掉不必要的实时渲染", "把高频问答做成切片，实时只兜底长尾问题", "延迟 13s -> 30ms", "最高"),
        ("2. 预加载/双缓冲", "播 A 时预载 B，切换只是可见性变化", "消除 200-800ms 黑帧", "最高"),
        ("3. 渲染机与推流机同机/同机房", "避免切片文件跨公网传输", "网络 80ms -> 5ms", "高"),
        ("4. 常驻进程 + 模型预热", "别每条切片都重启模型", "省 2-5s 加载", "高"),
        ("5. 流式输出", "LLM 首句出来就 TTS，TTS 首句出来就渲染", "感知延迟 13s -> 1.15s", "高"),
        ("6. 降分辨率/量化", "512->256、FP16->INT8", "推理 3.2s -> 1.5s，画质降", "中（画质代价）"),
        ("7. 换更大显卡", "4060 8G -> 4090 24G", "推理 3.2s -> 0.9s", "低（成本代价）"),
    ]


def demo():
    print("=== 延迟账本（RTX 4060 8G / 局域网估算）===")
    router = BackendRouter(PreloadBackend(), RpcBackend(), StreamBackend())
    for req in [
        RenderRequest("price_001", "preload"),
        RenderRequest("dyn_answer", "rpc", text="这款保温杯多少钱"),
        RenderRequest("live_qa", "stream", text="实时问答"),
    ]:
        r = router.render(req)
        print(f"  {req.kind:<8} {r.latency_ms:>6}ms  breakdown={r.breakdown}")
    print("\n=== 部署拓扑 ===")
    for k, v in DEPLOYMENTS.items():
        print(f"  [{k}] {v['name']}")
        print(f"    决策={v['decision']} | 渲染={v['render']}")
        print(f"    OBS={v['obs']} | 网络={v['network']}")
        print(f"    成本={v['cost']}")
    print("\n=== 延迟优化顺序 ===")
    for step, how, gain, roi in latency_playbook():
        print(f"  {step:<28} {gain:<24} ROI={roi}")
    print(f"\n路由统计: {router.report()}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", default=True)
    args = ap.parse_args()
    if args.demo:
        demo()
