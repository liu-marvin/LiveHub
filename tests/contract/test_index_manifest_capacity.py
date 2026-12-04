"""V1/V6/V12/V13 举证：7 索引、整包校验、manifest 审核门、扩容矩阵与配置安全。"""
from __future__ import annotations

import pytest

from shared_core.dispatch_index import IndexError_, build_five_indexes, verify_bundle_payload
from shared_core.manifest import ManifestError, build_manifest
from shared_core.policy_config import assert_client_safe, runtime_env, server_snapshot
from shared_core.ref_data_registry import capacity_headroom, combination_count, load_registry
from shared_core.topic_engine import TopicError, expand
from shared_core.unified_spec import appendix_e_fields, get_spec, legacy_profiles


def _contract(clip_id="clip-00000001"):
    return {
        "schema_version": "2.0.0",
        "contract_id": f"{clip_id}@2.0.0",
        "spec_profile": "bake",
        "media": {
            "path": f"clips/{clip_id}.mp4", "codec": "mp4/bake", "width": 320, "height": 180,
            "fps": 25, "duration_ms": 8000, "sha256": "a" * 64,
            "implicit_label": {"issuer": "rule_matrix", "generated_at_ms": 1, "content_digest": "d" * 64},
        },
        "semantic": {
            "clip_id": clip_id, "kind": "speech", "transcript": {"speech": "早上好", "product": "p001"},
            "scene": "default", "in_seam_ms": 350, "out_seam_ms": 350,
            "tone": "friendly", "expression": "plain",
            "intent": "greeting", "role": "ack", "topic": "开场", "response_key": "greeting_ack",
        },
        "ref_versions_json": {"ref_data_registry": "r1"},
        "license": {"status": "active", "revoke_policy": "hard_offline"},
        "compliance": {
            "ai_label_required": True, "lexicon_version": "lex-1",
            "review": {"check_result": "pass", "checker": "offline_gate",
                       "lexicon_version": "lex-1", "checked_at_ms": 1},
        },
        "produced_by": "rule_matrix", "produced_at_ms": 1,
    }


def _reviews_and_marks(ids):
    reviews = {cid: {"check_result": "pass", "checker": "offline_gate",
                     "lexicon_version": "lex-1", "checked_at_ms": 1} for cid in ids}
    marks = {cid: {"present": True} for cid in ids}
    return reviews, marks


# --- 组 4：manifest / 索引 / 整包校验 ---------------------------------------

def test_build_manifest_requires_passing_review_and_label_mark():
    ids = ["clip-00000001", "clip-00000002"]
    reviews, marks = _reviews_and_marks(ids)
    man = build_manifest([_contract(i) for i in ids], reviews, marks, "bv1")
    assert man["schema_version"] == "2.0.0"
    assert man["clip_count"] == 2
    assert man["env"] == runtime_env()
    assert len(man["clips"]) == 2
    for item in man["clips"]:
        assert item["compliance_review"]["check_result"] == "pass"
        assert item["implicit_label_present"] is True
        assert item["ai_label_required"] is True


@pytest.mark.parametrize("case", [
    "no_review", "review_fail", "no_label_mark", "label_present_false", "contract_rejected",
])
def test_build_manifest_rejects_any_missing_gate(case):
    cid = "clip-00000001"
    contracts = [_contract(cid)]
    reviews, marks = _reviews_and_marks([cid])
    if case == "no_review":
        reviews = {}
    elif case == "review_fail":
        reviews[cid] = {**reviews[cid], "check_result": "fail"}
    elif case == "no_label_mark":
        marks = {}
    elif case == "label_present_false":
        marks[cid] = {"present": False}
    elif case == "contract_rejected":
        bad = contracts[0]
        bad["compliance"]["ai_label_required"] = False
        contracts = [bad]
    with pytest.raises(ManifestError):
        build_manifest(contracts, reviews, marks, "bv1")


def test_build_five_indexes_returns_seven_indexes():
    ids = ["clip-00000001", "clip-00000002"]
    reviews, marks = _reviews_and_marks(ids)
    man = build_manifest([_contract(i) for i in ids], reviews, marks, "bv1")
    indexes = build_five_indexes(man, load_registry()["taxonomy"])
    assert set(indexes) == {
        "by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id", "by_keyword", "by_kind",
        "by_product", "by_trigger_phrase",
    }
    assert len(indexes) == 9
    for k in ("by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id"):
        assert indexes[k], f"主索引 {k} 不得为空"
    assert indexes["by_clip_id"] == {cid: [cid] for cid in ids}
    assert indexes["by_kind"]["speech"] == ids
    assert indexes["by_keyword"], "带 keywords 的 taxonomy 应产出兼容索引内容"


def test_build_five_indexes_materialises_missing_role_with_warning():
    clip = {"clip_id": "c1", "semantic": {"intent": "greeting", "topic": "开场", "kind": "speech"},
            "response_key": ""}
    indexes = build_five_indexes({"schema_version": "2.0.0", "clips": [clip]})
    assert indexes["by_role"]["single"] == ["c1"]
    assert "role materialised to single" in clip["warnings"]


@pytest.mark.parametrize("case", ["empty_clips", "invalid_role"])
def test_build_five_indexes_rejects_bad_bundle(case):
    if case == "empty_clips":
        man = {"schema_version": "2.0.0", "clips": []}
    else:
        man = {"schema_version": "2.0.0", "clips": [
            {"clip_id": "c1", "semantic": {"intent": "greeting", "role": "bogus", "topic": "开场"}}]}
    with pytest.raises(IndexError_):
        build_five_indexes(man)


def _verify_fixture():
    man = {"schema_version": "2.0.0", "clips": [
        {"clip_id": "c1", "compliance_review": {"check_result": "pass", "checker": "offline_gate"},
         "implicit_label_present": True, "ai_label_required": True}]}
    checksums = {"clips/c1.mp4": "a" * 64, "clips/c1.aigc.json": "b" * 64}
    return man, checksums, dict(checksums)


def test_verify_bundle_payload_accepts_intact_bundle():
    man, checksums, actual = _verify_fixture()
    assert verify_bundle_payload(man, checksums, actual).ok is True


@pytest.mark.parametrize("case", [
    "schema", "no_review", "review_fail", "no_label", "label_false", "ai_label_false",
    "checksum_set_mismatch", "media_tampered",
])
def test_verify_bundle_payload_rejects_any_missing_predicate(case):
    man, checksums, actual = _verify_fixture()
    if case == "schema":
        man["schema_version"] = "1.0.0"
    elif case == "no_review":
        man["clips"][0].pop("compliance_review")
    elif case == "review_fail":
        man["clips"][0]["compliance_review"]["check_result"] = "fail"
    elif case == "no_label":
        man["clips"][0].pop("implicit_label_present")
    elif case == "label_false":
        man["clips"][0]["implicit_label_present"] = False
    elif case == "ai_label_false":
        man["clips"][0]["ai_label_required"] = False
    elif case == "checksum_set_mismatch":
        actual["extra.bin"] = "e" * 64
    elif case == "media_tampered":
        actual["clips/c1.mp4"] = "f" * 64
    r = verify_bundle_payload(man, checksums, actual)
    assert r.ok is False
    assert r.reason.strip()


# --- 组 5：扩容矩阵 / 配置安全 / UNIFIED_SPEC ---------------------------------

def test_expansion_matrix_has_at_least_3x_headroom():
    reg = load_registry()
    m = reg["matrices"]
    expected = len(m["templates"])
    for values in m["variable_slots"].values():
        expected *= len(values)
    expected *= len(m["expression_variants"])
    assert combination_count(reg) == expected, "与实现独立交叉核算组合数"
    assert combination_count(reg) >= 3 * 200
    assert capacity_headroom(reg, 200) >= 3.0
    assert capacity_headroom(reg, 0) == float("inf")


def test_topic_engine_expand_is_deterministic_and_windowed():
    reg = load_registry()
    batch = expand(reg["matrices"], reg["taxonomy"], count=20)
    assert len(batch) == 20
    assert [s.text for s in batch] == [
        s.text for s in expand(reg["matrices"], reg["taxonomy"], count=20)]
    assert batch[0].clip_id == "clip-00000000"
    shifted = expand(reg["matrices"], reg["taxonomy"], count=3, offset=10)
    assert shifted[0].clip_id == "clip-00000010"
    assert [s.text for s in shifted] == [
        s.text for s in expand(reg["matrices"], reg["taxonomy"], count=13, offset=0)][10:13]


@pytest.mark.parametrize("kwargs", [
    {"count": 0}, {"count": 1, "offset": -1}, {"count": 10, "offset": 999999},
])
def test_topic_engine_expand_rejects_invalid_windows(kwargs):
    reg = load_registry()
    with pytest.raises(TopicError):
        expand(reg["matrices"], reg["taxonomy"], **kwargs)


@pytest.mark.parametrize("payload,forbidden", [
    ({"env": "LIVE"}, ["env"]),
    ({"provider_mode": "real"}, ["provider_mode"]),
    ({"env": "LIVE", "provider_mode": "real", "batch_size": 20}, ["env", "provider_mode"]),
])
def test_assert_client_safe_rejects_server_written_fields(payload, forbidden):
    with pytest.raises(ValueError) as ei:
        assert_client_safe(payload)
    for f in forbidden:
        assert f in str(ei.value)


def test_assert_client_safe_allows_client_parameters():
    assert_client_safe({"batch_size": 20, "cron_expr": "0 2 * * *", "foo": "bar"})


def test_server_snapshot_is_real_only():
    snap = server_snapshot()
    assert snap["env"] in ("GRAY", "LIVE")
    assert snap["env"] == runtime_env()
    assert snap["provider_mode"] == "real"


@pytest.mark.parametrize("profile", ["bake", "alpha"])
def test_get_spec_returns_declared_baseline(profile):
    sp = get_spec(profile)
    assert sp.profile == profile
    assert sp.fps == 25
    assert sp.seam_ms_min == 350
    assert sp.schema_version == "2.0.0"
    assert set(sp.implicit_label_fields) == {"issuer", "generated_at_ms", "content_digest"}
    assert len(sp.appendix_e_fields) == 7


@pytest.mark.parametrize("bad", ["nope", "legacy-v1-30fps", "", "BAKE"])
def test_get_spec_rejects_unknown_profile(bad):
    with pytest.raises(ValueError) as ei:
        get_spec(bad)
    assert "unknown spec_profile" in str(ei.value)


def test_legacy_profiles_and_appendix_e_fields():
    assert "legacy-v1-30fps" in legacy_profiles()
    assert len(appendix_e_fields()) == 7


# --- 待真机验证：显式 skip，不作通过声明 -------------------------------------

@pytest.mark.real_verify
def test_real_verify_label_readback_after_transcode():
    pytest.skip("RV-01/TC-V5-03：需 ExifTool + 验标 CLI，真 XMP uuid box 写入并转码后 read-back；"
                "本机缺真实后端，显式 skip 不作通过声明")


@pytest.mark.real_verify
def test_real_verify_gpu_720_throughput():
    pytest.skip("RV-04/TC-V14-01：需 GPU/torch 主机做 720 真规压测与 T_success<=82s / 日更>=200 真值；"
                "本机无 GPU，本轮不承诺")
