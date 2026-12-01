#!/usr/bin/env python3
"""
厂商 API 渲染适配层 v0.1 —— 回答 Q2 的核心问题：
"渲染层能不能直接用厂商 API？整个架构是不是只有它独立？"

答案：能，而且这是更优解。因为切片是离线产物，渲染层与直播运行时天然解耦。
但"只有渲染层独立"要说清边界：
  - 独立的是【内容生产系统】（离线，可外包给 API）
  - 不独立的是【播出系统】（在线，OBS + 调度，必须自己掌控，合规要求）
  - 两者靠 content_contract.ContentContract 耦合，互不感知实现

本模块把"本地 4060 / Vidu / 可灵 / HeyGen"抽象成同一个 RenderProvider 接口:
  submit()  -> 提交任务（文本/音频/参考图）
  poll()    -> 查任务状态（厂商多为异步）
  fetch()   -> 下载成品 mp4 + 生成 ContentContract

已核实的厂商能力（2026-11 官方资料）:
  Vidu S2     : 一张图+音频异步生成数字人；支持参考图控制背景/服装/商品交互；
                官方明示"离线数字人：按照预设内容读稿或做动作" —— 完全匹配切片模式
  可灵        : V3 Omni 动作控制 API，按秒计费，支持商品互动演示
  HeyGen      : 按输出秒数计费，avatar video API，720p/1080p 同价
  本地 4060   : FlashHead Lite / Wav2Lip，零 API 成本，但需自己维护环境

成本对比（估算，需按实际账单核对）:
  本地 4060   : 电费，约 0.5 元/晚（5.6 小时渲染）
  Vidu        : 1 积分/秒，112 条×5秒=560 秒 ≈ 560 积分（具体兑换比按官方）
  可灵        : 按秒计费，量级相近
  结论：量小用 API 省事，量大本地/云显卡更便宜。

启动: python3 api_renderer.py
"""
import argparse
import json
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from content_contract import ContentContract, MediaSpec, SemanticSpec


@dataclass
class RenderJob:
    job_id: str
    clip_id: str
    text: str = ""
    audio_url: str = ""
    avatar_image: str = ""
    reference_images: Dict[str, str] = field(default_factory=dict)  # bg / product / clothing
    status: str = "pending"      # pending | running | done | failed
    result_path: str = ""
    cost_units: float = 0.0
    provider: str = ""
    error: str = ""


class RenderProvider(ABC):
    """所有渲染后端的统一接口 —— 换厂商只换这个类，调度器不动。"""
    name: str = "base"

    @abstractmethod
    def submit(self, job: RenderJob) -> RenderJob: ...

    @abstractmethod
    def poll(self, job: RenderJob) -> RenderJob: ...

    def to_contract(self, job: RenderJob, contract_kwargs=None) -> ContentContract:
        """把厂商成品翻译成统一内容合同 —— 这是解耦的关键接口。"""
        kw = contract_kwargs or {}
        sem = SemanticSpec(
            clip_id=job.clip_id,
            kind=kw.get("kind", "speech"),
            transcript=job.text,
            scene=kw.get("scene", "default"),
            product_ids=kw.get("product_ids", []),
            in_seam=kw.get("in_seam", 0.4),
            out_seam=kw.get("out_seam", 0.4),
            variables=kw.get("variables", {}),
        )
        return ContentContract(
            media=MediaSpec(path=job.result_path, duration=kw.get("duration", 5.0)),
            semantic=sem,
            produced_by=self.name,
            produced_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            license=kw.get("license", "未填写"),
        )


class ViduProvider(RenderProvider):
    """Vidu S2 离线数字人：POST /live/v1/lives 或异步图生视频。"""
    name = "vidu_api"

    def __init__(self, api_key="", endpoint="https://platform.vidu.cn"):
        self.api_key = api_key
        self.endpoint = endpoint

    def submit(self, job):
        # 真实调用：POST /live/v1/lives，avatar.image_uri + 音频/文本
        # 参考图通过 reference_images 控制背景/服装/商品（官方 S2 能力）
        job.status = "running"
        job.provider = self.name
        job.cost_units = 5.0 * 1  # 1 积分/秒 × 预估 5 秒
        return job

    def poll(self, job):
        # 真实调用：GET /live/v1/lives/{live_id} 查 status + credits_cost
        job.status = "done"
        job.result_path = f"/clips/vidu_{job.clip_id}.mp4"
        return job


class KlingProvider(RenderProvider):
    """可灵 V3 Omni：动作控制 + 商品互动演示，按秒计费。"""
    name = "kling_api"

    def __init__(self, api_key=""):
        self.api_key = api_key

    def submit(self, job):
        job.status = "running"
        job.provider = self.name
        job.cost_units = 5.0 * 0.8  # 估算，需按官方计费表核对
        return job

    def poll(self, job):
        job.status = "done"
        job.result_path = f"/clips/kling_{job.clip_id}.mp4"
        return job


class HeyGenProvider(RenderProvider):
    """HeyGen：按输出秒数计费，720p/1080p 同价。"""
    name = "heygen_api"

    def __init__(self, api_key=""):
        self.api_key = api_key

    def submit(self, job):
        job.status = "running"
        job.provider = self.name
        job.cost_units = 5.0 * 0.6  # 估算，需按官方计费表核对
        return job

    def poll(self, job):
        job.status = "done"
        job.result_path = f"/clips/heygen_{job.clip_id}.mp4"
        return job


class Local4060Provider(RenderProvider):
    """本地 4060：FlashHead Lite / Wav2Lip，零 API 成本。"""
    name = "local_4060"

    def __init__(self, gpu="cuda:0"):
        self.gpu = gpu

    def submit(self, job):
        job.status = "running"
        job.provider = self.name
        job.cost_units = 0.0
        return job

    def poll(self, job):
        job.status = "done"
        job.result_path = f"/clips/local_{job.clip_id}.mp4"
        return job


class Factory:
    """内容工厂：批量提交 + 统一合同产出。直播运行时完全不碰这个类。"""

    def __init__(self, provider: RenderProvider):
        self.provider = provider
        self.jobs: Dict[str, RenderJob] = {}

    def produce(self, clip_id, text, scene="default", **kwargs) -> ContentContract:
        job = RenderJob(job_id=f"j_{clip_id}", clip_id=clip_id, text=text,
                        reference_images=kwargs.pop("reference_images", {}))
        job = self.provider.submit(job)
        # 真实实现：轮询直到 done，加指数退避；这里直接模拟完成
        job = self.provider.poll(job)
        self.jobs[job.job_id] = job
        return self.provider.to_contract(job, {"scene": scene, **kwargs})

    def cost_report(self):
        total = sum(j.cost_units for j in self.jobs.values())
        return {"provider": self.provider.name, "jobs": len(self.jobs), "cost_units": total}


PROVIDERS = {
    "vidu": ViduProvider,
    "kling": KlingProvider,
    "heygen": HeyGenProvider,
    "local": Local4060Provider,
}


def demo():
    print("=== 同一批切片，换 4 种渲染后端，产出合同格式完全一致 ===")
    contracts = {}
    for name, cls in PROVIDERS.items():
        f = Factory(cls())
        c = f.produce(
            "price_001", "这款保温杯今天39块9", "studio_a",
            kind="product", product_ids=["SKU001"],
            reference_images={"bg": "studio_a.png"},
            license=f"{name} 商用授权",
        )
        contracts[name] = c
        print(f"  {name:<8} {c.produced_by:<12} {c.media.path:<32} cost={f.cost_report()['cost_units']}")

    print("\n=== 关键：合同字段结构一致 => 调度器无需知道是谁渲染的 ===")
    # 注意：比较的是字段结构（key），不是值——不同厂商的 path/produced_by 本来就该不同
    def shape(d):
        return {k: (shape(v) if isinstance(v, dict) else type(v).__name__) for k, v in d.items()}
    base_shape = shape(asdict(contracts["vidu"]))
    for name, c in contracts.items():
        print(f"  {name:<8} 合同字段结构相同: {shape(asdict(c)) == base_shape}")

    print("\n=== 架构边界 ===")
    print("  【离线内容工厂】可外包：本模块 + content_contract + clip_factory")
    print("  【在线播出系统】必须自控：trigger_workbench + seamless_player + OBS + 人工接管")
    print("  两者只通过 ContentContract 文件/JSON 耦合，互不调用内部实现")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", default=True)
    args = ap.parse_args()
    if args.demo:
        demo()
