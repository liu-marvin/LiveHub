"""唯一的规范化入口：仅生成 ffmpeg 参数（不启动子进程）。

真正的 ffmpeg 执行位于 content_factory/providers/_ffmpeg.py，从而让
shared_core 不含 subprocess / fastapi / APScheduler 导入（static guard 1）。
"""
from __future__ import annotations

from .unified_spec import Spec


class SpecError(ValueError):
    pass


def normalize_params(spec: Spec, src: str, dst: str) -> list[str]:
    """为单个片段生成确定性的 ffmpeg argv，整条链路中完全一致。"""
    if spec.fps < 24:
        raise SpecError("fps must be >= 24")
    if spec.audio_hz <= 0 or not spec.loudnorm:
        raise SpecError("audio baseline incomplete")
    argv: list[str] = [
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", src,
        "-c:v", spec.video_codec,
        "-pix_fmt", spec.pix_fmt,
        "-r", str(spec.fps),
        "-s", f"{spec.width}x{spec.height}",
        *spec.extra_video_args,
        "-af", f"loudnorm={spec.loudnorm}",
        "-c:a", spec.audio_codec,
        "-ar", str(spec.audio_hz),
        *spec.extra_audio_args,
    ]
    if spec.audio_codec == "aac":
        argv += ["-b:a", spec.audio_bitrate]
    argv += ["-shortest", dst]
    return argv


def lavfi_params(spec: Spec, dst: str, duration_s: int | None = None,
                 frequency: int = 440) -> list[str]:
    """中性的 lavfi 源：生成真实编码字节，不依赖外部模型后端。"""
    dur = duration_s if duration_s is not None else spec.clip_duration_s
    return [
        "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={spec.width}x{spec.height}:rate={spec.fps}:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={dur}",
        "-c:v", spec.video_codec,
        "-pix_fmt", spec.pix_fmt,
        "-r", str(spec.fps),
        *spec.extra_video_args,
        "-af", f"loudnorm={spec.loudnorm}",
        "-c:a", spec.audio_codec,
        "-ar", str(spec.audio_hz),
        *spec.extra_audio_args,
        "-shortest", dst,
    ]
