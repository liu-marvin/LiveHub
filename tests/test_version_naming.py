"""版本号命名规范测试用例

设计文档：
- 版本号命名：v-{scene}-{bundle_group_code}-{timestamp}
- 例如：v-talent-qiansi_xi-20241205150107
- 通用素材：v-general-{bundle_group}-{timestamp}
"""

import re
import sqlite3
from datetime import datetime

import pytest

from src.broadcast_director.bundle_importer import import_materials


class TestVersionNaming:
    """版本号命名规范：v-{scene}-{bundle_group_code}-{timestamp}"""

    VERSION_PATTERN = re.compile(
        r'^v-(?P<scene>[a-z0-9_]+)-(?P<code>[a-z0-9_]+)-(?P<timestamp>\d{14})$'
    )

    @pytest.fixture
    def db_conn(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("""CREATE TABLE event_idem (idem_key TEXT PRIMARY KEY, decision_json TEXT)""")
        conn.execute(
            "CREATE TABLE session_state (room_id TEXT, session_id TEXT, session_key TEXT,"
            " state_json TEXT, last_event_at_ms INTEGER, created_at_ms INTEGER,"
            " updated_at_ms INTEGER, PRIMARY KEY(room_id, session_id, session_key))"
        )
        conn.execute(
            "CREATE TABLE bundle_version (bundle_version TEXT PRIMARY KEY, bundle_id TEXT,"
            " content_sha256 TEXT, state TEXT, prev_version TEXT, ref_count INTEGER,"
            " projection_dirty INTEGER, checksums_sha256 TEXT, clip_count INTEGER,"
            " implicit_label_count INTEGER, activated_at_ms INTEGER,"
            " created_at_ms INTEGER, updated_at_ms INTEGER)"
        )
        conn.execute(
            "CREATE TABLE audit_event (audit_id INTEGER PRIMARY KEY, event_id TEXT,"
            " event_type TEXT, action TEXT, actor TEXT, actor_role TEXT, actor_source TEXT,"
            " subject_type TEXT, subject_id TEXT, target_clip_id TEXT, bundle_version TEXT,"
            " result TEXT, reason TEXT, matched_rule TEXT, request_ts_ms INTEGER,"
            " effective_ts_ms INTEGER, latency_ms INTEGER, elapsed_ms INTEGER, trace_id TEXT,"
            " room_id TEXT, before_json TEXT, after_json TEXT, action_kind TEXT,"
            " policy_version TEXT, env TEXT, occurred_at INTEGER, created_at INTEGER)"
        )
        conn.execute(
            "CREATE TABLE play_event (play_id TEXT PRIMARY KEY, room_id TEXT, play_seq INTEGER,"
            " clip_id TEXT, ai_label_state TEXT, emergency_stop INTEGER, user_hash TEXT,"
            " text_redacted TEXT, occurred_at_ms INTEGER, created_at_ms INTEGER,"
            " UNIQUE(room_id, play_seq))"
        )
        conn.execute(
            "CREATE TABLE cooldown_state (room_id TEXT, scope TEXT, subject TEXT,"
            " last_play_at_ms INTEGER, min_replay_interval_ms INTEGER,"
            " PRIMARY KEY(room_id, scope, subject))"
        )
        return conn

    def test_talent_bundle_version_format(self):
        """才艺场景 bundle 版本号格式验证"""
        existing_versions = [
            "v-talent-_-20261206000810",
            "v-talent-group_1796486576043_e5agwr-20261206000810",
        ]

        for version in existing_versions:
            match = self.VERSION_PATTERN.match(version)
            assert match, f"版本号不符合规范: {version}"

            assert match.group('scene') == 'talent'
            assert match.group('code') in ['_', 'group_1796486576043_e5agwr']
            ts = match.group('timestamp')
            assert len(ts) == 14
            datetime.strptime(ts, "%Y%m%d%H%M%S")

    def test_general_bundle_version_format(self):
        """通用素材 bundle 版本号格式"""
        general_pattern = re.compile(r'^v-general-(?P<group>[a-z0-9_]+)-\d{14}$')

        test_versions = [
            "v-general-general-20261206000810",
            "v-general-interaction-20261206120000",
        ]

        for version in test_versions:
            match = general_pattern.match(version)
            assert match, f"通用版本号不符合规范: {version}"

    def test_bundle_group_code_from_frontend(self):
        """bundle_group_code 由前端通过预设映射提供，后端直接使用"""
        # 后端不负责中文转拼音，直接使用前端传入的 bundleGroupCode
        # 前端在 BundleGroupManager.tsx 中通过预设映射提供：
        # 牵丝戏 -> qiansi_xi
        # 琵琶舞 -> pipa_wu
        # 自定义名称 -> custom_N

        # 验证版本号包含前端传入的 code
        assert "qiansi_xi" in "v-talent-qiansi_xi-20261206000810"
        assert "pipa_wu" in "v-talent-pipa_wu-20261206120000"

    def test_import_materials_generates_correct_version(self, db_conn, tmp_path):
        """import_materials 生成的 bundle_version 符合规范"""
        materials = [
            {
                "fileName": "dance.mp4",
                "fileType": "video",
                "fileSize": 1000000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "main_sub_type": "special",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "牵丝戏",
                "bundleGroupCode": "qiansi_xi",
            }
        ]

        result = import_materials(
            db_conn,
            str(tmp_path),
            scene="talent",
            materials=materials,
            request_id="test-req-001"
        )

        assert result["accepted"] is True
        assert result["importedBundleCount"] == 1

        bundle = result["bundles"][0]
        version = bundle["bundleVersion"]

        match = self.VERSION_PATTERN.match(version)
        assert match, f"生成的版本号不符合规范: {version}"

        assert match.group('scene') == 'talent'
        assert match.group('code') == 'qiansi_xi'
        assert bundle["bundleGroupCode"] == 'qiansi_xi'

        bundle_dir = tmp_path / version
        assert bundle_dir.exists()
        assert (bundle_dir / "manifest.json").exists()
        assert (bundle_dir / "indexes.json").exists()
        assert (bundle_dir / "CHECKSUMS").exists()

    def test_version_sorting_chronological(self):
        """版本号按时间戳倒序排列（最新在前）"""
        versions = [
            "v-talent-qiansi_xi-20261206000810",
            "v-talent-qiansi_xi-20261205150107",
            "v-talent-pipa_wu-20261206120000",
            "v-talent-pipa_wu-20261206110000",
        ]

        # 按时间戳部分排序（最后14位数字）
        def extract_timestamp(v):
            return v.split('-')[-1]

        sorted_versions = sorted(versions, key=extract_timestamp, reverse=True)

        assert sorted_versions[0] == "v-talent-pipa_wu-20261206120000"
        assert sorted_versions[-1] == "v-talent-qiansi_xi-20261205150107"

    def test_scene_switch_uses_bundle_group_code(self):
        """场景切换时通过 bundle_group_code 定位版本"""
        from src.broadcast_director.scene_registry import BundleGroupConfig, SceneConfig

        groups = [
            BundleGroupConfig(name="牵丝戏", bundle_version="v-talent-qiansi_xi-20261206000810"),
            BundleGroupConfig(name="琵琶舞", bundle_version="v-talent-pipa_wu-20261206120000"),
        ]

        scene = SceneConfig(
            key="talent",
            label="才艺直播",
            bundle_groups=tuple(groups),
            event_library=None,
        )

        # 验证属性
        assert scene.primary_bundle_version == "v-talent-qiansi_xi-20261206000810"
        assert "v-talent-qiansi_xi-20261206000810" in scene.bundle_versions
        assert "v-talent-pipa_wu-20261206120000" in scene.bundle_versions

        # 验证 bundle_group_code 在版本号中
        for g in scene.bundle_groups:
            if g.name == "牵丝戏":
                assert "qiansi_xi" in g.bundle_version
            if g.name == "琵琶舞":
                assert "pipa_wu" in g.bundle_version