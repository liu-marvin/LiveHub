"""离线逐切片合规门禁。强制、不可跳过（P-4）。

这里刻意没有 `skip` 参数，也没有测试开关：每个运行时
环境都执行完全相同的检查。未通过的切片绝不会入库，
也绝不会被打包。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_NUMBER_RE = re.compile(r"\d+")
_VARIABLE_TERMS = ("现货", "库存", "优惠", "倒计时", "限时", "价格", "促销价")


@dataclass(frozen=True)
class ReviewResult:
    passed: bool
    matched_rule: str | None = None
    review: dict = field(default_factory=dict)


def _advertising_law_hit(text: str, lexicon: dict) -> tuple[str, str] | None:
    terms = sorted(lexicon.get("advertising_law", []),
                   key=lambda x: int(x.get("priority", 0)), reverse=True)
    for item in terms:
        if str(item["term"]) in text:
            return str(item["term"]), str(item.get("rule", "advertising_law"))
    return None


def _sensitive_hit(text: str, lexicon: dict) -> tuple[str, str] | None:
    for item in lexicon.get("sensitive_topics", []):
        if str(item["term"]) in text:
            return str(item["term"]), str(item.get("rule", "sensitive_topic"))
    return None


def _number_mismatch(clip: dict, product_db: dict) -> tuple[str, str] | None:
    """产品数字只能来自版本化的产品数据库。"""
    pid = str(clip.get("product_id", ""))
    if pid and pid not in product_db:
        return pid, "product_number_consistency:unknown_product"
    allowed = set()
    if pid:
        allowed = {int(n) for n in product_db[pid].get("allowed_numbers", [])}
    declared = [int(n) for n in clip.get("product_numbers", [])]
    for n in declared:
        if n not in allowed:
            return str(n), "product_number_consistency:number_not_in_product_db"
    # 文本中出现的任何数字都必须是注入的允许数字之一。
    for raw in _NUMBER_RE.findall(str(clip.get("text", ""))):
        if int(raw) not in allowed:
            return raw, "product_number_consistency:free_text_number"
    return None


def _variable_info_hit(clip: dict) -> str | None:
    """可变信息不得烤进口播；显式标记或文本命中都拒绝。"""
    if clip.get("has_variable_info") is True:
        return "marked"
    text = str(clip.get("text", ""))
    for term in _VARIABLE_TERMS:
        if term in text:
            return term
    return None


def compliance_check(clip: dict, lexicon: dict | None = None,
                     registry: dict | None = None, wall_ms: int = 0) -> ReviewResult:
    """clip: {text, product_id, product_numbers}。返回通过结果 + 审核标记。

    通过时生成 compliance.review{lexicon_version, check_result=pass,
    checked_at_ms, checker='offline_gate'}，并编译进 manifest。
    """
    if lexicon is None:
        if registry is None:
            raise ValueError("compliance_check needs lexicon or registry")
        lexicon = registry["lexicon"]
    text = str(clip.get("text", ""))
    version = str(lexicon.get("ref_version", "unversioned"))
    checked_at_ms = int(wall_ms)

    hit = _advertising_law_hit(text, lexicon)
    if hit:
        return ReviewResult(False, f"advertising_law:{hit[0]}", {})
    hit = _sensitive_hit(text, lexicon)
    if hit:
        return ReviewResult(False, f"sensitive_topic:{hit[0]}", {})
    product_db = lexicon.get("product_db", {})
    hit = _number_mismatch(clip, product_db)
    if hit:
        return ReviewResult(False, f"product_number_consistency:{hit[0]}", {})
    variable = _variable_info_hit(clip)
    if variable:
        return ReviewResult(False, f"variable_info:baked_into_script:{variable}", {})

    return ReviewResult(True, None, {
        "lexicon_version": version,
        "check_result": "pass",
        "checked_at_ms": checked_at_ms,
        "checker": "offline_gate",
    })


def assert_review(review: dict, lexicon_version: str) -> None:
    """切片进入 COMPOSED 之前使用的硬性断言。"""
    if not isinstance(review, dict) or review.get("check_result") != "pass":
        raise ValueError("compliance.review missing or != pass")
    if review.get("checker") != "offline_gate":
        raise ValueError("compliance.review.checker must be offline_gate")
    if review.get("lexicon_version") != lexicon_version:
        raise ValueError("compliance.review.lexicon_version mismatch")
