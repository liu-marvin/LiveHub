#!/usr/bin/env python3
"""
离线切片工厂 —— 话术表 → 批量 TTS → 批量对口型 → 质检 → manifest.json。

在 Windows 4060 机器上运行（TTS 与渲染分时执行，避免显存叠加）。
在 Mac 上也可跑 TTS 部分（edge-tts 走云），但对口型必须在 Windows。

目录约定:
  clips/
  ├── scripts/scripts.csv        输入：id,text,category,priority,keywords,cooldown
  ├── audio/{id}.wav             TTS 输出
  ├── raw/{id}.mp4               数字人渲染输出
  ├── final/{id}.mp4             加字幕/贴片后的成品
  ├── qa/report.json             质检报告
  └── index/manifest.json        触发工作台读取的索引

用法:
  # 阶段 1：TTS（Windows 本地 Ming Q8，或 Mac 上 edge-tts）
  python clip_factory.py tts --scripts clips/scripts/scripts.csv --backend ming_q8
  # 阶段 2：对口型（Windows，逐条调用 FlashHead Lite）
  python clip_factory.py render --scripts clips/scripts/scripts.csv --render-cmd "python your_flashhead_infer.py --audio {audio} --out {out}"
  # 阶段 3：后处理 + 质检 + 索引
  python clip_factory.py finalize --scripts clips/scripts/scripts.csv
"""
import argparse
import csv
import hashlib
import json
import subprocess
import wave
from datetime import datetime
from pathlib import Path

REQUIRED = ["id", "text", "category", "priority", "keywords", "cooldown"]


def load_scripts(path):
    rows = list(csv.DictReader(Path(path).open(encoding="utf-8")))
    for r in rows:
        for k in REQUIRED:
            if k not in r:
                raise ValueError(f"{path} 缺少列: {k}")
        r["keywords"] = [x.strip() for x in r["keywords"].split("|") if x.strip()]
        r["priority"] = int(r["priority"])
        r["cooldown"] = float(r["cooldown"])
    return rows


def wav_duration(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def cmd_tts(args):
    rows = load_scripts(args.scripts)
    root = Path(args.root)
    (root / "audio").mkdir(parents=True, exist_ok=True)
    for r in rows:
        out = root / "audio" / f"{r['id']}.wav"
        if out.exists() and not args.force:
            print("skip", out)
            continue
        if args.backend == "edge_tts":
            # 云兜底，不在本地跑，音色授权风险低但需联网
            cmd = [
                "edge-tts", "--voice", args.voice, "--text", r["text"],
                "--write-media", str(out),
            ]
        elif args.backend == "ming_q8":
            # 替换为 Ming TTS Q8 的实际 CLI；{text} {out} 占位
            cmd = [
                "python", "ming_infer_q8.py",
                "--text", r["text"], "--out", str(out),
                "--gguf", args.gguf,
            ]
        else:
            raise ValueError(args.backend)
        print("→", r["id"], r["text"][:20])
        subprocess.run(cmd, check=True)
    print(f"TTS 完成 {len(rows)} 条")


def cmd_render(args):
    rows = load_scripts(args.scripts)
    root = Path(args.root)
    (root / "raw").mkdir(parents=True, exist_ok=True)
    for i, r in enumerate(rows):
        audio = root / "audio" / f"{r['id']}.wav"
        out = root / "raw" / f"{r['id']}.mp4"
        if not audio.exists():
            print("缺少音频，跳过:", audio)
            continue
        if out.exists() and not args.force:
            continue
        # 关键：单条命令模板，模型进程逐条启动。若要省加载时间，
        # 把 render-cmd 改成支持批量输入的脚本，一次加载模型跑完全部。
        cmd = args.render_cmd.format(
            audio=str(audio), out=str(out), image=args.image,
            id=r["id"], text=r["text"],
        )
        print(f"[{i+1}/{len(rows)}]", r["id"])
        subprocess.run(cmd, shell=True, check=True)
    print("渲染完成")


def cmd_finalize(args):
    rows = load_scripts(args.scripts)
    root = Path(args.root)
    (root / "final").mkdir(parents=True, exist_ok=True)
    (root / "qa").mkdir(parents=True, exist_ok=True)
    clips, qa = [], []
    for r in rows:
        raw = root / "raw" / f"{r['id']}.mp4"
        audio = root / "audio" / f"{r['id']}.wav"
        final = root / "final" / f"{r['id']}.mp4"
        if not raw.exists() or not audio.exists():
            qa.append({"id": r["id"], "status": "missing", "detail": str(raw)})
            continue
        dur = wav_duration(audio)
        # 后处理：统一 30fps / H.264 / AAC，混音响度标准化，烧录字幕可选
        vf = args.vf or "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"
        cmd = [
            "ffmpeg", "-y", "-i", str(raw), "-i", str(audio),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-r", "30", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            str(final),
        ]
        subprocess.run(cmd, capture_output=True, check=False)
        if not final.exists() or final.stat().st_size < 1024:
            qa.append({"id": r["id"], "status": "ffmpeg_failed", "detail": ""})
            continue
        # 质检：时长偏差 + 黑帧检测（用 blackdetect 滤镜）
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(final)],
            capture_output=True, text=True,
        )
        vdur = float(probe.stdout.strip() or 0)
        black = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", str(final),
             "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        has_black = "black_start:" in (black.stderr or "")
        status = "ok" if abs(vdur - dur) < 1.5 and not has_black else "review"
        qa.append({
            "id": r["id"], "status": status,
            "audio_sec": round(dur, 2), "video_sec": round(vdur, 2),
            "black_frames": has_black,
        })
        h = hashlib.md5(final.read_bytes()).hexdigest()[:12]
        clips.append({
            "id": r["id"], "path": str(final.resolve()),
            "duration": round(vdur, 2), "category": r["category"],
            "keywords": r["keywords"], "priority": r["priority"],
            "cooldown": r["cooldown"], "weight": float(r.get("weight", 1)),
            "enabled": status == "ok", "hash": h, "text": r["text"],
        })

    manifest = {
        "version": "1.0",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(clips),
        "clips": clips,
    }
    idx = root / "index"
    idx.mkdir(parents=True, exist_ok=True)
    # 原子写：避免工作台读到半截 JSON
    tmp = idx / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(idx / "manifest.json")
    (root / "qa" / "report.json").write_text(
        json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    bad = [q for q in qa if q["status"] != "ok"]
    print(f"完成 {len(clips)} 条，需人工复核 {len(bad)} 条")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="clips")
    sub = ap.add_subparsers(dest="stage", required=True)

    p = sub.add_parser("tts")
    p.add_argument("--scripts", default="clips/scripts/scripts.csv")
    p.add_argument("--backend", choices=["ming_q8", "edge_tts"], default="ming_q8")
    p.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    p.add_argument("--gguf", default="models/Ming-3.0-TTS-0.5B-Q8.gguf")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_tts)

    p = sub.add_parser("render")
    p.add_argument("--scripts", default="clips/scripts/scripts.csv")
    p.add_argument("--image", default="assets/portrait.png")
    p.add_argument("--render-cmd", required=True, help="含 {audio} {out} {id} 占位")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("finalize")
    p.add_argument("--scripts", default="clips/scripts/scripts.csv")
    p.add_argument("--vf", default="")
    p.set_defaults(func=cmd_finalize)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
