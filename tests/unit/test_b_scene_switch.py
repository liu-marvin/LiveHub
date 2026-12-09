"""播出导演场景选择：注册表映射、原子切换、事件库隔离与壳路由。

测试资源直接复制仓库中已有的真实 bundle，不依赖 TTS/渲染后端。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

import infra.db as db
from broadcast_director import bundle_importer
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from console.routes import resolve_route
from infra.timebase import FakeClock
from shared_core.policy_config import load_policy, runtime_env
from tests import ab_support as S
from tests.unit.test_console_contract import BridgeTransport

ROOT = Path(__file__).resolve().parents[2]
SOURCE_BUNDLES = ROOT / "bundles"


@dataclass
class SceneEnv:
    root: Path
    bundles: Path
    conn: sqlite3.Connection
    policy: dict
    state: BState
    current: str
    target: str


def _clip_ids(bundles: Path, version: str) -> set[str]:
    manifest = json.loads((bundles / version / "manifest.json").read_text(encoding="utf-8"))
    # 五索引按调度语义只收 main clip；opening / music / ending 不进入调度索引。
    return {
        str(clip["clip_id"])
        for clip in manifest["clips"]
        if clip.get("clip_type", "main") == "main"
    }


def _active_payload(env: SceneEnv) -> dict:
    return json.loads((env.bundles / "active_bundle.json").read_text(encoding="utf-8"))


def _active_bytes(env: SceneEnv) -> bytes:
    return (env.bundles / "active_bundle.json").read_bytes()


def _make_scene_env() -> SceneEnv:
    pointer = json.loads((SOURCE_BUNDLES / "active_bundle.json").read_text(encoding="utf-8"))
    current = str(pointer["bundle_version"])
    target = next(p.name for p in sorted(SOURCE_BUNDLES.iterdir())
                  if p.is_dir() and p.name.startswith("v-") and p.name != current)

    root = Path(tempfile.mkdtemp(prefix="scene-switch-"))
    bundles = root / "bundles"
    shutil.copytree(SOURCE_BUNDLES, bundles, ignore=shutil.ignore_patterns(".*"))
    db_path = root / "broadcast_b.db"
    conn = db.setup("B", db_path=db_path)
    config = root / "config"
    events_dir = config / "scene_events"
    events_dir.mkdir(parents=True)

    scenes = {
        "schema_version": "1",
        "default_scene": "ecommerce",
        "scenes": [
            {"key": "ecommerce", "label": "直播带货", "bundle_version": current,
             "event_library": "scene_events/ecommerce.json"},
            {"key": "talent", "label": "才艺直播", "bundle_version": target,
             "event_library": "scene_events/talent.json"},
            {"key": "matrix", "label": "矩阵直播", "bundle_version": None,
             "event_library": "scene_events/matrix.json"},
        ],
    }
    (config / "scenes.json").write_text(
        json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
    libraries = {
        "ecommerce": [{"key": "enter", "label": "进场", "text": "你好", "intent": "welcome"}],
        "talent": [{"key": "gift", "label": "礼物", "text": "谢谢", "intent": "thanks"}],
        "matrix": [],
    }
    for key, presets in libraries.items():
        (events_dir / f"{key}.json").write_text(
            json.dumps({"scene": key, "presets": presets}, ensure_ascii=False),
            encoding="utf-8")

    policy = load_policy()
    policy.update({
        "db_path_b": str(db_path),
        "bundles_dir": str(bundles),
        "config_dir": str(config),
    })
    state = BState(
        conn=conn, policy=policy, bundles_dir=bundles, clock=FakeClock(),
        gate=ComplianceGate(), indexes={}, active=bundle_importer.read_active(bundles),
        schema_version=db.current_version(conn) or db.EXPECTED_SCHEMA_VERSION,
        env=runtime_env(),
    )
    return SceneEnv(root, bundles, conn, policy, state, current, target)


def _close(env: SceneEnv) -> None:
    env.conn.close()
    shutil.rmtree(env.root, ignore_errors=True)


def test_scenes_catalog_maps_bundle_and_event_library() -> None:
    env = _make_scene_env()
    try:
        with S.open_b_client(env.state) as (_app, client):
            response = client.get("/api/scenes")
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["current_scene"] == "ecommerce"
            assert [scene["key"] for scene in data["scenes"]] == [
                "ecommerce", "talent", "matrix"]
            assert data["scenes"][0]["bundle_version"] == env.current
            assert data["scenes"][0]["events"][0]["intent"] == "welcome"
            assert data["scenes"][1]["events"][0]["intent"] == "thanks"
            assert data["scenes"][2]["configured"] is False
            assert data["scenes"][2]["events"] == []
    finally:
        _close(env)


def test_scene_switch_swaps_pointer_and_preloaded_indexes() -> None:
    env = _make_scene_env()
    try:
        with S.open_b_client(env.state) as (_app, client):
            before = _active_payload(env)
            response = client.post("/api/scene/switch", json={"scene": "talent"})
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert data["scene"] == "talent"
            assert data["bundle_version"] == env.target
            after = _active_payload(env)
            assert after["bundle_version"] == env.target
            assert after["prev_version"] == before["bundle_version"]
            assert env.state.scene == "talent"
            assert set(env.state.indexes["by_clip_id"]) == _clip_ids(env.bundles, env.target)
            assert data["events"][0]["intent"] == "thanks"
    finally:
        _close(env)


def test_unconfigured_scene_clears_runtime_but_keeps_pointer() -> None:
    env = _make_scene_env()
    try:
        with S.open_b_client(env.state) as (_app, client):
            pointer_before = _active_bytes(env)
            response = client.post("/api/scene/switch", json={"scene": "matrix"})
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["configured"] is False
            assert data["bundle_version"] is None
            assert env.state.active is None
            assert env.state.indexes == {}
            assert _active_bytes(env) == pointer_before
    finally:
        _close(env)


def test_unknown_scene_is_rejected_without_state_change() -> None:
    env = _make_scene_env()
    try:
        with S.open_b_client(env.state) as (_app, client):
            response = client.post("/api/scene/switch", json={"scene": "missing"})
            assert response.status_code == 422
            assert response.json()["code"] == 422
            assert env.state.scene == "ecommerce"
            assert env.state.active["bundle_version"] == env.current
    finally:
        _close(env)


def test_console_routes_scene_endpoints_to_b() -> None:
    catalog = resolve_route("/api/scenes", {})
    switch = resolve_route("/api/scene/switch", {})
    assert catalog.target == "B" and catalog.allow_retry is True
    assert switch.target == "B" and switch.allow_retry is False


def test_console_shell_proxies_scene_api() -> None:
    env = _make_scene_env()
    try:
        with S.open_b_client(env.state) as (_app, b_client):
            shell = S.make_console_app(env, transport=BridgeTransport(b_client))
            client = TestClient(shell)
            catalog = client.get("/api/scenes")
            assert catalog.status_code == 200, catalog.text
            assert catalog.json()["data"]["current_scene"] == "ecommerce"
            switched = client.post("/api/scene/switch", json={"scene": "talent"})
            assert switched.status_code == 200, switched.text
            assert switched.json()["data"]["bundle_version"] == env.target
    finally:
        _close(env)
