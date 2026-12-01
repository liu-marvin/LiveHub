#!/usr/bin/env python3
"""
Ming-3.0-TTS Q8 压测载荷模板 —— 在 Windows 4060 机器上运行。

同 bench_payload_flashhead.py：这是测量脚手架，需要你在 synthesize() 中
接入真实的 Ming TTS Q8 推理调用（GGUF Q8 / llama.cpp 后端）。

关键指标:
  RTF (Real-Time Factor) = 合成耗时 / 生成音频时长
  RTF < 1.0 才快于实时；< 0.3 才有余量给数字人渲染
  first_audio_ms : 从文本输入到首段音频可播放的延迟（流式场景下最关键）
  peak_vram_mb   : torch / llama.cpp 进程显存峰值
"""
import argparse
import json
import time
import wave
from datetime import datetime
from pathlib import Path

import torch


def load_model(args):
    t0 = time.perf_counter()
    torch.cuda.reset_peak_memory_stats()
    # ---------------------------------------------------------------
    # TODO: 替换为真实加载，例如 GGUF Q8 via llama.cpp / exllamav2:
    #   from llama_cpp import Llama
    #   model = Llama(model_path=args.gguf, n_gpu_layers=-1, ...)
    # 或 torch 版:
    #   from models import MingTTS
    #   model = MingTTS.from_pretrained(args.model_dir).cuda().eval()
    # ---------------------------------------------------------------
    model = None
    return model, (time.perf_counter() - t0) * 1000


def wav_duration(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def synthesize(model, args, text, out_path):
    """返回 (合成耗时秒, 首音频延迟毫秒)"""
    t0 = time.perf_counter()
    first_audio_ms = None
    # ---------------------------------------------------------------
    # TODO: 真实推理 + 写 wav；若支持流式，在首个 audio chunk 到达时记录:
    #   if first_audio_ms is None:
    #       first_audio_ms = (time.perf_counter() - t0) * 1000
    # ---------------------------------------------------------------
    if model is None:
        # 占位：生成 3 秒静音 wav，用于验证脚手架本身
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x00" * 24000 * 3)
        time.sleep(0.05)
        first_audio_ms = 50.0
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    return time.perf_counter() - t0, first_audio_ms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gguf", default="models/Ming-3.0-TTS-0.5B-Q8.gguf")
    ap.add_argument("--model-dir", default="models/Ming-3.0-tts")
    ap.add_argument("--text", default="欢迎来到直播间，今天给大家介绍一款非常实用的好物。")
    ap.add_argument("--repeat", type=int, default=20)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--out", default="bench_out/mingtts_q8_payload.json")
    args = ap.parse_args()

    model, load_ms = load_model(args)
    tmp = Path("bench_out/_tmp.wav")
    tmp.parent.mkdir(parents=True, exist_ok=True)

    for _ in range(args.warmup):
        synthesize(model, args, args.text, tmp)

    elapsed = []
    first_ms = []
    audio_secs = []
    for _ in range(args.repeat):
        sec, fms = synthesize(model, args, args.text, tmp)
        elapsed.append(sec)
        first_ms.append(fms)
        audio_secs.append(wav_duration(tmp))
        tmp.unlink(missing_ok=True)

    total_audio = sum(audio_secs)
    total_elapsed = sum(elapsed)
    result = {
        "timestamp": datetime.now().isoformat(),
        "variant": "ming_tts_q8",
        "repeat": args.repeat,
        "load_ms": round(load_ms, 1),
        "avg_synth_ms": round(total_elapsed / args.repeat * 1000, 1),
        "avg_audio_sec": round(total_audio / args.repeat, 2),
        "rtf": round(total_elapsed / total_audio, 3) if total_audio else None,
        "avg_first_audio_ms": round(
            sum(x for x in first_ms if x) / max(1, len([x for x in first_ms if x])), 1
        ),
        "peak_vram_mb": (
            round(torch.cuda.max_memory_allocated() / 1024**2, 1)
            if torch.cuda.is_available()
            else None
        ),
        "note": "synthesize 为占位实现时，RTF/显存不代表真实 Ming TTS Q8 性能",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
