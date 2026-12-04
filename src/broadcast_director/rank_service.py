"""本场礼物贡献榜（本地统计）：计分、里程碑、回合结算。

边界（不可越界）：
  - 只统计本房间本场的礼物钻石数，不接平台赛事、不宣称官方榜单
  - 话术由切片内容承担，本模块只产出合规的 clip_id 与脱敏展示数据
  - 状态持久化在 B 库 session_state，不新增表、不写 audit_event
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict, cast

from infra.timebase import wall_ms

DISPLAY_LABEL = "本场礼物贡献（本地统计）"
SESSION_KEY = "rank_board"
DEFAULT_ROUND_SECONDS = 300
MAX_ROUNDS = 20
MAX_USERS = 512
DEFAULT_MILESTONES: tuple[int, ...] = (99, 199, 6888, 20000)


class RankBoard(TypedDict):
    """session_state.state_json 的形状。"""

    round_no: int
    round_start_ms: int
    round_seconds: int
    total_diamonds: int
    users: dict[str, int]
    milestones_fired: list[int]
    top3_fired: list[str]
    recent_rounds: list[dict[str, object]]


@dataclass(frozen=True)
class RankConfig:
    round_seconds: int
    milestones: tuple[int, ...]
    clip_map: dict[str, str]
    top3_clip: str
    round_end_clip: str
    display_label: str = DISPLAY_LABEL


@dataclass(frozen=True)
class RankCue:
    clip_id: str
    reason: str


@dataclass(frozen=True)
class RankOutcome:
    score_delta: int
    total_diamonds: int
    cues: tuple[RankCue, ...]
    round_ended: bool
    round_no: int
    board: RankBoard


def load_config(path: str | Path) -> RankConfig:
    """从 JSON 载入计分配置；字段非法时显式失败，不静默兜底。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("rank config root must be an object")
    round_seconds = int(payload.get("round_seconds", DEFAULT_ROUND_SECONDS))
    if round_seconds < 60:
        raise ValueError("rank round_seconds must be >= 60")
    milestones = _parse_milestones(payload.get("milestones"))
    clip_map = _parse_clip_map(payload.get("clip_map"))
    missing = [str(m) for m in milestones if str(m) not in clip_map]
    if missing:
        raise ValueError(f"rank clip_map missing milestones: {missing}")
    top3 = str(payload.get("top3_clip", "")).strip()
    round_end = str(payload.get("round_end_clip", "")).strip()
    if not top3 or not round_end:
        raise ValueError("rank top3_clip and round_end_clip are required")
    label = str(payload.get("display_label", DISPLAY_LABEL))
    if label != DISPLAY_LABEL:
        raise ValueError(f"rank display_label must be exactly {DISPLAY_LABEL!r}")
    return RankConfig(round_seconds, milestones, clip_map, top3, round_end, label)


def _parse_milestones(value: object) -> tuple[int, ...]:
    if value is None:
        return DEFAULT_MILESTONES
    if not isinstance(value, list):
        raise ValueError("rank milestones must be a list")
    parsed = sorted({int(m) for m in value if int(m) > 0})
    if not parsed:
        raise ValueError("rank milestones must not be empty")
    return tuple(parsed)


def _parse_clip_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("rank clip_map must be an object")
    return {str(k): str(v).strip() for k, v in value.items() if str(v).strip()}


def _session_id(room_id: str, now_ms: int) -> str:
    day = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y%m%d")
    return f"rank:{room_id}:{day}"


def new_board(now_ms: int, cfg: RankConfig) -> RankBoard:
    return {
        "round_no": 1,
        "round_start_ms": now_ms,
        "round_seconds": cfg.round_seconds,
        "total_diamonds": 0,
        "users": {},
        "milestones_fired": [],
        "top3_fired": [],
        "recent_rounds": [],
    }


def load_board(conn: sqlite3.Connection, room_id: str, now_ms: int,
               cfg: RankConfig) -> RankBoard:
    row = conn.execute(
        "SELECT state_json FROM session_state "
        "WHERE room_id=? AND session_id=? AND session_key=?",
        (room_id, _session_id(room_id, now_ms), SESSION_KEY),
    ).fetchone()
    if row is None:
        return new_board(now_ms, cfg)
    try:
        payload: object = json.loads(row["state_json"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"corrupt rank board for {room_id}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"rank board for {room_id} is not an object")
    return _coerce_board(payload, now_ms, cfg)


def _coerce_board(payload: dict[object, object], now_ms: int,
                  cfg: RankConfig) -> RankBoard:
    """把 DB 投影收窄到 RankBoard；坏字段显式报错，不用假数据兜底。"""
    users = payload.get("users")
    if not isinstance(users, dict):
        raise ValueError("rank board.users must be an object")
    clean_users: dict[str, int] = {}
    for key, value in users.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("rank board.users values must be non-negative ints")
        clean_users[str(key)[:16]] = value
    fired = payload.get("milestones_fired")
    top3_fired = payload.get("top3_fired")
    rounds = payload.get("recent_rounds")
    if not all(isinstance(x, list) for x in (fired, top3_fired, rounds)):
        raise ValueError("rank board list fields must be arrays")
    return {
        "round_no": max(1, int(cast(int, payload.get("round_no", 1)))),
        "round_start_ms": int(cast(int, payload.get("round_start_ms", now_ms))),
        "round_seconds": cfg.round_seconds,
        "total_diamonds": max(0, int(cast(int, payload.get("total_diamonds", 0)))),
        "users": clean_users,
        "milestones_fired": [int(x) for x in cast(list[object], fired)],
        "top3_fired": [str(x) for x in cast(list[object], top3_fired)],
        "recent_rounds": [x for x in cast(list[object], rounds) if isinstance(x, dict)],
    }


def save_board(conn: sqlite3.Connection, room_id: str, board: RankBoard,
               now_ms: int) -> None:
    conn.execute(
        "INSERT INTO session_state"
        "(room_id,session_id,session_key,state_json,last_event_at_ms,"
        " created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(room_id,session_id,session_key) DO UPDATE SET "
        "state_json=excluded.state_json,"
        "last_event_at_ms=excluded.last_event_at_ms,"
        "updated_at_ms=excluded.updated_at_ms",
        (room_id, _session_id(room_id, now_ms), SESSION_KEY,
         json.dumps(board, ensure_ascii=False, sort_keys=True),
         now_ms, now_ms, now_ms),
    )


def apply_gift(board: RankBoard, user_hash: str, value: int, now_ms: int,
               cfg: RankConfig) -> RankOutcome:
    """纯函数：线性累加钻石，判定里程碑 / 首次进前三 / 回合结束。"""
    if value <= 0 or not user_hash:
        return RankOutcome(0, board["total_diamonds"], (), False,
                           board["round_no"], board)

    next_board: RankBoard = {
        **board,
        "users": dict(board["users"]),
        "milestones_fired": list(board["milestones_fired"]),
        "top3_fired": list(board["top3_fired"]),
        "recent_rounds": list(board["recent_rounds"]),
    }
    before_top3 = _top3(board["users"])
    cues: list[RankCue] = []

    round_ended = _roll_round(next_board, now_ms, cfg)
    next_board["users"][user_hash] = next_board["users"].get(user_hash, 0) + value
    next_board["total_diamonds"] += value
    if len(next_board["users"]) > MAX_USERS:
        raise ValueError("rank board user capacity exceeded")

    _fire_milestones(next_board, board["total_diamonds"], cfg, cues)
    _fire_top3(next_board, before_top3, cfg, cues)
    if round_ended:
        cues.append(RankCue(cfg.round_end_clip, "round_end"))
    return RankOutcome(value, next_board["total_diamonds"], tuple(cues),
                       round_ended, next_board["round_no"], next_board)


def _roll_round(board: RankBoard, now_ms: int, cfg: RankConfig) -> bool:
    if now_ms - board["round_start_ms"] < cfg.round_seconds * 1000:
        return False
    board["recent_rounds"].append({
        "round_no": board["round_no"],
        "top3": list(_top3(board["users"])),
        "diamonds": board["total_diamonds"],
    })
    board["recent_rounds"] = board["recent_rounds"][-MAX_ROUNDS:]
    board["round_no"] += 1
    board["round_start_ms"] = now_ms
    return True


def _fire_milestones(board: RankBoard, previous_total: int, cfg: RankConfig,
                     cues: list[RankCue]) -> None:
    for milestone in cfg.milestones:
        crossed = previous_total < milestone <= board["total_diamonds"]
        if crossed and milestone not in board["milestones_fired"]:
            board["milestones_fired"].append(milestone)
            cues.append(RankCue(cfg.clip_map[str(milestone)], f"milestone:{milestone}"))


def _fire_top3(board: RankBoard, before: tuple[str, ...], cfg: RankConfig,
               cues: list[RankCue]) -> None:
    for user in _top3(board["users"]):
        if user not in before and user not in board["top3_fired"]:
            board["top3_fired"].append(user)
            cues.append(RankCue(cfg.top3_clip, "top3"))


def _top3(users: dict[str, int]) -> tuple[str, ...]:
    ranked = sorted(users.items(), key=lambda item: (-item[1], item[0]))
    return tuple(user for user, _ in ranked[:3])


def snapshot(board: RankBoard) -> dict[str, object]:
    """对外展示：脱敏昵称 + 排名，不暴露钻石数（避免攀比）。"""
    top3 = [{"rank": index + 1, "user": user[:8]}
            for index, user in enumerate(_top3(board["users"]))]
    return {
        "label": DISPLAY_LABEL,
        "round_no": board["round_no"],
        "top3": top3,
        "round_seconds": board["round_seconds"],
    }


def load_board_for_status(conn: sqlite3.Connection, room_id: str) -> dict[str, object] | None:
    """供 /api/status 读取；坏数据返回 None，不把投影故障伪装成空榜。"""
    row = conn.execute(
        "SELECT state_json FROM session_state "
        "WHERE room_id=? AND session_key=? "
        "ORDER BY last_event_at_ms DESC LIMIT 1",
        (room_id, SESSION_KEY),
    ).fetchone()
    if row is None:
        return None
    try:
        payload: object = json.loads(row["state_json"])
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    users = payload.get("users")
    if not isinstance(users, dict):
        return None
    clean: dict[str, int] = {}
    for key, value in users.items():
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            clean[str(key)[:16]] = value
    board: RankBoard = {
        "round_no": max(1, int(cast(int, payload.get("round_no", 1)))),
        "round_start_ms": int(cast(int, payload.get("round_start_ms", 0))),
        "round_seconds": int(cast(int, payload.get("round_seconds", DEFAULT_ROUND_SECONDS))),
        "total_diamonds": max(0, int(cast(int, payload.get("total_diamonds", 0)))),
        "users": clean,
        "milestones_fired": [],
        "top3_fired": [],
        "recent_rounds": [],
    }
    return snapshot(board)


def now_ms() -> int:
    return wall_ms()
