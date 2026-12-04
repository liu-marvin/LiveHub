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

# EBU R128 loudnorm 标准：-16 LUFS 集成响度，用于统一所有切片音量
# 双通道模式：先分析再标准化（两遍），或使用 linear 模式单遍
# 双遍模式：第一遍分析生成 JSON 参数，第二遍应用参数 —— 生产级精度
LOUDNORM_FILTER = (
    "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json"
)
LOUDNORM_FILTER_LINEAR = (
    "loudnorm=I=-16:TP=-1.5:LRA=11:linear=true:print_format=json"
)


def loudnorm_filter(two_pass: bool = True) -> str:
    """返回 loudnorm 滤镜字符串。

    Args:
        two_pass: 是否使用双遍模式（先分析再标准化）。默认 True（生产级精度）。

    Returns:
        ffmpeg 可用的滤镜字符串。
    """
    return LOUDNORM_FILTER if two_pass else LOUDNORM_FILTER_LINEAR


def loudnorm_two_pass_first(input_path: str | Path) -> list[str]:
    """返回 loudnorm 双遍第一遍（分析）的 ffmpeg 参数。

    运行后会输出 JSON 格式的测量参数，需传给第二遍。
    """
    return [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(input_path),
        "-af", LOUDNORM_FILTER, "-f", "null", "-"
    ]


def loudnorm_two_pass_second(input_path: str | Path, output_path: str | Path,
                             measured_json: dict, **encode_kwargs) -> list[str]:
    """返回 loudnorm 双遍第二遍（应用）的 ffmpeg 参数。

    Args:
        input_path: 输入文件
        output_path: 输出文件
        measured_json: 第一遍输出的 JSON 测量参数
        **encode_kwargs: 其他编码参数（如 -c:v, -c:a 等）
    """
    # 从第一遍提取测量参数
    measured = measured_json.get("measured", {})
    input_i = measured.get("input_i", "-16")
    input_tp = measured.get("input_tp", "-1.5")
    input_lra = measured.get("input_lra", "11")
    input_thresh = measured.get("input_thresh", "-26.8")
    offset = measured.get("target_offset", "0")

    # 构建第二遍滤镜：使用 measured 参数进行精确标准化
    filter_str = (
        f"loudnorm=I=-16:TP=-1.5:LRA=11:"
        f"measured_I={input_i}:measured_TP={input_tp}:measured_LRA={input_lra}:"
        f"measured_thresh={input_thresh}:offset={offset}:linear=true:print_format=summary"
    )

    argv = [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(input_path),
            "-af", filter_str]
    argv.extend([f"-{k}", v] for k, v in encode_kwargs.items())
    argv.append(str(output_path))
    # 扁平化
    flat_argv = [argv[0]]
    for item in argv[1:]:
        if isinstance(item, list):
            flat_argv.extend(item)
        else:
            flat_argv.append(item)
    return flat_argv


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
