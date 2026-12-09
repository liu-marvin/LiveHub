"""SKU 切片扩展：可选字段兼容、类型校验与合同构建。纯逻辑，零 I/O。"""
from __future__ import annotations

import pytest

from shared_core.content_contract import (
    CLIP_CATEGORIES,
    Rejected,
    Validated,
    build_contract_v2,
    validate_v2,
)
from shared_core.manifest import build_manifest
from shared_core.provider_ports import LabelPayload, MediaArtifact, Script

SCHEMA = "2.0.0"
REVIEW = {
    "check_result": "pass",
    "checker": "offline_gate",
    "lexicon_version": "lex-test-1",
    "checked_at_ms": 1,
}
REGISTRY = {
    "lexicon": {"ref_version": "lex-1"},
    "versions": {
        "ref_data_registry": "r1",
        "compliance_lexicon": "lex-1",
        "intent_taxonomy": "it-1",
    },
}


def _contract() -> dict:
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
        "license": {
            "license_id": "self-owned",
            "status": "active",
            "revoke_policy": "hard_offline",
        },
        "compliance": {
            "ai_label_required": True,
            "lexicon_version": "lex-test-1",
            "review": dict(REVIEW),
        },
        "produced_by": "rule_matrix",
        "produced_at_ms": 1,
    }


def test_old_contract_without_extensions_still_valid() -> None:
    assert isinstance(validate_v2(_contract()), Validated)


def test_full_extensions_are_accepted() -> None:
    contract = _contract()
    contract["semantic"].update({
        "clip_category": "qa",
        "action": "show_back",
        "trigger_phrases": ["背后再看一下呗", "显瘦吗"],
        "has_variable_info": False,
        "interruptible": True,
        "in_pose": "front",
        "out_pose": "side",
    })
    assert isinstance(validate_v2(contract), Validated)


@pytest.mark.parametrize("field,value", [
    ("clip_category", "unknown"),
    ("clip_category", 1),
    ("has_variable_info", "true"),
    ("trigger_phrases", "显瘦吗"),
    ("trigger_phrases", [123]),
    ("in_pose", 1),
])
def test_invalid_extensions_are_rejected(field: str, value: object) -> None:
    contract = _contract()
    contract["semantic"][field] = value
    result = validate_v2(contract)
    assert isinstance(result, Rejected)
    assert field in result.reason


def _script(**kwargs: object) -> Script:
    base = dict(
        clip_id="clip-00000009",
        text="早上好",
        template_id="t01",
        tone="friendly",
        expression="plain",
        intent="greeting",
        role="ack",
        topic="开场",
        product_id="p001",
        product_numbers=(99,),
    )
    base.update(kwargs)
    return Script(**base)  # type: ignore[arg-type]


def _media() -> MediaArtifact:
    return MediaArtifact(
        "clips/c9.mp4", "b" * 64, 25, 8000, 350, "bake", "mp4", 320, 180)


def _label() -> LabelPayload:
    return LabelPayload(1, "cp", "pid", "r1", "pr", "pgid", "r2", "issuer-x", 7, "e" * 64)


def test_build_contract_writes_extensions_only_when_present() -> None:
    plain = build_contract_v2(_script(), _media(), dict(REVIEW), _label(), REGISTRY, "bv1", 123)
    assert "clip_category" not in plain["semantic"]

    rich = build_contract_v2(
        _script(
            clip_category="demonstration",
            action="show_back",
            trigger_phrases=("背后看一下",),
            interruptible=True,
            in_pose="front",
            out_pose="side",
        ),
        _media(), dict(REVIEW), _label(), REGISTRY, "bv1", 123,
    )
    semantic = rich["semantic"]
    assert semantic["clip_category"] == "demonstration"
    assert semantic["action"] == "show_back"
    assert semantic["trigger_phrases"] == ["背后看一下"]
    assert semantic["interruptible"] is True
    assert semantic["in_pose"] == "front"
    assert semantic["out_pose"] == "side"
    assert isinstance(validate_v2(rich), Validated)


def _audio_contract() -> dict:
    contract = _contract()
    contract["media"] = {
        "kind": "audio",
        "path": "clips/bgm.mp3",
        "codec": "mp3/bake",
        "duration_ms": 164214,
        "sha256": "b" * 64,
        "implicit_label": {
            "issuer": "rule_matrix",
            "generated_at_ms": 1,
            "content_digest": "d" * 64,
        },
    }
    contract["semantic"]["clip_category"] = "music"
    return contract


def test_validate_v2_accepts_audio_contract_without_video_dimensions() -> None:
    contract = _audio_contract()
    assert isinstance(validate_v2(contract), Validated)


def test_clip_categories_include_outro_and_music() -> None:
    assert "outro" in CLIP_CATEGORIES
    assert "music" in CLIP_CATEGORIES
    for cat in ("outro", "music"):
        contract = _contract()
        contract["semantic"]["clip_category"] = cat
        assert isinstance(validate_v2(contract), Validated)


@pytest.mark.parametrize("case", ["zero_duration", "empty_sha", "ai_label_false", "review_fail"])
def test_validate_v2_audio_still_enforces_compliance_and_duration(case: str) -> None:
    contract = _audio_contract()
    if case == "zero_duration":
        contract["media"]["duration_ms"] = 0
    elif case == "empty_sha":
        contract["media"]["sha256"] = ""
    elif case == "ai_label_false":
        contract["compliance"]["ai_label_required"] = False
    elif case == "review_fail":
        contract["compliance"]["review"]["check_result"] = "fail"
    result = validate_v2(contract)
    assert isinstance(result, Rejected)
    if case == "ai_label_false":
        # G6: 绝不回填为 True
        assert contract["compliance"]["ai_label_required"] is False


def test_build_manifest_forwards_duration_media_kind_clip_type_and_phase() -> None:
    video_c = _contract()
    audio_c = _audio_contract()
    audio_c["semantic"]["clip_id"] = "clip-audio-01"
    audio_c["semantic"]["clip_type"] = "music"
    audio_c["semantic"]["clip_phase"] = "music"

    reviews = {
        "clip-00000001": dict(REVIEW),
        "clip-audio-01": dict(REVIEW),
    }
    marks = {
        "clip-00000001": {"present": True},
        "clip-audio-01": {"present": True},
    }
    manifest = build_manifest([video_c, audio_c], reviews, marks, "bv-test", env="GRAY")
    by_id = {item["clip_id"]: item for item in manifest["clips"]}

    v_item = by_id["clip-00000001"]
    assert v_item["duration_ms"] == 8000
    assert v_item["media_kind"] == "video"
    assert v_item["clip_type"] == "main"
    assert v_item["clip_phase"] == "main"

    a_item = by_id["clip-audio-01"]
    assert a_item["duration_ms"] == 164214
    assert a_item["media_kind"] == "audio"
    assert a_item["clip_type"] == "music"
    assert a_item["clip_phase"] == "music"
