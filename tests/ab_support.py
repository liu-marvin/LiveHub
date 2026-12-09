"""Shared A->B fixtures for the acceptance suite and smoke_ab_pipeline.py.

Nothing here starts a server or opens a socket. Every artefact lives under a
``tempfile.mkdtemp()`` workspace: A-side bundles are produced by REALLY running
``job_orchestrator.dispatch_batch/run_batch`` with the real provider set
(real TTS/render/label/bench backends, CHECKSUMS / contracts / FS ACTIVE pointer),
never by a hand-written stub. Missing backends are an explicit pytest skip, not
a fake success. B/M libraries are always opened with an EXPLICIT path (the
connect() default always points at the A library).
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI
from fastapi.testclient import TestClient

import infra.db as db
from broadcast_director import bundle_importer, scene_registry, streamer
from broadcast_director.api import create_app as create_b_app
from broadcast_director.api import execute_action
from broadcast_director.audit import write_audit
from broadcast_director.bundle_state_machine import SceneController
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from console.shell import create_app as create_console_app
from content_factory import job_orchestrator as orch
from content_factory.bundle_builder import write_checksums
from content_factory.providers.registry import bind
from infra.timebase import FakeClock
from shared_core.policy_config import load_policy, runtime_env
from shared_core.ref_data_registry import load_registry
from shared_core.unified_spec import get_spec

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
ACTIVE_FILE = "active_bundle.json"
ENVELOPE_FIELDS = ("code", "message", "data", "trace_id", "ts")


@dataclass
class AbTemplate:
    """One real A-side production (2+ PUBLISHED bundles)."""

    root: Path
    bundles_dir: Path
    conn_a: sqlite3.Connection
    versions: list[str]
    active: dict
    taxonomy: dict


@dataclass
class AbEnv:
    """Per-test writable copy of the bundles + fresh isolated B/M libraries."""

    root: Path
    bundles_dir: Path
    db_path_b: Path
    db_path_m: Path
    conn_b: sqlite3.Connection
    conn_m: sqlite3.Connection
    policy: dict
    state: BState
    template: AbTemplate


def build_a_template(batch_count: int = 2, clips_per_batch: int = 2) -> AbTemplate:
    """Really run 2-3 batches so activate() produces a real FS prev_version."""
    root = Path(tempfile.mkdtemp(prefix="ab-a-"))
    bundles = root / "bundles"
    conn_a = db.setup("A", db_path=root / "a_prod.db")
    registry = load_registry(CONFIG_DIR)
    ports = bind("real")
    spec = get_spec("bake")
    clock = FakeClock()
    versions: list[str] = []
    for i in range(batch_count):
        ctx = orch.dispatch_batch(
            conn_a, registry, ports, spec, str(bundles),
            trigger_source="manual", count=clips_per_batch, clock=clock,
            batch_id=f"QA-ABATCH-{i:04d}",
        )
        result = orch.run_batch(ctx)
        assert result["published"] == clips_per_batch, result
        assert result["failed_clips"] == [], result
        versions.append(str(result["bundle_version"]))
        clock.advance(hours=6)
    active = json.loads((bundles / ACTIVE_FILE).read_text(encoding="utf-8"))
    assert active["bundle_version"] == versions[-1], (active, versions)
    assert active["prev_version"] == versions[-2], (active, versions)
    assert len(set(versions)) == len(versions), versions
    return AbTemplate(root, bundles, conn_a, versions, active, registry["taxonomy"])


def _writable_copy(src: Path, dst: Path) -> Path:
    """A-side activate() chmods files 0444 / dirs 0555; make the copy writable."""
    shutil.copytree(src, dst)
    for p in sorted(dst.rglob("*"), reverse=True):
        p.chmod(0o755 if p.is_dir() else 0o644)
    return dst


def make_env(template: AbTemplate) -> AbEnv:
    root = Path(tempfile.mkdtemp(prefix="ab-env-"))
    bundles = _writable_copy(template.bundles_dir, root / "bundles")
    db_path_b = root / "broadcast_b.db"
    db_path_m = root / "monitor_m.db"
    # D-B2: NEVER rely on the default db_path (it always points at the A library).
    conn_b = db.setup("B", db_path=db_path_b)
    conn_m = db.setup("M", db_path=db_path_m)
    policy = load_policy()
    policy.update({
        "db_path": str(template.root / "a_prod.db"),
        "db_path_b": str(db_path_b),
        "db_path_m": str(db_path_m),
        "bundles_dir": str(bundles),
        "config_dir": str(CONFIG_DIR),
    })
    state = BState(
        conn=conn_b,
        policy=policy,
        bundles_dir=bundles,
        clock=FakeClock(),
        gate=ComplianceGate(),          # per-test gate: no global-singleton bleed
        indexes={},
        active=bundle_importer.read_active(bundles),
        ready=False,
        schema_version=db.current_version(conn_b) or db.EXPECTED_SCHEMA_VERSION,
        env=runtime_env(),
    )
    return AbEnv(root, bundles, db_path_b, db_path_m, conn_b, conn_m,
                 policy, state, template)


def cleanup(env: AbEnv) -> None:
    env.conn_b.close()
    env.conn_m.close()
    shutil.rmtree(env.root, ignore_errors=True)


def cleanup_template(template: AbTemplate) -> None:
    template.conn_a.close()
    shutil.rmtree(template.root, ignore_errors=True)


@contextmanager
def open_b_client(state: BState) -> Iterator[tuple[FastAPI, TestClient]]:
    """Run the real lifespan (assert_schema / gate.bind / scheduler runtime)."""
    app = create_b_app(state)
    app.state.state = state           # also usable without the context manager
    with TestClient(app) as client:
        yield app, client


def make_configured_bundle_state(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    keywords: tuple[str, str] = ("welcome", "price"),
) -> tuple[BState, list[str], FastAPI]:
    """Build a two-bundle B app whose SceneController is the real scheduler.

    Versions are synthetic so the lifespan cannot overwrite the hand-built
    indexes; the scene config still comes from ``config/scenes.json``.
    """
    catalog = scene_registry.load_catalog(str(CONFIG_DIR))
    scene = catalog.get(catalog.default_scene)
    if not scene.configured:
        scene = next((s for s in catalog.scenes if s.configured), None)
    if scene is None:
        raise RuntimeError("config/scenes.json must contain a configured scene")
    versions = ["v-pipe-A", "v-pipe-B"]

    bundles = tmp_path / "bundles"
    for version, keyword in zip(versions, keywords, strict=True):
        bundle = bundles / version
        clips_dir = bundle / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("opening.mp4", "music.mp4", "main.mp4", "ending.mp4"):
            (clips_dir / fname).write_bytes(b"fake-media-bytes")
        manifest = {
            "schema_version": "2.0.0",
            "bundle_version": version,
            "bundle_group": "group",
            "bundle_group_code": "grp",
            "keywords": [keyword],
            "interruptible": True,
            "clips": [
                {"clip_id": f"{version}-opening", "clip_type": "opening",
                 "duration_ms": 1000, "media": "clips/opening.mp4"},
                {"clip_id": f"{version}-music", "clip_type": "music",
                 "duration_ms": 2000, "media": "clips/music.mp4"},
                {"clip_id": f"{version}-main", "clip_type": "main",
                 "duration_ms": 5000, "media": "clips/main.mp4"},
                {"clip_id": f"{version}-ending", "clip_type": "ending",
                 "duration_ms": 1000, "media": "clips/ending.mp4"},
            ],
        }
        (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    policy = load_policy()
    policy.update({
        "db_path_b": str(tmp_path / "b.db"),
        "bundles_dir": str(bundles),
        "config_dir": str(CONFIG_DIR),
    })
    state = BState(
        conn=db.setup("B", db_path=str(tmp_path / "b.db")),
        policy=policy,
        bundles_dir=bundles,
        gate=ComplianceGate(),
        indexes={},
        active={"bundle_version": versions[0]},
        env=runtime_env(),
    )
    # 仅索引 main 切片（与 dispatch_index.build_five_indexes 契约一致）
    main_indexes = {
        version: {
            "by_clip_id": {
                f"{version}-main": {
                    "clip_id": f"{version}-main",
                    "clip_type": "main",
                    "media": "clips/main.mp4",
                    "duration_ms": 5000,
                }
            },
            "by_intent": {},
            "by_role": {},
            "by_topic": {},
            "by_intent_role": {},
        }
        for version in versions
    }
    state.bundle_indexes = main_indexes
    state.indexes = main_indexes[versions[0]]
    state.scene = scene.key

    app = create_b_app(state)
    state.scene_controller = SceneController(
        scene_key=scene.key,
        bundles_dir=bundles,
        bundle_groups=[
            {"name": "A", "bundle_version": versions[0]},
            {"name": "B", "bundle_version": versions[1]},
        ],
        active_getter=lambda: state.active,
        on_action=lambda action: execute_action(app, state, action),
        scene_config=scene,
    )
    streamer.reset_runtime()
    state.scene_controller.enter_initial_bundle()
    return state, versions, app


@contextmanager
def open_configured_bundle_client(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    keywords: tuple[str, str] = ("welcome", "price"),
) -> Iterator[tuple[BState, list[str], TestClient]]:
    state, versions, app = make_configured_bundle_state(
        tmp_path, monkeypatch, keywords=keywords)
    with TestClient(app) as client:
        yield state, versions, client


def make_console_app(env: AbEnv, transport: Any = None,
                     bases: dict[str, str] | None = None) -> FastAPI:
    return create_console_app(
        policy=env.policy,
        transport=transport,
        bases=bases or {"A": "http://a.invalid", "B": "http://b.invalid"},
    )


# --------------------------------------------------------------------------
# Assertion helpers
# --------------------------------------------------------------------------

def assert_envelope(body: dict) -> dict:
    """Unified envelope shape, byte-for-byte identical on A / B / console."""
    assert isinstance(body, dict), body
    assert all(k in body for k in ENVELOPE_FIELDS), body
    assert isinstance(body["code"], int), body
    assert isinstance(body["trace_id"], str) and body["trace_id"], body
    assert isinstance(body["ts"], str) and body["ts"], body
    return body


def assert_ok(resp: Any, http: int = 200) -> dict:
    """Success = HTTP 2xx AND code == 0 (error DOUBLE judgement)."""
    assert 200 <= resp.status_code < 300, (resp.status_code, resp.text[:400])
    body = assert_envelope(resp.json())
    assert body["code"] == 0, body
    return body


def assert_err(resp: Any, code: int, http: int | None = None) -> dict:
    body = assert_envelope(resp.json())
    assert body["code"] == code, body
    if http is not None:
        assert resp.status_code == http, (resp.status_code, code)
    return body


def count(conn: sqlite3.Connection, table: str, where: str = "",
          args: tuple = ()) -> int:
    return int(conn.execute(
        f"SELECT COUNT(*) AS n FROM {table} {where}", args).fetchone()["n"])


def active_bytes(env: AbEnv) -> bytes:
    return (env.bundles_dir / ACTIVE_FILE).read_bytes()


def active_payload(env: AbEnv) -> dict:
    return json.loads(active_bytes(env))


def write_audit_row(
    conn: sqlite3.Connection, *, event_id: str, occurred: int,
    env: str | None = None, actor: str = "qa-operator",
    actor_role: str = "operator", actor_source: str = "console",
    result: str = "pass", action: str = "qa_probe",
    action_kind: str = "other", latency_ms: int = 0,
) -> int:
    """Insert one full-width audit row (used to build real /api/audit fixtures)."""
    env = env or runtime_env()
    return write_audit(
        conn,
        event_id=event_id, event_type="rollback", action=action,
        actor=actor, actor_role=actor_role, actor_source=actor_source,
        result=result, reason="qa offline fixture",
        request_ts_ms=occurred, effective_ts_ms=occurred, latency_ms=latency_ms,
        trace_id=f"trace-{event_id}", room_id="default", target_clip_id=None,
        bundle_version=None, before_json=None, after_json=None,
        action_kind=action_kind, policy_version=None, env=env,
    )


# --------------------------------------------------------------------------
# Tamper variants: each must be rejected WHOLESALE by verify_bundle_dir_b
# --------------------------------------------------------------------------

def _variant(env: AbEnv, name: str) -> Path:
    src = env.bundles_dir / str(env.template.active["bundle_version"])
    return _writable_copy(src, env.root / f"variant-{name}")


def _first_media(root: Path) -> Path:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return root / str(manifest["clips"][0]["media"])


def _rewrite_manifest(root: Path, manifest: dict) -> None:
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def tamper_variants(env: AbEnv) -> list[tuple[str, Path, str]]:
    """Return (name, variant_dir, expected_reason_fragment).

    Business-payload tampering RECOMPUTES CHECKSUMS so the rejection provably
    comes from the business predicate, not merely from a digest mismatch. The
    media-byte flip is deliberately NOT recomputed - a real attacker would not
    repair the manifest for us, so the digest predicate must catch it.
    """
    out: list[tuple[str, Path, str]] = []

    d = _variant(env, "media-byte-flip")
    media = _first_media(d)
    raw = bytearray(media.read_bytes())
    assert raw, media
    raw[len(raw) // 2] ^= 0x01
    media.write_bytes(bytes(raw))
    out.append(("media-byte-flip", d, "tampered"))

    if bundle_importer.manifest_carrier(d) == "sidecar":
        # Historical pre-refactor bundles only; production writes real XMP.
        d = _variant(env, "sidecar-deleted")
        sidecars = sorted((d / "clips").glob("*.aigc.json"))
        assert sidecars, d
        sidecars[0].unlink()
        write_checksums(d)
        out.append(("sidecar-deleted", d, "sidecar missing"))

        d = _variant(env, "sidecar-digest-mismatch")
        sidecars = sorted((d / "clips").glob("*.aigc.json"))
        body = json.loads(sidecars[0].read_text(encoding="utf-8"))
        body["media_sha256"] = "0" * 64
        sidecars[0].write_text(
            json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        write_checksums(d)
        out.append(("sidecar-digest-mismatch", d, "label digest mismatch"))

    d = _variant(env, "review-not-pass")
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    manifest["clips"][0]["compliance_review"]["check_result"] = "fail"
    _rewrite_manifest(d, manifest)
    write_checksums(d)
    out.append(("review-not-pass", d, "unreviewed clip"))

    d = _variant(env, "implicit-label-dropped")
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    manifest["clips"][0].pop("implicit_label_present", None)
    _rewrite_manifest(d, manifest)
    write_checksums(d)
    out.append(("implicit-label-dropped", d, "missing implicit label"))

    # D-B13: B rebuilds the index snapshot and compares it to indexes.json.
    d = _variant(env, "index-snapshot-mismatch")
    idx = json.loads((d / "indexes.json").read_text(encoding="utf-8"))
    idx["by_clip_id"]["ghost-clip-not-in-manifest"] = ["ghost-clip-not-in-manifest"]
    (d / "indexes.json").write_text(
        json.dumps(idx, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    write_checksums(d)
    out.append(("index-snapshot-mismatch", d, "index snapshot mismatch"))

    return out
