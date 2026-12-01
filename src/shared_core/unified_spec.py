"""UNIFIED_SPEC v2：编码基线、两个 profile、隐式标签字段。

媒体参数的唯一事实来源。纯常量 + 配置加载器；
除读取 JSON 子集的 YAML 配置文件外没有 IO。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

SPEC_VERSION = "2.0.0"
DEFAULT_PROFILE = "bake"
VALID_PROFILES = ("bake", "alpha")

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CONFIG = _ROOT / "config" / "unified_spec.yaml"


@dataclass(frozen=True)
class Spec:
    schema_version: str
    profile: str
    fps: int
    audio_hz: int
    audio_bitrate: str
    loudnorm: str
    seam_ms_min: int
    clip_duration_s: int
    width: int
    height: int
    container: str
    video_codec: str
    pix_fmt: str
    audio_codec: str
    extra_video_args: tuple[str, ...]
    extra_audio_args: tuple[str, ...]
    implicit_label_fields: tuple[str, ...]
    appendix_e_fields: tuple[str, ...]


def load_spec_config(path: str | Path | None = None) -> dict:
    """config/*.yaml 使用 YAML 1.2 的 JSON 子集（D-12）：无需 PyYAML。"""
    with open(path or _DEFAULT_CONFIG, encoding="utf-8") as fh:
        return json.load(fh)


def get_spec(profile: str = DEFAULT_PROFILE, path: str | Path | None = None) -> Spec:
    if profile not in VALID_PROFILES:
        raise ValueError(f"unknown spec_profile: {profile!r}; valid={VALID_PROFILES}")
    cfg = load_spec_config(path)
    p = cfg["profiles"][profile]
    res = cfg["resolution"]
    return Spec(
        schema_version=str(cfg["schema_version"]),
        profile=profile,
        fps=int(cfg["fps"]),
        audio_hz=int(cfg["audio_hz"]),
        audio_bitrate=str(cfg["audio_bitrate"]),
        loudnorm=str(cfg["loudnorm"]),
        seam_ms_min=int(cfg["seam_ms_min"]),
        clip_duration_s=int(cfg["clip_duration_s"]),
        width=int(res["width"]),
        height=int(res["height"]),
        container=str(p["container"]),
        video_codec=str(p["video_codec"]),
        pix_fmt=str(p["pix_fmt"]),
        audio_codec=str(p["audio_codec"]),
        extra_video_args=tuple(p.get("extra_video_args", [])),
        extra_audio_args=tuple(p.get("extra_audio_args", [])),
        implicit_label_fields=tuple(cfg["implicit_label_fields"]),
        appendix_e_fields=tuple(cfg["gb45438_appendix_e_fields"]),
    )


def legacy_profiles(path: str | Path | None = None) -> list[str]:
    return list(load_spec_config(path).get("legacy_profiles", []))


def appendix_e_fields(path: str | Path | None = None) -> tuple[str, ...]:
    return tuple(load_spec_config(path)["gb45438_appendix_e_fields"])
