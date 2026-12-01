"""Console 单一 shell（端口 8765）：最长前缀 /api 转发 + 本地面。

* ``/health``  -> 始终 200（仅存活检查，不检查依赖）。
* ``/ready``   -> 自身路由表已加载 + 本地只读 DB 连接正常；
                  绝不探测 A/B 上游（D-B2 / D-B6）。
* ``/api/{path:path}`` -> 全方法分发；``/api`` 也处理。
* ``/``、``/console-a``、``/console-b``、``/app.js`` -> 静态骨架。

shell 构建的错误使用统一信封。转发的响应原样透传上游状态 + 正文
（基线 9.2：保留上游 ``code``，绝不吞掉错误）。
``env`` / ``provider_mode`` 由服务端写入：客户端若提供，
会得到一个统一的 422 信封；唯一例外是只读的
``/api/audit?env=`` *过滤*（审计 env 着色，基线 9.1）。
"""
from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from shared_core.policy_config import assert_client_safe, load_policy

from . import local_api, preview, proxy, ratelimit
from .envelope import envelope_err, envelope_ok, new_trace_id
from .routes import AUDIT_PATH, PREVIEW_PREFIX, RouteTable

_PAGES_DIR = Path(__file__).resolve().parent / "pages"
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]
_SERVER_WRITTEN = frozenset({"env", "provider_mode"})


@dataclass(frozen=True)
class ShellState:
    """请求级协作者，在应用构造时一次性构建。"""

    table: RouteTable
    cfg: dict
    tx: proxy.Transport | None
    bases: dict[str, str] | None
    pdir: Path


def get_shell_state(request: Request) -> ShellState:
    """FastAPI 依赖：唯一被注入的 shell 状态。"""
    state = getattr(request.app.state, "shell_state", None)
    if state is None:
        raise RuntimeError("shell state not initialised")
    return state


ShellStateDep = Annotated[ShellState, Depends(get_shell_state)]


def _client_field_guard(
    path: str, query: dict[str, str], body: bytes, trace_id: str
) -> JSONResponse | None:
    """用一个 422 信封拒绝客户端提供的服务端写入字段。"""
    leaked_q = _SERVER_WRITTEN.intersection(query)
    # /api/audit 把 `env` 当作只读过滤器，而非试图设置运行时环境；
    # 这是唯一有文档说明的豁免。
    audit_env_filter = (
        (path == AUDIT_PATH or path.startswith(AUDIT_PATH + "/"))
        and leaked_q == {"env"}
    )
    if leaked_q and not audit_env_filter:
        return envelope_err(
            422, "server-written fields must not be supplied by client", trace_id
        )
    if body:
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            try:
                assert_client_safe(parsed)
            except ValueError as exc:
                return envelope_err(422, str(exc), trace_id)
    return None


def _serve_page(pages_dir: Path, name: str, media_type: str, trace_id: str) -> Response:
    try:
        content = (pages_dir / name).read_bytes()
    except OSError:
        return envelope_err(404, f"static page not found: {name}", trace_id)
    return Response(content=content, media_type=media_type)


def _asset_media_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return {
        ".css": "text/css",
        ".js": "application/javascript",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".woff2": "font/woff2",
    }.get(suffix, "application/octet-stream")


def _serve_react_or_legacy(pages_dir: Path, legacy: str, trace_id: str) -> Response:
    react = _serve_page(pages_dir / "dist", "index.html", "text/html", trace_id)
    if react.status_code != 404:
        return react
    return _serve_page(pages_dir, legacy, "text/html", trace_id)


def create_app(
    routes: RouteTable | None = None,
    *,
    policy: dict | None = None,
    transport: proxy.Transport | None = None,
    bases: dict[str, str] | None = None,
    pages_dir: Path | None = None,
) -> FastAPI:
    """构建 shell。所有协作者都可注入，便于离线测试。"""
    table = routes if routes is not None else RouteTable()
    try:
        cfg = policy if policy is not None else load_policy()
    except (OSError, ValueError):
        cfg = {}
    tx = transport
    target_bases = bases
    pdir = pages_dir if pages_dir is not None else _PAGES_DIR
    app = FastAPI(title="liveHub console shell", version="2.0.0")
    app.state.shell_state = ShellState(table, cfg, tx, target_bases, pdir)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # 框架层面的校验仍须保持统一信封。
        return envelope_err(422, f"invalid request payload: {exc}", uuid.uuid4().hex)

    @app.get("/health")
    def health() -> dict:
        # 仅存活检查：恒为 200；env 反映真实运行模式。
        from shared_core.policy_config import server_snapshot

        return envelope_ok(
            {"status": "ok", "env": server_snapshot()["env"]}, uuid.uuid4().hex
        )

    @app.get("/ready")
    def ready(shell: ShellStateDep) -> Any:
        tid = uuid.uuid4().hex
        cfg = shell.cfg
        checks: dict[str, Any] = {
            "routes_loaded": len(shell.table) > 0,
            "route_count": len(shell.table),
            "upstream_probe": "skipped (shell never probes A/B)",
            **local_api.probe_local_db(cfg),
            **preview.probe(cfg),
        }
        checks["ready"] = bool(
            checks["routes_loaded"] and checks.get("audit_db_b") and checks.get("alert_db_m")
        )
        if not checks["ready"]:
            return envelope_err(503, "not ready", tid)
        return envelope_ok(checks, tid)

    async def _dispatch(request: Request, path: str, shell: ShellStateDep) -> Response:
        table, cfg, tx, target_bases = (
            shell.table, shell.cfg, shell.tx, shell.bases)
        full_path = "/api/" + path if path else "/api"
        query = dict(request.query_params)
        body = await request.body()
        raw_headers = {k.lower(): v for k, v in request.headers.items()}
        trace_id = new_trace_id(raw_headers)
        try:
            guard = _client_field_guard(full_path, query, body, trace_id)
            if guard is not None:
                return guard

            # P2：可选令牌桶。默认禁用，使现有调用方逐字节不变；
            # 以客户端 IP 为键（不含秘密）。
            client_key = request.client.host if request.client else "unknown"
            allowed, _obs = ratelimit.check(cfg, f"{client_key}|{full_path}")
            if not allowed:
                return envelope_err(429, "rate limit exceeded", trace_id)

            route = table.resolve(full_path, query)
            # Preview 是 shell 本地媒体面：提供 ACTIVE bundle 的真实
            # mp4，支持 Range 206。在目标分支之前拦截，
            # 因此绝不会尝试上游调用（零上游不变量 D-B6）。
            if full_path == "/api/preview" or full_path.startswith(PREVIEW_PREFIX):
                return preview.handle(
                    full_path, request.method, raw_headers, cfg, trace_id
                )
            if route.target == "local":
                local = local_api.handle_local(full_path, query, policy=cfg, trace_id=trace_id)
                if local is None:
                    return envelope_err(
                        404, f"no console route implemented: {full_path}", trace_id
                    )
                return JSONResponse(status_code=local.status_code, content=local.payload)

            result = await asyncio.to_thread(
                proxy.forward,
                route,
                request.method,
                query,
                body,
                raw_headers,
                transport=tx,
                bases=target_bases,
                policy=cfg,
            )
            return Response(
                content=result.content,
                status_code=result.status_code,
                headers=proxy.response_headers(result.headers),
            )
        except Exception as exc:
            # shell 自身的失败 -> 统一信封，绝不是裸 HTML 500。
            return envelope_err(
                503, f"console shell error: {type(exc).__name__}: {exc}", trace_id
            )

    async def _dispatch_root(request: Request) -> Response:
        return await _dispatch(request, "")

    app.add_api_route("/api/{path:path}", _dispatch, methods=_METHODS)
    app.add_api_route("/api", _dispatch_root, methods=_METHODS)

    @app.get("/", include_in_schema=False)
    def index(shell: ShellStateDep) -> Response:
        return _serve_react_or_legacy(shell.pdir, "console_a.html", uuid.uuid4().hex)

    @app.get("/console-a", include_in_schema=False)
    def console_a(shell: ShellStateDep) -> Response:
        return _serve_react_or_legacy(shell.pdir, "console_a.html", uuid.uuid4().hex)

    @app.get("/console-b", include_in_schema=False)
    def console_b(shell: ShellStateDep) -> Response:
        return _serve_react_or_legacy(shell.pdir, "console_b.html", uuid.uuid4().hex)

    @app.get("/assets/{asset_path:path}", include_in_schema=False)
    def react_asset(asset_path: str, shell: ShellStateDep) -> Response:
        name = Path(asset_path).name
        if name != asset_path or not name:
            return envelope_err(404, f"invalid asset path: {asset_path}", uuid.uuid4().hex)
        return _serve_page(shell.pdir / "dist" / "assets", name,
                           _asset_media_type(name), uuid.uuid4().hex)

    @app.get("/app.js", include_in_schema=False)
    def app_js(shell: ShellStateDep) -> Response:
        return _serve_page(shell.pdir, "app.js", "application/javascript",
                           uuid.uuid4().hex)

    return app


app = create_app()
