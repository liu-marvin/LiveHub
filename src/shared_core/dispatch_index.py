"""分发索引 + 包完整性判定（纯逻辑，零 IO）。

主要的五个索引遵循实现基线 V1.2 §6.5；另外两个
索引保留产品基线 V2.0 §7.2 作为兼容的派生视图（D-2）。
文件系统读取位于 content_factory/bundle_builder.py。
"""
from __future__ import annotations

from collections import defaultdict

from .content_contract import COMMON_CATEGORIES
from .provider_ports import VerifyResult


class IndexError_(ValueError):
    pass


# 哨兵值：区分"未传参"与"显式传 None"
_CLIP_TYPES_DEFAULT = object()

def build_five_indexes(manifest: dict, taxonomy: dict | None = None,
                       clip_types: list[str] | None = _CLIP_TYPES_DEFAULT) -> dict[str, dict]:
    """返回 5 个主索引 + 兼容索引 + 2 个 SKU 派生索引。缺失 role 绝不会被静默处理。

    Args:
        clip_types: 可选，仅索引指定 clip_type 的 clips。
                   - 未传参（默认）：仅索引 "main" 类型（用于调度）
                   - 传入列表：仅索引列表中的类型
                   - 显式传 None：索引所有类型（兼容旧行为，用于包完整性校验）
    """
    if clip_types is _CLIP_TYPES_DEFAULT:
        clip_types = ["main"]  # 默认仅 main 类型用于调度
    # clip_types is None 表示索引所有类型，不做过滤
    if clip_types is None:
        clips = list(manifest.get("clips", []))
    else:
        clips = [c for c in manifest.get("clips", []) if c.get("clip_type", "main") in clip_types]
    by_intent: dict[str, list] = defaultdict(list)
    by_role: dict[str, list] = defaultdict(list)
    by_topic: dict[str, list] = defaultdict(list)
    by_intent_role: dict[str, list] = defaultdict(list)
    by_clip_id: dict[str, list] = defaultdict(list)
    by_keyword: dict[str, list] = defaultdict(list)
    by_kind: dict[str, list] = defaultdict(list)
    by_product: dict[str, list] = defaultdict(list)
    by_trigger_phrase: dict[str, list] = defaultdict(list)

    keywords: list[tuple[str, str]] = []
    if taxonomy:
        for item in taxonomy.get("items", []):
            for kw in item.get("keywords", []):
                keywords.append((kw, item["intent"]))

    for c in clips:
        sem = c["semantic"]
        cid = c["clip_id"]
        role = sem.get("role")
        if not role:
            # 单个缺失的 role：物料化为 'single' + 可见警告。
            role = "single"
            c.setdefault("warnings", []).append("role materialised to single")
        if role not in {"ack", "core", "tail", "repeat", "single"}:
            raise IndexError_(f"invalid role {role}")
        by_intent[sem["intent"]].append(cid)
        by_role[role].append(cid)
        by_topic[sem["topic"]].append(cid)
        by_intent_role[f"{sem['intent']}|{role}"].append(cid)
        by_clip_id[cid].append(cid)
        by_kind[sem.get("kind", "speech")].append(cid)
        for kw, intent in keywords:
            if kw in str(c.get("response_key", "")) or intent == sem["intent"]:
                by_keyword[kw].append(cid)

        product = (str(c.get("product_id") or "")
                   or str(sem.get("product_id") or "")
                   or str((sem.get("transcript") or {}).get("product") or ""))
        category = str(sem.get("clip_category") or "")
        bucket = "__common__" if category in COMMON_CATEGORIES or product in ("", "common", "general") else product
        by_product[bucket].append(cid)
        phrases = sem.get("trigger_phrases")
        if isinstance(phrases, list):
            for phrase in phrases:
                if isinstance(phrase, str) and phrase.strip():
                    by_trigger_phrase[phrase.strip()].append(cid)

    indexes = {
        "by_intent": dict(by_intent),
        "by_role": dict(by_role),
        "by_topic": dict(by_topic),
        "by_intent_role": dict(by_intent_role),
        "by_clip_id": dict(by_clip_id),
        "by_keyword": dict(by_keyword),
        "by_kind": dict(by_kind),
        "by_product": dict(by_product),
        "by_trigger_phrase": dict(by_trigger_phrase),
    }
    primary = ("by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id")
    if any(not indexes[k] for k in primary):
        raise IndexError_("index set missing as a whole: reject bundle")
    return indexes


def verify_bundle_payload(manifest: dict, checksums: dict[str, str],
                          actual: dict[str, str]) -> VerifyResult:
    """五项判定；任一失败即拒绝整个包，并保留旧的 ACTIVE。"""
    if manifest.get("schema_version") != "2.0.0":
        return VerifyResult(False, "manifest schema_version != 2.0.0")
    for c in manifest.get("clips", []):
        if not c.get("compliance_review") or c["compliance_review"].get("check_result") != "pass":
            return VerifyResult(False, f"unreviewed clip: {c['clip_id']}")
        if not c.get("implicit_label_present"):
            return VerifyResult(False, f"missing implicit label: {c['clip_id']}")
        if c.get("ai_label_required") is not True:
            return VerifyResult(False, f"ai_label_required false: {c['clip_id']}")
    if set(checksums) != set(actual):
        return VerifyResult(False, "checksum file set differs from actual files")
    for name, digest in checksums.items():
        if actual.get(name) != digest:
            return VerifyResult(False, f"media/label tampered: {name}")
    return VerifyResult(True)


def activate_stub() -> None:
    """B 侧的导入/激活在本轮不在范围内。

    A 侧的激活在 content_factory/bundle_builder.py 中实现。
    该桩存在是为了让 B 侧日后可以复用 verify_bundle_payload()，
    而无需再次实现一遍验收判定。
    """
    raise NotImplementedError("B-side activate/rollback: post-MVP; use bundle_builder.activate() on A side")
