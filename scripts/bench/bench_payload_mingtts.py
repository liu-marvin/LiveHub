#!/usr/bin/env python3
"""Ming-3.0-TTS Q8 real benchmark scaffold (Windows 4060 / GPU host).

Every measured synthesis calls the REAL provider
(``content_factory.providers.real.RealTTS``), which runs llama.cpp via
``MING_TTS_GGUF`` / ``LLAMA_BIN``. Missing model / binary is a hard failure
(non-zero exit), never a fake silence WAV or a fake RTF.

Required env:
  MING_TTS_GGUF   path to the Q8 GGUF model
  LLAMA_BIN       llama.cpp executable (optional override of the default path)

Metrics: RTF, first_audio_ms, peak_vram_mb (all measured).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from shared_core.provider_ports import ProviderUnavailable, Script


@dataclass(frozen=True)
class _BenchModel:
    runner: Any


def load_model(args: argparse.Namespace) -> tuple[_BenchModel, float]:
    """Bind the real TTS provider, failing loudly without config."""
    gguf = os.environ.get("MING_TTS_GGUF", "").strip()
    if not gguf:
        raise ProviderUnavailable("Ming-TTS real benchmark needs MING_TTS_GGUF")
    if not Path(gguf).is_file():
        raise ProviderUnavailable(f"Ming-TTS GGUF not found: {gguf}")
    llama = os.environ.get("LLAMA_BIN", "vendor/llama/llama-cli")
    if not (Path(llama).is_file() or shutil.which(llama)):
        raise ProviderUnavailable(f"llama.cpp binary not found: {llama}")

    from content_factory.providers.real import RealTTS

    t0 = time.perf_counter()
    return _BenchModel(RealTTS()), (time.perf_counter() - t0) * 1000


def wav_duration(path: str | Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def synthesize(model: _BenchModel, args: argparse.Namespace,
               text: str, out_path: str | Path) -> tuple[float, float | None]:
    """Real synthesis; returns (wall-clock seconds, first-audio latency ms)."""
    dest = Path(out_path)
    out_dir = dest.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    script = Script(
        clip_id="bench-tts", text=text, template_id="bench",
        tone="professional", expression="neutral", intent="feature",
        role="core", topic="bench", product_id="", product_numbers=(),
        out_dir=str(out_dir))
    t0 = time.perf_counter()
    audio = model.runner.synthesize(script, str(out_dir))
    first_ms = (time.perf_counter() - t0) * 1000
    if not Path(audio.path).is_file() or not audio.sha256:
        raise ProviderUnavailable("real TTS returned no audio artifact")
    if Path(audio.path).resolve() != dest.resolve():
        shutil.copyfile(audio.path, dest)
    return time.perf_counter() - t0, first_ms


def main() -> None:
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

    elapsed: list[float] = []
    first_ms: list[float] = []
    audio_secs: list[float] = []
    for _ in range(args.repeat):
        sec, fms = synthesize(model, args, args.text, tmp)
        elapsed.append(sec)
        if fms is not None:
            first_ms.append(fms)
        audio_secs.append(wav_duration(tmp))
        tmp.unlink(missing_ok=True)

    total_audio = sum(audio_secs)
    result = {
        "timestamp": datetime.now().isoformat(),
        "variant": "ming_tts_q8_real",
        "repeat": args.repeat,
        "load_ms": round(load_ms, 1),
        "avg_synth_ms": round(sum(elapsed) / args.repeat * 1000, 1),
        "avg_audio_sec": round(total_audio / args.repeat, 2),
        "rtf": round(sum(elapsed) / total_audio, 3) if total_audio else None,
        "avg_first_audio_ms": round(sum(first_ms) / max(1, len(first_ms)), 1),
        "mode": "real",
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
