"""SKU 派生索引与选择器商品过滤；不改变整包拒绝语义。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from broadcast_director.selector import (
    IndexError_,
    pick_composed,
    pick_composed_with_reason,
)
from shared_core.dispatch_index import build_five_indexes


def _clip(clip_id: str, product_id: str = "", category: str = "",
          phrases: list[str] | None = None) -> dict:
    semantic = {
        "intent": "general",
        "role": "core",
        "topic": "通用",
        "kind": "speech",
        "transcript": {"speech": "早上好", "product": product_id},
        "response_key": "general_core",
    }
    if category:
        semantic["clip_category"] = category
    if phrases:
        semantic["trigger_phrases"] = phrases
    return {"clip_id": clip_id, "product_id": product_id, "semantic": semantic}


def _manifest() -> dict:
    return {"clips": [
        _clip("c-p001-core", "p001"),
        _clip("c-p002-core", "p002"),
        _clip("c-common-opening", "", "opening"),
        _clip("c-common-idle", "", "fallback"),
        _clip("c-p001-phrase", "p001", "qa", ["背后再看一下呗"]),
    ]}


def test_derived_indexes_split_product_and_common() -> None:
    indexes = build_five_indexes(_manifest())
    assert set(indexes["by_product"]["p001"]) == {"c-p001-core", "c-p001-phrase"}
    assert set(indexes["by_product"]["p002"]) == {"c-p002-core"}
    assert set(indexes["by_product"]["__common__"]) == {"c-common-opening", "c-common-idle"}
    assert indexes["by_trigger_phrase"]["背后再看一下呗"] == ["c-p001-phrase"]


def test_event_product_scope_excludes_other_sku() -> None:
    indexes = build_five_indexes(_manifest())
    evt = SimpleNamespace(intent="general", product_id="p002", trigger_phrase="")
    picks, reason = pick_composed_with_reason(evt, indexes, SimpleNamespace(is_cooling=lambda c: False), [])
    assert reason is None
    assert picks == ["c-p002-core"], "仅 p002 专属 core + 通用池；不得选 p001 专属切片"


def test_trigger_phrase_prefers_matched_clip() -> None:
    indexes = build_five_indexes(_manifest())
    evt = SimpleNamespace(intent="general", product_id="p001",
                          trigger_phrase="背后再看一下呗", text="背后再看一下呗")
    picks, reason = pick_composed_with_reason(evt, indexes, SimpleNamespace(is_cooling=lambda c: False), [])
    assert reason is None
    assert picks[0] == "c-p001-phrase"


def test_empty_product_scope_returns_unmatched_reason() -> None:
    indexes = build_five_indexes({"clips": [_clip("c-p001-core", "p001")]})
    evt = SimpleNamespace(intent="general", product_id="p999", trigger_phrase="", text="")
    picks, reason = pick_composed_with_reason(evt, indexes, SimpleNamespace(is_cooling=lambda c: False), [])
    assert picks == []
    assert reason == "product_no_clips"
    with pytest.raises(NotImplementedError, match="clip 级选择已废弃"):
        pick_composed(evt, indexes, SimpleNamespace(is_cooling=lambda c: False), [])


def test_missing_primary_index_still_rejects_whole_bundle() -> None:
    indexes = build_five_indexes(_manifest())
    indexes.pop("by_role")
    with pytest.raises(IndexError_, match="index set missing"):
        pick_composed_with_reason(
            SimpleNamespace(intent="general", product_id=""),
            indexes, SimpleNamespace(is_cooling=lambda c: False), [],
        )
