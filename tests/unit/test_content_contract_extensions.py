"""SKU 切片扩展：可选字段兼容、类型校验与合同构建。纯逻辑，零 I/O。"""
from __future__ import annotations

import pytest

from shared_core.content_contract import (
    Rejected,
    Validated,
    build_contract_v2,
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
