"""素材导入 4 项 Bug 修复回归测试。

覆盖：
1. 音频自动识别为 music（不再错标成 main）
2. 自定义曲目名动态命名（不再硬编码 qiansi_xi / 牵丝戏）
3. opening/ending clip 规范命名与自动兜底 + contracts/*.json 生成且通过 validate_v2 & verify_bundle_dir_b
4. POST /api/material/import 后自动写入 scenes.json、active_bundle.json 并同步 SceneController
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from broadcast_director import api as b_api
from broadcast_director.bundle_importer import import_materials, read_active, verify_bundle_dir_b
from shared_core.content_contract import Validated, validate_v2


def _make_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE event_idem (idem_key TEXT PRIMARY KEY, decision_json TEXT)")
    conn.execute(
        "CREATE TABLE session_state (room_id TEXT, session_id TEXT, session_key TEXT,"
        " state_json TEXT, last_event_at_ms INTEGER, created_at_ms INTEGER,"
        " updated_at_ms INTEGER, PRIMARY KEY(room_id, session_id, session_key))"
    )
    conn.execute(
        "CREATE TABLE bundle_version (bundle_version TEXT PRIMARY KEY, bundle_id TEXT,"
        " content_sha256 TEXT, state TEXT, prev_version TEXT, ref_count INTEGER,"
        " projection_dirty INTEGER, checksums_sha256 TEXT, clip_count INTEGER,"
        " implicit_label_count INTEGER, activated_at_ms INTEGER, created_at_ms INTEGER,"
        " updated_at_ms INTEGER)"
    )
    conn.execute(
        "CREATE TABLE audit_event (audit_id INTEGER PRIMARY KEY, event_id TEXT,"
        " event_type TEXT, action TEXT, actor TEXT, actor_role TEXT, actor_source TEXT,"
        " subject_type TEXT, subject_id TEXT, target_clip_id TEXT, bundle_version TEXT,"
        " result TEXT, reason TEXT, matched_rule TEXT, request_ts_ms INTEGER,"
        " effective_ts_ms INTEGER, latency_ms INTEGER, elapsed_ms INTEGER, trace_id TEXT,"
        " room_id TEXT, before_json TEXT, after_json TEXT, action_kind TEXT,"
        " policy_version TEXT, env TEXT, occurred_at INTEGER, created_at INTEGER)"
    )
    return conn


def test_talent_import_audio_naming_opening_ending_and_contracts(tmp_path: Path):
    """验证音频自动标 music、动态曲目名、自动补齐 opening/ending、contracts 完整且通过校验。"""
    conn = _make_memory_db()
    dummy_b64 = base64.b64encode(b"fake-media-bytes").decode("ascii")
    materials = [
        {
            "fileName": "dance_1.mp4",
            "fileType": "video",
            "fileSize": 16,
            "fileData": dummy_b64,
            "metadata": {
                "clipCategory": "demonstration",
                "clip_struct_type": "main",
                "clip_phase": "demonstration",
                "bundle_keywords": ["怎么说我不爱你", "跳舞"],
                "cold_scene_trigger_ms": 5000,
            },
            "bundleGroup": "怎么说我不爱你（DJ版）",
            "bundleGroupName": "怎么说我不爱你（DJ版）",
        },
        {
            "fileName": "怎么说我不爱你 （DJ版）.mp3",
            "fileType": "audio",
            "fileSize": 16,
            "fileData": dummy_b64,
            # 刻意不传 clip_struct_type，验证后端按 audio 自动识别为 music
            "metadata": {
                "bundle_keywords": ["怎么说我不爱你", "跳舞"],
                "cold_scene_trigger_ms": 5000,
            },
            "bundleGroup": "怎么说我不爱你（DJ版）",
            "bundleGroupName": "怎么说我不爱你（DJ版）",
        },
    ]

    result = import_materials(conn, tmp_path, "talent", materials, "req-fix-001")
    assert result["accepted"] is True
    bundle_version = result["bundles"][0]["bundleVersion"]
    assert "qiansi_xi" not in bundle_version
    assert re.fullmatch(r"v-talent-[a-z0-9_]+-\d{14}", bundle_version)

    bundle_dir = tmp_path / bundle_version
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    clips_by_type = {}
    for c in manifest["clips"]:
        clips_by_type.setdefault(c["clip_type"], []).append(c)

    # 1. 音频识别为 music
    assert len(clips_by_type.get("music", [])) == 1
    assert clips_by_type["music"][0]["file"].endswith(".mp3")
    assert "怎么说我不爱你DJ版" in clips_by_type["music"][0]["clip_id"]

    # 2. 自动补齐 opening & ending 且命名对齐 {bundle_version}-opening / -ending
    assert len(clips_by_type.get("opening", [])) == 1
    assert len(clips_by_type.get("ending", [])) == 1
    assert clips_by_type["opening"][0]["file"] == f"{bundle_version}-opening.mp4"
    assert clips_by_type["ending"][0]["file"] == f"{bundle_version}-ending.mp4"
    assert (bundle_dir / "clips" / f"{bundle_version}-opening.mp4").is_file()
    assert (bundle_dir / "clips" / f"{bundle_version}-ending.mp4").is_file()

    # 3. contracts 生成且全部通过 validate_v2 + verify_bundle_dir_b
    contracts_dir = bundle_dir / "contracts"
    contract_files = sorted(p.name for p in contracts_dir.glob("*.json"))
    assert f"{bundle_version}-opening.json" in contract_files
    assert f"{bundle_version}-ending.json" in contract_files
    assert f"{bundle_version}-music.json" in contract_files
    assert f"{bundle_version}-main-0.json" in contract_files
    assert len(contract_files) == len(manifest["clips"])

    for p in contracts_dir.glob("*.json"):
        verdict = validate_v2(json.loads(p.read_text(encoding="utf-8")))
        assert isinstance(verdict, Validated), f"contract {p.name} rejected: {verdict}"

    vr = verify_bundle_dir_b(bundle_dir)
    assert vr.ok, f"verify_bundle_dir_b failed: {vr.reason}"


def test_api_material_import_updates_scenes_and_active_bundle(tmp_path: Path):
    """验证 POST /api/material/import 后，新 bundle 写入 scenes.json 且加入 active_bundle.json。"""
    import infra.db as db
    from broadcast_director.compliance_gate import ComplianceGate
    from broadcast_director.state import BState
    from infra.timebase import FakeClock
    from shared_core.policy_config import load_policy, runtime_env

    bundles_dir = tmp_path / "bundles"
    bundles_dir.mkdir(parents=True)
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "scene_events").mkdir()
    (cfg_dir / "scene_events" / "talent.json").write_text(
        json.dumps({"scene": "talent", "presets": []}), encoding="utf-8"
    )
    (cfg_dir / "scenes.json").write_text(
        json.dumps({
            "schema_version": "2",
            "default_scene": "talent",
            "scenes": [{
                "key": "talent",
                "label": "才艺直播",
                "bundle_groups": [{"name": "牵丝戏", "bundle_version": None}],
                "event_library": "scene_events/talent.json",
                "cold_scene_strategy": "round_robin",
                "cold_scene_config": {},
                "cold_scene_trigger_ms": 30000,
                "cold_scene_min_interval_ms": 60000,
            }],
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    db_path = tmp_path / "b.db"
    conn = db.setup("B", db_path=db_path)
    # 预先放入一个已在 active_bundle.json 中的旧版本（模拟已有曲目）
    legacy_ver = "v-talent-legacy-20261206000000"
    legacy_dir = bundles_dir / legacy_ver
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "manifest.json").write_text(
        json.dumps({"schema_version": "2.0.0", "bundle_version": legacy_ver, "clips": []}),
        encoding="utf-8",
    )
    (bundles_dir / "active_bundle.json").write_text(
        json.dumps({
            "bundle_version": legacy_ver,
            "prev_version": None,
            "content_sha256": "0" * 64,
            "activated_at_ms": 1,
            "state": "active",
            "env": "LIVE",
            "extra": {"scene": "talent", "bundle_versions": [legacy_ver]},
        }),
        encoding="utf-8",
    )

    policy = load_policy()
    policy.update({
        "db_path_b": str(db_path),
        "bundles_dir": str(bundles_dir),
        "config_dir": str(cfg_dir),
    })
    state = BState(
        conn=conn,
        policy=policy,
        bundles_dir=bundles_dir,
        clock=FakeClock(),
        gate=ComplianceGate(),
        indexes={},
        active=read_active(bundles_dir),
        schema_version=db.current_version(conn) or db.EXPECTED_SCHEMA_VERSION,
        env=runtime_env(),
        scene="talent",
    )
    app = b_api.create_app(state)

    dummy_b64 = base64.b64encode(b"fake-media-bytes").decode("ascii")
    payload = {
        "scene": "talent",
        "requestId": "req-api-001",
        "materials": [
            {
                "fileName": "main.mp4",
                "fileType": "video",
                "fileSize": 16,
                "fileData": dummy_b64,
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "clip_phase": "demonstration",
                    "bundle_keywords": ["怎么说我不爱你"],
                    "cold_scene_trigger_ms": 5000,
                },
                "bundleGroup": "怎么说我不爱你（DJ版）",
                "bundleGroupName": "怎么说我不爱你（DJ版）",
            },
            {
                "fileName": "怎么说我不爱你 （DJ版）.mp3",
                "fileType": "audio",
                "fileSize": 16,
                "fileData": dummy_b64,
                "metadata": {
                    "bundle_keywords": ["怎么说我不爱你"],
                    "cold_scene_trigger_ms": 5000,
                },
                "bundleGroup": "怎么说我不爱你（DJ版）",
                "bundleGroupName": "怎么说我不爱你（DJ版）",
            },
        ],
    }

    with TestClient(app) as client:
        resp = client.post("/api/material/import", json=payload)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["code"] == 0
        version = body["data"]["bundles"][0]["bundleVersion"]

        # scenes.json 保留了原“牵丝戏”，新增了“怎么说我不爱你DJ版”且含 idle_enter/transition
        scenes_data = json.loads((cfg_dir / "scenes.json").read_text(encoding="utf-8"))
        groups_by_name = {g["name"]: g for g in scenes_data["scenes"][0]["bundle_groups"]}
        assert "牵丝戏" in groups_by_name
        added = groups_by_name["怎么说我不爱你DJ版"]
        assert added["bundle_version"] == version
        assert added["idle_enter"] == "slide"
        assert added["transition"] == {"type": "camera_switch", "duration_ms": 300}

        # active_bundle.json 保留了原有 legacy_ver 并追加了新 bundle（不替换丢失）
        active = read_active(bundles_dir)
        assert active is not None
        active_versions = (active.get("extra") or {}).get("bundle_versions", [])
        assert legacy_ver in active_versions
        assert version in active_versions
