"""console 只读指标接口：聚合、limit 与 DB 缺失错误。不污染仓库 data/。"""
from __future__ import annotations

import json

import pytest

from broadcast_director.audit import write_audit
from console.local_api import handle_local
from infra import db


@pytest.fixture()
def b_db(tmp_path):
    path = tmp_path / "b.db"
    conn = db.setup(profile="B", db_path=str(path))
    yield conn, path
    conn.close()


def _seed(conn) -> None:
    conn.execute(
        "INSERT INTO event_idem (idem_key,kind,decision_json,created_at_ms,last_hit_at_ms) "
        "VALUES ('EVT-http-evt-1','EVT',?,1,1)",
        (json.dumps({"status": "accepted", "clips": ["c1"]}),),
    )
    conn.execute(
        "INSERT INTO event_idem (idem_key,kind,decision_json,created_at_ms,last_hit_at_ms) "
        "VALUES ('EVT-http-evt-2','EVT',?,2,2)",
        (json.dumps({"status": "unmatched"}),),
    )
    for i, clip_id in enumerate(("c1", "c1", "c2"), start=1):
        conn.execute(
            "INSERT INTO play_event (play_id,room_id,play_seq,clip_id,"
            "occurred_at_ms,created_at_ms) VALUES (?,?,?,?,?,?)",
            (f"p{i}", "default", i, clip_id, i, i),
        )
    write_audit(
        conn,
        event_id="unmatched-http-evt-2",
        event_type="spot_check",
        action="clip_unmatched",
        actor="operator",
        actor_role="operator",
        actor_source="http",
        result="degrade",
        reason="product_no_clips",
        request_ts_ms=2,
        effective_ts_ms=3,
        latency_ms=1,
        trace_id="trace-metrics",
        room_id="default",
        target_clip_id=None,
        bundle_version=None,
        before_json=None,
        after_json=json.dumps({"trigger_phrase": "背后有口袋吗", "reason": "product_no_clips"}),
        action_kind="other",
        policy_version="sku-clip-v1",
        env="GRAY",
    )
    conn.commit()


def test_metrics_clips_aggregates_readonly_data(b_db) -> None:
    conn, path = b_db
    _seed(conn)
    result = handle_local(
        "/api/metrics/clips", {"limit": "2"},
        policy={"db_path_b": str(path)}, trace_id="trace-metrics")
    assert result is not None
    assert result.status_code == 200
    data = result.payload["data"]
    assert data["hit_count"] == 1
    assert data["unmatched_count"] == 1
    assert data["play_count"] == 3
    assert data["top_clips"][0] == {"clip_id": "c1", "count": 2}
    assert data["top_unmatched_phrases"][0]["trigger_phrase"] == "背后有口袋吗"


def test_metrics_clips_missing_db_returns_503(tmp_path) -> None:
    result = handle_local(
        "/api/metrics/clips", {},
        policy={"db_path_b": str(tmp_path / "missing.db")}, trace_id="trace-missing")
    assert result is not None
    assert result.status_code == 503
    assert result.payload["code"] == 503
