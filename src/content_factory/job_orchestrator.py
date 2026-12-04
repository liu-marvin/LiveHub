"""八阶段 Job 状态机 + 幂等 + 崩溃恢复。

顺序契约：每个阶段在任何副作用之前写入 `enter` 事件；
状态推进只在副作用成功后发生。两者之间崩溃会留下没有
`success` 的 `enter`，resume() 检测到后用下一次尝试重跑（<=2）。
重放同一个 idem key 是空操作。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from infra import alerter
from infra.idem import check_and_register, stage_idem_key, stage_key
from infra.timebase import FakeClock, mono_delta_ms, mono_ns, wall_ms
from shared_core.compliance_guard import compliance_check
from shared_core.policy_config import get as policy_get
from shared_core.provider_ports import MediaArtifact, Ports, Script
from shared_core.unified_spec import Spec

from . import bundle_builder, cost_ledger, license_ledger
from .bench_gate import check as gate_check
from .expansion_matrix import MatrixCapacityError, assert_capacity, expand

STAGES = ("DRAFT", "SCRIPTED", "TTS_DONE", "RENDERED", "NORMALIZED",
          "COMPOSED", "QC_PASSED", "PUBLISHED")
# 每片段生产阶段：每个片段产出自己的媒体制品。
PRE_STAGES = STAGES[:5]
# 批次级里程碑：不可变 bundle 只构建一次，在所有片段
# 都达到 NORMALIZED 之后，随后每个 job 记录自己的阶段事件。
# COMPOSED 绝不能放在每片段的 PRE_STAGES 循环内：
# 在那里构建 bundle 只能看到已处理的片段（不完整 bundle）。
BUNDLE_STAGES = STAGES[5:]


class ComplianceRejected(RuntimeError):
    """合规失败对该片段是终态；绝不重试进入 TTS。"""


@dataclass
class JobContext:
    conn: sqlite3.Connection
    registry: dict
    ports: Ports
    spec: Spec
    batch_id: str
    bundles_dir: Path
    clock: FakeClock
    trigger_source: str = "manual"
    job_ids: list[str] = field(default_factory=list)
    scripts: dict[str, Script] = field(default_factory=dict)
    artifacts: dict[str, dict] = field(default_factory=dict)
    bundle_result: bundle_builder.BundleResult | None = None
    provider_mode: str = "real"
    step_log: list[str] = field(default_factory=list)

    @property
    def clips_dir(self) -> Path:
        return self.bundles_dir / f".staging-{self.batch_id.replace('-', '')[:12]}" / "clips"


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def compute_input_hash(script: Script, stage: str) -> str:
    return _digest(stage, script.clip_id, script.text, script.template_id, script.variant_id)


def _script_from_dict(d: dict) -> Script:
    d = dict(d)
    d["product_numbers"] = tuple(d.get("product_numbers", []))
    # 向前/向后兼容：V2 之后新增的可选字段在持久化行中
    # 可能缺失，因此用 dataclass 默认值填充。
    fields = Script.__dataclass_fields__
    kwargs = {}
    for k, f in fields.items():
        if k in d:
            kwargs[k] = d[k]
        elif f.default is not dataclasses.MISSING:
            kwargs[k] = f.default
        elif f.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
            kwargs[k] = f.default_factory()  # type: ignore[misc]
    return Script(**kwargs)


def _media_from_dict(d: dict) -> MediaArtifact:
    return MediaArtifact(**{k: d[k] for k in MediaArtifact.__dataclass_fields__})


def write_stage_event(conn: sqlite3.Connection, job_id: str, stage: str,
                      attempt: int, event_type: str, input_hash: str,
                      output_ref: str | None = None, elapsed_ms: int | None = None) -> None:
    now = wall_ms()
    conn.execute(
        "INSERT OR IGNORE INTO job_stage_event"
        "(idem_key,stage_idem_key,job_id,stage,attempt,event_type,input_hash,"
        " output_ref,elapsed_ms,occurred_at_ms,created_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (stage_key(job_id, stage, attempt, event_type),
         stage_idem_key(job_id, stage, attempt), job_id, stage, attempt, event_type,
         input_hash, output_ref, elapsed_ms, now, now),
    )


def _has_success(conn: sqlite3.Connection, job_id: str, stage: str, attempt: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM job_stage_event WHERE job_id=? AND stage=? AND attempt=? "
        "AND event_type='success' LIMIT 1", (job_id, stage, attempt),
    ).fetchone()
    return row is not None


def _pending_stage(conn: sqlite3.Connection, job_id: str) -> tuple[str, int] | None:
    """最新的无 `success` 的 `enter` => 阶段执行中崩溃。"""
    rows = conn.execute(
        "SELECT stage,attempt,event_type FROM job_stage_event WHERE job_id=? "
        "ORDER BY occurred_at_ms,idem_key", (job_id,),
    ).fetchall()
    pending: dict[tuple[str, int], set[str]] = {}
    for r in rows:
        pending.setdefault((r["stage"], r["attempt"]), set()).add(r["event_type"])
    for (stage, attempt), kinds in sorted(pending.items(), key=lambda x: (x[0][1], x[0][0])):
        if "enter" in kinds and "success" not in kinds and "fail" not in kinds:
            return stage, attempt
    return None


def gate_and_review(ctx: JobContext, script: Script) -> dict:
    """SCRIPTED 与 TTS_DONE 之间的两个串行硬检查点。"""
    g = gate_check(ctx.spec, ctx.ports)          # 1. bench_gate
    clip = {"text": script.text, "product_id": script.product_id,
            "product_numbers": list(script.product_numbers),
            "has_variable_info": script.has_variable_info}
    r = compliance_check(clip, ctx.registry["lexicon"], ctx.registry,
                         ctx.clock.now_ms)        # 2. compliance_check
    if not r.passed:
        raise ComplianceRejected(f"{r.matched_rule}: clip {script.clip_id} rejected before TTS")
    ctx.artifacts[script.clip_id]["gate"] = {
        "mode": g.mode, "passed": g.passed, "reason": g.reason,
    }
    return r.review


def _persist_output(ctx: JobContext, job_id: str, script: Script) -> None:
    payload = {"script": script.to_dict(), "artifacts": ctx.artifacts[script.clip_id]}
    ctx.conn.execute(
        "UPDATE content_job SET output_ref=?, updated_at_ms=? WHERE job_id=?",
        (_canon(payload), wall_ms(), job_id),
    )


def _execute(ctx: JobContext, job_id: str, stage: str, script: Script) -> dict:
    art = ctx.artifacts.setdefault(script.clip_id, {})
    if stage == "DRAFT":
        return {"stage": stage}
    if stage == "SCRIPTED":
        return {"stage": stage, "script": script.to_dict()}
    if stage == "TTS_DONE":
        review = gate_and_review(ctx, script)   # 绝不可跳过，绝不在 TTS 之后
        art["review"] = review
        audio = ctx.ports.tts.synthesize(script, str(ctx.clips_dir))
        art["audio"] = asdict(audio)
        ctx.step_log.append("render")
        return {"stage": stage, "review": review}
    if stage == "RENDERED":
        from shared_core.provider_ports import AudioArtifact
        audio = AudioArtifact(**art["audio"])
        video = ctx.ports.render.render(script, audio, ctx.spec, str(ctx.clips_dir))
        art["video"] = asdict(video)
        return {"stage": stage}
    if stage == "NORMALIZED":
        from shared_core.provider_ports import VideoArtifact
        video = VideoArtifact(**art["video"])
        media = ctx.ports.normalizer.transcode(video, ctx.spec, str(ctx.clips_dir))
        art["media"] = asdict(media)
        ctx.step_log.append("transcode")
        return {"stage": stage, "media_sha256": media.sha256}
    if stage in BUNDLE_STAGES:
        # 幂等：publish() 在这些阶段运行之前已构建一次 bundle。
        # 此分支是重放/重入时的防御性回退。
        _ensure_bundle(ctx)
        return {"stage": stage, "bundle_version": ctx.bundle_result.version}
    raise ValueError(f"unknown stage: {stage}")


def run_stage(ctx: JobContext, job_id: str, stage: str, attempt: int = 1) -> dict:
    row = ctx.conn.execute("SELECT * FROM content_job WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise KeyError(f"job not found: {job_id}")
    if row["state"] == "FAILED":
        return {"ok": False, "reason": "terminal FAILED", "replay": True}
    script = ctx.scripts.get(row["clip_id"])
    if script is None:
        ref = json.loads(row["output_ref"] or "{}")
        script = _script_from_dict(ref["script"])
        ctx.scripts[row["clip_id"]] = script
        ctx.artifacts[row["clip_id"]] = ref.get("artifacts", {})
    ih = compute_input_hash(script, stage)
    status, first = check_and_register(
        ctx.conn, stage_key(job_id, stage, attempt, "enter"), "JOB",
        {"job_id": job_id, "stage": stage, "attempt": attempt},
    )
    if status == "replay":
        return {"ok": True, "replay": True, "decision": first, "stage": stage}

    started = mono_ns()
    write_stage_event(ctx.conn, job_id, stage, attempt, "enter", ih)
    try:
        out = _execute(ctx, job_id, stage, script)
    except ComplianceRejected as exc:
        write_stage_event(ctx.conn, job_id, stage, attempt, "fail", ih, str(exc))
        ctx.conn.execute(
            "UPDATE content_job SET state='FAILED', stage='FAILED', attempts=?, "
            "last_event_ms=?, updated_at_ms=? WHERE job_id=?",
            (min(2, attempt), wall_ms(), wall_ms(), job_id),
        )
        return {"ok": False, "reason": str(exc), "stage": stage, "compliance": True}
    except Exception as exc:
        write_stage_event(ctx.conn, job_id, stage, attempt, "fail", ih, str(exc))
        if attempt >= 2:
            ctx.conn.execute("UPDATE content_job SET state='FAILED', stage='FAILED', "
                             "attempts=2, updated_at_ms=? WHERE job_id=?", (wall_ms(), job_id))
        else:
            ctx.conn.execute("UPDATE content_job SET attempts=?, updated_at_ms=? WHERE job_id=?",
                             (attempt, wall_ms(), job_id))
        return {"ok": False, "reason": str(exc), "stage": stage}
    elapsed = mono_delta_ms(started)
    write_stage_event(ctx.conn, job_id, stage, attempt, "success", ih,
                      _canon(out), elapsed)
    _persist_output(ctx, job_id, script)
    ctx.conn.execute(
        "UPDATE content_job SET stage=?, state=?, input_hash=?, last_event_ms=?, "
        "updated_at_ms=? WHERE job_id=?",
        (stage, "PUBLISHED" if stage == "PUBLISHED" else "RUNNING", ih,
         wall_ms(), wall_ms(), job_id),
    )
    return {"ok": True, "replay": False, "stage": stage, "output": out}


def _ensure_bundle(ctx: JobContext) -> bundle_builder.BundleResult:
    if ctx.bundle_result is not None:
        return ctx.bundle_result
    records: list[bundle_builder.JobRecord] = []
    for clip_id, art in sorted(ctx.artifacts.items()):
        if "media" not in art or "review" not in art:
            continue
        script = ctx.scripts[clip_id]
        records.append(bundle_builder.JobRecord(
            clip_id, script, _media_from_dict(art["media"]), art["review"]))
    if not records:
        raise RuntimeError("no normalized clips available for bundle build")
    ctx.bundle_result = bundle_builder.build(
        records, ctx.registry, ctx.ports, ctx.spec, str(ctx.bundles_dir),
        ctx.batch_id, ctx.clock.now_ms, ctx.provider_mode,
    )
    ctx.step_log.append("label")
    ctx.step_log.append("verify_label")
    ctx.step_log.append("checksums")
    ctx.step_log.append("pack")
    return ctx.bundle_result


def _persist_contracts(ctx: JobContext, ok_jobs: list[str]) -> None:
    assert ctx.bundle_result is not None
    now = wall_ms()
    for c in ctx.bundle_result.contracts:
        sem, media = c["semantic"], c["media"]
        ctx.conn.execute(
            "INSERT OR IGNORE INTO content_contract"
            "(contract_id,clip_id,schema_version,spec_profile,semantic_intent,semantic_role,"
            " semantic_topic,bundle_version,ref_versions_json,media_sha256,media_fps,seam_ms,"
            " produced_by,transcript_speech,transcript_product,compliance_review,review_mark,"
            " implicit_label_json,ai_label_required,license_id,created_at_ms,updated_at_ms)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (c["contract_id"], sem["clip_id"], c["schema_version"], c["spec_profile"],
             sem["intent"], sem["role"], sem["topic"], c["bundle_version"],
             _canon(c["ref_versions_json"]), media["sha256"], media["fps"],
             sem["in_seam_ms"], c["produced_by"], sem["transcript"]["speech"],
             sem["transcript"]["product"], "pass", _canon(c["compliance"]["review"]),
             _canon(media["implicit_label"]), 1, c["license"]["license_id"], now, now),
        )
        ctx.conn.execute(
            "INSERT INTO qc_review"
            "(review_id,clip_id,job_id,contract_id,spec_profile,checks_json,result,"
            " implicit_label_checked,reviewer,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (_digest(c["contract_id"], "qc"), sem["clip_id"], None, c["contract_id"],
             c["spec_profile"], _canon({"label": True, "media_sha256": True}),
             "pass", 1, "auto", now, now),
        )
        ctx.conn.execute(
            "INSERT OR IGNORE INTO clip_hash_archive"
            "(clip_id,media_sha256,contract_id,bundle_version,created_at_ms) VALUES(?,?,?,?,?)",
            (sem["clip_id"], media["sha256"], c["contract_id"], c["bundle_version"], now),
        )
    for job_id in ok_jobs:
        # P2：经由账本的唯一写入方，同时保持
        # 精确的幂等键（"job_id|batch_id" 的 sha256）和预算标签。
        cost_ledger.record(
            ctx.conn, ctx.batch_id, job_id, "ffmpeg", None,
            _canon({"stage": "normalize"}),
            provider_mode=ctx.provider_mode,
            cost_id="cost-" + _digest(job_id, ctx.batch_id)[:32],
        )


def _bundle_attempt(ctx: JobContext, job_id: str, stage: str, resume: bool) -> int:
    """恢复时，崩溃的 bundle 阶段（有 enter 无 success/fail）必须用
    下一次尝试重试：复用 attempt=1 会命中同一个 idem 键，
    作为空操作重放而短路，使该阶段停留在未完成状态。
    """
    if not resume:
        return 1
    pending = _pending_stage(ctx.conn, job_id)
    if pending and pending[0] == stage and pending[1] < 2:
        return pending[1] + 1
    return 1


def publish(ctx: JobContext, resume: bool = False) -> dict:
    """批次级 COMPOSED -> QC_PASSED -> PUBLISHED，每个 job 记录事件。

    bundle 是批次级制品：在每个成功的片段都达到 NORMALIZED 后
    只构建一次，因此包含完整片段集合。T-13 成立：
    label 是最后一个 write_media，checksums/pack 只读，activate 是
    单次 fs_pointer 替换。
    """
    ok_jobs = []
    for j in ctx.job_ids:
        row = ctx.conn.execute("SELECT state,clip_id FROM content_job WHERE job_id=?", (j,)).fetchone()
        if row["state"] == "FAILED" or "media" not in ctx.artifacts.get(row["clip_id"], {}):
            continue
        ok_jobs.append(j)
    if not ok_jobs:
        ctx.conn.execute("UPDATE content_batch SET state='FAILED', updated_at_ms=? WHERE batch_id=?",
                         (wall_ms(), ctx.batch_id))
        return {"batch_id": ctx.batch_id, "published": 0, "state": "FAILED"}

    bundle = _ensure_bundle(ctx)
    # P2：hard-offline 闸门。自上次发布以来过期的任何许可证
    # 都会拒绝整个 bundle；账本无行时为空操作。
    license_ids = [c["license"]["license_id"] for c in bundle.contracts]
    expired = license_ledger.enforce(ctx.conn, license_ids, ctx.clock.now_ms)
    if expired:
        ctx.conn.execute("UPDATE content_batch SET state='FAILED', updated_at_ms=? WHERE batch_id=?",
                         (wall_ms(), ctx.batch_id))
        return {"batch_id": ctx.batch_id, "published": 0, "state": "FAILED",
                "reason": "license hard_offline", "expired_licenses": expired}
    for j in ok_jobs:
        r = run_stage(ctx, j, "COMPOSED", _bundle_attempt(ctx, j, "COMPOSED", resume))
        if not r.get("ok") and not r.get("replay"):
            raise RuntimeError(f"COMPOSED failed for {j}: {r.get('reason')}")
    vr = bundle_builder.verify_bundle_dir(bundle.path)
    if not vr.ok:
        raise RuntimeError(f"bundle verify failed, whole bundle rejected: {vr.reason}")
    for j in ok_jobs:
        run_stage(ctx, j, "QC_PASSED", _bundle_attempt(ctx, j, "QC_PASSED", resume))
    active = bundle_builder.activate(ctx.conn, bundle, str(ctx.bundles_dir),
                                     ctx.clock.now_ms)
    ctx.step_log.append("activate")
    for j in ok_jobs:
        run_stage(ctx, j, "PUBLISHED", _bundle_attempt(ctx, j, "PUBLISHED", resume))
    _persist_contracts(ctx, ok_jobs)
    ctx.conn.execute(
        "UPDATE content_batch SET state='PUBLISHED', clip_count=?, updated_at_ms=? WHERE batch_id=?",
        (len(bundle.contracts), wall_ms(), ctx.batch_id),
    )
    return {
        "batch_id": ctx.batch_id,
        "published": len(bundle.contracts),
        "failed_clips": bundle.failed_clips,
        "bundle_version": bundle.version,
        "content_sha256": bundle.content_sha256,
        "active": active["bundle_version"],
        "step_log": ctx.step_log,
    }


def run_batch(ctx: JobContext, resume: bool = False) -> dict:
    """运行 5 个每片段生产阶段，然后发布批次级 bundle。
    `resume=True` 用下一次尝试重跑崩溃的阶段；
    已完成的阶段通过相同 idem 键短路（不重复工作，
    不重复计费）。
    """
    for job_id in ctx.job_ids:
        pending = _pending_stage(ctx.conn, job_id) if resume else None
        for stage in PRE_STAGES:
            attempt = 1
            if pending and pending[0] == stage and pending[1] < 2:
                attempt = pending[1] + 1
            r = run_stage(ctx, job_id, stage, attempt)
            if not r.get("ok") and not r.get("replay"):
                break
    return publish(ctx, resume=resume)


def resume(ctx: JobContext) -> dict:
    return run_batch(ctx, resume=True)


def dispatch_batch(conn: sqlite3.Connection, registry: dict, ports: Ports,
                   spec: Spec, bundles_dir: str | Path,
                   batch_id: str | None = None, trigger_source: str = "manual",
                   count: int | None = None, clock: FakeClock | None = None,
                   policy: dict | None = None) -> JobContext:
    """APScheduler 与手动 POST /api/batch 的单一入口。"""
    from infra.idem import make_key
    clock = clock or FakeClock()
    size = int(count or policy_get("batch_size", 20, policy))
    floor = clock.window_floor_ms(int(policy_get("production_window_hours", 6, policy)))
    bid = batch_id or make_key("BND", trigger_source, str(floor),
                               registry["versions"]["ref_data_registry"], "default")
    row = conn.execute("SELECT job_ids_json FROM content_batch WHERE batch_id=?", (bid,)).fetchone()
    if row is not None:
        ctx = _context(conn, registry, ports, spec, bundles_dir, bid, clock, trigger_source)
        ctx.job_ids = json.loads(row["job_ids_json"])
        return ctx

    try:
        assert_capacity(registry, int(policy_get("daily_target", 200, policy)),
                        float(policy_get("capacity_headroom_min", 3.0, policy)))
    except MatrixCapacityError as exc:
        alerter.emit(conn, event_type="probe", action="matrix_capacity",
                     reason=str(exc), result="error", subject_id=bid)
        raise
    offset = conn.execute("SELECT COUNT(*) AS n FROM content_job").fetchone()["n"]
    staging = Path(bundles_dir) / f".staging-{bid.replace('-', '')[:12]}" / "clips"
    scripts = expand(registry, size, offset, str(staging))
    job_ids = [f"job-{bid.replace('-', '')[:12]}-{i:04d}" for i in range(size)]
    now = wall_ms()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO content_batch"
            "(batch_id,trigger_source,spec_profile,state,clip_count,job_ids_json,"
            " consecutive_failures,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?)",
            (bid, trigger_source, spec.profile, "RUNNING", size, json.dumps(job_ids), 0, now, now),
        )
        for s, jid in zip(scripts, job_ids, strict=True):
            ref = _canon({"script": s.to_dict(), "artifacts": {}})
            conn.execute(
                "INSERT INTO content_job"
                "(job_id,batch_id,clip_id,stage,attempts,state,input_hash,output_ref,"
                " last_event_ms,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (jid, bid, s.clip_id, "DRAFT", 0, "RUNNING",
                 compute_input_hash(s, "DRAFT"), ref, now, now, now),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    ctx = _context(conn, registry, ports, spec, bundles_dir, bid, clock, trigger_source)
    ctx.job_ids = job_ids
    for s in scripts:
        ctx.scripts[s.clip_id] = s
        ctx.artifacts[s.clip_id] = {}
    return ctx


def dispatch_custom(conn: sqlite3.Connection, registry: dict, ports: Ports,
                    spec: Spec, bundles_dir: str | Path, scripts: list[Script],
                    batch_id: str, trigger_source: str = "manual",
                    clock: FakeClock | None = None,
                    policy: dict | None = None) -> JobContext:
    """从运营方/模型提供的 Script 启动批次。

    与 dispatch_batch 类似，但使用显式脚本列表而非矩阵展开。
    下游的一切（阶段、bundle、标签、activate）完全相同，
    因此生成继承了 V2 的所有保证。batch_id 由调用方派生
    （输入的哈希）=> 可重放的幂等性。
    """
    if not scripts:
        raise ValueError("no scripts supplied to generation batch")
    clock = clock or FakeClock()
    row = conn.execute("SELECT job_ids_json FROM content_batch WHERE batch_id=?",
                       (batch_id,)).fetchone()
    if row is not None:
        ctx = _context(conn, registry, ports, spec, bundles_dir, batch_id,
                       clock, trigger_source)
        ctx.job_ids = json.loads(row["job_ids_json"])
        return ctx
    job_ids = [f"job-gen-{batch_id.replace('-', '')[:10]}-{i:04d}"
               for i in range(len(scripts))]
    now = wall_ms()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO content_batch"
            "(batch_id,trigger_source,spec_profile,state,clip_count,job_ids_json,"
            " consecutive_failures,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?)",
            (batch_id, trigger_source, spec.profile, "RUNNING", len(scripts),
             json.dumps(job_ids), 0, now, now),
        )
        for s, jid in zip(scripts, job_ids, strict=True):
            ref = _canon({"script": s.to_dict(), "artifacts": {}})
            conn.execute(
                "INSERT INTO content_job"
                "(job_id,batch_id,clip_id,stage,attempts,state,input_hash,output_ref,"
                " last_event_ms,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (jid, batch_id, s.clip_id, "DRAFT", 0, "RUNNING",
                 compute_input_hash(s, "DRAFT"), ref, now, now, now),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    ctx = _context(conn, registry, ports, spec, bundles_dir, batch_id,
                   clock, trigger_source)
    ctx.job_ids = job_ids
    for s in scripts:
        ctx.scripts[s.clip_id] = s
        ctx.artifacts[s.clip_id] = {}
    return ctx


def _context(conn, registry, ports, spec, bundles_dir, bid, clock,
             trigger_source) -> JobContext:
    return JobContext(
        conn=conn, registry=registry, ports=ports, spec=spec, batch_id=bid,
        bundles_dir=Path(bundles_dir), clock=clock, trigger_source=trigger_source,
        provider_mode=str(policy_get("provider_mode", "real")),
    )


def load_context(conn, registry, ports, spec, bundles_dir, batch_id,
                 clock: FakeClock | None = None) -> JobContext:
    """进程重启后从 SQLite 重建 JobContext。"""
    row = conn.execute("SELECT * FROM content_batch WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None:
        raise KeyError(f"batch not found: {batch_id}")
    ctx = _context(conn, registry, ports, spec, bundles_dir, batch_id,
                   clock or FakeClock(), row["trigger_source"])
    ctx.job_ids = json.loads(row["job_ids_json"])
    for jid in ctx.job_ids:
        j = conn.execute("SELECT * FROM content_job WHERE job_id=?", (jid,)).fetchone()
        ref = json.loads(j["output_ref"] or "{}")
        if "script" not in ref:
            continue
        s = _script_from_dict(ref["script"])
        ctx.scripts[j["clip_id"]] = s
        ctx.artifacts[j["clip_id"]] = ref.get("artifacts", {})
        # 短路已有 success 事件的阶段。
    return ctx
