"""A 系统 Web 入口（端口 8767）。单一 FastAPI 应用，统一响应封装。

成功需要同时满足 HTTP 2xx 与 code == 0（错误双重判定）。
env / provider_mode 由服务端写入；客户端不能提供。
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

import infra.db as db
from infra.idem import check_and_register, make_key
from infra.monitor import probe
from infra.timebase import FakeClock, iso8601, wall_ms
from shared_core.policy_config import (
    assert_client_safe,
    load_policy,
    server_snapshot,
)
from shared_core.policy_config import (
    get as policy_get,
)
from shared_core.provider_ports import Ports
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import Spec, get_spec

from . import generation_provider as gen
from . import job_orchestrator as orch
from .generation_provider import SCENE_KEYS as _SCENE_KEYS
from .production_scheduler import AutoPublishScheduler, make_batch_id
from .providers.generation_render import GenerationRender
from .providers.registry import bind as bind_ports
from .sku_csv import parse_sku_csv, select_sku, sku_scene_params

HTTP_BY_CODE = {0: 200, 400: 400, 401: 401, 403: 403, 409: 409, 422: 422, 503: 503}


@dataclass
class AppState:
    conn: sqlite3.Connection
    registry: dict
    ports: Ports
    spec: Spec
    bundles_dir: Path
    clock: FakeClock = field(default_factory=FakeClock)
    policy: dict = field(default_factory=dict)
    scheduler: AutoPublishScheduler | None = None
    scheduler_running: bool = False
    ready: bool = False
    provider_mode: str = "real"
    schema_version: str = db.EXPECTED_SCHEMA_VERSION
    generator: gen.GenerationProvider | None = None


def envelope_ok(data: Any, trace_id: str) -> dict:
    return {"code": 0, "message": "ok", "data": data,
            "trace_id": trace_id, "ts": iso8601(wall_ms())}


def envelope_err(code: int, message: str, trace_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=HTTP_BY_CODE.get(code, 400),
        content={"code": code, "message": message, "data": None,
                 "trace_id": trace_id, "ts": iso8601(wall_ms())},
    )


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: str | None = None
    trigger_source: Literal["manual", "scheduler"] = "manual"
    count: int | None = Field(default=None, ge=1, le=200)
    room_id: str | None = None


class BundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_ids: list[str] | None = None
    bundle_version: str | None = None
    profile: Literal["bake", "alpha"] = "bake"


class RetireRequest(BaseModel):
    """显式的真实退役入口；不是静默的仅候选投影。"""
    model_config = ConfigDict(extra="forbid")
    clip_ids: list[str] = Field(default_factory=list, max_length=500)
    all_candidates: bool = False


class SceneParamsModel(BaseModel):
    """场景专属参数。字段按场景使用，未使用的字段保持空值。

    这是一个严格的 Pydantic Schema（extra='forbid'），不允许前端
    传入未定义的字段；env/provider_mode 同样被拒绝。
    """
    model_config = ConfigDict(extra="forbid")
    person_image: str | None = None
    product_image: str | None = None
    host_intro: str | None = None
    sku_csv: str | None = None
    sku_id: str | None = None
    product_price: str | None = None
    promo_price: str | None = None
    product_intro: str | None = None
    music: str | None = None
    chat_topic: str | None = None
    chat_tone: str | None = None
    course_topic: str | None = None
    key_points: str | None = None
    depth: str | None = None
    store_image: str | None = None
    store_name: str | None = None
    address: str | None = None
    package: str | None = None
    room_count: int | None = Field(default=None, ge=1, le=1000)
    suffix: str | None = None
    clip_category: Literal[
        "opening", "introduction", "demonstration", "qa", "interaction",
        "transition", "marketing", "rhythm", "fallback",
    ] | None = None
    action: str | None = Field(default=None, max_length=64)
    trigger_phrases: list[str] | None = Field(default=None, max_length=50)
    has_variable_info: bool = False
    interruptible: bool = False
    in_pose: str | None = Field(default=None, max_length=64)
    out_pose: str | None = Field(default=None, max_length=64)


class GenerationRequestModel(BaseModel):
    """模型驱动生成的运营方输入。

    图片可以是 data URI（base64）或绝对本地路径。env/provider_mode
    仍由服务端写入，并通过 extra='forbid' 在此处禁止。
    """
    model_config = ConfigDict(extra="forbid")
    theme: str = Field(default="", max_length=2000)
    person_image: str | None = None
    product_image: str | None = None
    prop_images: list[str] = Field(default_factory=list)
    background_image: str | None = None
    prompt: str | None = None
    tone: str = "professional"
    intent: str = "core"
    role: str = "core"
    topic: str | None = None
    product_id: str | None = None
    count: int = Field(default=1, ge=1, le=200)
    clip_duration_s: int = Field(default=8, ge=2, le=60)
    # V2 六场景插件：为空/缺失时保持旧版单主题行为。
    # 非空列表表示"每个选中场景生成 count 个片段"。取值按
    # 下方的规范场景枚举校验（非法键返回 422）。
    scenes: list[str] = Field(default_factory=list)
    # 场景专属参数（按当前 Tab 提交）；为空时保持旧版行为。
    scene_params: SceneParamsModel | None = None
    # 显式选择厂商渲染；'local' 保持现有路径。
    render_provider: Literal["local", "vidu", "kling", "heygen", "openmotion"] = "local"
    request_id: str | None = None


def _canon_payload(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalise_request_scenes(scenes: list[str] | None) -> list[str]:
    """校验 + 去重场景键；非法取值抛出 ValueError。

    保持为普通函数（而非 Pydantic 校验器），以便 422 响应能
    通过统一封装携带精确、运营方可读的消息。
    """
    if not scenes:
        return []
    out: list[str] = []
    for s in scenes:
        if s not in _SCENE_KEYS:
            raise ValueError(
                f"invalid scene '{s}'; allowed: {', '.join(_SCENE_KEYS)}")
        if s not in out:
            out.append(s)
    return out


def _save_image(value: str | None, dest: Path) -> str:
    """将 data URI 或已有的绝对路径持久化到 staging；返回路径。

    http(s) URL 会被拒绝（读取路径中不进行网络抓取）；已有文件路径的
    普通字符串会被复制。data:<mime>;base64,<b64> 会被解码。
    空输入返回空字符串。
    """
    if not value:
        return ""
    if value.startswith(("http://", "https://")):
        raise ValueError("remote image URLs are not accepted; upload as data URI")
    import base64
    dest.parent.mkdir(parents=True, exist_ok=True)
    if value.startswith("data:"):
        header, _, b64 = value.partition(",")
        if not header.startswith("data:image/") or not b64:
            raise ValueError("invalid image data URI")
        raw = base64.b64decode(b64, validate=False)
        suffix = header.split(";", 1)[0].split("/", 1)[-1] or "png"
        suffix = "jpg" if suffix == "jpeg" else suffix[:5]
        path = dest.with_suffix("." + suffix)
        path.write_bytes(raw)
        return str(path)
    p = Path(value)
    if not p.is_absolute() or not p.is_file():
        raise ValueError(f"image path not found or not absolute: {value}")
    suffix = p.suffix or ".png"
    path = dest.with_suffix(suffix)
    path.write_bytes(p.read_bytes())
    return str(path)


def _apply_sku_csv(params: dict[str, Any]) -> None:
    """解析选中的 SKU；CSV 文本不进入槽位，只合并其结构化描述字段。

    表单中显式填写的同名字段优先（setdefault），避免导入文件覆盖人工输入。
    """
    raw = str(params.pop("sku_csv", "") or "")
    selected = str(params.pop("sku_id", "") or "")
    if not raw:
        return
    record = select_sku(parse_sku_csv(raw), selected)
    for key, value in sku_scene_params(record).items():
        if value:
            params.setdefault(key, value)


def _materialise_request(req: "GenerationRequestModel", inputs_dir: Path) -> gen.GenerationRequest:
    params: dict[str, Any] = (
        req.scene_params.model_dump(exclude_none=True) if req.scene_params else {}
    )
    _apply_sku_csv(params)
    clip_category = str(params.pop("clip_category", "") or "")
    action = str(params.pop("action", "") or "")
    raw_phrases = params.pop("trigger_phrases", None) or []
    trigger_phrases = tuple(str(p).strip() for p in raw_phrases if str(p).strip())
    has_variable_info = bool(params.pop("has_variable_info", False))
    interruptible = bool(params.pop("interruptible", False))
    in_pose = str(params.pop("in_pose", "") or "")
    out_pose = str(params.pop("out_pose", "") or "")
    # 顶层图片字段优先（兼容旧调用方）；场景参数里的图片作为补充。
    person_value = req.person_image or params.get("person_image")
    product_value = req.product_image or params.get("product_image")
    person = _save_image(person_value, inputs_dir / "person")
    product = _save_image(product_value, inputs_dir / "product")
    background = _save_image(req.background_image, inputs_dir / "background")
    props = [_save_image(v, inputs_dir / f"prop_{i}")
             for i, v in enumerate(req.prop_images) if v]
    # 门店图属于场景素材，落盘后仅把本地路径写入 slot_values。
    store_image = _save_image(params.get("store_image"), inputs_dir / "store")
    if store_image:
        params["store_image"] = store_image
    scene_params = {k: str(v) for k, v in params.items()
                    if v is not None and v != ""}
    return gen.GenerationRequest(
        theme=req.theme or "产品展示",
        person_image=person, product_image=product,
        prop_images=[p for p in props if p], background_image=background,
        prompt=req.prompt or "", tone=req.tone, intent=req.intent, role=req.role,
        topic=req.topic or req.theme or "产品展示", product_id=req.product_id or "",
        count=req.count, clip_duration_s=req.clip_duration_s,
        scenes=_normalise_request_scenes(req.scenes),
        scene_params=scene_params,
        clip_category=clip_category,
        action=action,
        trigger_phrases=trigger_phrases,
        has_variable_info=has_variable_info,
        interruptible=interruptible,
        in_pose=in_pose,
        out_pose=out_pose,
    )


def build_default_state() -> AppState:
    policy = load_policy()
    conn = db.setup("A")
    db.assert_schema(conn)
    reg = load_registry()
    ports = bind_ports(policy=policy)
    spec = get_spec(str(policy_get("spec_profile", "bake", policy)) if "spec_profile" in policy else "bake")
    root = Path(__file__).resolve().parents[2]
    bundles = root / str(policy_get("bundles_dir", "bundles", policy))
    clock = FakeClock()
    # 生成渲染器感知图片，但在没有 asset_refs 时退化为完全一致的
    # 旧版路径，因此规则矩阵保持不变。
    ports = dataclasses.replace(ports, render=GenerationRender())
    st = AppState(conn, reg, ports, spec, bundles, clock, policy,
                  provider_mode=ports.mode, schema_version=db.current_version(conn) or "001")
    st.scheduler = AutoPublishScheduler(conn, reg, ports, spec, bundles, clock, policy)
    st.generator = gen.bind_generation(policy)
    return st


def create_app(state: AppState | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal state
        if state is None:
            state = build_default_state()
        app.state.state = state
        db.assert_schema(state.conn)
        # 自动发布是选择启用（默认 cron_enabled=false）。
        # APScheduler 后台任务仅在显式启用时启动。
        state.scheduler_running = False
        if state.scheduler is not None and bool(policy_get("cron_enabled", False, state.policy)):
            state.scheduler.start_scheduler()
            state.scheduler_running = True
        state.ready = True
        try:
            yield
        finally:
            state.ready = False
            if state.scheduler is not None:
                state.scheduler.shutdown()
            state.scheduler_running = False

    app = FastAPI(title="content-factory A / V2.0", version="2.0.0",
                  lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # 即使是框架级校验失败也必须保持统一封装；
        # 否则客户端会看到仅含 `detail` 的 HTTP 422 响应体，
        # 并误认为它是格式良好的 API 响应。
        return envelope_err(422, f"invalid request payload: {exc}", uuid.uuid4().hex)

    def st(request: Request) -> AppState:
        return request.app.state.state

    @app.get("/health")
    def health() -> dict:
        return envelope_ok(
            {"status": "ok", "env": server_snapshot()["env"]}, uuid.uuid4().hex
        )

    @app.get("/ready")
    def ready(request: Request) -> Any:
        tid = uuid.uuid4().hex
        checks = probe(st(request).conn)
        if not st(request).ready or not checks["ready"]:
            return envelope_err(503, "not ready", tid)
        return envelope_ok(checks, tid)

    @app.get("/api/status")
    def status(request: Request, profile: str = "A") -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        if profile != "A":
            return envelope_err(400, "only profile=A is implemented this round", tid)
        rows = s.conn.execute(
            "SELECT stage, COUNT(*) AS n FROM content_job GROUP BY stage"
        ).fetchall()
        stages = {r["stage"]: int(r["n"]) for r in rows}
        active = s.bundles_dir / "active_bundle.json"
        active_version = None
        if active.exists():
            active_version = json.loads(active.read_text(encoding="utf-8")).get("bundle_version")
        batches = s.conn.execute("SELECT COUNT(*) AS n FROM content_batch").fetchone()["n"]
        return envelope_ok({
            "env": server_snapshot()["env"], "provider_mode": s.provider_mode,
            "profile": profile,
            "stage_distribution": stages, "queued": stages.get("DRAFT", 0),
            "active_bundle": active_version, "batches": int(batches),
            "schema_version": s.schema_version,
            "auto_publish_paused": s.scheduler.is_paused() if s.scheduler else False,
            "scheduler_running": s.scheduler_running,
            "daily_target": policy_get("daily_target", 200, s.policy),
            "blocked": 0,
            "generation_mode": s.generator.mode if s.generator else "none",
            "generation_available": s.generator is not None,
            "product_catalog": [
                {"id": pid, "name": str(info.get("name") or pid)}
                for pid, info in sorted(s.registry["lexicon"].get("product_db", {}).items())
            ],
            "inventory": _inventory_projection(s),
        }, tid)

    def _inventory_projection(s: AppState) -> dict:
        """接入 /api/status 的只读库存周转事实。"""
        from . import inventory_turnover as inv

        now = s.clock.now_ms
        day_start = now - 86_400_000
        snap = inv.inventory_snapshot(s.conn, day_start_ms=day_start, now_ms=now)
        rotation = inv.rotation_status(s.conn, now_ms=now)
        candidates = inv.retirement_candidates(s.conn, now_ms=now)
        return {
            "snapshot": {
                "total_clips": snap.total_clips,
                "retired_clips": snap.retired_clips,
                "active_clips": snap.active_clips,
                "daily_new_clips": snap.daily_new_clips,
                "active_bundle_version": snap.active_bundle_version,
                "bundle_count": snap.bundle_count,
                "snapshot_at_ms": snap.snapshot_at_ms,
            },
            "daily_rate": inv.daily_rate(s.conn, day_start),
            "rotation": {
                "active_version": rotation.active_version,
                "newest_version": rotation.newest_version,
                "only_old_bundle": rotation.only_old_bundle,
                "reason": rotation.reason,
            },
            "retirement_candidates": list(candidates),
        }

    @app.post("/api/inventory/retire")
    def post_inventory_retire(req: RetireRequest, request: Request) -> Any:
        """真正写入 retired_at_ms；绝不只返回候选。"""
        tid = uuid.uuid4().hex
        s = st(request)
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        from . import inventory_turnover as inv

        now = s.clock.now_ms
        clip_ids = list(req.clip_ids)
        if req.all_candidates:
            clip_ids = list(dict.fromkeys(
                clip_ids + list(inv.retirement_candidates(s.conn, now_ms=now))))
        if not clip_ids:
            return envelope_err(400, "clip_ids or all_candidates is required", tid)
        result = inv.retire_clips(s.conn, clip_ids, now_ms=now)
        s.conn.commit()
        return envelope_ok(result, tid)

    @app.post("/api/batch")
    def post_batch(req: BatchRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        hours = int(policy_get("production_window_hours", 6, s.policy))
        bid = req.batch_id or make_batch_id(
            req.trigger_source, s.clock.window_floor_ms(hours),
            s.registry["versions"]["ref_data_registry"])
        key = make_key("REQ", "batch", bid)
        decision, first = check_and_register(s.conn, key, "REQ", {"route": "batch", "batch_id": bid})
        if decision == "replay":
            return envelope_ok({"replay": True, "decision": first}, tid)
        try:
            ctx = orch.dispatch_batch(
                s.conn, s.registry, s.ports, s.spec, str(s.bundles_dir),
                batch_id=bid, trigger_source=req.trigger_source, count=req.count,
                clock=s.clock, policy=s.policy,
            )
            result = orch.run_batch(ctx)
        except Exception as exc:
            return envelope_err(422, f"batch failed: {exc}", tid)
        s.conn.execute("UPDATE event_idem SET decision_json=? WHERE idem_key=?",
                       (json.dumps({"route": "batch", **result}, ensure_ascii=False,
                                   sort_keys=True, default=str), key))
        return envelope_ok({"batch_id": bid, "job_ids": ctx.job_ids,
                            "queued": len(ctx.job_ids), "gate_required": True,
                            **result}, tid)

    @app.post("/api/generate")
    def post_generate(req: GenerationRequestModel, request: Request) -> Any:
        """模型驱动生成：输入 -> Script -> 现有八阶段流水线。

        图片写入 inputs staging 目录；如果没有图片是真实文件，
        本地生成器仍产出纯文本片段（旧版路径）。
        幂等键由完整输入载荷派生。
        """
        tid = uuid.uuid4().hex
        s = st(request)
        if s.generator is None:
            return envelope_err(422, "generation provider not bound", tid)
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)
        # 在派生幂等键之前校验场景键，使非法场景
        # 绝不会注册被污染的 batch id。
        try:
            scenes = _normalise_request_scenes(req.scenes)
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)

        # 厂商渲染选择：缺少 key 时显式失败（422），
        # 绝不静默回退到本地。'local' 保持现有八阶段路径。
        from shared_core.provider_ports import ProviderUnavailable

        # OpenMotion 走独立旁路：参考视频复刻 → 导出 MP4，
        # 不进入八阶段 TTS/render 流水线（产物需人工审核后入库）。
        if req.render_provider == "openmotion":
            from .providers.openmotion_render import OpenMotionError, OpenMotionJob
            from .providers.openmotion_render import render as om_render
            if len(scenes) != 1:
                return envelope_err(
                    422, "openmotion requires exactly one scene", tid)
            om_params = (
                req.scene_params.model_dump(exclude_none=True)
                if req.scene_params else {}
            )
            try:
                _apply_sku_csv(om_params)
            except ValueError as exc:
                return envelope_err(422, f"invalid scene params: {exc}", tid)
            try:
                done = om_render(OpenMotionJob(
                    job_id=tid, scene=scenes[0],
                    title=req.theme or "场景视频",
                    requirements=req.prompt or "",
                    params={k: str(v) for k, v in om_params.items()},
                ), str(s.bundles_dir / ".openmotion"))
            except (OpenMotionError, ProviderUnavailable) as exc:
                return envelope_err(422, str(exc), tid)
            return envelope_ok({
                "batch_id": f"om-{tid[:16]}",
                "generation_mode": "openmotion",
                "render_provider": "openmotion",
                "pipeline": "openmotion_bypass",
                "scenes": [{"key": scenes[0], "label": gen.SCENE_LABELS.get(scenes[0], scenes[0])}],
                "openmotion_job": {
                    "project_id": done.project_id,
                    "result_path": done.result_path,
                    "scene": done.scene,
                },
            }, tid)

        from .providers.vendor_render import RenderJob, bind_render_provider

        render = bind_render_provider(req.render_provider)
        vendor_job: dict[str, Any] | None = None
        if req.render_provider != "local":
            try:
                submitted = render.submit(RenderJob(
                    job_id=tid, clip_id=req.render_provider,
                    text=req.prompt or req.theme, avatar_image=req.person_image or "",
                ))
                vendor_job = {"provider": submitted.provider,
                              "task_id": submitted.task_id,
                              "status": submitted.status}
            except ProviderUnavailable as exc:
                return envelope_err(422, str(exc), tid)

        # 从请求载荷派生稳定的 batch id（可重放）。
        # ``scenes`` 是 model_dump() 的一部分，因此不同场景组合
        # 自然映射到不同的 batch id。
        payload = _canon_payload(req.model_dump())
        bid = "gen-" + __import__("hashlib").sha256(payload.encode("utf-8")).hexdigest()[:16]
        inputs_dir = s.bundles_dir / ".inputs" / bid
        try:
            gen_req = _materialise_request(req, inputs_dir)
        except Exception as exc:
            return envelope_err(422, f"invalid scene params: {exc}", tid)

        # 幂等重放：成功/已发布的批次返回存储的结果。
        # FAILED 批次不是已完成的结果：永远重放它
        # 会把运营方困在旧的代码 bug 上（例如已修复的
        # ffmpeg -map 顺序），无法重试。因此我们允许
        # 有限次重跑：从载荷加当前代码版本派生新的
        # 尝试 batch id，同时保留所有成功批次的幂等性。
        # 不删除或修改任何已有 DB 行。
        existing = s.conn.execute(
            "SELECT state FROM content_batch WHERE batch_id=?", (bid,)).fetchone()
        if existing is not None and existing["state"] != "FAILED":
            return envelope_ok({"replay": True, "batch_id": bid,
                                "state": existing["state"],
                                "generation_mode": s.generator.mode}, tid)
        if existing is not None and existing["state"] == "FAILED":
            import hashlib
            retry_marker = f"{payload}|{gen.GEN_PROVIDER_VERSION}|render-v2"
            bid = "gen-" + hashlib.sha256(retry_marker.encode("utf-8")).hexdigest()[:16]
            inputs_dir = s.bundles_dir / ".inputs" / bid
            # 给 clip_ids 加盐，使重试绝不与历史批次的
            # contract_id / qc_review 行冲突。FAILED 批次本身
            # 原样保留作为证据。
            salt = bid.replace("-", "")[:10]
            gen_req = _materialise_request(
                req.model_copy(update={"scenes": scenes}), inputs_dir)
            gen_req = dataclasses.replace(gen_req, idempotency_salt=salt)
            retry_row = s.conn.execute(
                "SELECT state FROM content_batch WHERE batch_id=?", (bid,)).fetchone()
            if retry_row is not None and retry_row["state"] != "FAILED":
                return envelope_ok({"replay": True, "batch_id": bid,
                                    "state": retry_row["state"],
                                    "generation_mode": s.generator.mode}, tid)

        out_dir = s.bundles_dir / f".staging-{bid.replace('-', '')[:12]}" / "clips"

        # SSE 检查：Accept 头决定返回模式
        accept_header = request.headers.get("accept", "")
        wants_sse = "text/event-stream" in accept_header
        has_agenerate = hasattr(s.generator, "agenerate") and callable(getattr(s.generator, "agenerate", None))

        # SSE 流式响应分支
        if wants_sse and has_agenerate:
            import json as _json

            from starlette.responses import StreamingResponse

            async def event_stream():
                try:
                    agen = s.generator.agenerate(gen_req, str(out_dir))
                    scripts_list: list = []
                    async for event in agen:
                        # script_done 事件：只转发
                        # done 事件包含 scripts 列表，用于后续流水线
                        if event["type"] == "done" and "scripts" in event:
                            scripts_list = event["scripts"]
                        yield f"data: {_json.dumps(event, ensure_ascii=False)}\n\n"

                    # 有 scripts 时统一进入流水线
                    if scripts_list:
                        try:
                            # 使用 helper 函数重建 Script 对象
                            script_objects = [
                                gen._make_script_from_info(gen_req, s, str(out_dir), idx=i)
                                for i, s in enumerate(scripts_list)
                            ]
                            ctx = orch.dispatch_custom(
                                s.conn, s.registry, s.ports, s.spec, str(s.bundles_dir),
                                script_objects, batch_id=bid, trigger_source="manual", clock=s.clock,
                                policy=s.policy)
                            orch.run_batch(ctx)
                            final_event = {
                                "type": "done",
                                "batch_id": bid,
                                "job_ids": ctx.job_ids,
                            }
                            yield f"data: {_json.dumps(final_event, ensure_ascii=False)}\n\n"
                        except Exception as exc:
                            err_payload = {"type": "error", "message": f"pipeline failed: {exc}"}
                            yield f"data: {_json.dumps(err_payload, ensure_ascii=False)}\n\n"
                except gen.GenerationError as exc:
                    err_payload = {"type": "error", "message": f"generation failed: {exc}"}
                    yield f"data: {_json.dumps(err_payload, ensure_ascii=False)}\n\n"
                except Exception as exc:
                    err_payload = {"type": "error", "message": f"unexpected error: {exc}"}
                    yield f"data: {_json.dumps(err_payload, ensure_ascii=False)}\n\n"

            return StreamingResponse(event_stream(), media_type="text/event-stream")

        # 同步非 SSE 分支（原有逻辑）
        try:
            scripts = s.generator.generate(gen_req, str(out_dir))
        except gen.GenerationError as exc:
            return envelope_err(422, f"generation failed: {exc}", tid)
        try:
            ctx = orch.dispatch_custom(
                s.conn, s.registry, s.ports, s.spec, str(s.bundles_dir),
                scripts, batch_id=bid, trigger_source="manual", clock=s.clock,
                policy=s.policy)
            result = orch.run_batch(ctx)
        except Exception as exc:
            return envelope_err(422, f"generation pipeline failed: {exc}", tid)
        resp: dict[str, Any] = {
            "batch_id": bid,
            "job_ids": ctx.job_ids,
            "generation_mode": s.generator.mode,
            "clips_requested": len(scripts),
            "render_provider": req.render_provider,
            "vendor_job": vendor_job,
        }
        if scenes:
            # 按场景细分，便于控制台显示"每个场景得到 N 个"。
            resp["scenes"] = [
                {"key": sc, "label": gen.SCENE_LABELS.get(sc, sc),
                 "clips": req.count}
                for sc in scenes
            ]
            resp["per_scene_count"] = req.count
        return envelope_ok({**resp, **result}, tid)

    @app.post("/api/bundle")
    def post_bundle(req: BundleRequest, request: Request) -> Any:
        tid = uuid.uuid4().hex
        s = st(request)
        active = s.bundles_dir / "active_bundle.json"
        if not active.exists():
            return envelope_err(422, "no ACTIVE bundle yet", tid)
        payload = json.loads(active.read_text(encoding="utf-8"))
        version = req.bundle_version or payload["bundle_version"]
        row = s.conn.execute(
            "SELECT clip_count, implicit_label_count, checksums_sha256 FROM bundle_version "
            "WHERE bundle_version=?", (version,),
        ).fetchone()
        return envelope_ok({
            "bundle_version": version,
            "sha256": payload["content_sha256"],
            "clip_count": int(row["clip_count"]) if row else 0,
            "checksums_sha256": row["checksums_sha256"] if row else None,
            "ai_label_required": True,
            "implicit_label_count": int(row["implicit_label_count"]) if row else 0,
            "profile": req.profile,
        }, tid)

    # 静态路由已在上方注册；不存在通配前缀路由，
    # 因此 /api/batch 绝不会被 /api/bundle 式的前缀匹配吞掉。
    return app


app = create_app()
