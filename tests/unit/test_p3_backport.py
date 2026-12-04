"""P3 regression tests: demo-leading capabilities ported into src/.

- topic ranking: cooldown pushed to tail, deterministic, duplicate_rate.
- rules engine: four modes, priority order, explicit 'any' semantics.
- realism: sampling, intent inference, composed clips, repeat rephrase.
- OBS: no OBS_WS_HOST fails loud with ObsUnavailable; permission split enforced.
- gate: real bench JSON drives observed values, never a fabricated green.
- vendor render: providers + contract shape, key gating.
"""
from __future__ import annotations

import json

import pytest

from broadcast_director import obs_client, realism, rules
from content_factory.providers import real, vendor_render
from shared_core import topic_engine
from shared_core.unified_spec import get_spec

# ---- topic engine ---------------------------------------------------------

def test_rank_topics_cooldown_and_duplicate_rate():
    now = 2_000_000_000_000
    topics = [{"id": "a", "weight": 1.0}, {"id": "b", "weight": 1.0},
              {"id": "c", "weight": 1.0}]
    usage = {"a": now - 100, "a#n": 2, "b": now - 1_000_000, "b#n": 0}
    ranked = topic_engine.rank_topics(topics, usage, now, cooldown_ms=1000, seed=1)
    assert ranked[-1]["id"] == "a"  # cooldown -> tail
    assert [t["id"] for t in topic_engine.rank_topics(topics, usage, now, 1000, seed=1)] == \
           [t["id"] for t in ranked]
    assert topic_engine.duplicate_rate(["a", "a", "b"]) == pytest.approx(1 / 3)
    assert topic_engine.duplicate_rate(["a"]) == 0.0


# ---- rules ----------------------------------------------------------------

def test_rules_modes_and_priority():
    loader = rules.RuleLoader([
        {"name": "high", "events": ["chat"], "mode": "contains",
         "keywords": ["价格"], "clip_id": "high_1", "priority": 10},
        {"name": "low", "events": ["chat"], "mode": "regex",
         "keywords": ["多少|几块"], "clip_id": "low_1", "priority": 2},
        {"name": "exact", "events": ["chat"], "mode": "exact",
         "keywords": ["你好"], "clip_id": "exact_1", "priority": 5},
    ])
    hits = loader.match({"kind": "chat", "text": "这个价格多少", "value": 0})
    assert [h.clip_id for h in hits] == ["high_1", "low_1"]
    assert loader.match({"kind": "chat", "text": "你好", "value": 0})[0].clip_id == "exact_1"


def test_rules_any_and_empty_keywords():
    loader = rules.RuleLoader([
        {"name": "gift", "events": ["gift"], "mode": "any", "keywords": [],
         "clip_id": "thanks", "priority": 10, "min_value": 100},
    ])
    assert loader.match({"kind": "gift", "text": "", "value": 100})[0].clip_id == "thanks"
    assert loader.match({"kind": "gift", "text": "", "value": 1}) == []
    with pytest.raises(rules.RuleError):
        rules.RuleLoader([{"mode": "bogus", "clip_id": "x"}])


# ---- realism --------------------------------------------------------------

def test_realism_intent_and_composed_clips():
    clips = [
        {"id": "ack1", "intent": "price", "role": "ack"},
        {"id": "core1", "intent": "price", "role": "core"},
        {"id": "tail1", "intent": "price", "role": "tail"},
    ]
    # chat responds selectively (rate 0.22); find a seed that samples in so
    # the composed-selection branch is exercised deterministically.
    decision = None
    for seed in range(20):
        candidate = realism.RealismPolicy(clips, seed=seed).decide(
            {"kind": "chat", "text": "多少钱", "value": 0, "user_hash": "u1"},
            now=1_000_000)
        if candidate.accept:
            decision = candidate
            break
    assert decision is not None
    assert "core1" in decision.clip_ids
    assert decision.delay_ms > 0
    assert realism._infer_intent("gift", "") == "thanks"
    assert realism._infer_intent("chat", "怎么买") == "buy"


def test_realism_manual_always_accepted():
    policy = realism.RealismPolicy([], seed=1)
    d = policy.decide({"kind": "manual", "clip_id": "manual_1"})
    assert d.accept and d.clip_ids == ["manual_1"] and d.delay_ms == 0


# ---- OBS ------------------------------------------------------------------

def test_obs_fail_loud_and_permission_split(monkeypatch):
    obs_client.reset_v5()
    monkeypatch.delenv("OBS_WS_HOST", raising=False)
    restricted = obs_client.RestrictedObsClient()
    # No OBS configuration: a read probe must fail loud, never a fake receipt.
    with pytest.raises(obs_client.ObsUnavailable):
        restricted.call("GetCurrentProgramScene")
    with pytest.raises(PermissionError):
        restricted.call("SetCurrentProgramScene")
    # 显式传入单缓冲模式槽位，避免双缓冲验证
    director = obs_client.ObsDirector(slots=("媒体", "媒体"))
    with pytest.raises(obs_client.ObsUnavailable):
        director.switch("clips/a.mp4")


# ---- bench gate -----------------------------------------------------------

def test_gate_reads_real_bench_json(tmp_path, monkeypatch):
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"observed": {"vram_head_mb": 6500, "rtf": 0.4}}))
    monkeypatch.setenv("LIVEHUB_BENCH_JSON", str(bench))
    result = real.RealGate().bench(get_spec("bake"))
    assert result.checks["vram_head_mb"]["observed"] == 6500
    assert result.checks["rtf"]["observed"] == 0.4
    assert result.passed is True


def test_gate_bench_honours_real_verdict(tmp_path, monkeypatch):
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({
        "passed": False, "observed": {"vram_head_mb": 9000},
    }))
    monkeypatch.setenv("LIVEHUB_BENCH_JSON", str(bench))
    result = real.RealGate().bench(get_spec("bake"))
    assert result.passed is False
    assert result.checks["vram_head_mb"]["observed"] == 9000
    monkeypatch.delenv("LIVEHUB_BENCH_JSON")
    with pytest.raises(RuntimeError, match="not configured"):
        real.RealGate().bench(get_spec("bake"))


# ---- vendor render --------------------------------------------------------

def test_vendor_providers_and_contract():
    assert set(vendor_render.PROVIDERS) == {"vidu", "kling", "heygen", "local"}
    job = vendor_render.RenderJob("j1", "c1", text="hello")
    local = vendor_render.Local4060Provider()
    submitted = local.submit(job)
    assert submitted.status == "running" and submitted.cost_units == 0.0
    contract = local.to_contract(submitted, {"scene": "studio"})
    assert contract["produced_by"] == "local_4060"
    assert contract["semantic"]["scene"] == "studio"


def test_vendor_requires_credential(monkeypatch):
    monkeypatch.delenv("VIDU_API_KEY", raising=False)
    from shared_core.provider_ports import ProviderUnavailable
    with pytest.raises(ProviderUnavailable):
        vendor_render.ViduProvider().submit(
            vendor_render.RenderJob("j1", "c1", text="hello"))
