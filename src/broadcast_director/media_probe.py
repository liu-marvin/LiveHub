"""轻量媒体时长探测工具：优先调用 ffprobe，失败时安全回退。

放在 broadcast_director 层（严守 G1，不污染 shared_core），仅依赖标准库
（严守 G2，绝不导入 cv2/torch/渲染库）。
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import Any

_FFPROBE_TIMEOUT_S = 5


def _coerce_positive_ms(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric <= 0:
        return None
    ms = int(round(numeric))
    return ms if ms > 0 else None


def _probe_with_ffprobe(path: Path) -> int | None:
    if not path.is_file():
        return None
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = (proc.stdout or "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw.splitlines()[0].strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    ms = int(round(seconds * 1000))
    return ms if ms > 0 else None


def probe_duration_ms(
    path: Path,
    metadata: dict[str, Any] | None = None,
    default_ms: int = 8000,
) -> int:
    """探测音视频文件的真实毫秒时长。

    优先级：
    1. ``ffprobe`` 实测毫秒时长（5 秒超时）；
    2. 若 ``ffprobe`` 不可用、超时、返回 <= 0 或文件为测试假字节，则回退
       ``metadata["duration_ms"]``（需为正数）；
    3. 仍无效时回退 ``default_ms``。
    """
    probed = _probe_with_ffprobe(Path(path))
    if probed is not None:
        return probed
    if isinstance(metadata, dict):
        meta_ms = _coerce_positive_ms(metadata.get("duration_ms"))
        if meta_ms is not None:
            return meta_ms
    return int(default_ms)
