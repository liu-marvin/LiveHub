"""Inventory turnover wired into A /api/status + real retirement writes."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from content_factory import api
from content_factory import inventory_turnover as inv
from infra import db
from tests import ab_support as S


def test_retire_clips_writes_both_libraries(tmp_path: Path, ab_template: S.AbTemplate) -> None:
    conn_a = ab_template.conn_a
    conn_b = db.setup("B", db_path=tmp_path / "b.db")
    try:
        conn_a.execute(
            "INSERT INTO clip_hash_archive"
            "(clip_id,media_sha256,contract_id,bundle_version,created_at_ms) "
            "VALUES('c-ret','" + "a" * 64 + "','ct','bv',1)")
        conn_b.execute(
            "INSERT INTO clip_policy(clip_id,created_at_ms,updated_at_ms) VALUES('c-ret',1,1)")

        result = inv.retire_clips(conn_a, ["c-ret"], conn_b=conn_b, now_ms=12345)
        assert result["archive_updated"] == 1 and result["policy_updated"] == 1
        assert conn_a.execute(
            "SELECT retired_at_ms FROM clip_hash_archive WHERE clip_id='c-ret'"
        ).fetchone()[0] == 12345
        assert conn_b.execute(
            "SELECT retired_at_ms FROM clip_policy WHERE clip_id='c-ret'"
        ).fetchone()[0] == 12345

        again = inv.retire_clips(conn_a, ["c-ret"], conn_b=conn_b, now_ms=99999)
        assert again["archive_updated"] == 0 and again["policy_updated"] == 0
    finally:
        conn_b.close()


def test_a_status_exposes_inventory_projection(ab_template: S.AbTemplate) -> None:
    state = api.AppState(
        conn=ab_template.conn_a, registry={}, ports=None,  # type: ignore[arg-type]
        spec=None,  # type: ignore[arg-type]
        bundles_dir=ab_template.bundles_dir,
    )
    with TestClient(api.create_app(state)) as client:
        body = client.get("/api/status?profile=A").json()
    assert body["code"] == 0
    inv_data = body["data"]["inventory"]
    assert "daily_rate" in inv_data and "rotation" in inv_data
    assert "retirement_candidates" in inv_data
    assert inv_data["rotation"]["reason"] in {
        inv.REASON_NO_ACTIVE, inv.REASON_OLD, inv.REASON_LATEST}
    # Do NOT close the session-scoped ab_template.conn_a here.
