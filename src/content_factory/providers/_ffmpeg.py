"""共享的 ffmpeg/ffprobe 进程辅助函数与文件哈希。

中立工具层：这里不存在 provider-mode 概念。真实渲染 provider
和感知图片的生成渲染器都使用这些辅助函数来运行真实的 ffmpeg
进程并对真实媒体字节做哈希。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(argv: list[str]) -> None:
    proc = subprocess.run([FFMPEG, *argv], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[:400]}")


def probe(path: str | Path) -> dict:
    out = subprocess.check_output([
        FFPROBE, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,r_frame_rate,nb_frames,duration,pix_fmt",
        "-show_entries", "format=duration", "-of", "json", str(path),
    ], text=True)
    return json.loads(out)


def fps(value: str) -> int:
    if "/" in value:
        a, b = value.split("/", 1)
        return int(round(float(a) / float(b)))
    return int(round(float(value)))
