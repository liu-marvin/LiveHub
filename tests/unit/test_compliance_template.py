"""V1 举证：compliance_check 三类规则/无跳过开关，variable_template 确定性。"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import shared_core.compliance_guard as guard
from shared_core.compliance_guard import ReviewResult, assert_review, compliance_check
from shared_core.variable_template import SlotError, fill, slots_in

LEXICON = {
    "ref_version": "lex-test-1",
    "advertising_law": [
        {"term": "国家级", "priority": 100},
        {"term": "最佳", "priority": 95},
    ],
    "sensitive_topics": [{"term": "稳赚"}, {"term": "医疗功效"}],
    "product_db": {"p001": {"name": "示例保温杯", "allowed_numbers": [99, 500, 12]}},
}


@pytest.mark.parametrize("clip,expected_rule", [
    # 广告法词：按 priority 降序，首个命中生效
    ({"text": "这是最佳选择"}, "advertising_law:最佳"),
    ({"text": "国家级品质"}, "advertising_law:国家级"),
    # 敏感话题
    ({"text": "稳赚不赔"}, "sensitive_topic:稳赚"),
    ({"text": "有医疗功效"}, "sensitive_topic:医疗功效"),
    # 产品数字一致性：未知商品 / 声明数字不在库 / 自由文本夹带数字
    ({"text": "好", "product_id": "p_unknown", "product_numbers": []},
     "product_number_consistency:p_unknown"),
    ({"text": "好", "product_id": "p001", "product_numbers": [999]},
     "product_number_consistency:999"),
    ({"text": "只要8888", "product_id": "p001", "product_numbers": []},
     "product_number_consistency:8888"),
])
def test_compliance_check_rejects_three_rule_families(clip, expected_rule):
    r = compliance_check(clip, lexicon=LEXICON, wall_ms=7)
    assert isinstance(r, ReviewResult)
    assert r.passed is False
    assert r.matched_rule == expected_rule
    assert r.review == {}, "失败切片不得产生 review mark（V1：零入库/零打包）"


def test_compliance_check_pass_emits_offline_gate_review_mark():
    clip = {"text": "早上好，欢迎看看示例保温杯，99 元", "product_id": "p001", "product_numbers": [99, 500]}
    r = compliance_check(clip, lexicon=LEXICON, wall_ms=1234)
    assert r.passed is True
    assert r.matched_rule is None
    assert r.review == {
        "lexicon_version": "lex-test-1",
        "check_result": "pass",
        "checked_at_ms": 1234,
        "checker": "offline_gate",
    }


def test_compliance_check_registry_bundle_and_missing_source():
    assert compliance_check({"text": "稳赚"}, registry={"lexicon": LEXICON}).passed is False
    with pytest.raises(ValueError):
        compliance_check({"text": "x"})  # 既无 lexicon 又无 registry


def test_no_compliance_skip_switch_exists():
    """TC-V1-03：DRY-RUN 与 LIVE 同检查，源码/签名中不存在任何跳过开关。"""
    sig = inspect.signature(compliance_check)
    assert set(sig.parameters) == {"clip", "lexicon", "registry", "wall_ms"}
    assert "skip" not in sig.parameters
    src = Path(guard.__file__).read_text(encoding="utf-8")
    for token in ("SKIP_COMPLIANCE", "skip_compliance", "skip =", "skip=",
                  "pytest.skip", "os.environ", "getenv"):
        assert token not in src, f"发现合规跳过痕迹: {token}"
    # 任何 wall_ms / registry 组合都不能把违规切片变成 pass
    bad = {"text": "最佳"}
    for wall in (0, 1, 2 ** 40):
        assert compliance_check(bad, lexicon=LEXICON, wall_ms=wall).passed is False
    assert compliance_check(bad, registry={"lexicon": LEXICON}, wall_ms=0).passed is False


@pytest.mark.parametrize("bad_review", [
    {},
    {"check_result": "fail", "checker": "offline_gate", "lexicon_version": "lex-test-1"},
    {"check_result": "pass", "checker": "human", "lexicon_version": "lex-test-1"},
    {"check_result": "pass", "checker": "offline_gate", "lexicon_version": "lex-other"},
])
def test_assert_review_enforces_gate(bad_review):
    with pytest.raises(ValueError):
        assert_review(bad_review, "lex-test-1")


def test_assert_review_passes_valid_mark():
    assert_review({"check_result": "pass", "checker": "offline_gate",
                   "lexicon_version": "lex-test-1"}, "lex-test-1")


def test_slots_in_lists_slots_in_template_order():
    assert slots_in("{a}-{b}-{a}") == ["a", "b", "a"]
    assert slots_in("无槽文本") == []


def test_fill_is_deterministic_and_pure():
    tpl = "{时间问候}，{称呼}！"
    slots = {"时间问候": "早上好", "称呼": "家人们"}
    expected = "早上好，家人们！"
    assert fill(tpl, slots) == expected
    assert all(fill(tpl, dict(slots)) == expected for _ in range(10))
    assert fill("{x}{x}", {"x": "Q"}) == "QQ"
    assert slots == {"时间问候": "早上好", "称呼": "家人们"}, "fill 不得修改入参"


@pytest.mark.parametrize("tpl,slots,err", [
    ("{a}-{b}", {"a": "x"}, "missing slot values"),
    ("{a}-{b}", {}, "missing slot values"),
    ("{a}", {"a": "x", "b": "y"}, "unknown slot values"),
    ("{a}", {"a": "{b}"}, "unresolved slot"),
])
def test_fill_rejects_missing_extra_and_unresolved_slots(tpl, slots, err):
    with pytest.raises(SlotError) as ei:
        fill(tpl, slots)
    assert err in str(ei.value)
