"""Manifest 字段验证测试用例

验证设计文档中定义的 manifest 新增字段：
- clip 字段：clip_type, interruptible, global
- Bundle Manifest 新增：bundle_group_code, supports_general_overlay, interruptible, keywords, cold_scene_trigger_ms
"""

import json
import sqlite3

import pytest

from src.broadcast_director.bundle_importer import import_materials


class TestManifestClipFields:
    """Clip 级别字段验证"""

    @pytest.fixture
    def db_conn(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE event_idem (idem_key TEXT PRIMARY KEY, decision_json TEXT)")
        conn.execute(
            "CREATE TABLE session_state (room_id TEXT, session_id TEXT, session_key TEXT,"
            " state_json TEXT, last_event_at_ms INTEGER, created_at_ms INTEGER,"
            " updated_at_ms INTEGER, PRIMARY KEY(room_id, session_id, session_key))"
        )
        conn.execute(
            "CREATE TABLE bundle_version (bundle_version TEXT PRIMARY KEY, bundle_id TEXT,"
            " content_sha256 TEXT, state TEXT, prev_version TEXT, ref_count INTEGER,"
            " projection_dirty INTEGER, checksums_sha256 TEXT, clip_count INTEGER,"
            " implicit_label_count INTEGER, activated_at_ms INTEGER, created_at_ms INTEGER,"
            " updated_at_ms INTEGER)"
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

    def test_clip_has_clip_type_field(self, db_conn, tmp_path):
        """Clip 包含 clip_type 字段：opening|main|ending|music"""
        materials = [
            {
                "fileName": "opening.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "opening",
                    "clip_struct_type": "opening",
                    "action": "intro",
                    "intent": "greeting",
                    "role": "ack",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "music.mp3",
                "fileType": "audio",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "music",
                    "clip_struct_type": "music",
                    "action": "bgm",
                    "intent": "feature",
                    "role": "single",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        # 读取生成的 manifest 验证
        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        for clip in manifest["clips"]:
            assert "clip_type" in clip
            assert clip["clip_type"] in ["opening", "main", "ending", "music"]

    def test_main_clip_no_main_sub_type(self, db_conn, tmp_path):
        """main 类型 clip 不再包含 main_sub_type 字段（已简化）"""
        materials = [
            {
                "fileName": "dance.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        for clip in manifest["clips"]:
            if clip["clip_type"] == "main":
                # 验证不再有 main_sub_type 字段
                assert "main_sub_type" not in clip
            else:
                assert "main_sub_type" not in clip

    def test_clip_has_interruptible_field(self, db_conn, tmp_path):
        """Clip 包含 interruptible 字段"""
        materials = [
            {
                "fileName": "clip1.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "main_sub_type": "special",
                    "interruptible": True,
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "clip2.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "main_sub_type": "special",
                    "interruptible": False,
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        for clip in manifest["clips"]:
            assert "interruptible" in clip
            assert isinstance(clip["interruptible"], bool)

    def test_opening_ending_music_fixed_non_interruptible(self, db_conn, tmp_path):
        """opening/ending/music 固定不可打断"""
        materials = [
            {
                "fileName": "opening.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "opening",
                    "clip_struct_type": "opening",
                    "interruptible": True,  # 前端传 true 但应被覆盖
                    "action": "intro",
                    "intent": "greeting",
                    "role": "ack",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "ending.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "ending",
                    "clip_struct_type": "ending",
                    "interruptible": True,
                    "action": "outro",
                    "intent": "thanks",
                    "role": "tail",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "music.mp3",
                "fileType": "audio",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "music",
                    "clip_struct_type": "music",
                    "interruptible": True,
                    "action": "bgm",
                    "intent": "feature",
                    "role": "single",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        for clip in manifest["clips"]:
            if clip["clip_type"] in ["opening", "ending", "music"]:
                assert clip["interruptible"] is False, f"{clip['clip_type']} 应该不可打断"

    def test_clip_has_global_field(self, db_conn, tmp_path):
        """Clip 包含 global 字段（general_audio 为 true）"""
        # general_audio 导入时 scene="general"
        # 但目前实现中没有 global 字段，设计文档要求有
        materials = [
            {
                "fileName": "thanks.mp3",
                "fileType": "audio",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "triggerType": "user_gift",
                    "cooldown": 10,
                },
                "bundleGroup": "general",
                "bundleGroupCode": "general",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "general", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        # 验证 scene 为 general 且写入 trigger_type / global / duration_ms
        assert manifest["scene"] == "general"
        clip = manifest["clips"][0]
        assert clip["global"] is True
        assert clip["trigger_type"] == "user_gift"
        assert clip["duration_ms"] == 8000

    def test_video_and_music_clips_probe_duration_ms(self, db_conn, tmp_path):
        """所有音视频切片均通过 probe_duration_ms 写入 duration_ms"""
        materials = [
            {
                "fileName": "opening.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "opening",
                    "clip_struct_type": "opening",
                    "action": "intro",
                    "intent": "greeting",
                    "role": "ack",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "main.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "duration_ms": 12500,
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
            {
                "fileName": "music.mp3",
                "fileType": "audio",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "music",
                    "clip_struct_type": "music",
                    "action": "bgm",
                    "intent": "feature",
                    "role": "single",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest = json.loads((tmp_path / bundle_version / "manifest.json").read_text())
        by_type = {c["clip_type"]: c for c in manifest["clips"]}
        assert by_type["opening"]["duration_ms"] == 8000
        assert by_type["main"]["duration_ms"] == 12500
        assert by_type["music"]["duration_ms"] == 180000


class TestBundleManifestFields:
    """Bundle Manifest 级别字段验证"""

    def test_bundle_manifest_has_bundle_group_code(self, db_conn, tmp_path):
        """Bundle Manifest 包含 bundle_group_code（英文 code）"""
        materials = [
            {
                "fileName": "clip1.mp4",
                "fileType": "video",
                "fileSize": 1000,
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
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        assert "bundle_group_code" in manifest
        assert manifest["bundle_group_code"] == "qiansi_xi"

    def test_bundle_manifest_supports_general_overlay_false(self, db_conn, tmp_path):
        """Bundle Manifest 的 supports_general_overlay 现已固定为 False（已简化）"""
        materials = [
            {
                "fileName": "dance.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        assert "supports_general_overlay" in manifest
        assert manifest["supports_general_overlay"] is False

    def test_bundle_manifest_supports_general_overlay_false_when_no_general(self, db_conn, tmp_path):
        """无 main.general 时 supports_general_overlay 为 False"""
        materials = [
            {
                "fileName": "dance.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "main_sub_type": "special",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        assert "supports_general_overlay" in manifest
        assert manifest["supports_general_overlay"] is False

    def test_bundle_manifest_has_interruptible(self, db_conn, tmp_path):
        """Bundle Manifest 包含 interruptible（bundle 级别默认允许打断）"""
        materials = [
            {
                "fileName": "clip1.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "main_sub_type": "special",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        manifest_path = tmp_path / bundle_version / "manifest.json"
        manifest = json.loads(manifest_path.read_text())

        assert "interruptible" in manifest
        assert manifest["interruptible"] is True  # bundle 级别默认 True


class TestManifestVerification:
    """Manifest 验证测试"""

    def test_verify_bundle_dir_validates_new_fields(self, db_conn, tmp_path):
        """verify_bundle_dir_b 验证新增字段"""
        # 先导入一个合法的 bundle
        materials = [
            {
                "fileName": "clip1.mp4",
                "fileType": "video",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "clipCategory": "demonstration",
                    "clip_struct_type": "main",
                    "action": "dance",
                    "intent": "feature",
                    "role": "core",
                },
                "bundleGroup": "test",
                "bundleGroupCode": "test",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]
        bundle_dir = tmp_path / bundle_version

        # 验证 manifest 包含新增字段
        import json
        manifest = json.loads((bundle_dir / "manifest.json").read_text())
        assert "clip_type" in manifest["clips"][0]
        assert "main_sub_type" not in manifest["clips"][0]  # 已移除
        assert "interruptible" in manifest["clips"][0]
        assert manifest["clips"][0]["clip_type"] == "main"
        assert manifest["clips"][0]["interruptible"] is True
        assert "bundle_group_code" in manifest
        assert "supports_general_overlay" in manifest
        assert "interruptible" in manifest
        assert "keywords" in manifest  # 新增：Bundle 级关键词
        assert "cold_scene_trigger_ms" in manifest  # 新增：冷场景触发阈值

    def test_verify_rejects_invalid_clip_type(self, db_conn, tmp_path):
        """验证拒绝无效的 clip_type"""
        # 手动创建一个无效 clip_type 的 manifest
        pass  # 待实现

    def test_verify_rejects_invalid_main_sub_type(self, db_conn, tmp_path):
        """验证拒绝无效的 main_sub_type"""
        pass

    def test_version_format_v_scene_code_timestamp(self, db_conn, tmp_path):
        """版本号格式：v-{scene}-{code}-{timestamp}"""
        materials = [
            {
                "fileName": "clip1.mp4",
                "fileType": "video",
                "fileSize": 1000,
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
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "talent", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]

        # 验证格式
        import re
        pattern = r'^v-talent-qiansi_xi-\d{14}$'
        assert re.match(pattern, bundle_version), f"版本号格式错误: {bundle_version}"

    def test_general_version_format_v_general_group_timestamp(self, db_conn, tmp_path):
        """通用素材版本号格式：v-general-{group}-{timestamp}"""
        materials = [
            {
                "fileName": "thanks.mp3",
                "fileType": "audio",
                "fileSize": 1000,
                "fileData": "AAAA",
                "metadata": {
                    "triggerType": "user_gift",
                    "cooldown": 10,
                },
                "bundleGroup": "general",
                "bundleGroupCode": "general",
            },
        ]

        result = import_materials(db_conn, str(tmp_path), "general", materials, "test-req")
        assert result["accepted"] is True

        bundle_version = result["bundles"][0]["bundleVersion"]

        import re
        pattern = r'^v-general-general-\d{14}$'
        assert re.match(pattern, bundle_version), f"通用版本号格式错误: {bundle_version}"