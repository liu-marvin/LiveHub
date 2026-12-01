"""集成举证：八级全链路、断点续跑、两道硬卡点、合规拒收终态、API 统一包络。

对应判据 V1/V3/V5/V8/V9/V12/V15（dry-run 自动部分）。
仅本地 DRY-RUN：临时 SQLite + tmp_path，不污染仓库 data/ 与 bundles/。
真机相关项（真实转码后验标 / ExifTool / GPU / LIVE）见 tests/REAL_VERIFY.md，
本文件不伪称通过。
"""
from __future__ import annotations

import inspect
import json
from dataclasses import replace
from pathlib import Path

import pytest

import infra.db as db
from content_factory import bundle_builder
from content_factory import job_orchestrator as orch
from content_factory.api import AppState, create_app
from content_factory.bench_gate import GateHalt
from content_factory.bench_gate import check as gate_check
from content_factory.production_scheduler import AutoPublishScheduler
from content_factory.providers.registry import bind
from infra.idem import check_and_register, stage_key
from infra.timebase import FakeClock
from shared_core.compliance_guard import compliance_check
from shared_core.provider_ports import GateResult
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import get_spec
from tests.real_deps import require_real_backends

ENVELOPE_KEYS = {"code", "message", "data", "trace_id", "ts"}


def _components(tmp_path: Path):
    """一组全新的、隔离的运行时依赖（每个用例独立，绝不复用仓库 db/bundles）。"""
    require_real_backends()
    conn = db.setup("A", db_path=tmp_path / "a.db")
    registry = load_registry()
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()
    bundles = tmp_path / "bundles"
    return conn, registry, ports, spec, clock, bundles


def _new_ctx(tmp_path: Path, count: int = 2, batch_id: str | None = None):
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    ctx = orch.dispatch_batch(conn, registry, ports, spec, str(bundles),
                              batch_id=batch_id, trigger_source="manual",
                              count=count, clock=clock)
    return ctx, conn, bundles


def _new_app_state(tmp_path: Path):
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    policy = {
        "batch_size": 2,
        "daily_target": 200,
        "capacity_headroom_min": 3.0,
        "production_window_hours": 6,
        "auto_publish_pause_threshold": 3,
        "cron_expr": "0 2 * * *",
    }
    state = AppState(conn, registry, ports, spec, bundles, clock, policy,
                     provider_mode=ports.mode)
    state.scheduler = AutoPublishScheduler(conn, registry, ports, spec, bundles,
                                           clock, policy)
    return state, conn, bundles


def _event_counts(conn, job_id: str):
    rows = conn.execute(
        "SELECT stage, attempt, event_type, COUNT(*) AS n FROM job_stage_event "
        "WHERE job_id=? GROUP BY stage, attempt, event_type", (job_id,)).fetchall()
    return {(r["stage"], r["attempt"], r["event_type"]): r["n"] for r in rows}


def _success_envelope(resp):
    """成功 = HTTP 2xx 且 code==0 且包络五键齐（错误双重判定）。"""
    body = resp.json()
    assert resp.status_code < 300, (resp.status_code, body)
    assert body.get("code") == 0, body
    assert set(body) == ENVELOPE_KEYS, body
    return body


# ---------------------------------------------------------------------------
# 组 1：八级全链路 + 断点续跑
# ---------------------------------------------------------------------------

def test_eight_stages_full_pipeline_to_published(tmp_path):
    """DRAFT->PUBLISHED 八级，每级 enter+success；bundle 含全部 clip。"""
    ctx, conn, bundles = _new_ctx(tmp_path, count=2)
    result = orch.run_batch(ctx)

    assert result["published"] == 2, result
    assert result["failed_clips"] == [], result
    assert "bundle_version" in result and result["bundle_version"]

    # 每个 job 的每一级都有 enter 与 success 事件
    for job_id in ctx.job_ids:
        for stage in orch.STAGES:
            rows = conn.execute(
                "SELECT event_type FROM job_stage_event WHERE job_id=? AND stage=?",
                (job_id, stage)).fetchall()
            kinds = {r["event_type"] for r in rows}
            assert {"enter", "success"} <= kinds, (job_id, stage, kinds)

    version_dir = bundles / result["bundle_version"]
    manifest = json.loads((version_dir / "manifest.json").read_text(encoding="utf-8"))
    assert {c["clip_id"] for c in manifest["clips"]} == set(ctx.scripts), manifest
    assert manifest["clip_count"] == len(ctx.scripts)

    assert bundle_builder.verify_bundle_dir(version_dir).ok
    active = json.loads((bundles / "active_bundle.json").read_text(encoding="utf-8"))
    assert active["bundle_version"] == result["bundle_version"]
    assert active["state"] == "active"


def test_crash_resume_retries_next_attempt_without_duplicates(tmp_path):
    """注入 RENDERED attempt=1 enter/no-success 崩溃：resume 用 attempt=2 续跑，
    已完成阶段零重复事件、cost_ledger / content_contract 无重复行。"""
    ctx, conn, bundles = _new_ctx(tmp_path, count=2)
    for j in ctx.job_ids:
        for stage in ("DRAFT", "SCRIPTED", "TTS_DONE"):
            assert orch.run_stage(ctx, j, stage, 1)["ok"]

    crashed = ctx.job_ids[0]
    row = conn.execute("SELECT clip_id FROM content_job WHERE job_id=?",
                       (crashed,)).fetchone()
    script = ctx.scripts[row["clip_id"]]
    ih = orch.compute_input_hash(script, "RENDERED")
    orch.write_stage_event(conn, crashed, "RENDERED", 1, "enter", ih)
    check_and_register(conn, stage_key(crashed, "RENDERED", 1, "enter"), "JOB",
                       {"job_id": crashed, "stage": "RENDERED", "attempt": 1})
    conn.commit()

    before = _event_counts(conn, crashed)
    frozen = {k: v for k, v in before.items()
              if k[0] in ("DRAFT", "SCRIPTED", "TTS_DONE")}

    result = orch.resume(ctx)
    assert result["published"] == 2, result

    after = _event_counts(conn, crashed)
    for k, v in frozen.items():
        assert after.get(k) == v, f"completed stage duplicated: {k}: {v} -> {after.get(k)}"
    assert ("RENDERED", 2, "enter") in after, after
    assert ("RENDERED", 2, "success") in after, after

    # 所有 8 级每个 job 恰好一次 success
    for stage in orch.STAGES:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM job_stage_event WHERE stage=? "
            "AND event_type='success'", (stage,)).fetchone()["n"]
        assert n == len(ctx.job_ids), (stage, n)

    assert conn.execute("SELECT COUNT(*) AS n FROM cost_ledger").fetchone()["n"] == len(ctx.job_ids)
    assert conn.execute("SELECT COUNT(*) AS n FROM content_contract").fetchone()["n"] == len(ctx.job_ids)
    assert bundle_builder.verify_bundle_dir(bundles / result["bundle_version"]).ok


# ---------------------------------------------------------------------------
# 组 2：两道硬卡点（bench_gate -> compliance_check 串行且不可跳过）
# ---------------------------------------------------------------------------

def test_two_serial_hard_gates_never_skipped(monkeypatch, tmp_path):
    """TTS 之前两道卡点恒执行、顺序固定，且无 skip 开关；provider 失败不洗成 passed。"""
    ctx, conn, bundles = _new_ctx(tmp_path, count=1)
    script = next(iter(ctx.scripts.values()))
    ctx.artifacts[script.clip_id] = {}

    order: list[str] = []
    real_gate, real_compliance = orch.gate_check, orch.compliance_check

    def spy_gate(spec, ports):
        order.append("bench_gate")
        return real_gate(spec, ports)

    def spy_compliance(clip, lexicon, registry, wall_ms):
        order.append("compliance_check")
        return real_compliance(clip, lexicon, registry, wall_ms)

    monkeypatch.setattr(orch, "gate_check", spy_gate)
    monkeypatch.setattr(orch, "compliance_check", spy_compliance)

    review = orch.gate_and_review(ctx, script)
    assert order == ["bench_gate", "compliance_check"], order
    assert review["check_result"] == "pass"
    assert ctx.artifacts[script.clip_id]["gate"]["passed"] is True

    # compliance_check 无 skip / test 开关：DRY-RUN 与 LIVE 执行同一套检查
    params = inspect.signature(compliance_check).parameters
    assert "skip" not in params and "test" not in params, list(params)

    # bench_gate 永不把 real-mode 失败转成 passed=True
    class FailingGate:
        def bench(self, spec):
            return GateResult(False, "real", {}, "vram exhausted")

    with pytest.raises(GateHalt):
        gate_check(ctx.spec, replace(ctx.ports, gate=FailingGate()))


def test_compliance_rejection_terminal_no_tts_no_cost_no_manifest(tmp_path):
    """合规拒收：该 job FAILED，不进 TTS、不记 cost、不写 contract/manifest、不激活。"""
    ctx, conn, bundles = _new_ctx(tmp_path, count=1)
    clip_id = next(iter(ctx.scripts))
    # 命中 advertising_law 词条（lexicon 优先级最高项），在 TTS 之前被拦下
    ctx.scripts[clip_id] = replace(ctx.scripts[clip_id],
                                  text="国家级 绝对 全网最低 包治百病")

    result = orch.run_batch(ctx)
    assert result["published"] == 0, result
    assert result.get("state") == "FAILED", result

    job_id = ctx.job_ids[0]
    row = conn.execute("SELECT state, stage FROM content_job WHERE job_id=?",
                       (job_id,)).fetchone()
    assert row["state"] == "FAILED", tuple(row)

    ev = conn.execute(
        "SELECT event_type FROM job_stage_event WHERE job_id=? AND stage='TTS_DONE'",
        (job_id,)).fetchall()
    kinds = {r["event_type"] for r in ev}
    assert "success" not in kinds, kinds
    assert "fail" in kinds, kinds

    # 未进入 TTS：无音频产物、无 render 步骤日志
    assert "audio" not in ctx.artifacts.get(clip_id, {})
    assert "render" not in ctx.step_log

    assert conn.execute("SELECT COUNT(*) AS n FROM cost_ledger").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM content_contract").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM qc_review").fetchone()["n"] == 0
    assert list(bundles.rglob("manifest.json")) == []
    assert not (bundles / "active_bundle.json").exists()


# ---------------------------------------------------------------------------
# 组 5（API 部分）：统一包络 + 错误双重判定 + 服务端字段禁传
# ---------------------------------------------------------------------------

def test_api_unified_envelope_and_client_field_guard(tmp_path):
    """{code,message,data,trace_id,ts} 统一包络；HTTP 2xx 且 code==0 才算成功；
    env/provider_mode 客户端禁传返回 422 且包络五键齐；profile=B -> 400+code 400。"""
    pytest.importorskip("fastapi.testclient")
    from fastapi.testclient import TestClient

    state, conn, bundles = _new_app_state(tmp_path)
    with TestClient(create_app(state)) as client:
        _success_envelope(client.get("/health"))
        _success_envelope(client.get("/ready"))
        st = _success_envelope(client.get("/api/status"))["data"]
        assert st["profile"] == "A" and st["env"] == "GRAY" and st["provider_mode"] == "real", st

        body = _success_envelope(client.post("/api/batch", json={
            "batch_id": "API-PIPELINE-001", "count": 2}))
        assert body["data"]["published"] == 2, body
        assert body["data"]["gate_required"] is True, body

        # request_id 重放：同 batch_id 不重复投产
        replay = _success_envelope(client.post("/api/batch", json={
            "batch_id": "API-PIPELINE-001", "count": 2}))
        assert replay["data"].get("replay") is True, replay

        # 客户端禁传服务端字段：422 + 统一包络五键齐
        for forbidden in ("env", "provider_mode"):
            bad = client.post("/api/batch", json={forbidden: "LIVE"})
            assert bad.status_code == 422, (forbidden, bad.status_code, bad.json())
            b = bad.json()
            assert set(b) == ENVELOPE_KEYS, (forbidden, b)
            assert b["code"] == 422, (forbidden, b)
            # 即便带包络，也绝非成功（HTTP 非 2xx 或 code!=0）
            assert not (bad.status_code < 300 and b.get("code") == 0)

        # 非 A profile：HTTP 400 + code 400（错误双重判定）
        err = client.get("/api/status?profile=B")
        assert err.status_code == 400, err.json()
        eb = err.json()
        assert eb["code"] == 400 and set(eb) == ENVELOPE_KEYS, eb
        assert not (err.status_code < 300 and eb.get("code") == 0)

    # 一次人工批次 + 一次 request_id 重放，不产生第二个 batch
    assert conn.execute("SELECT COUNT(*) AS n FROM content_batch").fetchone()["n"] == 1
