"""API envelope + auto-publish scheduler smoke verification (real providers).

Proves the FastAPI layer and the APScheduler path actually run end to end:
unified envelope on success AND error, client-written server fields rejected,
request-id idempotency, and the paused/resume auto-publish gate.

Usage:
    PYTHONPATH=src python scripts/smoke_api_scheduler.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from _real_deps import skip_if_unconfigured  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import infra.db as db  # noqa: E402
from content_factory.api import AppState, create_app  # noqa: E402
from content_factory.production_scheduler import AutoPublishScheduler  # noqa: E402
from content_factory.providers.registry import bind  # noqa: E402
from infra.timebase import FakeClock  # noqa: E402
from shared_core.policy_config import runtime_env  # noqa: E402
from shared_core.ref_data_registry import load_registry  # noqa: E402
from shared_core.unified_spec import get_spec  # noqa: E402

ENVELOPE_KEYS = {"code", "message", "data", "trace_id", "ts"}


def _ok(resp, label: str) -> dict:
    body = resp.json()
    assert resp.status_code < 300, (label, resp.status_code, body)
    assert body.get("code") == 0, (label, body)
    assert set(body) == ENVELOPE_KEYS, (label, body)
    return body["data"]


def main() -> int:
    if skip_if_unconfigured("smoke_api_scheduler"):
        return 0  # explicit real skip, never a fake success
    workspace = Path(tempfile.mkdtemp(prefix="cf-api-"))
    conn = db.setup("A", db_path=workspace / "a_prod.db")
    bundles = workspace / "bundles"
    registry = load_registry()
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()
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

    with TestClient(create_app(state)) as client:
        assert _ok(client.get("/health"), "/health")["env"] == runtime_env()
        ready = _ok(client.get("/ready"), "/ready")
        assert ready["ready"] is True, ready
        st = _ok(client.get("/api/status"), "/api/status")
        assert st["profile"] == "A" and st["env"] == runtime_env(), st
        print("[1] /health /ready /api/status: unified envelope ok")

        r = client.post("/api/batch", json={"batch_id": "API-TEST-001", "count": 2})
        d = _ok(r, "POST /api/batch")
        assert d["published"] == 2 and d["gate_required"] is True, d
        print(f"[2] POST /api/batch ok: published={d['published']} bundle={d['bundle_version']}")

        r2 = client.post("/api/batch", json={"batch_id": "API-TEST-001", "count": 2})
        d2 = _ok(r2, "POST /api/batch replay")
        assert d2.get("replay") is True, d2
        print("[3] same batch_id replayed via request_id idem: no duplicate batch")

        bad = client.post("/api/batch", json={"env": "LIVE"})
        bad_body = bad.json()
        assert bad.status_code == 422, (bad.status_code, bad_body)
        assert set(bad_body) == ENVELOPE_KEYS and bad_body["code"] == 422, bad_body
        bad2 = client.post("/api/batch", json={"provider_mode": "real"})
        assert bad2.json()["code"] == 422, bad2.json()
        print("[4] client-written env/provider_mode rejected with unified 422 envelope")

        b = _ok(client.post("/api/bundle", json={}), "POST /api/bundle")
        assert b["ai_label_required"] is True and b["clip_count"] == 2, b
        print(f"[5] POST /api/bundle ok: clip_count={b['clip_count']} sha={b['sha256'][:16]}...")

        err = client.get("/api/status?profile=B")
        assert err.status_code == 400 and err.json()["code"] == 400, err.json()
        print("[6] non-A profile rejected: HTTP 400 + code 400 (double judgement)")

    sched = state.scheduler
    cron = sched.cron_job(scheduled_floor_ms=clock.now_ms)
    assert cron.get("published") == policy["batch_size"], cron
    assert cron.get("bundle_version"), cron
    print(f"[7] scheduler cron_job ok: published={cron['published']} via shared dispatch_batch")

    sched.paused = True
    skipped = sched.cron_job(scheduled_floor_ms=clock.now_ms + 1)
    assert skipped.get("skipped") == "paused", skipped
    sched.resume_scheduler()
    assert sched.is_paused() is False
    print("[8] auto-publish pause gate + explicit-only resume ok")

    total = conn.execute("SELECT COUNT(*) AS n FROM content_batch").fetchone()["n"]
    assert total == 2, f"expected manual+scheduler batches, got {total}"
    print(f"[9] content_batch rows={total} (manual + scheduler); OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
