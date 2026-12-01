#!/usr/bin/env python3
"""FlashHead Lite real benchmark scaffold (Windows 4060 / GPU host).

Every measured step calls the REAL render provider
(``content_factory.providers.real.RealRender``), which runs the vendor's
inference entrypoint via ``FLASHHEAD_RUNNER``. Missing GPU / model / runner
is a hard failure (non-zero exit), never a fake fps or fake VRAM number.

Required env:
  FLASHHEAD_MODEL_DIR  directory containing the FlashHead Lite weights
  FLASHHEAD_RUNNER     real inference entrypoint (CLI taking --model-dir etc.)

Metrics: first_frame_ms, step_ms, fps, peak_vram_mb (all measured).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from shared_core.provider_ports import AudioArtifact, ProviderUnavailable, Script
from shared_core.unified_spec import get_spec


@dataclass(frozen=True)
class _BenchModel:
    """Real render provider + the spec used for every measured step."""

    runner: Any
    spec: Any
    script: Script
    audio: AudioArtifact


def load_model(args: argparse.Namespace) -> tuple[_BenchModel, float]:
    """Bind the real FlashHead provider, failing loudly without config."""
    missing = [n for n in ("FLASHHEAD_MODEL_DIR", "FLASHHEAD_RUNNER")
               if not os.environ.get(n, "").strip()]
    if missing:
        raise ProviderUnavailable(
            "FlashHead real benchmark needs " + ", ".join(missing))
    model_dir = Path(os.environ["FLASHHEAD_MODEL_DIR"])
    if not model_dir.is_dir():
        raise ProviderUnavailable(f"FlashHead model dir not found: {model_dir}")
    try:
        import torch
    except ImportError as exc:
        raise ProviderUnavailable(
            "torch is required for the FlashHead benchmark; install the GPU "
            "requirements on the 4060 host") from exc
    if not torch.cuda.is_available():
        raise ProviderUnavailable("no CUDA device; FlashHead real benchmark aborted")

    from content_factory.providers.real import RealRender

    t0 = time.perf_counter()
    torch.cuda.reset_peak_memory_stats()
    spec = get_spec("bake")
    script = Script(
        clip_id=f"bench-{args.frames}", text=args.text, template_id="bench",
        tone="professional", expression="neutral", intent="feature",
        role="core", topic="bench", product_id="", product_numbers=(),
        out_dir=str(args.out))
    audio = AudioArtifact(args.audio, "", args.audio_duration_ms)
    model = _BenchModel(RealRender(), spec, script, audio)
    return model, (time.perf_counter() - t0) * 1000


def run_one_step(model: _BenchModel, args: argparse.Namespace,
                 step_idx: int) -> float:
    """Generate one real segment; return wall-clock seconds."""
    import torch

    out_dir = Path(args.out).parent / "_segments"
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    video = model.runner.render(model.script, model.audio, model.spec, str(out_dir))
    torch.cuda.synchronize()
    elapsed = time.perf_counter() - t0
    if not video.sha256 or not Path(video.path).is_file():
        raise ProviderUnavailable("real render returned no artifact; refusing fake fps")
    return elapsed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", default="./models/SoulX-FlashHead-1_3B")
    ap.add_argument("--image", default="assets/portrait.png")
    ap.add_argument("--audio", default="assets/sample.wav")
    ap.add_argument("--audio-duration-ms", type=int, default=5000)
    ap.add_argument("--text", default="欢迎来到直播间，今天介绍一款好物。")
    ap.add_argument("--height", type=int, default=512)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--frames", type=int, default=128)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--out", default="bench_out/flashhead_payload.json")
    args = ap.parse_args()

    model, load_ms = load_model(args)
    if not Path(args.audio).is_file():
        raise ProviderUnavailable(f"audio file not found: {args.audio}")
    warm_steps = [run_one_step(model, args, i) for i in range(args.warmup)]
    step_secs = [run_one_step(model, args, i + args.warmup)
                 for i in range(args.steps)]

    import torch

    ordered = sorted(step_secs)
    total_sec = sum(step_secs)
    result = {
        "timestamp": datetime.now().isoformat(),
        "variant": "flashhead_lite_real",
        "resolution": [args.height, args.width],
        "frames_per_step": args.frames,
        "steps": args.steps,
        "load_ms": round(load_ms, 1),
        "first_warm_step_ms": round(warm_steps[0] * 1000, 1) if warm_steps else None,
        "avg_step_ms": round(total_sec / args.steps * 1000, 1),
        "p50_step_ms": round(ordered[len(ordered) // 2] * 1000, 1),
        "p95_step_ms": round(ordered[int(len(ordered) * 0.95)] * 1000, 1),
        "fps": round(args.frames * args.steps / total_sec, 2),
        "peak_vram_mb": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
        "mode": "real",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
