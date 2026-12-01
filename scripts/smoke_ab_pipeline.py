"""A->B offline closed-loop smoke. The single "it really runs" evidence.

Usage:
    PYTHONPATH=src .venv/bin/python scripts/smoke_ab_pipeline.py

Everything is in-process and tempfile-backed: NO uvicorn, NO socket, NO real
OBS/DyHub, NO LIVE. A-side bundles are produced by REALLY running
job_orchestrator.dispatch_batch/run_batch (ffmpeg lavfi media, CHECKSUMS,
sidecars, contracts, FS ACTIVE pointer). B/M libraries are opened with
EXPLICIT paths. Prints each step; exits 0 ONLY when every assertion passes.

Identity note: the brake/recover/rollback intents here use B's documented
legacy three-column identity (actor/actor_role/actor_source). The console
front-end's real payload shape (kind/operator/source and recover=request_id
only, D-B15) is asserted separately in tests/unit/test_b_api_contract.py and
tests/unit/test_console_contract.py - this smoke never claims that contract
is satisfied when it is not.
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "src"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fastapi.testclient import TestClient  # noqa: E402

from broadcast_director import bundle_importer  # noqa: E402
from broadcast_director.api import create_app  # noqa: E402
from tests import ab_support as S  # noqa: E402
from tests.real_deps import missing  # noqa: E402

LEGACY_IDENTITY = {
    "request_id": "smoke-ab-estop-1",
    "actor": "alice",
    "actor_role": "operator",
    "actor_source": "console",
    "reason": "smoke A->B emergency brake",
}


def main() -> int:
    gap = missing()
    if gap:
        print(f"SKIP / real backends unconfigured: {', '.join(gap)}")
        return 0
    template = S.build_a_template(batch_count=2, clips_per_batch=2)
    env = None
    try:
        env = S.make_env(template)
        print(f"[1] A real backends: 2 batches x 2 clips -> PUBLISHED bundles "
              f"{template.versions} / FS ACTIVE={template.active['bundle_version']}")
        assert (template.active["prev_version"] == template.versions[0]
                and (template.bundles_dir / S.ACTIVE_FILE).is_file())

        a_tables = S.count(template.conn_a, "sqlite_master",
                           "WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        b_tables = S.count(env.conn_b, "sqlite_master",
                           "WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        m_tables = S.count(env.conn_m, "sqlite_master",
                           "WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        assert (a_tables, b_tables, m_tables) == (14, 11, 6)
        assert env.db_path_b != env.db_path_m
        print(f"[2] three isolated libraries (explicit paths): "
              f"A={a_tables} B={b_tables} M={m_tables} tables")

        app = create_app(env.state)
        app.state.state = env.state
        with TestClient(app) as client:
            health = S.assert_ok(client.get("/health"))
            assert health["data"]["profile"] == "B"
            assert "dry_run" not in health["data"]
            S.assert_ok(client.get("/ready"))
            status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
            assert status["env"] == "GRAY" and status["provider_mode"] == "real"
            assert status["review_checked"] == 0
            print("[3] /health + /ready + /api/status?profile=B -> code=0, GRAY/real")

            before = S.active_bytes(env)
            imported = S.assert_ok(client.post("/api/bundle/import", json={}))["data"]
            assert imported["active_pointer_written"] is False
            assert imported["review_checked"] >= 1
            assert imported["implicit_label_checked"] >= 1
            assert S.active_bytes(env) == before, "D-B13: import must NOT write FS pointer"
            after = S.assert_ok(client.get("/api/status?profile=B"))["data"]
            assert after["review_checked"] == imported["review_checked"]
            assert after["implicit_label_checked"] == imported["implicit_label_checked"]
            print(f"[4] /api/bundle/import: real review_checked={imported['review_checked']} "
                  f"implicit_label_checked={imported['implicit_label_checked']}; "
                  f"ACTIVE bytes unchanged")

            first = S.assert_ok(client.post("/api/event", json={
                "source": "console", "event_id": "smoke-ab-event-1"}))["data"]
            assert first["replay"] is False and first["decision"]["played"] == 1
            assert S.count(env.conn_b, "play_event") == 1
            for _ in range(100):
                dup = S.assert_ok(client.post("/api/event", json={
                    "source": "console", "event_id": "smoke-ab-event-1"}))["data"]
                assert dup["replay"] is True and dup["duplicate"] is True
                assert dup["decision"] == first["decision"]
            assert S.count(env.conn_b, "play_event") == 1
            assert S.count(env.conn_b, "broadcast_event") == 1
            print("[5] event + 100 same-key replays: play_event=1, broadcast_event=1")

            estop = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
            assert estop["data"]["state"] == "SAFE"
            audit = env.conn_b.execute(
                "SELECT * FROM audit_event WHERE action='emergency_stop' "
                "ORDER BY audit_id DESC LIMIT 1").fetchone()
            assert audit is not None and len(audit.keys()) == 27
            for col in ("actor", "actor_role", "actor_source", "trace_id"):
                assert audit[col] and str(audit[col]).strip(), col
            assert audit["env"] == "GRAY"
            assert audit["latency_ms"] >= 0 and audit["elapsed_ms"] == audit["latency_ms"]
            assert audit["occurred_at"] and audit["created_at"]
            assert S.assert_ok(client.get("/api/status?profile=B"))["data"][
                "compliance_state"] == "SAFE"
            print(f"[6] emergency_stop -> SAFE; audit_id={audit['audit_id']}, "
                  f"27 cols, 4 identity cols non-empty, elapsed==latency")

            audits_before = S.count(env.conn_b, "audit_event")
            replay = S.assert_ok(client.post("/api/emergency_stop", json=LEGACY_IDENTITY))
            assert replay["data"]["replay"] is True
            assert S.count(env.conn_b, "audit_event") == audits_before
            print("[7] same request_id replay: replay=True, no duplicate audit row")

            recovered = S.assert_ok(client.post("/api/recover", json={
                **LEGACY_IDENTITY, "request_id": "smoke-ab-recover-1"}))
            assert recovered["data"]["state"] == "AI_LIVE"
            print("[8] recover -> AI_LIVE")

            rb = S.assert_ok(client.post("/api/bundle/rollback", json={
                **LEGACY_IDENTITY, "request_id": "smoke-ab-rollback-1"}))
            assert rb["data"]["active_pointer_written"] is True
            assert rb["data"]["bundle_version"] == template.active["prev_version"]
            assert S.active_payload(env)["bundle_version"] == template.active["prev_version"]
            print(f"[9] rollback: FS ACTIVE -> prev_version "
                  f"{template.active['prev_version']} (one os.replace)")

        active_before = S.active_bytes(env)
        variants = S.tamper_variants(env)
        for name, variant_dir, fragment in variants:
            verdict = bundle_importer.verify_bundle_dir_b(variant_dir, template.taxonomy)
            assert verdict.ok is False, (name, verdict)
            assert fragment in verdict.reason, (name, verdict.reason)
            assert S.active_bytes(env) == active_before, name
            print(f"[10] tamper {name}: REJECTED ({verdict.reason})")
        clean = S._variant(env, "clean-control")
        assert bundle_importer.verify_bundle_dir_b(clean, template.taxonomy).ok is True
        print(f"[10] {len(variants)}/{len(variants)} tamper variants rejected whole-bundle; "
              f"clean control verifies; old ACTIVE byte-identical")

        # GRAY only: latency is telemetry, LIVE denominator is empty.
        assert S.count(env.conn_b, "audit_event", "WHERE env='LIVE'") == 0
        assert S.count(env.conn_b, "audit_event", "WHERE env='GRAY'") == S.count(
            env.conn_b, "audit_event")
        print("[11] env=GRAY only; WHERE env='LIVE' empty (no fabricated LIVE rows); "
              "latency is telemetry, NOT a 1s SLA claim")

        print(json.dumps({"ok": True, "bundles": template.versions,
                          "tamper_variants": len(variants)}, ensure_ascii=False))
        print("OK / A->B offline closed loop (GRAY/real backends, no LIVE claim)")
        return 0
    finally:
        if env is not None:
            S.cleanup(env)
        S.cleanup_template(template)


if __name__ == "__main__":
    try:
        _code = main()
    except Exception as _exc:  # noqa: BLE001 - a failed smoke must exit non-zero
        print(f"FAIL / A->B smoke: {type(_exc).__name__}: {_exc}", file=sys.stderr)
        traceback.print_exc()
        _code = 1
    raise SystemExit(_code)
