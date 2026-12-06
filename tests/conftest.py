"""测试配置文件"""

import pytest
import sys
from pathlib import Path

# 确保 src 可导入
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

@pytest.fixture(scope="session")
def bundles_dir():
    return Path("/Users/marvin/Documents/liveHub/bundles")

@pytest.fixture(scope="session")
def sample_manifests(bundles_dir):
    """加载所有现有 manifest 作为测试数据"""
    import json
    manifests = {}
    for bundle_dir in bundles_dir.iterdir():
        if bundle_dir.is_dir() and not bundle_dir.name.startswith("."):
            manifest_path = bundle_dir / "manifest.json"
            if manifest_path.exists():
                manifests[bundle_dir.name] = json.loads(manifest_path.read_text())
    return manifests

@pytest.fixture
def db_conn():
    """创建测试用的内存数据库"""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE event_idem (idem_key TEXT PRIMARY KEY, decision_json TEXT)""")
    conn.execute("""CREATE TABLE session_state (room_id TEXT, session_id TEXT, session_key TEXT, state_json TEXT, last_event_at_ms INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER, PRIMARY KEY(room_id, session_id, session_key))""")
    conn.execute("""CREATE TABLE bundle_version (bundle_version TEXT PRIMARY KEY, bundle_id TEXT, content_sha256 TEXT, state TEXT, prev_version TEXT, ref_count INTEGER, projection_dirty INTEGER, checksums_sha256 TEXT, clip_count INTEGER, implicit_label_count INTEGER, activated_at_ms INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER)""")
    conn.execute("""CREATE TABLE audit_event (audit_id INTEGER PRIMARY KEY, event_id TEXT, event_type TEXT, action TEXT, actor TEXT, actor_role TEXT, actor_source TEXT, subject_type TEXT, subject_id TEXT, target_clip_id TEXT, bundle_version TEXT, result TEXT, reason TEXT, matched_rule TEXT, request_ts_ms INTEGER, effective_ts_ms INTEGER, latency_ms INTEGER, elapsed_ms INTEGER, trace_id TEXT, room_id TEXT, before_json TEXT, after_json TEXT, action_kind TEXT, policy_version TEXT, env TEXT, occurred_at INTEGER, created_at INTEGER)""")
    conn.execute("""CREATE TABLE play_event (play_id TEXT PRIMARY KEY, room_id TEXT, play_seq INTEGER, clip_id TEXT, ai_label_state TEXT, emergency_stop INTEGER, user_hash TEXT, text_redacted TEXT, occurred_at_ms INTEGER, created_at_ms INTEGER, UNIQUE(room_id, play_seq))""")
    conn.execute("""CREATE TABLE cooldown_state (room_id TEXT, scope TEXT, subject TEXT, last_play_at_ms INTEGER, min_replay_interval_ms INTEGER, PRIMARY KEY(room_id, scope, subject))""")
    return conn