"""B 侧运行时状态。schema 不匹配时启动即拒绝运行。

D-B2：B 库始终使用显式的、仅 B 使用的 db 路径打开
（策略键 db_path_b）。不带显式路径的 db.setup("B") 会指向
A 库文件，因此被禁止。
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import infra.db as db
from infra.timebase import FakeClock
from shared_core.policy_config import get as policy_get
from shared_core.policy_config import load_policy, server_snapshot

from .bundle_importer import read_active
from .compliance_gate import ComplianceGate, get_gate


@dataclass
class BState:
    conn: sqlite3.Connection
    policy: dict
    bundles_dir: Path
    clock: FakeClock = field(default_factory=FakeClock)
    gate: ComplianceGate = field(default_factory=get_gate)
    # 兼容旧代码：merged indexes（逐步废弃）
    indexes: dict = field(default_factory=dict)
    # 新架构：每个 bundle_version 独立的索引 {version: indexes}
    bundle_indexes: dict = field(default_factory=dict)
    # 当前调度使用的 bundle_version（对应一个 bundle_group）
    current_bundle_version: str | None = None
    active: dict | None = None
    scene: str = ""
    ready: bool = False
    schema_version: str = db.EXPECTED_SCHEMA_VERSION
    env: str = "GRAY"
    # P3：可选的 realism / rules 引擎，启用时于应用启动时构建。
    realism: Any = None
    rules: Any = None
    # 本场礼物贡献榜：由 policy.rank_enabled 决定是否启用。
    rank: Any = None
    # 新架构：场景控制器（管理 bundle 状态机）
    scene_controller: Any = None
    # 执行层核心与共享状态锁
    playout_executor: Any = None
    obs_pipe_enabled: bool = False
    general_audio_dir: Path | None = None
    db_lock: threading.RLock = field(default_factory=threading.RLock)


def build_default_state(db_path: str | Path | None = None,
                        policy_path: str | Path | None = None) -> BState:
    """用显式的仅 B 使用的 DB 路径构建状态；schema 不匹配则拒绝。"""
    policy = load_policy(policy_path)
    explicit_b_path = db_path or str(
        policy_get("db_path_b", "data/broadcast_director_b.db", policy))
    conn = db.setup("B", db_path=explicit_b_path)
    db.assert_schema(conn)          # 启动门禁：不匹配 -> 立即失败
    root = Path(__file__).resolve().parents[2]
    bundles = root / str(policy_get("bundles_dir", "bundles", policy))
    return BState(
        conn=conn,
        policy=policy,
        bundles_dir=bundles,
        clock=FakeClock(),
        gate=get_gate(),
        indexes={},
        active=read_active(bundles),
        ready=False,
        schema_version=db.current_version(conn) or db.EXPECTED_SCHEMA_VERSION,
        env=str(server_snapshot()["env"]),
    )
