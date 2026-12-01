"""One-shot pipeline verification: eight stages -> bundle -> ACTIVE.

Usage:
    PYTHONPATH=src python scripts/smoke_pipeline.py --count 2
    PYTHONPATH=src python scripts/smoke_pipeline.py --count 20 --workdir /tmp/cf-verify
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
from infra.timebase import FakeClock  # noqa: E402
from shared_core.ref_data_registry import load_registry  # noqa: E402
from shared_core.unified_spec import get_spec  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=2)
    ap.add_argument("--workdir", type=str, default=None)
    ap.add_argument("--db", type=str, default=None)
    ap.add_argument("--bundles", type=str, default=None)
    args = ap.parse_args()

    if skip_if_unconfigured("smoke_pipeline"):
        return 0  # explicit real skip, never a fake success

    workspace = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="cf-verify-"))
    workspace.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db) if args.db else workspace / "a_prod.db"
    bundles_dir = Path(args.bundles) if args.bundles else workspace / "bundles"

    conn = db.setup("A", db_path=db_path)
    registry = load_registry()
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()
    print(f"[1] setup ok: db={db_path} bundles={bundles_dir} count={args.count}")

    ctx = orch.dispatch_batch(conn, registry, ports, spec, str(bundles_dir),
                              trigger_source="manual", count=args.count, clock=clock)
    first = next(iter(ctx.scripts.values()))
    print(f"[2] dispatch ok: jobs={len(ctx.job_ids)} sample={first.text}")

    result = orch.run_batch(ctx)
    print("[3] run_batch ok: " + json.dumps({
        k: result[k] for k in ("batch_id", "published", "bundle_version", "failed_clips", "step_log")
    }, ensure_ascii=False))

    version_dir = bundles_dir / result["bundle_version"]
    verdict = bundle_builder.verify_bundle_dir(version_dir)
    print(f"[4] verify_bundle_dir: {verdict}")
    if not verdict.ok:
        return 2

    rows = conn.execute(
        "SELECT stage, COUNT(*) AS n FROM job_stage_event GROUP BY stage ORDER BY stage"
    ).fetchall()
    print("[5] stage events: " + json.dumps({r["stage"]: r["n"] for r in rows}))

    active = json.loads((bundles_dir / "active_bundle.json").read_text(encoding="utf-8"))
    print(f"[6] ACTIVE={active['bundle_version']} prev={active['prev_version']}")

    checksums = (version_dir / "CHECKSUMS").read_text(encoding="utf-8").splitlines()
    print(f"[7] CHECKSUMS lines={len(checksums)} first={checksums[0][:96] if checksums else '-'}")

    contracts = conn.execute("SELECT COUNT(*) AS n FROM content_contract").fetchone()["n"]
    print(f"[8] content_contract rows={contracts}; OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
