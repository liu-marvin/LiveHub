"""Incremental capability tests: model-driven generation + RTMP streaming.

Covers the new seams without touching the frozen V2 semantics:
  - generation produces Scripts that pass through the existing 8-stage pipeline
  - GenerationRender degrades to legacy path without asset_refs
  - streamer is intent-only in DRY_RUN and refuses LIVE without an RTMP URL
  - console routes send the new endpoints to the correct upstream
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import shared_core.policy_config as pc
from broadcast_director import streamer
from broadcast_director.api import create_app as b_app
from console.routes import resolve_route
from content_factory.api import create_app as a_app
from content_factory.generation_provider import (
    SCENE_KEYS,
    GenerationRequest,
    LocalGeneration,
)
from tests.real_deps import require_real_backends


@pytest.fixture()
def isolated_policy(tmp_path, monkeypatch):
    require_real_backends()
    policy = json.loads(Path("config/policy_config.yaml").read_text())
    policy.update({
        "db_path": str(tmp_path / "a.db"),
        "db_path_b": str(tmp_path / "b.db"),
        "db_path_m": str(tmp_path / "m.db"),
        "bundles_dir": str(tmp_path / "bundles"),
    })
    pf = tmp_path / "policy.json"
    pf.write_text(json.dumps(policy))
    monkeypatch.setattr(pc, "_DEFAULT_CONFIG", pf)
    return policy


def test_local_generation_is_deterministic():
    g = LocalGeneration()
    req = GenerationRequest(theme="夏季连衣裙", prompt="面料轻薄", count=2)
    a = g.generate(req, "/tmp")
    b = g.generate(req, "/tmp")
    assert [s.text for s in a] == [s.text for s in b]
    assert all(s.generation_mode == "model_generation" for s in a)


def test_generation_pipeline_publishes_bundle(isolated_policy):
    with TestClient(a_app()) as c:
        r = c.post("/api/generate", json={"theme": "夏季连衣裙", "count": 2,
                                          "prompt": "面料轻薄透气"})
        assert r.status_code == 200 and r.json()["code"] == 0
        data = r.json()["data"]
        assert data["published"] == 2
        assert data["bundle_version"]
        rb = c.post("/api/bundle", json={})
        assert rb.json()["code"] == 0
        assert rb.json()["data"]["implicit_label_count"] == 2


def test_generation_replay_is_idempotent(isolated_policy):
    payload = {"theme": "帆布包", "count": 1, "prompt": "大容量"}
    with TestClient(a_app()) as c:
        first = c.post("/api/generate", json=payload).json()["data"]
        second = c.post("/api/generate", json=payload).json()["data"]
        assert first["batch_id"] == second["batch_id"]
        assert second["replay"] is True


# ---------------------------------------------------------------------------
# V2 six scenes x per-scene count (incremental capability, 2026-11-29).
# ---------------------------------------------------------------------------

def test_local_generation_six_scenes_distinct():
    """Each selected scene gets N substantively different startup clips."""
    req = GenerationRequest(theme="夏季连衣裙", count=2, scenes=list(SCENE_KEYS))
    scripts = LocalGeneration().generate(req, "/tmp")
    assert len(scripts) == len(SCENE_KEYS) * 2
    assert len({s.clip_id for s in scripts}) == len(scripts)
    assert len({s.text for s in scripts}) == len(scripts)
    assert [s.slot_values["scene"] for s in scripts] == [
        sc for sc in SCENE_KEYS for _ in range(2)]
    assert all(s.slot_values["scene_label"] for s in scripts)


def test_local_generation_empty_scenes_is_legacy():
    """Old callers must see byte-identical clip ids and text."""
    req = GenerationRequest(theme="帆布包", count=2)
    scripts = LocalGeneration().generate(req, "/tmp")
    assert [s.clip_id for s in scripts] == ["gen-00000000", "gen-00000001"]
    assert scripts[0].text == "今天给大家介绍帆布包，喜欢的观众记得点赞关注。"
    assert "scene" not in scripts[0].slot_values


def test_generation_six_scenes_pipeline(isolated_policy):
    """All scene clips survive the existing eight-stage pipeline."""
    with TestClient(a_app()) as c:
        r = c.post("/api/generate", json={"theme": "夏季连衣裙", "count": 2,
                                          "scenes": list(SCENE_KEYS)})
        assert r.status_code == 200 and r.json()["code"] == 0
        d = r.json()["data"]
        assert d["clips_requested"] == 12
        assert d["published"] == 12          # no clip may be dropped
        assert d["failed_clips"] == []
        assert d["per_scene_count"] == 2
        assert [x["key"] for x in d["scenes"]] == list(SCENE_KEYS)
        assert all(x["clips"] == 2 for x in d["scenes"])


def test_generation_rejects_illegal_scene(isolated_policy):
    with TestClient(a_app()) as c:
        r = c.post("/api/generate", json={"theme": "x", "scenes": ["no_such_scene"]})
        assert r.status_code == 422 and r.json()["code"] == 422
        assert "no_such_scene" in r.json()["message"]
        assert "ecommerce" in r.json()["message"]


def test_generation_scenes_participate_in_idempotency(isolated_policy):
    with TestClient(a_app()) as c:
        a = c.post("/api/generate", json={"theme": "x", "count": 1,
                                          "scenes": ["ecommerce"]}).json()["data"]
        b = c.post("/api/generate", json={"theme": "x", "count": 1,
                                          "scenes": ["talent"]}).json()["data"]
        c2 = c.post("/api/generate", json={"theme": "x", "count": 1,
                                           "scenes": ["ecommerce"]}).json()["data"]
        assert a["batch_id"] != b["batch_id"]
        assert c2["batch_id"] == a["batch_id"] and c2["replay"] is True


def test_failed_batch_is_retryable(isolated_policy):
    """A historical FAILED batch must not pin the operator forever."""
    payload = {"theme": "重试测试", "count": 1, "scenes": ["ecommerce"]}
    with TestClient(a_app()) as c:
        state = c.app.state.state
        first = c.post("/api/generate", json=payload).json()["data"]
        old_bid = first["batch_id"]
        # Simulate a historic failure without deleting or rewriting rows.
        state.conn.execute(
            "UPDATE content_batch SET state='FAILED' WHERE batch_id=?", (old_bid,))
        retry = c.post("/api/generate", json=payload).json()
        assert retry["code"] == 0
        rd = retry["data"]
        assert rd["batch_id"] != old_bid and rd["published"] == 1
        third = c.post("/api/generate", json=payload).json()["data"]
        assert third["replay"] is True and third["state"] == "PUBLISHED"
        rows = [dict(r) for r in state.conn.execute(
            "SELECT batch_id,state FROM content_batch")]
        assert any(r["batch_id"] == old_bid and r["state"] == "FAILED" for r in rows)


def test_b_import_event_and_unconfigured_stream(isolated_policy):
    with TestClient(a_app()) as ca:
        ca.post("/api/generate", json={"theme": "连衣裙", "count": 2, "prompt": "轻薄"})
    streamer.reset_runtime()
    with TestClient(b_app()) as cb:
        assert cb.post("/api/bundle/import", json={}).json()["code"] == 0
        ev = cb.post("/api/event", json={"source": "console", "event_id": "evt-1"}).json()
        assert ev["code"] == 0
        assert ev["data"]["decision"]["played"] == 1
        snap = cb.get("/api/mode").json()["data"]
        assert snap["mode"] == "unconfigured" and snap["streaming"] is False
        play = cb.post("/api/stream/play", json={"request_id": "r1"}).json()
        assert play["code"] == 422 and "RTMP URL not configured" in play["message"]
        bad = cb.post("/api/mode", json={"mode": "live"})
        assert bad.status_code == 400
    streamer.reset_runtime()


@pytest.mark.parametrize("path,query,target", [
    ("/api/generate", {}, "A"),
    ("/api/mode", {}, "B"),
    ("/api/stream/status", {}, "B"),
    ("/api/stream/start", {}, "B"),
    ("/api/stream/force_next", {}, "B"),
    ("/api/stream/play", {}, "B"),
    ("/api/stream/stop", {}, "B"),
])
def test_new_console_routes(path, query, target):
    assert resolve_route(path, query).target == target
