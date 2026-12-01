"""原型：D1 媒体路径兼容（反向校准用，不是生产代码）。"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

MEDIA_KEYS = ("path", "file", "media_path", "url")


def _as_rel_path(media: object) -> str | None:
    if isinstance(media, str) and media:
        return media
    if isinstance(media, dict):
        for key in MEDIA_KEYS:
            value = media.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _unsafe(rel: str) -> bool:
    if rel.startswith("/") or rel.startswith("\\"):
        return True
    if len(rel) > 1 and rel[1] == ":":
        return True
    if "://" in rel:
        return True
    return ".." in PurePosixPath(rel).parts


def resolve_clip_path(
    bundles_dir: Path,
    active: dict[str, object] | None,
    clip_id: str,
) -> Path | None:
    """兼容 manifest media 字符串与 legacy dict，拒绝绝对路径/URL/目录穿越。"""
    if active is None:
        return None
    bundle_version = active.get("bundle_version")
    if not isinstance(bundle_version, str) or not bundle_version:
        return None
    clips = active.get("clips")
    if not isinstance(clips, dict):
        return None
    media = clips.get(clip_id)
    rel = _as_rel_path(media)
    if rel is None or _unsafe(rel):
        return None
    base_raw = bundles_dir / bundle_version
    base_resolved = base_raw.resolve()
    candidate_raw = base_raw / rel
    candidate_resolved = candidate_raw.resolve()
    if not candidate_resolved.is_relative_to(base_resolved):
        return None
    return candidate_raw if candidate_raw.is_file() else None
