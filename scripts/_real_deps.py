"""Shared real-backend gate for smoke scripts.

No fake success: when a required backend is unconfigured the caller must
report an explicit SKIP (or fail loud), never a green run.
"""
from __future__ import annotations

import os
import sys

REQUIRED = (
    "MING_TTS_GGUF",
    "FLASHHEAD_MODEL_DIR",
    "FLASHHEAD_RUNNER",
    "EXIFTOOL_BIN",
    "LIVEHUB_BENCH_JSON",
)


def missing() -> list[str]:
    """Env vars for real backends that are not configured."""
    return [name for name in REQUIRED if not os.environ.get(name, "").strip()]


def skip_if_unconfigured(label: str = "smoke") -> bool:
    """Return True (after printing an explicit skip) when real deps are absent."""
    gap = missing()
    if not gap:
        return False
    print(
        f"[SKIP] {label}: real backends unconfigured: {', '.join(gap)}. "
        "Explicit real-dependency skip — NOT a pass.",
        file=sys.stderr,
    )
    return True
