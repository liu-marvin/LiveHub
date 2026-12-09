"""带可注入传输层的同步 ``/api`` 转发。

上游的状态和正文都原样透传：shell 绝不改写 ``code``，
绝不吞掉错误信封（基线 9.2）。只有连接失败 / 超时
才会变成 shell 构建的 ``code=503`` 信封。

D-B12：连接 2 秒 / 读取 5 秒（建议值）；写操作绝不重试
（B 侧 REQ/BND 幂等意味着重试会抬高 hit_count）；只读 GET
可以重试一次，且仅在 ``Route.allow_retry`` 为 True 时。

传输说明：``requests`` 已在 requirements/web.txt 中声明，
但此 venv 未安装。默认传输优先使用它，若无则回退到
标准库 ``urllib.request``——不引入新依赖，每个模块
都保持可导入。测试注入伪传输，因此不使用真实网络。
"""
from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from shared_core.policy_config import get as policy_get

from .envelope import envelope_payload, new_trace_id
from .routes import CONNECT_TIMEOUT_S, Route

CONNECT_S = CONNECT_TIMEOUT_S
_FORWARD_HEADER_WHITELIST = frozenset({"content-type", "x-request-id", "accept", "range"})
_RESPONSE_HEADER_WHITELIST = frozenset({"content-type", "x-request-id", "cache-control", "content-range"})


@dataclass(frozen=True)
class RawResponse:
    """传输层返回的内容；body 是原始字节（绝不重新序列化）。"""

    status_code: int
    content: bytes
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProxyResponse:
    """forward() 返回给 shell 的内容；content 原样透传。"""

    status_code: int
    content: bytes
    headers: dict[str, str] = field(default_factory=dict)


class Transport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
        data: bytes | None,
        headers: dict[str, str],
        connect_s: float,
        read_s: float,
    ) -> RawResponse: ...


def pick_headers(raw: dict[str, str]) -> dict[str, str]:
    """只转发契约点名的请求头；绝不泄漏 Host 等。"""
    return {k.lower(): v for k, v in raw.items() if k.lower() in _FORWARD_HEADER_WHITELIST}


def response_headers(upstream: dict[str, str]) -> dict[str, str]:
    """上游响应头的白名单，content-type 默认为 JSON。"""
    out = {k.lower(): v for k, v in upstream.items() if k.lower() in _RESPONSE_HEADER_WHITELIST}
    out.setdefault("content-type", "application/json")
    return out


def _extract_response_headers(raw_headers: Any) -> dict[str, str]:
    """从传输层原始响应头中按白名单采集响应头，缺省 content-type 回退 JSON。"""
    if not raw_headers:
        return {"content-type": "application/json"}
    out = {
        str(k).lower(): str(v)
        for k, v in raw_headers.items()
        if str(k).lower() in _RESPONSE_HEADER_WHITELIST
    }
    out.setdefault("content-type", "application/json")
    return out


class RequestsTransport:
    """首选传输；惰性导入 requests，使模块导入安全。"""

    def __call__(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
        data: bytes | None,
        headers: dict[str, str],
        connect_s: float,
        read_s: float,
    ) -> RawResponse:
        import requests

        resp = requests.request(
            method=method.upper(),
            url=url,
            params=params or None,
            data=data,
            headers=headers or None,
            timeout=(connect_s, read_s),
        )
        return RawResponse(
            status_code=int(resp.status_code),
            content=resp.content,
            headers=_extract_response_headers(resp.headers),
        )


class UrllibTransport:
    """标准库回退，遵循相同的线协议（一个合并的 socket 超时）。"""

    def __call__(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
        data: bytes | None,
        headers: dict[str, str],
        connect_s: float,
        read_s: float,
    ) -> RawResponse:
        full = url
        if params:
            full = url + ("&" if "?" in url else "?") + urlparse.urlencode(params)
        req = urlrequest.Request(full, data=data, headers=headers or {}, method=method.upper())
        # urllib 只暴露一个 socket 超时，而非 (connect, read) 对；两者之和
        # 是保守的界限。这是一种近似，此处如实说明。
        try:
            with urlrequest.urlopen(req, timeout=connect_s + read_s) as resp:
                return RawResponse(
                    status_code=int(resp.status),
                    content=resp.read(),
                    headers=_extract_response_headers(resp.headers),
                )
        except urlerror.HTTPError as exc:
            # HTTPError 本身就是上游响应（例如 404/409/422）——
            # 原样透传其状态和正文，绝不转成 503。
            return RawResponse(
                status_code=int(exc.code),
                content=exc.read(),
                headers=_extract_response_headers(exc.headers),
            )


_DEFAULT_TRANSPORT: Transport | None = None


def default_transport() -> Transport:
    """解析一次：已安装 requests 则用之，否则用 urllib。可注入。"""
    global _DEFAULT_TRANSPORT
    if _DEFAULT_TRANSPORT is None:
        if importlib.util.find_spec("requests") is not None:
            _DEFAULT_TRANSPORT = RequestsTransport()
        else:
            _DEFAULT_TRANSPORT = UrllibTransport()
    return _DEFAULT_TRANSPORT


def _is_transport_error(exc: BaseException) -> bool:
    """OSError 涵盖 urllib（含 URLError/超时）；requests.* 有自有异常。"""
    if isinstance(exc, OSError):
        return True
    return (type(exc).__module__ or "").startswith("requests")


def forward(
    route: Route,
    method: str,
    query: dict[str, str],
    body: bytes | None,
    headers: dict[str, str],
    *,
    transport: Transport | None = None,
    bases: dict[str, str] | None = None,
    policy: dict | None = None,
    get_retries: int = 1,
) -> ProxyResponse:
    """转发一个请求；原样返回上游状态 + 正文，或返回 503。"""
    tx = transport if transport is not None else default_transport()
    targets = bases if bases is not None else {
        "A": str(policy_get("backend_a_url", "http://127.0.0.1:8767", policy)),
        "B": str(policy_get("backend_b_url", "http://127.0.0.1:8766", policy)),
    }
    url = targets.get(route.target, "").rstrip("/") + route.upstream_path
    verb = method.upper()
    read_s = float(route.timeout_s) if route.timeout_s > 0 else 5.0
    attempts = 1 + (get_retries if verb == "GET" and route.allow_retry else 0)
    last_error: BaseException | None = None
    for _ in range(attempts):
        try:
            raw = tx(
                verb,
                url,
                params=dict(query or {}),
                data=body,
                headers=pick_headers(headers),
                connect_s=CONNECT_S,
                read_s=read_s,
            )
            return ProxyResponse(raw.status_code, raw.content, dict(raw.headers))
        except Exception as exc:
            if not _is_transport_error(exc):
                raise  # 编程错误不得伪装成 503
            last_error = exc
    trace_id = new_trace_id(headers)
    message = f"upstream {route.target} unreachable/timeout: {type(last_error).__name__}"
    payload = envelope_payload(503, message, None, trace_id)
    return ProxyResponse(
        503,
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        {"content-type": "application/json"},
    )
