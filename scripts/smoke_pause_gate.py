#!/usr/bin/env python3
"""V15 auto-publish pause/resume gate regression (D-25 + restart recovery).

Real providers only: temp SQLite + temp bundles dir; skips when backends absent.
Proves: 3 consecutive failures pause + audit once; no auto-resume; a restart
keeps the pause in force (no implicit resume); an explicit resume really
resumes production and survives a second restart; a success resets the streak.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from _real_deps import skip_if_unconfigured

import infra.db as db
from content_factory import job_orchestrator as orch
from content_factory.production_scheduler import AutoPublishScheduler
from content_factory.providers.registry import bind
from infra.timebase import FakeClock
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import get_spec

WINDOW_MS = 6 * 3600 * 1000


def main() -> None:
    if skip_if_unconfigured("smoke_pause_gate"):
        return  # explicit real skip, never a fake success
    work = Path(tempfile.mkdtemp(prefix="v15-gate-"))
    conn = db.setup("A", db_path=work / "a.db")
    policy = {
        "batch_size": 2,
        "production_window_hours": 6,
        "auto_publish_pause_threshold": 3,
    }
    clock = FakeClock()
    registry = load_registry()
    spec = get_spec("bake")

    def new_scheduler() -> AutoPublishScheduler:
        """Stand-in for a fresh process over the same persistent A DB."""
        return AutoPublishScheduler(
            conn, registry, bind("real"), spec, work / "bundles", clock, policy,
        )

    sched = new_scheduler()
    real_run_batch = orch.run_batch

    def failing_run_batch(_ctx):
        raise RuntimeError("injected provider failure")

    base = clock.window_floor_ms(6)
    orch.run_batch = failing_run_batch
    results = [sched.cron_job(scheduled_floor_ms=base + i * WINDOW_MS) for i in range(4)]
    assert [r.get("state") for r in results[:3]] == ["FAILED"] * 3, results
    assert results[2].get("consecutive_failures") == 3, results[2]
    assert results[2].get("paused") is True, results[2]
    assert results[3].get("skipped") == "paused", results[3]
    assert sched.is_paused() is True
    audit_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM audit_event WHERE action='auto_publish_pause'"
    ).fetchone()["n"]
    assert audit_rows == 1, audit_rows
    print("[1] 3 failures -> streak=3, paused=True, audit auto_publish_pause=1")

    for i in range(4, 7):
        r = sched.cron_job(scheduled_floor_ms=base + i * WINDOW_MS)
        assert r.get("skipped") == "paused", r
    assert sched.is_paused() is True
    print("[2] no auto-resume: 3 further cron jobs all skipped")

    restarted = new_scheduler()
    assert restarted.is_paused() is True, "restart must not implicitly resume"
    assert restarted._failure_streak == 3, restarted._failure_streak
    assert restarted.cron_job(scheduled_floor_ms=base + 7 * WINDOW_MS).get("skipped") == "paused"
    print("[3] simulated restart -> still paused, streak restored from DB")

    orch.run_batch = real_run_batch
    restarted.resume_scheduler()
    assert restarted.is_paused() is False
    ok = restarted.cron_job(scheduled_floor_ms=base + 8 * WINDOW_MS)
    assert ok.get("skipped") is None and ok.get("state") != "FAILED", ok
    assert ok.get("published") == 2, ok
    print(f"[4] explicit resume -> production resumed: published={ok.get('published')}")

    restarted_again = new_scheduler()
    assert restarted_again.is_paused() is False, "resume must survive a restart"
    ok2 = restarted_again.cron_job(scheduled_floor_ms=base + 9 * WINDOW_MS)
    assert ok2.get("skipped") is None and ok2.get("state") != "FAILED", ok2
    print("[5] second restart -> stays recovered, production continues")

    orch.run_batch = failing_run_batch
    one = restarted_again.cron_job(scheduled_floor_ms=base + 10 * WINDOW_MS)
    assert one.get("consecutive_failures") == 1, one
    assert restarted_again.is_paused() is False
    print("[6] success reset the streak: isolated failure -> streak=1, not paused")

    orch.run_batch = real_run_batch
    print("OK / V15 pause-resume gate + restart recovery")


if __name__ == "__main__":
    main()
