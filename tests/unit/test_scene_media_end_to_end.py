"""场景切换 -> ACTIVE 指针 -> 预览列表 -> 媒体字节 的端到端链路测试。

用真实仓库的 ``bundles/`` 与 ``config/`` 跑一遍完整链路，确认：

1. 切换场景后，ACTIVE 指针指向磁盘上真实存在的 bundle 目录（不是虚拟合并目录）；
2. 指针记录该场景的完整 bundle 集合（``extra.bundle_versions``）；
3. console 预览列出该场景所有 bundle 的 clips，视频类切片全部可播；
4. 预览媒体端点返回真实 mp4 字节，Range 请求返回 206；
5. 素材导入后新 bundle 登记回 ``config/scenes.json``，并能立即在预览中播放。
"""
from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import infra.db as db
from broadcast_director import bundle_importer
from broadcast_director.compliance_gate import ComplianceGate
from broadcast_director.state import BState
from console import preview
from infra.timebase import FakeClock
from shared_core.policy_config import load_policy, runtime_env
from tests import ab_support as S
from tests.unit.test_console_contract import BridgeTransport

ROOT = Path(__file__).resolve().parents[2]
SOURCE_BUNDLES = ROOT / "bundles"
SOURCE_CONFIG = ROOT / "config"
_VIDEO_SUFFIXES = (".mp4", ".m4v", ".webm")


@pytest.fixture()
def scene_env(tmp_path: Path):
    """真实 bundles/ + config/ 的临时副本，配好 B 侧 state。"""
    bundles = tmp_path / "bundles"
    shutil.copytree(SOURCE_BUNDLES, bundles, ignore=shutil.ignore_patterns(".*"))
    config = tmp_path / "config"
    shutil.copytree(SOURCE_CONFIG, config)
    db_path = tmp_path / "b.db"
    conn = db.setup("B", db_path=db_path)
    policy = load_policy()
    policy.update({"db_path_b": str(db_path), "bundles_dir": str(bundles),
                   "config_dir": str(config)})
    state = BState(
        conn=conn, policy=policy, bundles_dir=bundles, clock=FakeClock(),
        gate=ComplianceGate(), indexes={},
        active=bundle_importer.read_active(bundles),
        schema_version=db.current_version(conn) or db.EXPECTED_SCHEMA_VERSION,
        env=runtime_env(),
    )
    try:
        yield state, bundles, config
    finally:
        conn.close()


def _pointer(bundles: Path) -> dict:
    return json.loads((bundles / "active_bundle.json").read_text(encoding="utf-8"))


def test_scene_switch_points_pointer_at_real_bundle(scene_env) -> None:
    state, bundles, _config = scene_env
    with S.open_b_client(state) as (_app, client):
        response = client.post("/api/scene/switch", json={"scene": "talent"})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["scene"] == "talent"

        pointer = _pointer(bundles)
        version = pointer["bundle_version"]
        # 指针必须指向真实 bundle 目录：它是 bundles/<version>/manifest.json 的定位器
        assert (bundles / version / "manifest.json").is_file(), \
            f"指针指向的 bundle 不存在: {version}"
        # 场景的完整 bundle 集合记在 extra 里，供预览与推流按来源解析媒体
        extra = pointer.get("extra") or {}
        assert extra.get("scene") == "talent"
        assert version in list(extra.get("bundle_versions") or [])
        assert list(extra.get("bundle_versions")) == list(data["bundle_versions"])


def test_preview_lists_and_streams_scene_media(scene_env) -> None:
    state, bundles, _config = scene_env
    with S.open_b_client(state) as (_app, b_client):
        switched = b_client.post("/api/scene/switch", json={"scene": "talent"})
        assert switched.status_code == 200, switched.text

        shell = S.make_console_app(
            type("E", (), {"policy": state.policy})(),
            transport=BridgeTransport(b_client))
        console = TestClient(shell)

        listing = console.get("/api/preview/clips").json()["data"]
        assert listing["bundle_versions"] == switched.json()["data"]["bundle_versions"]
        assert listing["clip_count"] > 0

        video_clips = [c for c in listing["clips"]
                       if (c["media"] or "").lower().endswith(_VIDEO_SUFFIXES)]
        assert video_clips, "没有视频切片"
        broken = [c["clip_id"] for c in video_clips if not c["available"]]
        assert not broken, f"视频切片不可播: {broken}"

        clip_id = video_clips[0]["clip_id"]
        full = console.get(f"/api/preview/{clip_id}")
        assert full.status_code == 200, full.text[:300]
        assert len(full.content) == video_clips[0]["bytes"]

        rng = console.get(f"/api/preview/{clip_id}", headers={"Range": "bytes=0-1023"})
        assert rng.status_code == 206, rng.text[:300]
        assert rng.headers["content-range"] == f"bytes 0-1023/{len(full.content)}"
        assert rng.content == full.content[:1024]

        facts = preview.probe(state.policy)
        assert facts["preview_media"] is True
        assert facts["preview_available_clips"] >= 1
        assert facts["preview_bundle"] == _pointer(bundles)["bundle_version"]


def test_imported_material_registers_and_plays(scene_env) -> None:
    state, bundles, config = scene_env
    with S.open_b_client(state) as (_app, b_client):
        # 取一个真实 mp4 作为导入样本
        sample_source = next(
            p for p in sorted(bundles.glob("v-*/clips/*.mp4")) if p.is_file())
        sample = sample_source.read_bytes()

        response = b_client.post("/api/material/import", json={
            "requestId": "e2e-1",
            "scene": "talent",
            "materials": [{
                "fileName": "e2e-clip.mp4",
                "fileType": "video",
                "fileSize": len(sample),
                "fileData": base64.b64encode(sample).decode(),
                "metadata": {"clipCategory": "opening", "action": "greeting",
                             "triggerPhrases": ["开场"]},
                "bundleGroup": "e2e",
            }],
        })
        assert response.status_code == 200, response.text[:400]
        imported = response.json()["data"]
        assert imported["accepted"] is True
        new_version = imported["bundles"][0]["bundleVersion"]
        assert (bundles / new_version / "manifest.json").is_file()

        # CHECKSUMS 用相对 POSIX 路径
        sums = (bundles / new_version / "CHECKSUMS").read_text("utf-8").splitlines()
        assert any("  clips/" in line for line in sums), "CHECKSUMS 未使用相对路径"

        # 新 bundle 登记回场景配置的 bundle_group
        scenes_cfg = json.loads((config / "scenes.json").read_text("utf-8"))
        talent_cfg = next(s for s in scenes_cfg["scenes"] if s["key"] == "talent")
        groups = {g["name"]: g["bundle_version"] for g in talent_cfg["bundle_groups"]}
        assert groups.get("e2e") == new_version, "新 bundle 未登记回场景配置"

        # 切换场景后，新素材进入 bundle 集合且立即可播
        switched = b_client.post("/api/scene/switch", json={"scene": "talent"})
        assert switched.status_code == 200, switched.text[:300]
        assert new_version in switched.json()["data"]["bundle_versions"]

        shell = S.make_console_app(
            type("E", (), {"policy": state.policy})(),
            transport=BridgeTransport(b_client))
        console = TestClient(shell)
        listing = console.get("/api/preview/clips").json()["data"]
        entry = next((c for c in listing["clips"]
                      if c["clip_id"].startswith("talent-e2e-")), None)
        assert entry is not None, "预览未列出新导入的切片"
        assert entry["available"] is True
        assert entry["bytes"] == len(sample)

        got = console.get(f"/api/preview/{entry['clip_id']}")
        assert got.status_code == 200, got.text[:300]
        assert got.content == sample, "预览返回的字节与导入文件不一致"
