"""用户故事验收测试（docs/architecture_v2/01_需求说明.md §1.3 US-1..US-9）。

这些用例覆盖"故事可验收"的最小判据；涉及真机 OBS/RTMP/平台画面的部分只验证
DRY-RUN 契约与进程内状态，真机项仍由 tests/REAL_VERIFY.md 跟踪。
"""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from broadcast_director import streamer
from broadcast_director.realism import RealismPolicy
from console.routes import resolve_route
from content_factory.expansion_matrix import assert_capacity, expand
from shared_core.provider_ports import (
    AudioArtifact,
    GateResult,
    LabeledMedia,
    LabelPayload,
    MediaArtifact,
    Ports,
    Script,
    VideoArtifact,
)
from shared_core.ref_data_registry import load_registry
from shared_core.render_backend import render_batch
from shared_core.unified_spec import get_spec
from shared_core.variable_template import fill
from tests import ab_support as S

# ---------------------------------------------------------------------------
# Test doubles for US-3 (local/cloud backend swap proof)
# ---------------------------------------------------------------------------


def _story_script() -> Script:
    return Script(
        clip_id="us3-clip",
        text="用户故事测试脚本",
        template_id="t-story",
        tone="friendly",
        expression="plain",
        intent="price",
        role="core",
        topic="价格",
        product_id="p001",
        product_numbers=(99,),
    )


class _StoryTts:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def synthesize(self, script: Script, out_dir: str) -> AudioArtifact:
        return AudioArtifact(
            path=f"{self.prefix}/{script.clip_id}.wav",
            sha256="a" * 64,
            duration_ms=8000,
        )


class _StoryRender:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def render(
        self, script: Script, audio: AudioArtifact, spec: object, out_dir: str
    ) -> VideoArtifact:
        return VideoArtifact(
            path=f"{self.prefix}/{script.clip_id}.mp4",
            sha256="b" * 64,
            fps=25,
            duration_ms=8000,
            seam_ms=400,
        )


class _StoryNormalizer:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def transcode(self, src: VideoArtifact, spec: object, out_dir: str) -> MediaArtifact:
        return MediaArtifact(
            path=f"{self.prefix}/{Path(src.path).name}",
            sha256="c" * 64,
            fps=src.fps,
            duration_ms=src.duration_ms,
            seam_ms=src.seam_ms,
            profile="bake",
            container="mp4",
            width=720,
            height=1280,
        )


class _StoryLabelWriter:
    def write(
        self, media: MediaArtifact, payload: LabelPayload, out_dir: str
    ) -> LabeledMedia:
        return LabeledMedia(media_path=media.path, label_path="", payload=payload)


class _StoryLabelReader:
    def read(self, labeled: LabeledMedia) -> LabelPayload:
        return labeled.payload


class _StoryGate:
    def bench(self, spec: object) -> GateResult:
        return GateResult(True, "real", {})


def _story_ports(prefix: str) -> Ports:
    return Ports(
        tts=_StoryTts(prefix),
        render=_StoryRender(prefix),
        normalizer=_StoryNormalizer(prefix),
        label_writer=_StoryLabelWriter(),
        label_reader=_StoryLabelReader(),
        gate=_StoryGate(),
        mode="real",
    )


def _label_payload() -> LabelPayload:
    return LabelPayload(
        Label=1,
        ContentProducer="story-suite",
        ProduceID="us3",
        ReservedCode1="",
        ContentPropagator="story-suite",
        PropagateID="us3",
        ReservedCode2="",
        issuer="LocalGeneration",
        generated_at_ms=0,
        content_digest="c" * 64,
    )


# ---------------------------------------------------------------------------
# US-1 / US-2 / US-5 / US-9 need a real imported bundle in B.
# ---------------------------------------------------------------------------


def _import_story_bundle(client: TestClient) -> dict:
    return S.assert_ok(client.post("/api/bundle/import", json={}))["data"]


def test_us1_price_answer_is_fast_and_not_identical(
    b_client: tuple[FastAPI, TestClient],
) -> None:
    """观众问"多少钱"时快速得到回答，多次措辞不完全相同。"""
    _app, client = b_client
    _import_story_bundle(client)
    picked: list[str] = []
    accepted = 0
    for i in range(4):
        started = time.monotonic()
        body = S.assert_ok(client.post("/api/event", json={
            "source": "dyhub",
            "event_id": f"us1-price-{i}",
            "user": f"us1-user-{i}",
            "kind": "chat",
            "intent": "price",
            "text": "多少钱",
        }))["data"]
        elapsed_ms = int((time.monotonic() - started) * 1000)
        assert elapsed_ms < 1500, (i, elapsed_ms)
        decision = body["decision"]
        if decision["status"] != "accepted":
            continue
        accepted += 1
        assert decision["played"] == 1, decision
        picked.extend(str(c) for c in decision["clips"][:1])
    assert accepted >= 2, f"价格事件未被稳定受理：{accepted}/4"
    assert len(set(picked)) >= 2, f"多次回答全部相同：{picked}"


def test_us2_emergency_stop_enters_safe_with_label(
    b_client: tuple[FastAPI, TestClient], ab_env: S.AbEnv
) -> None:
    """紧急制动进入 SAFE；不停播、不黑屏、AI 标识仍可见。"""
    _app, client = b_client
    _import_story_bundle(client)
    S.assert_ok(client.post("/api/event", json={
        "source": "dyhub", "event_id": "us2-event", "text": "多少钱",
        "intent": "price",
    }))
    stopped = S.assert_ok(client.post("/api/emergency_stop", json={
        "request_id": "us2-stop",
        "actor": "alice",
        "actor_role": "operator",
        "actor_source": "console",
        "reason": "user story 2",
    }))["data"]
    assert stopped["state"] == "SAFE"
    assert stopped["ai_label_visible"] is True
    row = ab_env.conn_b.execute(
        "SELECT action_kind,env FROM audit_event WHERE action='emergency_stop' "
        "ORDER BY audit_id DESC LIMIT 1"
    ).fetchone()
    assert row is not None and row["action_kind"] == "emergency_stop"
    assert row["env"] == "GRAY"
    recovered = S.assert_ok(client.post("/api/recover", json={
        "request_id": "us2-recover",
        "actor": "alice",
        "actor_role": "operator",
        "actor_source": "console",
    }))["data"]
    assert recovered["state"] == "AI_LIVE"


def test_us5_hit_stats_are_queryable(
    b_client: tuple[FastAPI, TestClient], ab_env: S.AbEnv
) -> None:
    """运营可看到切片命中与事件统计。"""
    _app, client = b_client
    _import_story_bundle(client)
    for i in range(3):
        S.assert_ok(client.post("/api/event", json={
            "source": "dyhub", "event_id": f"us5-{i}", "intent": "price",
        }))
    status = S.assert_ok(client.get("/api/status?profile=B"))["data"]
    assert status["broadcast_events"] == S.count(ab_env.conn_b, "broadcast_event")
    assert status["play_events"] == S.count(ab_env.conn_b, "play_event")
    assert status["play_events"] >= 1
    assert status["audit_events"] == S.count(ab_env.conn_b, "audit_event")
    assert status["latency_samples"] >= 0


# ---------------------------------------------------------------------------
# US-3 / US-4 / US-6 / US-7 are pure or port-level tests.
# ---------------------------------------------------------------------------


def test_us3_local_manifest_is_portable_to_cloud_ports() -> None:
    """本地 4060 生产的 manifest 换云后端不改业务代码。"""
    spec = get_spec("bake")
    script = _story_script()
    local = render_batch([script], spec, _story_ports("local"), "/tmp/local")
    cloud = render_batch([script], spec, _story_ports("cloud"), "/tmp/cloud")
    assert len(local) == len(cloud) == 1
    assert local[0].path.startswith("local/") and cloud[0].path.startswith("cloud/")
    for field in ("profile", "fps", "duration_ms", "seam_ms", "width", "height"):
        assert getattr(local[0], field) == getattr(cloud[0], field), field


def test_us4_cold_start_rule_emits_timed_response() -> None:
    """冷场时规则化抛话，延迟落在 product 档位区间。"""
    clips = [
        {"id": "c1", "intent": "product", "role": "core"},
        {"id": "c2", "intent": "product", "role": "single"},
    ]
    policy = RealismPolicy(clips, seed=7)
    decision = policy.decide({"kind": "timer", "text": "", "user_hash": ""}, now=1000.0)
    assert decision.accept is True
    assert decision.clip_ids, decision
    # timer 走 product 意图，DELAY_PROFILE 未单列 product，回退 unknown(2.8±1.2s)。
    assert 1600 <= decision.delay_ms <= 5200, decision.delay_ms


def test_us6_ten_skus_produce_ten_scripts() -> None:
    """夜里导入 10 个 SKU，早上得到 10 条可生产话术。"""
    registry = copy.deepcopy(load_registry())
    skus = [f"sku-{i:03d}" for i in range(1, 11)]
    registry["matrices"]["variable_slots"]["商品名"] = skus
    registry["lexicon"]["product_db"] = {
        sku: {"name": f"SKU {i}", "price": i, "allowed_numbers": [i]}
        for i, sku in enumerate(skus, start=1)
    }
    assert assert_capacity(registry, 10) >= 3.0
    # 商品名是第三个变量槽，后面还有 3×4×3 个槽位 × 4 个变体；
    # 每个 SKU 占 144 个组合，取 1440 才能覆盖全部 10 个 SKU。
    scripts = expand(registry, count=1440)
    assert len(scripts) >= 10
    assert {s.product_id for s in scripts} == set(skus)
    display_names = {f"SKU {i}" for i in range(1, 11)}
    assert all(any(name in s.text for name in display_names) for s in scripts)


def test_us7_price_variable_change_regenerates_text() -> None:
    """改一个价格变量，相关切片话术随之变化。"""
    template = "{称呼}问价格，{商品名}是{价位档}，{卖点}。"
    slots = {
        "称呼": "家人们",
        "商品名": "示例保温杯",
        "卖点": "保温耐用",
    }
    old = fill(template, {**slots, "价位档": "两位数价位"})
    new = fill(template, {**slots, "价位档": "百元内价位"})
    assert old != new
    assert "两位数价位" in old and "百元内价位" in new
    assert "{" not in new


# ---------------------------------------------------------------------------
# US-8 / US-9 are contract + shell/API flow tests.
# ---------------------------------------------------------------------------


def test_us8_switch_contract_has_no_black_frame_risk(ab_env: S.AbEnv) -> None:
    """切片切换无黑帧、AI 标识常在（DRY-RUN 契约级判据）。"""
    version = str(S.active_payload(ab_env)["bundle_version"])
    bundle_dir = ab_env.bundles_dir / version
    contracts = sorted((bundle_dir / "contracts").glob("*.json"))
    assert contracts, "bundle 内没有 ContentContract"
    manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
    assert all(c["implicit_label_present"] is True for c in manifest["clips"])
    assert all(c["ai_label_required"] is True for c in manifest["clips"])
    for path in contracts:
        contract = json.loads(path.read_text(encoding="utf-8"))
        assert int(contract["media"]["fps"]) >= 25, path
        assert int(contract["semantic"]["in_seam_ms"]) >= 350, path
        assert int(contract["semantic"]["out_seam_ms"]) >= 350, path
        assert contract["compliance"]["ai_label_required"] is True, path


def test_us9_web_entry_drives_mode_and_stream_status(
    b_client: tuple[FastAPI, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Web 入口可驱动模式/推流状态；壳按最长前缀正确分流。"""
    assert resolve_route("/api/generate", {}).target == "A"
    assert resolve_route("/api/mode", {}).target == "B"
    assert resolve_route("/api/stream/play", {}).target == "B"
    assert resolve_route("/api/stream/start", {}).target == "B"
    assert resolve_route("/api/stream/force_next", {}).target == "B"
    assert resolve_route("/api/preview/us1-clip", {}).target == "local"

    from broadcast_director import obs_client

    class FakeObs:
        def query(self, op, payload=None):
            if op == "GetStreamServiceSettings":
                return {"streamServiceSettings": {"server": "rtmp://127.0.0.1/live/story"}}
            if op == "GetStreamStatus":
                return {"outputActive": False}
            raise AssertionError(op)

        def call(self, op, payload=None):
            return obs_client.ObsReceipt(True, "ok")

    monkeypatch.setenv("OBS_WS_HOST", "127.0.0.1")
    monkeypatch.setattr(streamer, "_READ", FakeObs())
    monkeypatch.setattr(streamer, "_WRITE", FakeObs())
    _app, client = b_client
    try:
        bad = client.post("/api/mode", json={
            "mode": "live",
            "rtmp_url": "rtmp://127.0.0.1/live/story",
            "request_id": "us9-rejected",
        })
        assert bad.status_code == 400 and "no longer accepted" in bad.json()["message"]
        live = S.assert_ok(client.post("/api/mode", json={
            "mode": "live", "request_id": "us9-live",
        }))["data"]
        assert live["mode"] == "live"
        assert "<redacted>" in json.dumps(live, ensure_ascii=False)
        status = S.assert_ok(client.get("/api/stream/status"))["data"]
        assert status["mode"] == "live"
    finally:
        streamer.reset_runtime()
