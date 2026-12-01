"""Crash-resume verification for the eight-stage Job state machine.

Injects a realistic crash (a stage `enter` event with no `success`), then
proves resume() re-runs ONLY that stage with the next attempt, completed
stages short-circuit without duplicate work/cost, and the batch still
publishes a complete, verifiable bundle.

Usage:
    PYTHONPATH=src python scripts/smoke_resume.py --count 3
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from _real_deps import skip_if_unconfigured  # noqa: E402

import infra.db as db  # noqa: E402
from content_factory import bundle_builder  # noqa: E402
from content_factory import job_orchestrator as orch  # noqa: E402
from content_factory.providers.registry import bind  # noqa: E402
from infra.idem import check_and_register, stage_key  # noqa: E402
from infra.timebase import FakeClock  # noqa: E402
from shared_core.ref_data_registry import load_registry  # noqa: E402
from shared_core.unified_spec import get_spec  # noqa: E402


def _event_counts(conn, job_id: str) -> dict[tuple[str, int, str], int]:
    rows = conn.execute(
        "SELECT stage, attempt, event_type, COUNT(*) AS n FROM job_stage_event "
        "WHERE job_id=? GROUP BY stage, attempt, event_type", (job_id,),
    ).fetchall()
    return {(r["stage"], r["attempt"], r["event_type"]): r["n"] for r in rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--workdir", type=str, default=None)
    args = ap.parse_args()

    if skip_if_unconfigured("smoke_resume"):
        return 0  # explicit real skip, never a fake success

    workspace = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="cf-resume-"))
    workspace.mkdir(parents=True, exist_ok=True)
    db_path = workspace / "a_prod.db"
    bundles_dir = workspace / "bundles"

    conn = db.setup("A", db_path=db_path)
    registry = load_registry()
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()

    ctx = orch.dispatch_batch(conn, registry, ports, spec, str(bundles_dir),
                              trigger_source="manual", count=args.count, clock=clock)
    print(f"[1] dispatch ok: jobs={len(ctx.job_ids)}")

    # Complete the first three stages for every job.
    for j in ctx.job_ids:
        for stage in ("DRAFT", "SCRIPTED", "TTS_DONE"):
            r = orch.run_stage(ctx, j, stage, 1)
            assert r["ok"], (j, stage, r)

    # Inject a crash: RENDERED entered on attempt 1 but never succeeded.
    # The idem decision is registered too, so a naive attempt=1 retry would
    # short-circuit as replay instead of doing any work.
    crashed = ctx.job_ids[0]
    row = conn.execute("SELECT clip_id FROM content_job WHERE job_id=?", (crashed,)).fetchone()
    script = ctx.scripts[row["clip_id"]]
    ih = orch.compute_input_hash(script, "RENDERED")
    orch.write_stage_event(conn, crashed, "RENDERED", 1, "enter", ih)
    check_and_register(conn, stage_key(crashed, "RENDERED", 1, "enter"), "JOB",
                       {"job_id": crashed, "stage": "RENDERED", "attempt": 1})
    conn.commit()
    print(f"[2] injected crash: {crashed} RENDERED attempt=1 enter/no-success")

    before = _event_counts(conn, crashed)
    frozen = {k: v for k, v in before.items()
              if k[0] in ("DRAFT", "SCRIPTED", "TTS_DONE")}

    result = orch.resume(ctx)
    print("[3] resume ok: " + json.dumps({
        k: result[k] for k in ("batch_id", "published", "bundle_version", "failed_clips")
    }, ensure_ascii=False))

    after = _event_counts(conn, crashed)
    for k, v in frozen.items():
        assert after.get(k) == v, f"duplicate work on completed stage {k}: {v} -> {after.get(k)}"
    assert ("RENDERED", 2, "enter") in after, "crashed stage not retried with attempt=2"
    assert ("RENDERED", 2, "success") in after, "retried stage did not succeed"
    print("[4] no duplicate events on completed stages; RENDERED retried at attempt=2")

    rows = conn.execute(
        "SELECT stage, COUNT(*) AS n FROM job_stage_event WHERE event_type='success' "
        "GROUP BY stage ORDER BY stage"
    ).fetchall()
    successes = {r["stage"]: r["n"] for r in rows}
    for stage in orch.STAGES:
        assert successes.get(stage, 0) == args.count, (stage, successes)
    print(f"[5] all 8 stages succeeded for {args.count} jobs: {successes}")

    costs = conn.execute("SELECT COUNT(*) AS n FROM cost_ledger").fetchone()["n"]
    assert costs == args.count, f"duplicate cost rows: {costs}"
    contracts = conn.execute("SELECT COUNT(*) AS n FROM content_contract").fetchone()["n"]
    assert contracts == args.count, f"contract rows: {contracts}"
    print(f"[6] cost_ledger rows={costs} (no duplicate); content_contract rows={contracts}")

    version_dir = bundles_dir / result["bundle_version"]
    verdict = bundle_builder.verify_bundle_dir(version_dir)
    assert verdict.ok, verdict.reason
    active = json.loads((bundles_dir / "active_bundle.json").read_text(encoding="utf-8"))
    assert active["bundle_version"] == result["bundle_version"]
    print(f"[7] verify_bundle_dir ok; ACTIVE={active['bundle_version']}; OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
