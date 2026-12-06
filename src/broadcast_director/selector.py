"""基于五个调度索引的确定性只读片段选择。

缺失 / 空的主索引集会拒绝整个 bundle（IndexError_）；
绝不静默降级为硬编码的 'single' 片段。角色缺失的片段
会被共享构建器实体化为 'single'，并在返回的快照中
作为可见警告呈现。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from infra.timebase import wall_ms
from shared_core.dispatch_index import IndexError_, build_five_indexes

ROLE_ORDER = ("ack", "core", "tail", "repeat", "single")
PRIMARY_INDEXES = ("by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id")
RECENT_WINDOW = 6


def load_indexes(bundle_dir: str | Path, taxonomy: dict | None = None) -> dict:
    """从 manifest.json 重建索引快照（不导入 A 侧）。"""
    root = Path(bundle_dir)
    mf = root / "manifest.json"
    if not mf.exists():
        raise IndexError_("manifest.json missing: reject whole bundle")
    manifest = json.loads(mf.read_text(encoding="utf-8"))
    indexes = build_five_indexes(manifest, taxonomy)
    missing = [k for k in PRIMARY_INDEXES if not indexes.get(k)]
    if missing:
        raise IndexError_(f"primary index missing as a whole: {missing}; reject bundle")
    warnings = [
        str(c.get("clip_id"))
        for c in manifest.get("clips", [])
        if "role materialised to single" in (c.get("warnings") or [])
    ]
    if warnings:
        # 可见警告：共享构建器实体化了一个缺失的角色。
        indexes["_warnings"] = {"materialised_single": warnings}
    return indexes


def _cooling(cid: str, cooldown: Any, now_ms: int) -> bool:
    if not cooldown:
        return False
    if isinstance(cooldown, (set, frozenset, list, tuple)):
        return cid in cooldown
    if isinstance(cooldown, dict):
        v = cooldown.get(cid)
        if v is None:
            return False
        if isinstance(v, (int, float)):
            return now_ms < int(v)
        return bool(v)
    return False


def _event_value(evt: Any, name: str) -> Any:
    if isinstance(evt, dict):
        return evt.get(name)
    return getattr(evt, name, None)


def _scoped_pool(indexes: dict, product_id: str) -> set[str] | None:
    by_product = indexes.get("by_product") or {}
    if not product_id or not by_product:
        return None
    scope = {str(c) for c in by_product.get(product_id, [])}
    scope.update(str(c) for c in by_product.get("__common__", []))
    return scope


def _trigger_preferred(indexes: dict, evt: Any) -> set[str]:
    by_phrase = indexes.get("by_trigger_phrase") or {}
    if not by_phrase:
        return set()
    preferred: set[str] = set()
    phrase = str(_event_value(evt, "trigger_phrase") or "").strip()
    if phrase:
        preferred.update(str(c) for c in by_phrase.get(phrase, []))
    text = str(_event_value(evt, "text_redacted") or _event_value(evt, "text") or "")
    if text:
        for key, clips in by_phrase.items():
            if key and str(key) in text:
                preferred.update(str(c) for c in clips)
    return preferred


def pick_composed_with_reason(evt: Any, indexes: dict, cooldown: Any,
                              recent: list[str]) -> tuple[list[str], str | None]:
    """返回 (picks, unmatched_reason)；不修改调用方的拒绝语义。"""
    if not isinstance(indexes, dict):
        raise IndexError_("indexes payload missing: reject whole bundle")
    missing = [k for k in PRIMARY_INDEXES if not indexes.get(k)]
    if missing:
        raise IndexError_(f"primary index missing as a whole: {missing}; reject bundle")
    by_role = indexes.get("by_role") or {}
    if not any(by_role.get(r) for r in ROLE_ORDER):
        raise IndexError_("all role pools empty: reject whole bundle")

    product_id = str(_event_value(evt, "product_id") or "").strip()
    scope = _scoped_pool(indexes, product_id)
    if scope is not None:
        all_pools = {str(c) for role in ROLE_ORDER for c in (by_role.get(role) or [])}
        if not scope.intersection(all_pools):
            return [], "product_no_clips"

    # 小切片库保护：recent 窗口不得超过实际可用池的规模，否则
    # 三条切片全部被 banned，每个事件都触发整包拒绝并永远停在待调度。
    pool_size = len({str(c) for role in ROLE_ORDER for c in (by_role.get(role) or [])})
    window = min(RECENT_WINDOW, max(0, pool_size - 1))
    banned = {str(x) for x in recent[-window:]} if window else set()
    now_ms = wall_ms()
    intent = _event_value(evt, "intent")
    preferred = set(indexes.get("by_intent", {}).get(intent, [])) if intent else set()
    trigger_preferred = _trigger_preferred(indexes, evt)

    # 先检查是否有任何 role 池包含匹配 intent 的片段
    # 如果完全没有匹配 intent 的片段，直接返回空（不抛出错误）
    any_intent_match = False
    for role in ROLE_ORDER:
        pool = [str(c) for c in (by_role.get(role) or [])]
        candidates = [c for c in pool
                      if (scope is None or c in scope)
                      and c not in banned and not _cooling(c, cooldown, now_ms)]
        intent_matched = ([c for c in candidates if c in trigger_preferred]
                          + [c for c in candidates if c in preferred and c not in trigger_preferred])
        if intent_matched:
            any_intent_match = True
            break

    if not any_intent_match:
        return [], "intent_no_matching_clips"

    picked: list[str] = []
    for role in ROLE_ORDER:
        pool = [str(c) for c in (by_role.get(role) or [])]
        if not pool:
            continue                       # 空池：跳过该段
        candidates = [c for c in pool
                      if (scope is None or c in scope)
                      and c not in banned and not _cooling(c, cooldown, now_ms)]
        if not candidates:
            continue
        # 仅从匹配 intent 的候选中选择（trigger_preferred > preferred）
        # 如果该 role 池中无匹配 intent 的片段，跳过该 role（不回退到非匹配片段）
        intent_matched = ([c for c in candidates if c in trigger_preferred]
                          + [c for c in candidates if c in preferred and c not in trigger_preferred])
        if not intent_matched:
            continue  # 该 role 无匹配 intent 的片段，跳过
        chosen = intent_matched[0]
        picked.append(chosen)
        banned.add(chosen)
    if not picked:
        if scope is not None:
            return [], "product_scope_no_available_clips"
        raise IndexError_("all role pools cooled down or excluded: reject whole bundle")
    return picked, None


def pick_composed(evt: Any, indexes: dict, cooldown: Any,
                  recent: list[str]) -> list[str]:
    """五个角色池按固定顺序；空池跳过其对应段。

    索引集整体缺失、所有池为空，或所有候选都在冷却 /
    最近播放过，都会抛出 IndexError_（拒绝整个 bundle），
    而不是静默降级为单个片段。
    """
    picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)
    if not picks:
        raise IndexError_(reason or "no clips selected: reject whole bundle")
    return picks
