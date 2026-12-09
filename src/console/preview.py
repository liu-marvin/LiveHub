"""Console 本地的真实媒体预览（已取代 D-B6 占位符）。

shell 直接从磁盘提供 ACTIVE bundle 的真实 mp4 文件，
以便 console 展示实际播放预览。这不是直播流，
不是 A/B 上游调用，也不声称反映真实设备的 UX 指标：
shell 读取的是播放侧使用的同一棵 ``bundles/`` 目录树。

浏览器 ``<video>`` 需要字节范围来支持拖动，因此 GET/HEAD 显式实现
HTTP Range（206 / 416）。安全：片段 id 只针对
ACTIVE bundle 的 ``manifest.json`` 解析；``media`` 中的
绝对路径、URL 和路径穿越都被拒绝，且解析后的文件必须留在该
bundle 目录内。``env`` / ``provider_mode`` 仍由服务端写入，
绝不从请求中读取。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator
from urllib import parse as urlparse

from fastapi.responses import JSONResponse, Response, StreamingResponse

from .envelope import envelope_ok, envelope_payload

_ROOT = Path(__file__).resolve().parents[2]
_PREVIEW_PATH = "/api/preview"
_LIST_SUFFIXES = frozenset({"", "clips", "index"})
_CLIP_ID_RE = re.compile(r"^[一-鿿A-Za-z0-9_.\-]{1,128}$")
_BUNDLE_VERSION_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_GENERAL_EVENT_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_AUDIO_SUFFIXES = (".mp3", ".wav", ".aac", ".m4a", ".ogg")
_ALLOWED_SUFFIXES = frozenset({".mp4", ".m4v", ".webm", *_AUDIO_SUFFIXES})
_MEDIA_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".aac": "audio/aac",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
}
_CHUNK = 64 * 1024

MEDIA_TYPE = "video/mp4"


def _media_type_for_path(path: Path) -> str:
    return _MEDIA_TYPES.get(path.suffix.lower(), MEDIA_TYPE)


class RangeError(ValueError):
    """格式错误或无法满足的单个字节范围。"""


def _bundles_root(policy: dict | None) -> Path:
    raw = Path(str((policy or {}).get("bundles_dir") or "bundles"))
    return raw if raw.is_absolute() else _ROOT / raw


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("json root must be an object")
    return data


def _bundle_versions(active: dict) -> list[str]:
    """ACTIVE 指针指向的场景 bundle 集合。

    ``bundle_version`` 永远是真实 bundle 目录（指针是 manifest 的定位器）；
    ``extra.bundle_versions`` 记录该场景合并的全部 bundle，媒体按来源
    bundle 解析。扁平写法 ``bundle_versions`` 也接受，方便兼容旧写入方。
    """
    versions: list[str] = []
    primary = str(active.get("bundle_version") or "").strip()
    if primary:
        versions.append(primary)
    extra = active.get("extra")
    raw = extra.get("bundle_versions") if isinstance(extra, dict) else None
    if not isinstance(raw, list):
        raw = active.get("bundle_versions")
    if isinstance(raw, list):
        for item in raw:
            version = str(item or "").strip()
            if (version and version not in versions
                    and re.fullmatch(r"[A-Za-z0-9_.\-]+", version)):
                versions.append(version)
    return versions


def _active_bundles(root: Path) -> tuple[str, list[tuple[str, Path, list[dict]]]]:
    """读取 ACTIVE 指针指向的（主 bundle + 场景合并 bundle）及其 clips。"""
    active = _read_json(root / "active_bundle.json")
    versions = _bundle_versions(active)
    if not versions:
        raise ValueError("active_bundle.json has no usable bundle_version")
    bundles: list[tuple[str, Path, list[dict]]] = []
    for index, version in enumerate(versions):
        bundle_dir = (root / version).resolve()
        if bundle_dir.parent != root.resolve():
            if index == 0:
                raise ValueError("bundle_version escapes bundles_dir")
            continue
        try:
            manifest = _read_json(bundle_dir / "manifest.json")
            clips = manifest.get("clips")
            if not isinstance(clips, list):
                raise ValueError("manifest.clips must be a list")
        except (OSError, ValueError, TypeError):
            if index == 0:
                raise
            continue
        bundles.append((version, bundle_dir, [c for c in clips if isinstance(c, dict)]))
    if not bundles:
        raise ValueError("no readable bundle directory for the active pointer")
    return versions[0], bundles


def _active_manifest(root: Path) -> tuple[str, Path, list[dict]]:
    """主 bundle 的 manifest（保持旧调用方的语义）。"""
    version, bundles = _active_bundles(root)
    return version, bundles[0][1], bundles[0][2]


def _media_rel(clip: dict) -> str:
    """接受 v2 字符串 ``media`` 引用和旧版 dict 形状（与 B 相同）。"""
    for key in ("media", "path"):
        value = clip.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            for inner in ("path", "file", "media_path", "url"):
                item = value.get(inner)
                if isinstance(item, str) and item.strip():
                    return item.strip()
    return ""


def _media_candidates(clip: dict) -> list[str]:
    """媒体引用的候选相对路径。

    主引用是 v2 的 ``media``（``clips/xxx.mp4``）。更早的导入产物只在
    ``file`` 里记录 ``clips/`` 下的文件名，因此补一个候选 ``clips/<file>``，
    否则这类 bundle 的切片会被误判为「媒体不可用」。
    """
    candidates: list[str] = []
    primary = _media_rel(clip)
    if primary:
        candidates.append(primary)
    legacy = clip.get("file")
    if isinstance(legacy, str) and legacy.strip():
        name = legacy.strip()
        candidates.append(name if "/" in name else f"clips/{name}")
    return candidates


def _resolve_media(bundle_dir: Path, clip: dict) -> Path | None:
    for rel in _media_candidates(clip):
        if not rel or "://" in rel or rel.startswith(("/", "\\")) or "\\" in rel:
            continue
        if ".." in Path(rel).parts or Path(rel).suffix.lower() not in _ALLOWED_SUFFIXES:
            continue
        candidate = (bundle_dir / rel).resolve()
        try:
            candidate.relative_to(bundle_dir)
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    return None


def _clip_entry(bundle_dir: Path, clip: dict, bundle_version: str = "") -> dict:
    cid = str(clip.get("clip_id") or "").strip()
    media = _resolve_media(bundle_dir, clip)
    semantic = clip.get("semantic") if isinstance(clip.get("semantic"), dict) else {}
    # 报告实际解析到的相对路径（旧产物只有 ``file`` 字段时也能如实呈现）
    media_ref = _media_rel(clip)
    if media is not None:
        try:
            media_ref = media.relative_to(bundle_dir).as_posix()
        except ValueError:
            pass
    elif not media_ref:
        # 媒体存在但后缀不在 <video> 可播范围内（例如纯音频 .mp3）：
        # 仍如实给出引用，让前端知道这条为什么 unavailable。
        legacy = clip.get("file")
        if isinstance(legacy, str) and legacy.strip():
            name = legacy.strip()
            media_ref = name if "/" in name else f"clips/{name}"
    clip_type = str(
        clip.get("clip_type")
        or semantic.get("clip_type")
        or clip.get("clip_struct_type")
        or ""
    )
    clip_phase = str(clip.get("clip_phase") or semantic.get("clip_phase") or "")
    raw_dur = clip.get("duration_ms")
    if raw_dur is None and isinstance(clip.get("media"), dict):
        raw_dur = clip["media"].get("duration_ms")
    try:
        duration_ms = int(raw_dur) if raw_dur is not None else 0
    except (TypeError, ValueError):
        duration_ms = 0
    mime_type = _media_type_for_path(media) if media is not None else ""
    valid_cid = bool(_CLIP_ID_RE.fullmatch(cid))
    if valid_cid and bundle_version:
        entry_url: str | None = f"{_PREVIEW_PATH}/{bundle_version}/{cid}"
    elif valid_cid:
        entry_url = f"{_PREVIEW_PATH}/{cid}"
    else:
        entry_url = None
    return {
        "clip_id": cid,
        "bundle_version": bundle_version,
        "url": entry_url,
        "media": media_ref,
        "bytes": media.stat().st_size if media else 0,
        "available": media is not None,
        "clip_type": clip_type,
        "clip_phase": clip_phase,
        "duration_ms": duration_ms,
        "mime_type": mime_type,
        "intent": semantic.get("intent"),
        "response_key": clip.get("response_key"),
        "ai_label_required": bool(clip.get("ai_label_required", False)),
        "product_id": str(clip.get("product_id") or ""),
        "clip_category": str(semantic.get("clip_category") or ""),
        "action": str(semantic.get("action") or ""),
        "trigger_phrases": list(semantic.get("trigger_phrases") or []),
        "has_variable_info": bool(semantic.get("has_variable_info", False)),
        "interruptible": bool(semantic.get("interruptible", False)),
        "in_pose": str(semantic.get("in_pose") or ""),
        "out_pose": str(semantic.get("out_pose") or ""),
    }


def _err(status: int, message: str, trace_id: str,
         headers: dict[str, str] | None = None) -> JSONResponse:
    """即使在媒体路由上，shell 构建的错误也保持统一信封。"""
    return JSONResponse(
        status_code=status,
        content=envelope_payload(status, message, None, trace_id),
        headers=headers,
    )


def _parse_range(value: str | None, size: int) -> tuple[int, int] | None:
    """返回含端点的 (start, end)，无 Range 头时返回 None。

    仅支持单个范围（浏览器对 <video> 拖动使用一个范围）。
    多范围和格式错误的头返回 416，而不是静默返回 200。
    """
    if not value:
        return None
    match = _RANGE_RE.fullmatch(value.strip())
    if not match:
        raise RangeError("only a single byte range is supported")
    first, last = match.group(1), match.group(2)
    if not first and not last:
        raise RangeError("empty byte range")
    if size <= 0:
        raise RangeError("empty media file")
    if first:
        start = int(first)
        end = int(last) if last else size - 1
        if start > end:
            raise RangeError("reversed byte range")
    else:
        length = int(last)
        if length <= 0:
            raise RangeError("empty suffix range")
        start, end = max(0, size - length), size - 1
    if start >= size:
        raise RangeError("range start beyond end of file")
    return start, min(end, size - 1)


def _iter_bytes(path: Path, start: int, length: int) -> Iterator[bytes]:
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _stream(path: Path, method: str, range_header: str | None,
            trace_id: str) -> Response:
    size = path.stat().st_size
    media_type = _media_type_for_path(path)
    try:
        span = _parse_range(range_header, size)
    except RangeError as exc:
        return _err(416, f"invalid Range: {exc}", trace_id,
                    {"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
    base = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    if method == "HEAD":
        # HEAD 绝不携带正文；报告完整实体长度。
        return Response(status_code=200, content=b"", media_type=media_type,
                        headers={**base, "Content-Length": str(size)})
    if span is None:
        return StreamingResponse(
            _iter_bytes(path, 0, size), status_code=200, media_type=media_type,
            headers={**base, "Content-Length": str(size)},
        )
    start, end = span
    length = end - start + 1
    return StreamingResponse(
        _iter_bytes(path, start, length), status_code=206, media_type=media_type,
        headers={**base, "Content-Length": str(length),
                 "Content-Range": f"bytes {start}-{end}/{size}"},
    )


def _list_response(policy: dict | None, trace_id: str) -> Response:
    try:
        version, bundles = _active_bundles(_bundles_root(policy))
    except (OSError, ValueError, TypeError) as exc:
        return _err(404, f"no active bundle with readable manifest: {exc}", trace_id)
    entries: list[dict] = []
    for _bundle_version, bundle_dir, clips in bundles:
        for clip in clips:
            entries.append(_clip_entry(bundle_dir, clip, _bundle_version))
    entries = [e for e in entries if e["clip_id"] and _CLIP_ID_RE.fullmatch(e["clip_id"])]
    return JSONResponse(content=envelope_ok({
        "bundle_version": version,
        "bundle_versions": [v for v, _dir, _clips in bundles],
        "carrier": "local_mp4",
        "live_stream": False,
        "range_supported": True,
        "note": "local ACTIVE-bundle mp4 preview; no upstream call, no live stream",
        "clip_count": len(entries),
        "clips": entries,
    }, trace_id))


def _resolve_general_audio(policy: dict | None, event_type: str) -> Path | None:
    """按 policy.general_audio_dir -> bundles/v-general-* -> policy.general_audio_map 顺序定位通用互动音频。"""
    raw_dir = str((policy or {}).get("general_audio_dir") or "").strip()
    if raw_dir:
        base_dir = Path(raw_dir)
        if not base_dir.is_absolute():
            base_dir = _ROOT / base_dir
        resolved_base = base_dir.resolve()
        for ext in _AUDIO_SUFFIXES:
            candidate = (resolved_base / f"{event_type}{ext}").resolve()
            try:
                candidate.relative_to(resolved_base)
            except ValueError:
                continue
            if candidate.is_file():
                return candidate

    root = _bundles_root(policy).resolve()
    if root.is_dir():
        for bundle_dir in sorted(root.glob("v-general-*")):
            if not bundle_dir.is_dir():
                continue
            resolved_bundle = bundle_dir.resolve()
            if resolved_bundle.parent != root:
                continue
            try:
                manifest = _read_json(resolved_bundle / "manifest.json")
            except (OSError, ValueError, TypeError):
                continue
            clips = manifest.get("clips")
            if not isinstance(clips, list):
                continue
            for clip in clips:
                if not isinstance(clip, dict):
                    continue
                trigger = str(clip.get("trigger_type") or "").strip()
                cid = str(clip.get("clip_id") or "").strip()
                if trigger == event_type or cid == f"general-{event_type}":
                    media = _resolve_media(resolved_bundle, clip)
                    if media is not None and media.suffix.lower() in _AUDIO_SUFFIXES:
                        return media

    explicit_map = (policy or {}).get("general_audio_map")
    if isinstance(explicit_map, dict):
        mapped = explicit_map.get(event_type)
        if mapped:
            raw_path = Path(str(mapped))
            cand = (raw_path if raw_path.is_absolute() else (_ROOT / raw_path)).resolve()
            if cand.is_file() and cand.suffix.lower() in _AUDIO_SUFFIXES:
                return cand
    return None


def _resolve_bundle_clip(
    policy: dict | None, bundle_version: str, clip_id: str
) -> tuple[bool, Path | None]:
    """按指定 bundle_version 解析 clip，不依赖 active_bundle.json。"""
    root = _bundles_root(policy).resolve()
    bundle_dir = (root / bundle_version).resolve()
    if bundle_dir.parent != root:
        return False, None
    try:
        manifest = _read_json(bundle_dir / "manifest.json")
        clips = manifest.get("clips")
        if not isinstance(clips, list):
            return False, None
    except (OSError, ValueError, TypeError):
        return False, None

    known = False
    for clip in clips:
        if not isinstance(clip, dict):
            continue
        if str(clip.get("clip_id") or "").strip() != clip_id:
            continue
        known = True
        media = _resolve_media(bundle_dir, clip)
        if media is not None:
            return True, media
    return known, None


def handle(path: str, method: str, headers: dict[str, str] | None,
           policy: dict | None, trace_id: str) -> Response:
    """``/api/preview`` 和 ``/api/preview/...`` 的 shell 本地分发。

    绝不转发到 A/B：这里的每个响应都在进程内构建，因此
    console 预览面的“零上游调用”不变量依然成立。
    """
    if method not in ("GET", "HEAD"):
        return _err(405, "preview is read-only (GET/HEAD)", trace_id)
    suffix = path[len(_PREVIEW_PATH):].lstrip("/") if path.startswith(_PREVIEW_PATH) else ""
    raw_headers = headers or {}
    range_header = raw_headers.get("range") or raw_headers.get("Range")

    # 1. 列表查询
    if suffix in _LIST_SUFFIXES:
        return _list_response(policy, trace_id)

    # 拒绝原始路径中的 %2F 编码斜杠穿越
    if "%2f" in suffix.lower():
        return _err(404, f"unknown preview clip: {suffix}", trace_id)

    # 2. 通用互动音频：先拦空参数，再匹配 general/{event_type}
    if suffix == "general" or suffix == "general/":
        return _err(404, f"unknown general audio: {suffix}", trace_id)
    if suffix.startswith("general/"):
        event_type = suffix[len("general/"):]
        if (
            not event_type
            or "/" in event_type
            or ".." in event_type
            or not _GENERAL_EVENT_RE.fullmatch(event_type)
        ):
            return _err(404, f"unknown general audio: {suffix}", trace_id)
        media = _resolve_general_audio(policy, event_type)
        if media is None:
            return _err(404, f"unknown general audio: {event_type}", trace_id)
        return _stream(media, method, range_header, trace_id)

    # 3. 两段按版本寻址：{bundle_version}/{clip_id}（不依赖 active_bundle.json）
    if "/" in suffix:
        parts = suffix.split("/")
        if len(parts) != 2:
            return _err(404, f"unknown preview clip: {suffix}", trace_id)
        bundle_version, raw_clip_id = parts
        if (
            not bundle_version
            or ".." in bundle_version
            or not _BUNDLE_VERSION_RE.fullmatch(bundle_version)
        ):
            return _err(404, f"unknown preview clip: {suffix}", trace_id)
        clip_id = urlparse.unquote(raw_clip_id)
        if "/" in clip_id or "\\" in clip_id or not _CLIP_ID_RE.fullmatch(clip_id):
            return _err(404, f"unknown preview clip: {suffix}", trace_id)
        known, media = _resolve_bundle_clip(policy, bundle_version, clip_id)
        if media is not None:
            return _stream(media, method, range_header, trace_id)
        if known:
            return _err(404, f"media for {clip_id} is unavailable or outside the bundle", trace_id)
        return _err(404, f"unknown preview clip: {suffix}", trace_id)

    # 4. 兼容单段 /{clip_id}
    clip_id = urlparse.unquote(suffix)
    if "/" in clip_id or "\\" in clip_id or not _CLIP_ID_RE.fullmatch(clip_id):
        return _err(404, f"unknown preview clip: {suffix}", trace_id)
    try:
        _version, bundles = _active_bundles(_bundles_root(policy))
    except (OSError, ValueError, TypeError) as exc:
        return _err(404, f"no active bundle with readable manifest: {exc}", trace_id)
    known = False
    for _bundle_version, bundle_dir, clips in bundles:
        for clip in clips:
            if str(clip.get("clip_id") or "").strip() != clip_id:
                continue
            known = True
            media = _resolve_media(bundle_dir, clip)
            if media is None:
                continue
            return _stream(media, method, range_header, trace_id)
    if known:
        return _err(404, f"media for {clip_id} is unavailable or outside the bundle", trace_id)
    return _err(404, f"unknown preview clip: {suffix}", trace_id)


def probe(policy: dict | None) -> dict[str, Any]:
    """供 /ready 式诊断使用的低成本只读事实（不读取媒体字节）。"""
    try:
        version, bundles = _active_bundles(_bundles_root(policy))
        ready = sum(1 for _v, bundle_dir, clips in bundles
                    for c in clips if _resolve_media(bundle_dir, c) is not None)
        return {"preview_media": True, "preview_bundle": version,
                "preview_available_clips": ready, "preview_range": True}
    except (OSError, ValueError, TypeError):
        return {"preview_media": False, "preview_available_clips": 0,
                "preview_range": True}
