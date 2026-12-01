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


def pick_composed(evt: Any, indexes: dict, cooldown: Any,
                  recent: list[str]) -> list[str]:
    """五个角色池按固定顺序；空池跳过其对应段。

    索引集整体缺失、所有池为空，或所有候选都在冷却 /
    最近播放过，都会抛出 IndexError_（拒绝整个 bundle），
    而不是静默降级为单个片段。
    """
    if not isinstance(indexes, dict):
        raise IndexError_("indexes payload missing: reject whole bundle")
    missing = [k for k in PRIMARY_INDEXES if not indexes.get(k)]
    if missing:
        raise IndexError_(f"primary index missing as a whole: {missing}; reject bundle")
    by_role = indexes.get("by_role") or {}
    if not any(by_role.get(r) for r in ROLE_ORDER):
        raise IndexError_("all role pools empty: reject whole bundle")

    banned = {str(x) for x in recent[-RECENT_WINDOW:]}
    now_ms = wall_ms()
    intent = evt.get("intent") if isinstance(evt, dict) else getattr(evt, "intent", None)
    preferred = set(indexes.get("by_intent", {}).get(intent, [])) if intent else set()

    picked: list[str] = []
    for role in ROLE_ORDER:
        pool = [str(c) for c in (by_role.get(role) or [])]
        if not pool:
            continue                       # 空池：跳过该段
        candidates = [c for c in pool
                      if c not in banned and not _cooling(c, cooldown, now_ms)]
        if not candidates:
            continue
        ordered = ([c for c in candidates if c in preferred]
                   + [c for c in candidates if c not in preferred])
        chosen = ordered[0]
        picked.append(chosen)
        banned.add(chosen)
    if not picked:
        raise IndexError_("all role pools cooled down or excluded: reject whole bundle")
    return picked
