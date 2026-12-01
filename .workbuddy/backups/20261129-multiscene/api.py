"""System A Web entry (port 8767). Single FastAPI app, unified envelope.

Success requires BOTH HTTP 2xx AND code == 0 (error double-judgement).
env / provider_mode are server-written; clients cannot supply them.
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
)
from shared_core.policy_config import (
    get as policy_get,
)
from shared_core.provider_ports import Ports
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import Spec, get_spec

from . import generation_provider as gen
from . import job_orchestrator as orch
from .production_scheduler import AutoPublishScheduler, make_batch_id
from .providers.generation_render import GenerationRender
from .providers.registry import bind as bind_ports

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
    provider_mode: str = "dry_run"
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


class GenerationRequestModel(BaseModel):
    """Operator inputs for model-driven generation.

    Images may be data URIs (base64) or absolute local paths. env/provider_mode
    remain server-written and are forbidden here via extra='forbid'.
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
    request_id: str | None = None


def _canon_payload(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _save_image(value: str | None, dest: Path) -> str:
    """Persist a data URI or existing absolute path into staging; return path.

    http(s) URLs are rejected (no network fetch in the read path); a plain
    string that is an existing file path is copied. data:<mime>;base64,<b64>
    is decoded. Empty input returns empty string.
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


def _materialise_request(req: "GenerationRequestModel", inputs_dir: Path) -> gen.GenerationRequest:
    person = _save_image(req.person_image, inputs_dir / "person")
    product = _save_image(req.product_image, inputs_dir / "product")
    background = _save_image(req.background_image, inputs_dir / "background")
    props = [_save_image(v, inputs_dir / f"prop_{i}")
             for i, v in enumerate(req.prop_images) if v]
    return gen.GenerationRequest(
        theme=req.theme or "产品展示",
        person_image=person, product_image=product,
        prop_images=[p for p in props if p], background_image=background,
        prompt=req.prompt or "", tone=req.tone, intent=req.intent, role=req.role,
        topic=req.topic or req.theme or "产品展示", product_id=req.product_id or "",
        count=req.count, clip_duration_s=req.clip_duration_s,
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
    # Generation render is image-aware but degrades to the exact legacy path
    # when no asset_refs are present, so the rule matrix stays unchanged.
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
        # P2: auto-publish is opt-in (cron_enabled=false by default). Starting
        # the APScheduler background job only when explicitly enabled keeps the
        # DRY_RUN/test baseline unchanged.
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

    app = FastAPI(title="content-factory A / V2.0 DRY-RUN", version="2.0.0",
                  lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # Even framework-level validation failures must keep the unified
        # envelope; otherwise a client could see HTTP 422 with a bare `detail`
        # body and mistake it for a well-formed API response.
        return envelope_err(422, f"invalid request payload: {exc}", uuid.uuid4().hex)

    def st(request: Request) -> AppState:
        return request.app.state.state

    @app.get("/health")
    def health() -> dict:
        return envelope_ok({"status": "ok", "env": "DRY_RUN"}, uuid.uuid4().hex)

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
            "env": "DRY_RUN", "provider_mode": s.provider_mode, "profile": profile,
            "stage_distribution": stages, "queued": stages.get("DRAFT", 0),
            "active_bundle": active_version, "batches": int(batches),
            "schema_version": s.schema_version,
            "auto_publish_paused": s.scheduler.is_paused() if s.scheduler else False,
            "scheduler_running": s.scheduler_running,
            "daily_target": policy_get("daily_target", 200, s.policy),
            "blocked": 0,
            "generation_mode": s.generator.mode if s.generator else "none",
            "generation_available": s.generator is not None,
        }, tid)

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
        """Model-driven generation: inputs -> Scripts -> existing 8-stage pipeline.

        Images are written into an inputs staging dir; if no image is a real
        file the local generator still produces text-only clips (legacy path).
        Idempotency key is derived from the full input payload.
        """
        tid = uuid.uuid4().hex
        s = st(request)
        if s.generator is None:
            return envelope_err(422, "generation provider not bound", tid)
        try:
            assert_client_safe(req.model_dump())
        except ValueError as exc:
            return envelope_err(422, str(exc), tid)

        # Derive a stable batch id from the request payload (replay-safe).
        payload = _canon_payload(req.model_dump())
        bid = "gen-" + __import__("hashlib").sha256(payload.encode("utf-8")).hexdigest()[:16]
        inputs_dir = s.bundles_dir / ".inputs" / bid
        try:
            gen_req = _materialise_request(req, inputs_dir)
        except Exception as exc:
            return envelope_err(422, f"invalid image input: {exc}", tid)

        # Idempotent: a replayed batch id returns the existing outcome.
        existing = s.conn.execute(
            "SELECT state FROM content_batch WHERE batch_id=?", (bid,)).fetchone()
        if existing is not None:
            return envelope_ok({"replay": True, "batch_id": bid,
                                "state": existing["state"],
                                "generation_mode": s.generator.mode}, tid)

        out_dir = s.bundles_dir / f".staging-{bid.replace('-', '')[:12]}" / "clips"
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
        return envelope_ok({"batch_id": bid, "job_ids": ctx.job_ids,
                            "generation_mode": s.generator.mode,
                            "clips_requested": len(scripts), **result}, tid)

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

    # Static routes are registered above; no catch-all prefix route exists,
    # so /api/batch can never be swallowed by /api/bundle-style prefix matching.
    return app


app = create_app()
