"""离线合成兼容性检查（纯逻辑，不调用 ffmpeg）。"""
from __future__ import annotations

from .provider_ports import MediaArtifact
from .unified_spec import Spec


class IncompatibleMedia(ValueError):
    pass


def check_seam(media: MediaArtifact | dict) -> bool:
    seam = media.seam_ms if isinstance(media, MediaArtifact) else int(media.get("seam_ms", 0))
    return seam >= 350


def check_compatible(a: MediaArtifact, b: MediaArtifact, spec: Spec) -> bool:
    """禁止跨 spec 拼接（legacy-v1-30fps 为只读）。"""
    if a.profile != b.profile or a.container != b.container:
        raise IncompatibleMedia("cross-spec concatenation forbidden")
    if a.profile != spec.profile:
        raise IncompatibleMedia("media profile does not match active spec")
    if a.fps != spec.fps or b.fps != spec.fps:
        raise IncompatibleMedia("fps mismatch")
    if not check_seam(a) or not check_seam(b):
        raise IncompatibleMedia("seam < 350ms")
    return True


def assert_media(media: MediaArtifact, spec: Spec) -> None:
    if media.fps < 24:
        raise IncompatibleMedia("fps < 24")
    if media.fps != spec.fps:
        raise IncompatibleMedia("fps != spec fps")
    if not check_seam(media):
        raise IncompatibleMedia("seam < 350ms")
    if len(media.sha256) != 64:
        raise IncompatibleMedia("media sha256 not a 64-char hex digest")
