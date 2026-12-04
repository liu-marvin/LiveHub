"""SQLite A/B/M 三库：连接、PRAGMA、幂等迁移。

本轮只实例化 A 库（D-4）。001_init.sql 保留全部 21 张表；
`-- @LIB` 标签让每个库只执行属于自己的语句。
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

from shared_core.policy_config import get as policy_get

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_SCRIPT = _ROOT / "migrations" / "001_init.sql"
SCENE_STRATEGY_SCRIPT = _ROOT / "migrations" / "002_scene_strategy.sql"
EXPECTED_SCHEMA_VERSION = "001"
EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY = "002"

_CONNECT_PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA wal_autocheckpoint=1000",
    "PRAGMA temp_store=MEMORY",
)
_TAG_RE = re.compile(r"--\s*@LIB\s+(A|B|M|ALL)\b")


class SchemaMismatch(RuntimeError):
    """版本不匹配：拒绝启动，绝不隐式迁移。"""


def connect(profile: str = "A", db_path: str | Path | None = None) -> sqlite3.Connection:
    if profile not in ("A", "B", "M"):
        raise ValueError(f"unknown library profile: {profile}")
    raw = db_path or str(policy_get("db_path", "data/content_factory_a.db"))
    p = Path(raw) if Path(raw).is_absolute() else _ROOT / raw
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # journal_mode 是数据库文件级的属性，不能在事务内修改。
    conn.execute("PRAGMA journal_mode=WAL")
    for pragma in _CONNECT_PRAGMAS:  # 逐连接生效：每次 connect 都要重放
        conn.execute(pragma)
    return conn


def _statements_for(script_path: Path, lib: str) -> list[str]:
    out: list[str] = []
    for line in script_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("--") or s.upper().startswith("PRAGMA"):
            continue
        m = _TAG_RE.search(s)
        if m and m.group(1) not in (lib, "ALL"):
            continue
        out.append(s)
    return out


def _script_hash(script_path: Path) -> str:
    return hashlib.sha256(script_path.read_bytes()).hexdigest()


def current_version(conn: sqlite3.Connection) -> str | None:
    try:
        row = conn.execute(
            "SELECT version FROM schema_version WHERE result='success' ORDER BY version DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row["version"] if row else None


def assert_schema(conn: sqlite3.Connection,
                  expected_version: str = EXPECTED_SCHEMA_VERSION) -> None:
    """启动闸门：不匹配则快速失败，不隐式迁移、不自动建表。"""
    have = current_version(conn)
    if have != expected_version:
        raise SchemaMismatch(
            f"schema version mismatch: expected={expected_version} have={have}; "
            "run migrate() explicitly in a maintenance window"
        )


def migrate(conn: sqlite3.Connection, script_path: str | Path | None = None,
            version: str = EXPECTED_SCHEMA_VERSION, lib: str = "A") -> bool:
    """幂等迁移。新执行返回 True，重放返回 False。

    事务：BEGIN IMMEDIATE 把（过滤后的 DDL + schema_version 插入）
    包成一个整体；任何错误都整体回滚。已成功迁移的重复执行不写任何数据。
    """
    path = Path(script_path) if script_path else _DEFAULT_SCRIPT
    digest = _script_hash(path)
    try:
        row = conn.execute(
            "SELECT result, script_hash FROM schema_version WHERE version=?", (version,)
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        if row["result"] == "success" and row["script_hash"] == digest:
            return False
        raise SchemaMismatch(
            f"version {version} already applied with result={row['result']} "
            f"hash={row['script_hash']}; refuse to rewrite frozen migration"
        )

    statements = _statements_for(path, lib)
    wall_ms = int(__import__("time").time_ns() // 1_000_000)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in statements:
            conn.execute(stmt)
        conn.execute(
            "INSERT OR IGNORE INTO schema_version"
            "(version,applied_at_ms,script_hash,result,detail,created_at_ms) "
            "VALUES(?,?,?,?,?,?)",
            (version, wall_ms, digest, "success", f"lib={lib};statements={len(statements)}", wall_ms),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return True


def setup(profile: str = "A", db_path: str | Path | None = None,
          allow_migrate: bool = True) -> sqlite3.Connection:
    """连接 -> 显式迁移 -> 断言。不做任何隐式 schema 写入。"""
    conn = connect(profile, db_path)
    if allow_migrate:
        migrate(conn, lib=profile)
    assert_schema(conn)
    return conn
