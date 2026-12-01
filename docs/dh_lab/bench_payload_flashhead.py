#!/usr/bin/env python3
"""
FlashHead Lite 压测载荷模板 —— 在 Windows 4060 机器上运行。

重要: 这是【测量脚手架】，不是可直接跑的推理脚本。
SoulX-FlashHead 的官方入口是仓库根目录的:
    bash inference_script_single_gpu_lite.sh
Windows 下需要先把它里面的 python 命令逐条拆出来执行（见 README 中的
"FlashHead Windows 适配"一节），或者用 WSL2 + CUDA 跑 .sh。

你要改的地方只有一处: run_one_step() 函数体内的模型调用。
其余计时 / 显存 / 帧率统计已经写好。

指标定义:
  first_frame_ms : 冷启动后第一段视频出首帧的耗时（含模型加载则另记 load_ms）
  step_ms        : 每生成一段（默认 N 帧）的墙钟时间
  fps            : 生成帧数 / 生成耗时，>=25 才算准实时
  peak_vram_mb   : torch.cuda.max_memory_allocated，外部 bench_gpu.py 会再采一次 nvidia-smi
"""
import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import torch


def load_model(args):
    """在这里加载 FlashHead Lite 一次，返回可复用的 pipeline 对象。"""
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    # ---------------------------------------------------------------
    # TODO: 按官方 inference_script_single_gpu_lite.sh 的实际内容替换下面 3 行。
    # 常见形态（需按仓库实际 API 调整）:
    #   from pipeline import FlashHeadPipeline
    #   pipe = FlashHeadPipeline.from_pretrained(args.model_dir, variant="lite")
    #   pipe = pipe.to("cuda", torch_dtype=torch.bfloat16)
    # ---------------------------------------------------------------
    pipe = None
    load_ms = (time.perf_counter() - t0) * 1000
    return pipe, load_ms


def run_one_step(pipe, args, step_idx):
    """生成一段帧数 = args.frames 的视频；返回实际耗时秒。"""
    t0 = time.perf_counter()
    # ---------------------------------------------------------------
    # TODO: 替换为真实的单步推理调用，例如:
    #   video = pipe(
    #       source_image=args.image,
    #       audio=args.audio,
    #       num_frames=args.frames,
    #       height=args.height,
    #       width=args.width,
    #   )
    # 务必让输出计算完成（.cpu() 或 torch.cuda.synchronize()），否则计时虚低。
    # ---------------------------------------------------------------
    if pipe is None:
        # 占位：模拟 512x512 一帧的计算量，仅用于验证脚手架本身。
        x = torch.randn(1, 3, args.height, args.width, device="cuda", dtype=torch.float16)
        for _ in range(8):
            x = torch.nn.functional.conv2d(
                x, torch.randn(8, 3, 3, 3, device="cuda", dtype=torch.float16), padding=1
            )
        del x
    torch.cuda.synchronize()
    return time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", default="./models/SoulX-FlashHead-1_3B")
    ap.add_argument("--image", default="assets/portrait.png")
    ap.add_argument("--audio", default="assets/sample.wav")
    ap.add_argument("--height", type=int, default=512)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--frames", type=int, default=128, help="每段生成的帧数")
    ap.add_argument("--steps", type=int, default=20, help="重复生成段数")
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--out", default="bench_out/flashhead_payload.json")
    args = ap.parse_args()

    assert torch.cuda.is_available(), "未检测到 CUDA，压测无意义"
    torch.cuda.reset_peak_memory_stats()
    pipe, load_ms = load_model(args)

    warm_steps = []
    for i in range(args.warmup):
        warm_steps.append(run_one_step(pipe, args, i))
    torch.cuda.synchronize()

    step_secs = []
    for i in range(args.steps):
        step_secs.append(run_one_step(pipe, args, i + args.warmup))

    step_secs_sorted = sorted(step_secs)
    total_frames = args.frames * args.steps
    total_sec = sum(step_secs)
    result = {
        "timestamp": datetime.now().isoformat(),
        "variant": "flashhead_lite",
        "resolution": [args.height, args.width],
        "frames_per_step": args.frames,
        "steps": args.steps,
        "load_ms": round(load_ms, 1),
        "first_warm_step_ms": round(warm_steps[0] * 1000, 1) if warm_steps else None,
        "avg_step_ms": round(total_sec / args.steps * 1000, 1),
        "p50_step_ms": round(step_secs_sorted[len(step_secs) // 2] * 1000, 1),
        "p95_step_ms": round(step_secs_sorted[int(len(step_secs) * 0.95)] * 1000, 1),
        "fps": round(total_frames / total_sec, 2),
        "peak_vram_mb": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
        "note": "run_one_step 为占位实现时，fps/显存数据不代表真实 FlashHead 性能",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
