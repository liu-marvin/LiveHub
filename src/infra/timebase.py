"""时钟分离：耗时用单调钟，事件时刻用墙钟。"""
from __future__ import annotations

import time
from datetime import datetime, timezone


def mono_ns() -> int:
    return time.monotonic_ns()


def wall_ms() -> int:
    return time.time_ns() // 1_000_000


def wall_ns() -> int:
    return time.time_ns()


def mono_delta_ms(start_ns: int) -> int:
    """NTP 回拨永远不会产生负数耗时。"""
    delta = (time.monotonic_ns() - start_ns) // 1_000_000
    return max(0, delta)


def iso8601(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class FakeClock:
    """V7 用的确定性时钟（7 天不重复生产模拟）。"""
    def __init__(self, start_ms: int | None = None):
        self.now_ms = int(start_ms if start_ms is not None else wall_ms())

    def advance(self, days: int = 0, hours: int = 0, seconds: int = 0) -> int:
        self.now_ms += ((days * 24 + hours) * 3600 + seconds) * 1000
        return self.now_ms

    def window_floor_ms(self, window_hours: int) -> int:
        w = max(1, int(window_hours)) * 3600 * 1000
        return (self.now_ms // w) * w
