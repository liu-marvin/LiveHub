"""故障注入举证：bundle 完整性 / 篡改整包拒收 / 原子激活与回退 / 自动投产暂停。

使用真实 provider 集；缺真实后端时显式 skip，不伪称通过。
临时 SQLite + tmp_path，不污染仓库 data/ 与 bundles/。
"""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path

import pytest

import infra.db as db
from content_factory import bundle_builder
from content_factory import job_orchestrator as orch
from content_factory.production_scheduler import AutoPublishScheduler, make_batch_id
from content_factory.providers._ffmpeg import sha256_file
from content_factory.providers.registry import bind
from infra.timebase import FakeClock
from shared_core.policy_config import load_policy
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import get_spec
from tests.real_deps import require_real_backends

W = 6 * 3600 * 1000  # 6 小时投产窗口


def _components(tmp_path: Path):
    require_real_backends()
    conn = db.setup("A", db_path=tmp_path / "a.db")
    registry = load_registry()
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()
    bundles = tmp_path / "bundles"
    return conn, registry, ports, spec, clock, bundles


def _staged_bundle(conn, registry, ports, spec, clock, bundles,
                   batch_id: str, count: int = 1):
    """跑完 5 个逐 job 生产级并构建（未激活）的 bundle，供完整性/激活测试用。"""
    ctx = orch.dispatch_batch(conn, registry, ports, spec, str(bundles),
                              batch_id=batch_id, trigger_source="manual",
                              count=count, clock=clock)
    for j in ctx.job_ids:
        for stage in orch.PRE_STAGES:
            assert orch.run_stage(ctx, j, stage, 1)["ok"], (j, stage)
    return orch._ensure_bundle(ctx)


def _active(bundles: Path) -> dict:
    return json.loads((bundles / "active_bundle.json").read_text(encoding="utf-8"))


def _tamper_one_byte(path: Path) -> None:
    os.chmod(path, 0o644)  # build() 把媒体置为 444，篡改前恢复写权限
    with open(path, "r+b") as fh:
        first = fh.read(1)
        fh.seek(0)
        fh.write(bytes([first[0] ^ 1]))


# ---------------------------------------------------------------------------
# 组 4：CHECKSUMS 覆盖全部真实文件
# ---------------------------------------------------------------------------

def test_checksums_cover_all_real_bundle_files(tmp_path):
    """CHECKSUMS 覆盖实际媒体 / 标签载体 / contracts / manifest / indexes，
    且每条 digest 与真实文件一致、自身与 ACTIVE 指针不入表。"""
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    bundle = _staged_bundle(conn, registry, ports, spec, clock, bundles, "BND-CKS-1")
    version_dir = bundle.path

    checksums = bundle_builder.read_checksums(version_dir)
    actual = {
        p.relative_to(version_dir).as_posix()
        for p in version_dir.rglob("*")
        if p.is_file() and p.name not in ("CHECKSUMS", "active_bundle.json")
    }
    assert set(checksums) == actual, (set(checksums) ^ actual)
    assert "CHECKSUMS" not in checksums and "active_bundle.json" not in checksums

    names = set(checksums)
    assert any(n.startswith("clips/") and n.endswith(".mp4") for n in names), names       # 媒体
    assert any(n.startswith("contracts/") and n.endswith(".json") for n in names), names   # contract
    label_report = json.loads((version_dir / "label_verify_report.json").read_text(encoding="utf-8"))
    assert label_report["rows"] and all(r["carrier"] == "xmp" for r in label_report["rows"])
    for required in ("manifest.json", "indexes.json", "label_verify_report.json"):
        assert required in names, (required, names)

    for name, digest in checksums.items():
        assert sha256_file(version_dir / name) == digest, name
    assert bundle_builder.verify_bundle_dir(version_dir).ok


# ---------------------------------------------------------------------------
# 组 4：改 1 字节 -> verify ok=False -> 整包拒收、维持旧 ACTIVE
# ---------------------------------------------------------------------------

def test_tamper_one_byte_rejects_whole_bundle_keeps_old_active(tmp_path):
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    v1 = _staged_bundle(conn, registry, ports, spec, clock, bundles, "BND-TAMP-1")
    a1 = bundle_builder.activate(conn, v1, str(bundles), clock.now_ms)
    assert _active(bundles)["bundle_version"] == v1.version == a1["bundle_version"]

    v2 = _staged_bundle(conn, registry, ports, spec, clock, bundles, "BND-TAMP-2")
    media_file = next((v2.path / "clips").glob("*.mp4"))
    _tamper_one_byte(media_file)

    vr = bundle_builder.verify_bundle_dir(v2.path)
    assert vr.ok is False, vr
    assert "tampered" in vr.reason or "differs" in vr.reason, vr.reason

    # 激活被拒（先校验），旧 ACTIVE 完整保留
    with pytest.raises(ValueError, match="activate refused"):
        bundle_builder.activate(conn, v2, str(bundles), clock.now_ms)
    assert _active(bundles)["bundle_version"] == v1.version
    assert bundle_builder.verify_bundle_dir(v1.path).ok  # 在播包未被删/未被污染


# ---------------------------------------------------------------------------
# 组 4：activate 恰好一次 os.replace；rollback 可回指且先校验目标
# ---------------------------------------------------------------------------

def test_activate_single_replace_and_rollback_verifies_target(monkeypatch, tmp_path):
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    v1 = _staged_bundle(conn, registry, ports, spec, clock, bundles, "BND-ROLL-1")
    v2 = _staged_bundle(conn, registry, ports, spec, clock, bundles, "BND-ROLL-2")

    # 激活 = 恰好一次 os.replace（原子指针交换）
    real_replace = os.replace
    calls: list[int] = []

    def counting_replace(a, b):
        calls.append(1)
        return real_replace(a, b)

    with monkeypatch.context() as m:
        m.setattr(bundle_builder.os, "replace", counting_replace)
        bundle_builder.activate(conn, v1, str(bundles), clock.now_ms)
    assert len(calls) == 1, calls
    assert inspect.getsource(bundle_builder._atomic_pointer).count("os.replace(") == 1

    a2 = bundle_builder.activate(conn, v2, str(bundles), clock.now_ms)
    assert a2["prev_version"] == v1.version
    assert _active(bundles)["bundle_version"] == v2.version

    # rollback 先校验目标：不存在的版本被拒，ACTIVE 不变
    with pytest.raises(ValueError, match="rollback refused"):
        bundle_builder.rollback(conn, "v-does-not-exist", str(bundles), clock.now_ms)
    assert _active(bundles)["bundle_version"] == v2.version

    # 正常回指 v1
    rb = bundle_builder.rollback(conn, v1.version, str(bundles), clock.now_ms)
    assert rb["bundle_version"] == v1.version
    assert rb["prev_version"] == v2.version
    assert _active(bundles)["bundle_version"] == v1.version
    assert _active(bundles)["prev_version"] == v2.version


# ---------------------------------------------------------------------------
# 组 5（scheduler）：连续失败 N=3 暂停、不自动恢复、显式恢复入口
# ---------------------------------------------------------------------------

def test_auto_publish_pauses_after_n_consecutive_failures(monkeypatch, tmp_path):
    """连续 N=3 批失败即暂停自动投产；阈值来自 config/policy_config.yaml；
    未显式恢复前 cron_job 恒 skipped（不跳过审核、不自动恢复）。"""
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    policy = {
        "batch_size": 2, "daily_target": 200, "capacity_headroom_min": 3.0,
        "production_window_hours": 6, "auto_publish_pause_threshold": 3,
        "cron_expr": "0 2 * * *",
    }
    sched = AutoPublishScheduler(conn, registry, ports, spec, bundles, clock, policy)

    # 阈值真值来自配置文件，policy=None 时 policy_get 直接读盘
    assert load_policy()["auto_publish_pause_threshold"] == 3
    assert sched.threshold() == 3
    bare = AutoPublishScheduler(conn, registry, ports, spec, bundles, clock, None)
    assert bare.threshold() == 3

    real_run_batch = orch.run_batch

    def failing_run_batch(ctx):
        raise RuntimeError("injected provider failure")

    monkeypatch.setattr(orch, "run_batch", failing_run_batch)

    base = clock.window_floor_ms(6)
    results = [sched.cron_job(scheduled_floor_ms=base + i * W) for i in range(4)]
    assert all(r.get("state") == "FAILED" for r in results[:3]), results
    # 第 3 次失败即由内存 streak 触发暂停（非 is_paused 的 DB 兜底）
    assert results[2]["consecutive_failures"] == 3, results[2]
    assert results[2]["paused"] is True, results[2]
    assert results[3].get("skipped") == "paused", results
    assert sched.is_paused() is True
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM content_batch WHERE state='FAILED'").fetchone()["n"] >= 3

    # 达到阈值只告警一次
    audit_sql = "SELECT COUNT(*) AS n FROM audit_event WHERE action='auto_publish_pause'"
    assert conn.execute(audit_sql).fetchone()["n"] == 1

    # 暂停常驻：显式恢复之前反复触发 cron_job 都不投产，也不重复告警
    for i in range(4, 7):
        assert sched.cron_job(scheduled_floor_ms=base + i * W).get("skipped") == "paused"
    assert sched.is_paused() is True
    assert conn.execute(audit_sql).fetchone()["n"] == 1

    monkeypatch.setattr(orch, "run_batch", real_run_batch)

    # 只有 resume_scheduler() 能解除暂停；恢复后真实投产成功
    sched.resume_scheduler()
    assert sched.is_paused() is False
    resumed = sched.cron_job(scheduled_floor_ms=base + 7 * W)
    assert resumed.get("skipped") is None, resumed
    assert resumed.get("state") != "FAILED", resumed
    assert resumed.get("published") == policy["batch_size"], resumed
    resumed_bid = make_batch_id("scheduler", base + 7 * W,
                                registry["versions"]["ref_data_registry"])
    row = conn.execute("SELECT state FROM content_batch WHERE batch_id=?",
                       (resumed_bid,)).fetchone()
    assert row["state"] == "PUBLISHED", tuple(row)

    # 成功批清零 streak：随后 1 次孤立失败不暂停
    monkeypatch.setattr(orch, "run_batch", failing_run_batch)
    one = sched.cron_job(scheduled_floor_ms=base + 8 * W)
    assert one["consecutive_failures"] == 1, one
    assert sched.is_paused() is False
    monkeypatch.setattr(orch, "run_batch", real_run_batch)


def test_resume_scheduler_is_the_only_explicit_recovery_gate(tmp_path):
    """paused 门只有 resume_scheduler() 能解除；在此之前无自动恢复。"""
    conn, registry, ports, spec, clock, bundles = _components(tmp_path)
    policy = {"batch_size": 2, "production_window_hours": 6,
              "auto_publish_pause_threshold": 3}
    sched = AutoPublishScheduler(conn, registry, ports, spec, bundles, clock, policy)

    sched.paused = True
    assert sched.is_paused() is True
    base = clock.window_floor_ms(6)
    for i in range(3):
        assert sched.cron_job(scheduled_floor_ms=base + i * W).get("skipped") == "paused"
    assert sched.is_paused() is True  # 反复触发也不会自动恢复

    sched.resume_scheduler()
    assert sched.paused is False
    assert sched.is_paused() is False


def test_window_floor_batch_ids_unique_over_7_days(tmp_path):
    """V7：模拟时钟加速 7 天，window_floor 派生的 batch_id 零重复；相同窗口重放安全。"""
    ref_version = load_registry()["versions"]["ref_data_registry"]
    clock = FakeClock(start_ms=1_700_000_000_000)
    base = clock.window_floor_ms(6)

    ids = [make_batch_id("scheduler", base + i * W, ref_version) for i in range(7 * 4)]
    assert len(ids) == 28
    assert len(set(ids)) == 28, "7 天 28 个窗口出现重复 batch_id"

    # 同一 scheduled_floor 重放得到同一 batch_id（request_id 幂等，不重复投产）
    assert make_batch_id("scheduler", base, ref_version) == \
           make_batch_id("scheduler", base, ref_version)
    assert make_batch_id("scheduler", base, ref_version) != \
           make_batch_id("scheduler", base + W, ref_version)

    day_floors = []
    c = FakeClock(start_ms=1_700_000_000_000)
    for _ in range(7):
        day_floors.append(c.window_floor_ms(6))
        c.advance(days=1)
    assert len(set(day_floors)) == 7


# ---------------------------------------------------------------------------
# 真机子项：本轮不承诺，显式 skip（不伪装通过）
# ---------------------------------------------------------------------------

@pytest.mark.real_verify
def test_real_verify_concurrent_replace_consistency():
    pytest.skip("os.replace 瞬间并发读一致性（V9 真值）需真机/并发压力计时；"
                "本轮仅以单进程原子替换 + 激活前校验 + 回退举证，见 tests/REAL_VERIFY.md")
