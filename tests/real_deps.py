"""Real-backend gate for tests: explicit skip, never a fake success."""
from __future__ import annotations

import os

import pytest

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


def require_real_backends(*extra: str) -> None:
    """Skip the calling test when a real backend dependency is absent."""
    gap = missing() + [name for name in extra if not os.environ.get(name, "").strip()]
    if gap:
        pytest.skip(f"real backends unconfigured: {', '.join(gap)} — explicit skip, not a pass")
