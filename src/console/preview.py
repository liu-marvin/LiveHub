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

from fastapi.responses import JSONResponse, Response, StreamingResponse

from .envelope import envelope_ok, envelope_payload

_ROOT = Path(__file__).resolve().parents[2]
_PREVIEW_PATH = "/api/preview"
_LIST_SUFFIXES = frozenset({"", "clips", "index"})
_CLIP_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_ALLOWED_SUFFIXES = frozenset({".mp4", ".m4v", ".webm"})
_CHUNK = 64 * 1024

MEDIA_TYPE = "video/mp4"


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


def _active_manifest(root: Path) -> tuple[str, Path, list[dict]]:
    active = _read_json(root / "active_bundle.json")
    version = str(active.get("bundle_version") or "").strip()
    if not version or not re.fullmatch(r"[A-Za-z0-9_.\-]+", version):
        raise ValueError("active_bundle.json has no usable bundle_version")
    bundle_dir = (root / version).resolve()
    if bundle_dir.parent != root.resolve():
        raise ValueError("bundle_version escapes bundles_dir")
    manifest = _read_json(bundle_dir / "manifest.json")
    clips = manifest.get("clips")
    if not isinstance(clips, list):
        raise ValueError("manifest.clips must be a list")
    return version, bundle_dir, [c for c in clips if isinstance(c, dict)]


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


def _resolve_media(bundle_dir: Path, clip: dict) -> Path | None:
    rel = _media_rel(clip)
    if not rel or "://" in rel or rel.startswith(("/", "\\")) or "\\" in rel:
        return None
    if ".." in Path(rel).parts or Path(rel).suffix.lower() not in _ALLOWED_SUFFIXES:
        return None
    candidate = (bundle_dir / rel).resolve()
    try:
        candidate.relative_to(bundle_dir)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _clip_entry(bundle_dir: Path, clip: dict) -> dict:
    cid = str(clip.get("clip_id") or "").strip()
    media = _resolve_media(bundle_dir, clip)
    semantic = clip.get("semantic") if isinstance(clip.get("semantic"), dict) else {}
    return {
        "clip_id": cid,
        "url": f"{_PREVIEW_PATH}/{cid}" if _CLIP_ID_RE.fullmatch(cid) else None,
        "media": _media_rel(clip),
        "bytes": media.stat().st_size if media else 0,
        "available": media is not None,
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
    try:
        span = _parse_range(range_header, size)
    except RangeError as exc:
        return _err(416, f"invalid Range: {exc}", trace_id,
                    {"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
    base = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    if method == "HEAD":
        # HEAD 绝不携带正文；报告完整实体长度。
        return Response(status_code=200, content=b"", media_type=MEDIA_TYPE,
                        headers={**base, "Content-Length": str(size)})
    if span is None:
        return StreamingResponse(
            _iter_bytes(path, 0, size), status_code=200, media_type=MEDIA_TYPE,
            headers={**base, "Content-Length": str(size)},
        )
    start, end = span
    length = end - start + 1
    return StreamingResponse(
        _iter_bytes(path, start, length), status_code=206, media_type=MEDIA_TYPE,
        headers={**base, "Content-Length": str(length),
                 "Content-Range": f"bytes {start}-{end}/{size}"},
    )


def _list_response(policy: dict | None, trace_id: str) -> Response:
    try:
        version, bundle_dir, clips = _active_manifest(_bundles_root(policy))
    except (OSError, ValueError, TypeError) as exc:
        return _err(404, f"no active bundle with readable manifest: {exc}", trace_id)
    entries = [_clip_entry(bundle_dir, c) for c in clips]
    entries = [e for e in entries if e["clip_id"] and _CLIP_ID_RE.fullmatch(e["clip_id"])]
    return JSONResponse(content=envelope_ok({
        "bundle_version": version,
        "carrier": "local_mp4",
        "live_stream": False,
        "range_supported": True,
        "note": "local ACTIVE-bundle mp4 preview; no upstream call, no live stream",
        "clip_count": len(entries),
        "clips": entries,
    }, trace_id))


def handle(path: str, method: str, headers: dict[str, str] | None,
           policy: dict | None, trace_id: str) -> Response:
    """``/api/preview`` 和 ``/api/preview/...`` 的 shell 本地分发。

    绝不转发到 A/B：这里的每个响应都在进程内构建，因此
    console 预览面的“零上游调用”不变量依然成立。
    """
    if method not in ("GET", "HEAD"):
        return _err(405, "preview is read-only (GET/HEAD)", trace_id)
    suffix = path[len(_PREVIEW_PATH):].lstrip("/") if path.startswith(_PREVIEW_PATH) else ""
    if suffix in _LIST_SUFFIXES:
        return _list_response(policy, trace_id)
    if "/" in suffix or not _CLIP_ID_RE.fullmatch(suffix):
        return _err(404, f"unknown preview clip: {suffix}", trace_id)
    try:
        _version, bundle_dir, clips = _active_manifest(_bundles_root(policy))
    except (OSError, ValueError, TypeError) as exc:
        return _err(404, f"no active bundle with readable manifest: {exc}", trace_id)
    for clip in clips:
        if str(clip.get("clip_id") or "").strip() != suffix:
            continue
        media = _resolve_media(bundle_dir, clip)
        if media is None:
            return _err(404, f"media for {suffix} is unavailable or outside the bundle", trace_id)
        raw = headers or {}
        return _stream(media, method, raw.get("range") or raw.get("Range"), trace_id)
    return _err(404, f"unknown preview clip: {suffix}", trace_id)


def probe(policy: dict | None) -> dict[str, Any]:
    """供 /ready 式诊断使用的低成本只读事实（不读取媒体字节）。"""
    try:
        version, bundle_dir, clips = _active_manifest(_bundles_root(policy))
        ready = sum(1 for c in clips if _resolve_media(bundle_dir, c) is not None)
        return {"preview_media": True, "preview_bundle": version,
                "preview_available_clips": ready, "preview_range": True}
    except (OSError, ValueError, TypeError):
        return {"preview_media": False, "preview_available_clips": 0,
                "preview_range": True}
