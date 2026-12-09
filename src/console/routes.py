"""Console shell 的 ``/api`` 路由表——唯一真相来源。

``resolve_route`` 是纯函数：相同 ``(path, query)`` -> 相同 ``Route``，
无 I/O、无变更、无异常。规则按前缀长度降序匹配
（构造时显式排序），绝不按注册顺序，
因此 ``/api/bundle/import`` 绝不会被 ``/api/bundle`` 吞掉。

目标值：``A``/``B`` = 转发到对应上游，``local`` = shell 自身。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# D-B12 建议值，并非捏造的 SLA。
CONNECT_TIMEOUT_S = 2.0
READ_TIMEOUT_S = 5.0

# 导出的前缀使 shell.py 能分发 local/preview，而无需第二套
# 路由真相来源。Preview 现在是 shell 本地媒体面
# （来自 ACTIVE bundle 的真实 mp4，Range 206），绝不转发到 A/B。
AUDIT_PATH = "/api/audit"
ALERTS_PATH = "/api/alerts"
STATUS_PATH = "/api/status"
DEBUG_ACTIVE_BUNDLE_PATH = "/api/debug/active-bundle"
DEBUG_RATELIMIT_PATH = "/api/debug/ratelimit"
METRICS_CLIPS_PATH = "/api/metrics/clips"
PREVIEW_PREFIX = "/api/preview/"
FALLBACK_PREFIX = "/api"

Target = Literal["A", "B", "local"]


@dataclass(frozen=True)
class Route:
    target: Target
    upstream_path: str
    timeout_s: float
    allow_retry: bool


@dataclass(frozen=True)
class _Rule:
    prefix: str
    target: Target
    allow_retry: bool = False
    timeout_s: float = READ_TIMEOUT_S
    query_split: bool = False
    is_fallback: bool = False


# 冻结的决策顺序在此原样保留；RouteTable 按
# -len(prefix) 重新排序，因此注册顺序绝不决定匹配。
# allow_retry 是路由级能力标志：proxy.forward 仅对
# 只读 GET 重试。写路由为 False，因此 POST 绝不会被重放
# （D-B12：重试会抬高 B 侧 REQ/BND 的 hit_count）。
_RULES: tuple[_Rule, ...] = (
    _Rule("/api/stream/status", "B"),                      # 强制 B（生成/推流）
    _Rule("/api/stream/start", "B"),
    _Rule("/api/stream/force_next", "B"),
    _Rule("/api/stream/play", "B"),
    _Rule("/api/stream/stop", "B"),
    _Rule("/api/dyhub/register", "B"),                      # DyHub 房间切换 webhook 重注册（写）
    _Rule("/api/mode", "B"),
    _Rule("/api/bundle/import", "B"),                       # 强制 B (18)
    _Rule("/api/bundle/rollback", "B"),                     # 强制 B (20)
    _Rule("/api/scene/switch", "B"),                        # 场景切换（写）
    _Rule("/api/scene/", "B"),                              # 场景配置等子路由（如 PATCH /api/scene/{scene}/config）
    _Rule("/api/scenes", "B", allow_retry=True),            # 场景注册表（读）
    _Rule("/api/material/scenes", "B", allow_retry=True),   # 素材导入场景配置（读）
    _Rule("/api/material/import", "B"),                     # 素材导入（写）
    _Rule("/api/emergency_stop", "B"),
    _Rule(DEBUG_ACTIVE_BUNDLE_PATH, "local", allow_retry=True),
    _Rule(DEBUG_RATELIMIT_PATH, "local", allow_retry=True),
    _Rule("/api/baseline/", "B"),
    _Rule(PREVIEW_PREFIX, "local", allow_retry=True),       # shell 本地 mp4 + Range 206
    _Rule("/api/recover", "B"),
    _Rule("/api/takeover", "B"),
    _Rule("/api/event", "B"),
    _Rule(AUDIT_PATH, "local", allow_retry=True),
    _Rule(ALERTS_PATH, "local", allow_retry=True),
    _Rule(METRICS_CLIPS_PATH, "local", allow_retry=True),
    _Rule(STATUS_PATH, "A", allow_retry=True, query_split=True),  # 唯一的查询分流
    _Rule("/api/inventory/retire", "A"),
    _Rule("/api/bundle", "A"),
    _Rule("/api/generate", "A"),
    _Rule("/api/batch", "A"),
    _Rule(FALLBACK_PREFIX, "local", is_fallback=True),       # 兜底 -> 404
)


class RouteTable:
    """规则集的不可变视图，按前缀长度降序排列。"""

    def __init__(self, rules: tuple[_Rule, ...] = _RULES) -> None:
        # 稳定排序：等长前缀保持其书写顺序。
        self._rules = tuple(sorted(rules, key=lambda r: -len(r.prefix)))

    @property
    def rules(self) -> tuple[_Rule, ...]:
        return self._rules

    def __len__(self) -> int:
        return len(self._rules)

    def resolve(self, path: str, query: dict[str, str]) -> Route:
        q = query or {}
        for rule in self._rules:
            if path == rule.prefix or path.startswith(rule.prefix):
                target: Target = rule.target
                if rule.query_split:
                    # /api/status 是唯一的查询驱动分流：profile=B -> B，
                    # 其他一切（包括缺失 profile）-> A。
                    target = "B" if q.get("profile") == "B" else "A"
                return Route(
                    target=target,
                    # 本轮原样透传：保留该字段，以便未来
                    # 可在不改变调用方的情况下重写前缀。
                    upstream_path=path,
                    timeout_s=0.0 if rule.is_fallback else rule.timeout_s,
                    allow_retry=rule.allow_retry,
                )
        # _RULES 总是包含 /api 兜底，但保留一个硬默认值，
        # 使 resolve_route 即使面对自定义（畸形）表也不抛异常。
        return Route("local", path, 0.0, False)


DEFAULT_ROUTE_TABLE = RouteTable()


def resolve_route(path: str, query: dict[str, str]) -> Route:
    """默认表上的纯函数门面；未知路径 -> 兜底。"""
    return DEFAULT_ROUTE_TABLE.resolve(path, query or {})
