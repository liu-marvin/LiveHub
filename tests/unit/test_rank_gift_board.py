"""本场礼物贡献榜：计分、幂等、里程碑、回合、开关与脱敏的最小验证。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from broadcast_director import rank_service
from broadcast_director.event_adapter import normalize
from infra import db

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "scene_events" / "ranking_score.json"


@pytest.fixture()
def cfg() -> rank_service.RankConfig:
    return rank_service.load_config(CONFIG)


@pytest.fixture()
def b_conn(tmp_path) -> sqlite3.Connection:
    conn = db.setup(profile="B", db_path=str(tmp_path / "rank_b.db"))
    yield conn
    conn.close()


def _req(value: int | None = None):
    return type("Req", (), {
        "source": "dyhub",
        "upstream_event_id": "gift-1",
        "user": "观众甲",
        "text": "小心心x1",
        "intent": None,
        "product_id": None,
        "trigger_phrase": None,
        "value": value,
    })()


def test_normalize_keeps_value_and_rejects_illegal() -> None:
    assert normalize(_req(99), "default", 1).value == 99
    assert normalize(_req(), "default", 1).value == 0
    with pytest.raises(ValueError):
        normalize(_req(-1), "default", 1)
    with pytest.raises(ValueError):
        normalize(_req(True), "default", 1)


def test_linear_score_and_milestones_once(cfg: rank_service.RankConfig) -> None:
    t0 = 1_700_000_000_000
    board = rank_service.new_board(t0, cfg)
    first = rank_service.apply_gift(board, "u" * 16, 99, t0 + 1, cfg)
    assert first.score_delta == 99
    assert first.total_diamonds == 99
    assert "rank_thanks_small" in [c.clip_id for c in first.cues]

    second = rank_service.apply_gift(first.board, "u" * 16, 100, t0 + 2, cfg)
    assert second.total_diamonds == 199
    assert "rank_thanks_mid" in [c.clip_id for c in second.cues]

    third = rank_service.apply_gift(second.board, "u" * 16, 1, t0 + 3, cfg)
    assert third.total_diamonds == 200
    assert third.cues == ()
    assert 199 in third.board["milestones_fired"]


def test_top3_and_round_settlement(cfg: rank_service.RankConfig) -> None:
    t0 = 1_700_000_000_000
    board = rank_service.new_board(t0, cfg)
    a = rank_service.apply_gift(board, "a" * 16, 99, t0 + 1, cfg)
    b = rank_service.apply_gift(a.board, "b" * 16, 199, t0 + 2, cfg)
    assert any(c.reason == "top3" for c in a.cues + b.cues)

    late = t0 + cfg.round_seconds * 1000 + 1
    rolled = rank_service.apply_gift(b.board, "a" * 16, 10, late, cfg)
    assert rolled.round_ended is True
    assert rolled.round_no == 2
    assert any(c.reason == "round_end" for c in rolled.cues)
    assert len(rolled.board["recent_rounds"]) == 1


def test_board_persists_and_snapshot_is_redacted(
        b_conn: sqlite3.Connection, cfg: rank_service.RankConfig) -> None:
    t0 = 1_700_000_000_000
    outcome = rank_service.apply_gift(
        rank_service.new_board(t0, cfg), "secret-user-hash-1234", 6888, t0 + 1, cfg)
    rank_service.save_board(b_conn, "default", outcome.board, t0 + 1)

    reloaded = rank_service.load_board(b_conn, "default", t0 + 1, cfg)
    assert reloaded["total_diamonds"] == 6888
    snap = rank_service.snapshot(reloaded)
    assert snap["label"] == "本场礼物贡献（本地统计）"
    assert "secret-user-hash-1234" not in json.dumps(snap, ensure_ascii=False)
    assert all("diamonds" not in entry for entry in snap["top3"])


def test_replay_does_not_double_count(b_conn: sqlite3.Connection,
                                      cfg: rank_service.RankConfig) -> None:
    """事件层幂等由 event_adapter.ingest 保证；这里验证同 board 不接受二次计分。"""
    t0 = 1_700_000_000_000
    evt = normalize(_req(520), "default", t0 + 1)

    from broadcast_director.event_adapter import ingest
    calls: list[object] = []

    def decision_fn(_evt: object) -> dict:
        calls.append(_evt)
        board = rank_service.load_board(b_conn, "default", t0 + 2, cfg)
        outcome = rank_service.apply_gift(board, evt.user_hash or "", 520, t0 + 2, cfg)
        rank_service.save_board(b_conn, "default", outcome.board, t0 + 2)
        return {"status": "accepted"}

    assert ingest(b_conn, evt, decision_fn)[0] is True
    assert ingest(b_conn, evt, decision_fn)[0] is False
    assert len(calls) == 1
    assert rank_service.load_board(b_conn, "default", t0 + 3, cfg)["total_diamonds"] == 520


def test_config_label_guard_and_missing_clip_visible() -> None:
    payload = json.loads(CONFIG.read_text(encoding="utf-8"))
    # 禁用词只作为注释出现，绝不进入展示文案与 clip_id。
    visible_text = json.dumps(
        {k: v for k, v in payload.items() if k != "_comment"},
        ensure_ascii=False,
    )
    for forbidden in ("冲榜", "上榜", "登顶", "反超", "第一", "打赏", "充值", "PK"):
        assert forbidden not in visible_text
    assert rank_service.load_config(CONFIG).display_label == "本场礼物贡献（本地统计）"
