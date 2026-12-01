"""V4/V13 举证：ContentContract v2 的 10 条拒收硬条件与 v1->v2 importer 物化。

纯逻辑层，零 I/O：每条拒收都从同一份合法合同改坏一处，逐条参数化。
"""
from __future__ import annotations

import pytest

from shared_core.content_contract import (
    Rejected,
    Validated,
    build_contract_v2,
    migrate_v1_to_v2,
    validate_v2,
)
from shared_core.provider_ports import LabelPayload, MediaArtifact, Script

SCHEMA = "2.0.0"
REVIEW = {
    "check_result": "pass",
    "checker": "offline_gate",
    "lexicon_version": "lex-test-1",
    "checked_at_ms": 1,
}


def _valid_contract() -> dict:
    """完全合法、可通过 validate_v2 的基线合同；拒收用例从这里改坏一处。"""
    return {
        "schema_version": SCHEMA,
        "contract_id": "clip-00000001@" + SCHEMA,
        "spec_profile": "bake",
        "media": {
            "path": "clips/clip-00000001.mp4",
            "codec": "mp4/bake",
            "width": 320,
            "height": 180,
            "fps": 25,
            "duration_ms": 8000,
            "sha256": "a" * 64,
            "implicit_label": {
                "issuer": "rule_matrix",
                "generated_at_ms": 1,
                "content_digest": "d" * 64,
            },
        },
        "semantic": {
            "clip_id": "clip-00000001",
            "kind": "speech",
            "transcript": {"speech": "早上好，家人们", "product": "p001"},
            "scene": "default",
            "in_seam_ms": 350,
            "out_seam_ms": 350,
            "tone": "friendly",
            "expression": "plain",
            "intent": "greeting",
            "role": "ack",
            "topic": "开场",
        },
        "ref_versions_json": {"ref_data_registry": "r1"},
        "license": {"license_id": "self-owned", "status": "active", "revoke_policy": "hard_offline"},
        "compliance": {
            "ai_label_required": True,
            "lexicon_version": "lex-test-1",
            "review": dict(REVIEW),
        },
        "produced_by": "rule_matrix",
        "produced_at_ms": 1,
    }


def _del(d: dict, k: str) -> None:
    d.pop(k, None)


# 10 条拒收硬条件，逐条参数化；同一条内覆盖多个等价破坏方式。
_MUTATORS = {
    # ① ai_label_required=false 或缺 key（绝不补 1）
    "01-label-false": lambda c: c["compliance"].update(ai_label_required=False),
    "01-label-missing": lambda c: _del(c["compliance"], "ai_label_required"),
    "01-label-one": lambda c: c["compliance"].update(ai_label_required=1),
    "01-label-str": lambda c: c["compliance"].update(ai_label_required="true"),
    # ② media sha256 不符（格式/缺失；与实文件的比对属 V8 bundle 层）
    "02-sha-short": lambda c: c["media"].update(sha256="abc"),
    "02-sha-non-str": lambda c: c["media"].update(sha256=12345),
    "02-sha-missing": lambda c: _del(c["media"], "sha256"),
    # ③ fps<24
    "03-fps-23": lambda c: c["media"].update(fps=23),
    "03-fps-0": lambda c: c["media"].update(fps=0),
    # ④ seam<350ms
    "04-in-seam-349": lambda c: c["semantic"].update(in_seam_ms=349),
    "04-out-seam-349": lambda c: c["semantic"].update(out_seam_ms=349),
    # ⑤ speech/product 缺 transcript
    "05-tr-no-speech": lambda c: c["semantic"].update(transcript={"product": "p001"}),
    "05-tr-no-product": lambda c: c["semantic"].update(transcript={"speech": "早上好"}),
    "05-tr-not-dict": lambda c: c["semantic"].update(transcript="早上好"),
    "05-tr-missing": lambda c: _del(c["semantic"], "transcript"),
    # ⑥ 缺 produced_by
    "06-produced-by-missing": lambda c: _del(c, "produced_by"),
    "06-produced-by-empty": lambda c: c.update(produced_by=""),
    "06-produced-by-none": lambda c: c.update(produced_by=None),
    # ⑦ schema_version 无 validator
    "07-major-3": lambda c: c.update(schema_version="3.0.0"),
    "07-major-9": lambda c: c.update(schema_version="9.9.9"),
    "07-schema-missing": lambda c: _del(c, "schema_version"),
    # ⑧ license 到期/撤销 + hard_offline
    "08-license-expired": lambda c: c["license"].update(status="expired", revoke_policy="hard_offline"),
    "08-license-revoked": lambda c: c["license"].update(status="revoked", revoke_policy="hard_offline"),
    # ⑨ compliance.review 缺失或非 pass
    "09-review-missing": lambda c: _del(c["compliance"], "review"),
    "09-review-fail": lambda c: c["compliance"].update(
        review={"check_result": "fail", "checker": "offline_gate"}),
    "09-review-not-dict": lambda c: c["compliance"].update(review="pass"),
    "09-review-checker-wrong": lambda c: c["compliance"].update(
        review={"check_result": "pass", "checker": "human"}),
    # ⑩ media.implicit_label 缺失或校验失败
    "10-implicit-missing": lambda c: _del(c["media"], "implicit_label"),
    "10-implicit-empty": lambda c: c["media"].update(implicit_label={}),
    "10-implicit-not-dict": lambda c: c["media"].update(implicit_label="label"),
    "10-implicit-no-issuer": lambda c: _del(c["media"]["implicit_label"], "issuer"),
    "10-implicit-no-generated": lambda c: _del(c["media"]["implicit_label"], "generated_at_ms"),
    "10-implicit-no-digest": lambda c: _del(c["media"]["implicit_label"], "content_digest"),
}

_REASON_HINTS = {
    "01": "ai_label_required", "02": "sha256", "03": "fps", "04": "seam", "05": "transcript",
    "06": "produced_by", "07": "validator", "08": "license", "09": "review", "10": "implicit_label",
}


@pytest.mark.parametrize("case_id", list(_MUTATORS))
def test_validate_v2_rejects_each_of_10_hard_conditions(case_id):
    contract = _valid_contract()
    _MUTATORS[case_id](contract)
    result = validate_v2(contract)
    assert isinstance(result, Rejected), f"{case_id} 应拒收，实得 {type(result).__name__}"
    assert result.reason.strip()
    assert _REASON_HINTS[case_id[:2]] in result.reason, f"{case_id} reason={result.reason}"


@pytest.mark.parametrize("bad", [False, 0, 1, "true", None, "__missing__"])
def test_ai_label_required_is_never_patched_to_true(bad):
    """V4 核心：false/缺 key 一律拒收，且实现不得就地补 1 把合同洗白。"""
    contract = _valid_contract()
    if bad == "__missing__":
        _del(contract["compliance"], "ai_label_required")
    else:
        contract["compliance"]["ai_label_required"] = bad
    assert isinstance(validate_v2(contract), Rejected)
    assert contract["compliance"].get("ai_label_required") is not True, "合同被就地补 1"


def test_validate_v2_accepts_valid_contract():
    result = validate_v2(_valid_contract())
    assert isinstance(result, Validated)
    assert result.contract["contract_id"] == "clip-00000001@2.0.0"


def test_legacy_profile_is_read_only():
    c = _valid_contract()
    c["spec_profile"] = "legacy-v1-30fps"
    r = validate_v2(c)
    assert isinstance(r, Rejected) and "legacy" in r.reason


def test_expired_license_with_soft_policy_is_not_hard_offline_rejected():
    """⑧ 精确性：仅 hard_offline 触发硬下线，soft 撤销不在本硬条件内。"""
    c = _valid_contract()
    c["license"].update(status="expired", revoke_policy="soft")
    assert isinstance(validate_v2(c), Validated)


def test_unknown_schema_major_has_no_validator():
    c = _valid_contract()
    c["schema_version"] = "3.0.0"
    r = validate_v2(c)
    assert isinstance(r, Rejected) and "validator" in r.reason


def test_build_contract_v2_yields_valid_contract():
    registry = {
        "lexicon": {"ref_version": "lex-1"},
        "versions": {"ref_data_registry": "r1", "compliance_lexicon": "lex-1", "intent_taxonomy": "it-1"},
    }
    script = Script("clip-00000009", "早上好", "t01", "friendly", "plain",
                    "greeting", "ack", "开场", "p001", (99,))
    media = MediaArtifact("clips/c9.mp4", "b" * 64, 25, 8000, 350, "bake", "mp4", 320, 180)
    payload = LabelPayload(1, "cp", "pid", "r1", "pr", "pgid", "r2", "issuer-x", 7, "e" * 64)
    c = build_contract_v2(script, media, dict(REVIEW), payload, registry, "bv1", 123)
    assert isinstance(c, dict)
    assert isinstance(validate_v2(c), Validated)
    assert c["media"]["implicit_label"] == {
        "issuer": "issuer-x", "generated_at_ms": 7, "content_digest": "e" * 64,
    }
    assert c["compliance"]["ai_label_required"] is True
    assert c["spec_profile"] == media.profile
    assert c["semantic"]["response_key"] == "greeting_ack"


_TAXONOMY = {
    "ref_version": "it-test-1",
    "role_values": ["ack", "core", "tail", "repeat", "single"],
    "items": [
        {"intent": "greeting", "role": "ack", "topic": "开场"},
        {"intent": "general", "role": "single", "topic": "通用"},
    ],
}


def _legacy_v1() -> dict:
    return {
        "clip_id": "legacy-1",
        "response_key": "greeting_ack",
        "text": "早上好",
        "product": "p001",
        "spec_profile": "bake",
        "bundle_version": "b1",
        "media": _valid_contract()["media"],
        "semantic": {
            "clip_id": "legacy-1", "scene": "default", "in_seam_ms": 350, "out_seam_ms": 350,
            "tone": "friendly", "expression": "plain",
        },
        "ref_versions": {"ref_data_registry": "r1"},
        "license": {"status": "active", "revoke_policy": "hard_offline"},
        "compliance": {"ai_label_required": True, "review": dict(REVIEW)},
        "produced_by": "legacy",
        "produced_at_ms": 1,
    }


def _migrated_contract(out):
    # 当前实现返回 Validated 包装（签名标注为 dict，见完成报告），兼容两种取法。
    return out.contract if isinstance(out, Validated) else out


@pytest.mark.parametrize("response_key,intent,role,topic", [
    ("greeting_ack", "greeting", "ack", "开场"),
    ("mystery_core", "general", "single", "通用"),  # 未知前缀回落到 general
])
def test_migrate_v1_to_v2_materialises_intent_role_topic(response_key, intent, role, topic):
    v1 = _legacy_v1()
    v1["response_key"] = response_key
    contract = _migrated_contract(migrate_v1_to_v2(v1, _TAXONOMY))
    assert isinstance(contract, dict)
    sem = contract["semantic"]
    assert (sem["intent"], sem["role"], sem["topic"]) == (intent, role, topic)
    assert sem["kind"] == "speech"
    assert sem["transcript"] == {"speech": "早上好", "product": "p001"}
    assert isinstance(validate_v2(contract), Validated)


def test_migrate_rejects_legacy_without_review_or_implicit_label():
    """D-5：存量 v1 没有 review/implicit_label，不得被静默洗白成合规 v2。"""
    no_review = _legacy_v1()
    no_review["compliance"] = {}
    assert isinstance(migrate_v1_to_v2(no_review, _TAXONOMY), Rejected)

    no_label = _legacy_v1()
    no_label["media"] = dict(no_label["media"])
    _del(no_label["media"], "implicit_label")
    assert isinstance(migrate_v1_to_v2(no_label, _TAXONOMY), Rejected)


def test_migrate_rejects_non_object():
    assert isinstance(migrate_v1_to_v2([1, 2], _TAXONOMY), Rejected)
