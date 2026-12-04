"""事件商品过滤与未命中审计：复用现有 DDL 合法值，不新增枚举。"""
from __future__ import annotations

import json

import pytest

from broadcast_director.audit import write_audit
from broadcast_director.event_adapter import normalize
from broadcast_director.selector import pick_composed_with_reason
from infra import db
from shared_core.dispatch_index import build_five_indexes


@pytest.fixture()
def b_conn(tmp_path):
    conn = db.setup(profile="B", db_path=str(tmp_path / "b.db"))
    yield conn
    conn.close()


def test_normalized_event_keeps_product_and_trigger_phrase() -> None:
    req = type("Req", (), {
        "text": "背后有口袋吗",
        "source": "http",
        "event_id": "evt-1",
        "room_id": "default",
        "intent": "qa",
        "product_id": "p001",
        "trigger_phrase": "背后有口袋吗",
        "text_redacted": "背后有口袋吗",
        "occurred_at_ms": 1,
    })()
    evt = normalize(req, "default", 1)
    assert evt.product_id == "p001"
    assert evt.trigger_phrase == "背后有口袋吗"


def test_unmatched_event_does_not_pick_other_sku_clip() -> None:
    indexes = build_five_indexes({"clips": [{
        "clip_id": "c-p001",
        "product_id": "p001",
        "semantic": {
            "intent": "price", "role": "core", "topic": "价格", "kind": "speech",
            "transcript": {"speech": "售价99", "product": "p001"},
            "response_key": "price_core",
        },
    }]})
    evt = type("Evt", (), {
        "intent": "price", "product_id": "p999", "trigger_phrase": "多少钱",
        "text": "多少钱", "text_redacted": "多少钱",
    })()
    picks, reason = pick_composed_with_reason(
        evt, indexes, type("Cool", (), {"is_cooling": lambda self, cid: False})(), [])
    assert picks == []
    assert reason == "product_no_clips"


def test_unmatched_audit_row_uses_existing_ddl_values(b_conn) -> None:
    write_audit(
        b_conn,
        event_id="unmatched-http-evt-1",
        event_type="spot_check",
        action="clip_unmatched",
        actor="operator",
        actor_role="operator",
        actor_source="http",
        result="degrade",
        reason="product_no_clips",
        request_ts_ms=1,
        effective_ts_ms=2,
        latency_ms=1,
        trace_id="trace-1",
        room_id="default",
        target_clip_id=None,
        bundle_version=None,
        before_json=None,
        after_json=json.dumps(
            {"product_id": "p999", "trigger_phrase": "多少钱", "reason": "product_no_clips"}),
        action_kind="other",
        policy_version="sku-clip-v1",
        env="LIVE",
    )
    row = b_conn.execute(
        "SELECT event_type, action, result, action_kind, after_json "
        "FROM audit_event WHERE event_id='unmatched-http-evt-1'"
    ).fetchone()
    assert row["event_type"] == "spot_check"
    assert row["action"] == "clip_unmatched"
    assert row["result"] == "degrade"
    assert row["action_kind"] == "other"
    assert json.loads(row["after_json"])["trigger_phrase"] == "多少钱"
