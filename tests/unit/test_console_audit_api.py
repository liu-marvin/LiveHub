"""console 只读审计接口 `/api/audit` 单元测试：默认 ASC 增量、order=desc 最新窗口与翻页、边界校验。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from broadcast_director.audit import write_audit
from console.shell import create_app
from infra import db


@pytest.fixture()
def audit_env(tmp_path):
    path_b = tmp_path / "b.db"
    path_m = tmp_path / "m.db"
    conn_b = db.setup(profile="B", db_path=str(path_b))
    conn_m = db.setup(profile="M", db_path=str(path_m))
    app = create_app(
        policy={"db_path_b": str(path_b), "db_path_m": str(path_m)},
        bases={"A": "http://a.invalid", "B": "http://b.invalid"},
    )
    client = TestClient(app)
    yield conn_b, client
    conn_b.close()
    conn_m.close()


def _insert_audit(
    conn,
    *,
    event_id: str,
    action: str = "clip_unmatched",
    event_type: str = "spot_check",
    occurred_at: int = 1000,
    env: str = "GRAY",
) -> int:
    audit_id = write_audit(
        conn,
        event_id=event_id,
        event_type=event_type,
        action=action,
        actor="operator",
        actor_role="operator",
        actor_source="http",
        result="degrade",
        reason="unmatched",
        request_ts_ms=occurred_at,
        effective_ts_ms=occurred_at,
        latency_ms=1,
        trace_id=f"tr-{event_id}",
        room_id="default",
        target_clip_id=None,
        bundle_version=None,
        before_json=None,
        after_json=None,
        action_kind="other",
        policy_version="v1",
        env=env,
    )
    conn.commit()
    return audit_id


def test_audit_default_asc_backward_compatible(audit_env) -> None:
    conn, client = audit_env
    # occurred_at 故意乱序，验证默认仍以 audit_id ASC 排序。
    ids = [
        _insert_audit(conn, event_id=f"qa-{name}", occurred_at=occ)
        for name, occ in (("a", 3000), ("b", 1000), ("c", 2000))
    ]

    resp = client.get("/api/audit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["order_by"] == "audit_id ASC"
    assert [r["audit_id"] for r in data["items"]] == ids
    assert [r["occurred_at"] for r in data["items"]] == [3000, 1000, 2000]
    assert data["total"] == 3
    assert data["next_cursor"] is None

    # 显式 order=asc 与 cursor 增量翻页保持向后兼容
    page1 = client.get("/api/audit?order=asc&limit=1").json()["data"]
    assert page1["order_by"] == "audit_id ASC"
    assert [r["audit_id"] for r in page1["items"]] == [ids[0]]
    assert page1["next_cursor"] == ids[0]

    page2 = client.get(f"/api/audit?limit=2&cursor={page1['next_cursor']}").json()["data"]
    assert [r["audit_id"] for r in page2["items"]] == [ids[1], ids[2]]
    assert page2["next_cursor"] is None


def test_audit_order_desc_tail_and_cursor_pagination(audit_env) -> None:
    conn, client = audit_env
    # occurred_at 乱序，验证 order=desc 依然只以 audit_id 为时间真相。
    ids = [
        _insert_audit(conn, event_id=f"qa-tail-{idx}", occurred_at=occ)
        for idx, occ in enumerate((5000, 1000, 4000, 2000, 3000), start=1)
    ]

    # 1) 不带 cursor 时直接返回最新 N 行
    tail = client.get("/api/audit?order=desc&limit=2").json()["data"]
    assert tail["order_by"] == "audit_id DESC"
    assert [r["audit_id"] for r in tail["items"]] == [ids[4], ids[3]]
    assert [r["occurred_at"] for r in tail["items"]] == [3000, 2000]
    assert tail["total"] == 5
    assert tail["next_cursor"] == ids[3]

    # 2) 带 cursor 向前翻更早记录（audit_id < cursor），且大小写不敏感
    older = client.get(f"/api/audit?order=DESC&limit=2&cursor={tail['next_cursor']}").json()["data"]
    assert older["order_by"] == "audit_id DESC"
    assert [r["audit_id"] for r in older["items"]] == [ids[2], ids[1]]
    assert older["next_cursor"] == ids[1]

    oldest = client.get(f"/api/audit?order=desc&limit=2&cursor={older['next_cursor']}").json()["data"]
    assert [r["audit_id"] for r in oldest["items"]] == [ids[0]]
    assert oldest["next_cursor"] is None


def test_audit_tail_bootstrap_then_asc_incremental_on_large_table(audit_env) -> None:
    """模拟前端首次用 order=desc&limit=200 直接初始化最新一屏，随后按 ASC 增量追新事件。"""
    conn, client = audit_env
    ids = [
        _insert_audit(conn, event_id=f"throttled-dyhub-{i}", action="clip_throttled", occurred_at=i)
        for i in range(1, 251)
    ]

    # 首次同步：一请求直接拿到最新的 200 行（51..250），无需从 0 爬
    tail = client.get("/api/audit?limit=200&order=desc").json()["data"]
    assert len(tail["items"]) == 200
    assert tail["items"][0]["audit_id"] == ids[-1]
    assert tail["items"][-1]["audit_id"] == ids[50]
    assert tail["next_cursor"] == ids[50]

    # 后续新写入审计记录：用最大 audit_id 作为 cursor 增量拉取立即命中
    cursor = tail["items"][0]["audit_id"]
    new_id = _insert_audit(
        conn,
        event_id="unmatched-dyhub-7717315420395544064",
        action="clip_unmatched",
        occurred_at=9999,
    )
    inc = client.get(f"/api/audit?limit=200&cursor={cursor}").json()["data"]
    assert inc["order_by"] == "audit_id ASC"
    assert [r["audit_id"] for r in inc["items"]] == [new_id]
    assert inc["items"][0]["event_id"] == "unmatched-dyhub-7717315420395544064"


def test_audit_order_desc_with_filters_empty_and_invalid_order(audit_env) -> None:
    conn, client = audit_env

    # 空表 order=desc 不报错
    empty = client.get("/api/audit?limit=200&order=desc")
    assert empty.status_code == 200
    empty_data = empty.json()["data"]
    assert empty_data["items"] == []
    assert empty_data["next_cursor"] is None
    assert empty_data["total"] == 0
    assert empty_data["order_by"] == "audit_id DESC"

    # 与 env / event_type / since 过滤条件组合
    id_gray_1 = _insert_audit(
        conn, event_id="e1", env="GRAY", event_type="spot_check", occurred_at=100
    )
    _insert_audit(conn, event_id="e2", env="LIVE", event_type="spot_check", occurred_at=200)
    _insert_audit(conn, event_id="e2b", env="GRAY", event_type="takeover", occurred_at=250)
    id_gray_2 = _insert_audit(
        conn, event_id="e3", env="GRAY", event_type="spot_check", occurred_at=300
    )

    filtered = client.get(
        "/api/audit?order=desc&env=GRAY&event_type=spot_check&since=100"
    ).json()["data"]
    assert [r["audit_id"] for r in filtered["items"]] == [id_gray_2, id_gray_1]

    # 非法 order 参数返回 422 统一信封
    for bad in ("occurred_at", "invalid", "asc; DROP TABLE audit_event"):
        resp = client.get(f"/api/audit?order={bad}")
        assert resp.status_code == 422
        assert resp.json()["code"] == 422
