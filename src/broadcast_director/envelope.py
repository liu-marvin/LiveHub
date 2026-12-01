"""系统 B 的统一响应信封（字段名逐字取自系统 A）。

成功需要同时满足 HTTP 2xx 且 code == 0（错误双重判定）。
env / provider_mode 由服务端写入；客户端不能提供。
"""
from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from infra.timebase import iso8601, wall_ms

# A 侧的七个 code，加上 B 侧独有的三个 code（404 / 429 / 500）。
HTTP_BY_CODE = {
    0: 200, 400: 400, 401: 401, 403: 403, 404: 404,
    409: 409, 422: 422, 429: 429, 500: 500, 503: 503,
}


def envelope_ok(data: Any, trace_id: str) -> dict:
    return {"code": 0, "message": "ok", "data": data,
            "trace_id": trace_id, "ts": iso8601(wall_ms())}


def envelope_err(code: int, message: str, trace_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=HTTP_BY_CODE.get(code, 400),
        content={"code": code, "message": message, "data": None,
                 "trace_id": trace_id, "ts": iso8601(wall_ms())},
    )
