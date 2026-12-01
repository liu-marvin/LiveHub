"""Console shell 的统一信封。

字段名与 ``content_factory.api``（A 侧）逐字节相同：
``{code, message, data, trace_id, ts}``。成功需要同时满足 HTTP 2xx 且
``code == 0``（基线 9.2）；shell 绝不改写上游的 ``code``。

shell 刻意不导入任何 timebase 模块：依赖铁律
只允许使用该层的共享 DB 辅助函数，因此这里用标准库复现
``iso8601(wall_ms())`` 产生的 ISO8601 线格式，保持
完全相同的形状（UTC，以 ``Z`` 结尾）。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi.responses import JSONResponse

# 与 A 侧相同的映射；为 shell 独有的“未实现”路由增加了 404
# （/api 兜底，D-B6）。/api/preview/* 现在是真正的 shell 本地媒体
# 面，直接在 console/preview.py 中构建 405/416 信封。
HTTP_BY_CODE = {
    0: 200,
    400: 400,
    401: 401,
    403: 403,
    404: 404,
    409: 409,
    422: 422,
    503: 503,
}


def _iso8601_now() -> str:
    """仅用标准库复现 A 侧 ``iso8601(wall_ms())`` 的线格式。"""
    ms = time.time_ns() // 1_000_000
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def new_trace_id(headers: dict[str, str] | None = None) -> str:
    """存在调用方提供的 X-Request-Id 时复用它，否则新建一个。"""
    if headers:
        rid = headers.get("X-Request-Id") or headers.get("x-request-id")
        if rid:
            return rid
    return uuid.uuid4().hex


def envelope_payload(code: int, message: str, data: Any, trace_id: str) -> dict:
    """所有 console 构建的响应所使用的唯一 dict 形状。"""
    return {
        "code": code,
        "message": message,
        "data": data,
        "trace_id": trace_id,
        "ts": _iso8601_now(),
    }


def envelope_ok(data: Any, trace_id: str) -> dict:
    return envelope_payload(0, "ok", data, trace_id)


def envelope_err(code: int, message: str, trace_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=HTTP_BY_CODE.get(code, 400),
        content=envelope_payload(code, message, None, trace_id),
    )
