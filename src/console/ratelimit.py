"""shell 侧的内存令牌桶（P2）。

通过策略 ``ratelimit_enabled`` 选择性启用（默认 False）。禁用时
限流器为空操作，转发路径逐字节不变。启用时，
每个远端键获得一个含 ``ratelimit_burst`` 个令牌的桶，
按 ``ratelimit_rps`` 个/秒补充；桶耗尽时以 429 拒绝。

状态是进程本地的（单 shell 约束 D-25）；刻意不持久化。
无外部依赖，无跨层导入。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from shared_core.policy_config import get as policy_get


@dataclass
class _Bucket:
    tokens: float
    last_ms: float


@dataclass
class TokenBucketLimiter:
    rps: float = 20.0
    burst: int = 40
    _buckets: dict[str, _Bucket] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def allow(self, key: str, now_ms: float | None = None) -> bool:
        now = now_ms if now_ms is not None else time.time() * 1000
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=float(self.burst), last_ms=now)
                self._buckets[key] = bucket
            elapsed_s = max(0.0, (now - bucket.last_ms) / 1000.0)
            bucket.tokens = min(float(self.burst), bucket.tokens + elapsed_s * self.rps)
            bucket.last_ms = now
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True
            return False


_LIMITER = TokenBucketLimiter()


def enabled(policy: dict | None) -> bool:
    return bool(policy_get("ratelimit_enabled", False, policy))


def check(policy: dict | None, key: str) -> tuple[bool, dict[str, Any]]:
    """返回 (allowed, observation)。禁用时为空操作。"""
    if not enabled(policy):
        return True, {"wired": True, "enforced": False,
                      "note": "shell-side limiter wired but not enabled this round"}
    rps = float(policy_get("ratelimit_rps", 20.0, policy))
    burst = int(policy_get("ratelimit_burst", 40, policy))
    with _LIMITER._lock:
        _LIMITER.rps = rps
        _LIMITER.burst = burst
    allowed = _LIMITER.allow(key)
    return allowed, {"wired": True, "enforced": True, "rps": rps, "burst": burst}


def observation(policy: dict | None) -> dict[str, Any]:
    return {
        "wired": True,
        "enforced": enabled(policy),
        "rps": float(policy_get("ratelimit_rps", 20.0, policy)),
        "burst": int(policy_get("ratelimit_burst", 40, policy)),
        "note": ("shell-side in-memory token bucket active"
                 if enabled(policy) else "wired but disabled (default); no rate limiting in effect"),
    }
