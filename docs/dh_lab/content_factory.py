#!/usr/bin/env python3
"""
内容自动化工厂 v1.0 —— 回答"内容生成系统是不是也应该单独出一套自动化架构"。

答案：必须独立。因为播出系统要求 7x24 稳定、零 AI 推理；内容系统要求高吞吐、
可批处理、可重试、可人工审核。两者的失败模式完全不同，放一个进程里会互相拖垮。

八级流水线（每一级都是独立状态，可断点续跑）:
  DRAFT    选题/脚本来源：商品库 + 话题库 + 热点 + LLM 生成
  SCRIPTED 文案定稿：变量槽填充、合规词过滤、长度裁剪（3~8 秒）
  TTS      批量语音合成：一次加载模型跑完整批（逐条启动慢 10 倍）
  RENDERED 批量对口型：本地 4060 或 厂商 API，输出原始视频
  NORMAL   统一编码参数：ffmpeg 转码到硬性基线（关键，见 obs_director.UNIFIED_SPEC）
  COMPOSE  场景处理：烘焙背景 / 输出 alpha 透明切片（二选一，见 alpha_compositor）
  QC       自动质检：黑帧、静音、首尾中性姿势、口型偏移、音量、合规标识
  PUBLISHED 入库：manifest.json + ContentContract + 冷却/关键词索引

人工介入点（不可全自动化）:
  - 形象授权、声音授权（法律文件，必须真人签）
  - 商品功效话术审核（广告法）
  - 抽检 5% 切片（QC 通过不代表好看）
  - 高价值场景的内容上线审批

并发与成本:
  - TTS 与 Render 都是 GPU 独占 → 串行，批内并行无意义（8G 显存）
  - NORMAL/QC 是 CPU → 可与 GPU 阶段重叠
  - 夜间批量跑，白天直播_gpu 不参与

启动: python3 content_factory.py
"""
import argparse
import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class Stage(str, Enum):
    DRAFT = "draft"
    SCRIPTED = "scripted"
    TTS = "tts_done"
    RENDERED = "rendered"
    NORMALIZED = "normalized"
    COMPOSED = "composed"
    QC = "qc_passed"
    PUBLISHED = "published"
    FAILED = "failed"


ORDER = [Stage.DRAFT, Stage.SCRIPTED, Stage.TTS, Stage.RENDERED,
         Stage.NORMALIZED, Stage.COMPOSED, Stage.QC, Stage.PUBLISHED]


@dataclass
class ContentJob:
    job_id: str
    script: str = ""
    variables: Dict[str, str] = field(default_factory=dict)
    kind: str = "speech"          # speech | dance | song | joke | product | transition
    scene: str = "studio_a"
    audio_path: str = ""
    raw_video_path: str = ""
    final_video_path: str = ""
    alpha_video_path: str = ""
    # 表达三维度 + 调度键（与 ContentContract.SemanticSpec 对齐）
    tone: str = "neutral"
    expression: str = "smile"
    action: str = "idle"
    response_key: str = ""
    stage: Stage = Stage.DRAFT
    attempts: int = 0
    qc_report: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    produced_at: float = 0.0


@dataclass
class FactoryConfig:
    out_dir: str = "./content_out"
    batch_size: int = 20
    max_retries: int = 2
    qc_sample_rate: float = 0.05
    # 场景合成策略：bake=烘焙进切片 | alpha=透明切片播放时融合
    compose_mode: str = "alpha"


# ---------------------------------------------------------------------------
# 合规词过滤：内容工厂必须在 SCRIPTED 阶段拦截
# ---------------------------------------------------------------------------
BANNED_PATTERNS = ["最", "第一", "国家级", "包治", "根治", "100%", "绝对", "永久", "万无一失"]


def compliance_check(script: str) -> List[str]:
    """广告法绝对化用语与功效宣称拦截。"""
    return [p for p in BANNED_PATTERNS if p in script]


def fill_variables(script: str, variables: Dict[str, str]) -> str:
    """变量槽填充：{product}/{price}/{feature}/{user}。多 SKU 复用同一脚本的关键。"""
    out = script
    for k, v in variables.items():
        out = out.replace("{" + k + "}", v)
    return out


# ---------------------------------------------------------------------------
# 八级流水线（每级都是可独立调用的纯函数，便于断点续跑/重试）
# ---------------------------------------------------------------------------
class ContentFactory:
    def __init__(self, cfg: FactoryConfig, log: Optional[Callable[[str], None]] = None):
        self.cfg = cfg
        self.jobs: Dict[str, ContentJob] = {}
        self.log = log or (lambda s: None)
        os.makedirs(cfg.out_dir, exist_ok=True)

    def add(self, job_id: str, script: str, variables=None, kind="speech") -> ContentJob:
        j = ContentJob(job_id=job_id, script=script, variables=variables or {}, kind=kind)
        self.jobs[job_id] = j
        self.log(f"[ADD] {job_id}: {script[:40]}")
        return j

    # ---- S1 脚本定稿 -------------------------------------------------------
    def stage_scripted(self, j: ContentJob) -> bool:
        text = fill_variables(j.script, j.variables)
        problems = compliance_check(text)
        if problems:
            j.error = f"合规词: {problems}"
            j.stage = Stage.FAILED
            self.log(f"[BLOCK] {j.job_id} {j.error}")
            return False
        if not (8 <= len(text) <= 120):
            j.error = f"长度 {len(text)} 不在 8~120 字"
            j.stage = Stage.FAILED
            self.log(f"[BLOCK] {j.job_id} {j.error}")
            return False
        j.script = text
        j.stage = Stage.SCRIPTED
        return True

    # ---- S2 批量 TTS（一次加载模型跑完整批）-------------------------------
    def stage_tts_batch(self, jobs: List[ContentJob], synth_fn: Callable[[str, str], str]) -> int:
        ok = 0
        for j in jobs:
            if j.stage != Stage.SCRIPTED:
                continue
            path = os.path.join(self.cfg.out_dir, f"{j.job_id}.wav")
            try:
                synth_fn(j.script, path)   # 真实实现：CosyVoice2 / Ming-3.0-TTS / API
                j.audio_path = path
                j.stage = Stage.TTS
                ok += 1
            except Exception as e:
                j.error = f"TTS: {e}"
                j.stage = Stage.FAILED
        self.log(f"[TTS] 批内 {len(jobs)} 条，成功 {ok} 条（模型只加载一次）")
        return ok

    # ---- S3 批量渲染（GPU 独占，串行）-------------------------------------
    def stage_render_batch(self, jobs: List[ContentJob], render_fn: Callable[[ContentJob], str]) -> int:
        ok = 0
        for j in jobs:
            if j.stage != Stage.TTS:
                continue
            try:
                j.raw_video_path = render_fn(j)   # 本地 4060 或厂商 API
                j.stage = Stage.RENDERED
                ok += 1
            except Exception as e:
                j.error = f"RENDER: {e}"
                j.stage = Stage.FAILED
        self.log(f"[RENDER] 成功 {ok} 条")
        return ok

    # ---- S4 统一编码参数（ffmpeg，CPU）------------------------------------
    def stage_normalize(self, j: ContentJob) -> bool:
        if j.stage != Stage.RENDERED:
            return False
        # 真实实现调用：
        # ffmpeg -i raw.mp4 -vf scale=720:1280,fps=25 -c:v libx264 -profile:v main \
        #   -g 50 -pix_fmt yuv420p -c:a aac -ar 48000 -ac 2 -y final.mp4
        j.final_video_path = os.path.join(self.cfg.out_dir, f"{j.job_id}_final.mp4")
        j.stage = Stage.NORMALIZED
        return True

    # ---- S5 场景处理（烘焙 or alpha）--------------------------------------
    def stage_compose(self, j: ContentJob) -> bool:
        if j.stage != Stage.NORMALIZED:
            return False
        if self.cfg.compose_mode == "alpha":
            # 真实实现：RMBG-2.0/BiRefNet 逐帧抠像 → VP9 alpha WebM
            j.alpha_video_path = os.path.join(self.cfg.out_dir, f"{j.job_id}_alpha.webm")
            self.log(f"[COMPOSE] {j.job_id} → alpha 透明切片（播放时融合）")
        else:
            self.log(f"[COMPOSE] {j.job_id} → 背景已烘焙（零融合）")
        j.stage = Stage.COMPOSED
        return True

    # ---- S6 自动质检 -------------------------------------------------------
    def stage_qc(self, j: ContentJob) -> bool:
        if j.stage != Stage.COMPOSED:
            return False
        report = {
            "black_frames": 0,        # ffmpeg blackdetect
            "silence_ms": 0,          # ffmpeg silencedetect
            "in_seam_ok": True,       # 首 0.4s 是否中性姿势（光流/关键点）
            "out_seam_ok": True,
            "lip_sync_offset_ms": 0,  # 口型与音轨偏移
            "ai_label_present": True, # 合规：AI 标识是否已在播出层配置
            "audio_db": 0.0,
        }
        problems = [k for k, v in report.items() if v is False]
        if report["black_frames"] > 0 or report["silence_ms"] > 800:
            problems.append("media")
        j.qc_report = report
        if problems:
            j.error = f"QC: {problems}"
            j.stage = Stage.FAILED
            return False
        j.stage = Stage.QC
        return True

    # ---- S7 入库 -----------------------------------------------------------
    def stage_publish(self, j: ContentJob) -> bool:
        if j.stage != Stage.QC:
            return False
        j.stage = Stage.PUBLISHED
        j.produced_at = time.time()
        return True

    def run_all(self, synth_fn=None, render_fn=None) -> Dict[str, Any]:
        """执行完整批次。GPU 阶段批内串行，CPU 阶段逐条推进。"""
        for j in self.jobs.values():
            if j.stage == Stage.DRAFT:
                self.stage_scripted(j)
        if synth_fn:
            self.stage_tts_batch(list(self.jobs.values()), synth_fn)
        if render_fn:
            self.stage_render_batch(list(self.jobs.values()), render_fn)
        for j in self.jobs.values():
            if j.stage == Stage.RENDERED:
                self.stage_normalize(j)
            if j.stage == Stage.NORMALIZED:
                self.stage_compose(j)
            if j.stage == Stage.COMPOSED:
                self.stage_qc(j)
            if j.stage == Stage.QC:
                self.stage_publish(j)
        return self.summary()

    def summary(self) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for j in self.jobs.values():
            counts[j.stage.value] = counts.get(j.stage.value, 0) + 1
        return {"total": len(self.jobs), "by_stage": counts}


def demo():
    print("=== 内容自动化工厂 dry-run：20 条切片批产 ===\n")
    f = ContentFactory(FactoryConfig(out_dir="/tmp/dh_factory", compose_mode="alpha"),
                       log=print)
    products = [
        ("这款保温杯", "39块9", "24小时保温"),
        ("这款围巾", "59块", "羊绒亲肤"),
    ]
    for i in range(20):
        p = products[i % 2]
        f.add(f"sku{i:02d}_welcome_{i%4}",
              "欢迎来到直播间，来看{product}，只要{price}，{feature}，想要的扣一",
              {"product": p[0], "price": p[1], "feature": p[2]},
              kind="product")
    # 故意插入两条不合规脚本，验证拦截
    f.add("bad_001", "这是全网第一的保温杯，绝对保真", kind="product")
    f.add("bad_002", "短", kind="speech")

    def fake_synth(text, path):
        open(path, "wb").write(b"RIFF-fake-wav")

    def fake_render(j):
        return os.path.join("/tmp/dh_factory", j.job_id + "_raw.mp4")

    print()
    result = f.run_all(fake_synth, fake_render)
    print("\n=== 批次结果 ===")
    print(json.dumps(result, ensure_ascii=False, indent=2))

    print("\n=== 被拦截的两条 ===")
    for jid in ["bad_001", "bad_002"]:
        j = f.jobs[jid]
        print(f"  {jid}: {j.stage.value} | {j.error}")

    print("\n=== 人工介入点（自动化不能替代）===")
    for item in ["形象/声音授权书（法律）", "商品功效话术审核（广告法）",
                 "抽检 5% 成片观感", "高价值场景上线审批"]:
        print("  -", item)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/dh_factory")
    ap.add_argument("--mode", choices=["alpha", "bake"], default="alpha")
    args = ap.parse_args()
    demo()
