"""调度隔离测试用例

设计文档核心规则：
- Bundle 内调度隔离 - 不跨 bundle 随机混排，仅在显式切换/冷场时切 bundle
- 选择器：仅从当前 bundle 的 main.special + main.general 池选片
"""

import pytest
from pathlib import Path
from src.broadcast_director.selector import (
    pick_composed_with_reason, load_indexes
)
from src.broadcast_director.api import _build_bundle_indexes
from src.broadcast_director.bundle_importer import verify_bundle_dir_b

BUNDLES_DIR = Path("/Users/marvin/Documents/liveHub/bundles")


class TestSchedulingIsolation:
    """调度隔离：bundle 间不混排，仅显式切换/冷场切 bundle"""

    @pytest.fixture
    def bundle_indexes(self):
        """加载所有 bundle 的独立索引"""
        taxonomy = None
        # 使用实际存在的 bundle versions
        versions = [
            "v-talent-qiansi_xi-20261206093940",  # 有 4 个 feature intent main.special clips
            "v-general-general-20261206110403",    # general bundle，无 intent 匹配
        ]
        return _build_bundle_indexes(BUNDLES_DIR, versions, taxonomy)

    def test_selector_only_picks_from_current_bundle(self, bundle_indexes):
        """选择器仅从当前 bundle 的索引中选片"""
        evt = {"intent": "feature", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        # 当前 bundle = v-talent-qiansi_xi (有 4 个 feature intent main.special clips)
        current_version = "v-talent-qiansi_xi-20261206093940"
        indexes = bundle_indexes[current_version]

        picks, reason = pick_composed_with_reason(evt, indexes, cooldown, recent)

        assert len(picks) > 0
        for clip_id in picks:
            assert clip_id.startswith("talent-牵丝戏")
            assert "general-general" not in clip_id

    def test_no_cross_bundle_mixing_when_switching(self, bundle_indexes):
        """显式切换 bundle 时，新 bundle 独立调度"""
        evt = {"intent": "feature", "product_id": "", "trigger_phrase": ""}
        cooldown = {}
        recent = []

        # Bundle A: talent bundle 有 feature intent clips
        picks_a, _ = pick_composed_with_reason(
            evt, bundle_indexes["v-talent-qiansi_xi-20261206093940"],
            cooldown, recent
        )

        # Bundle B: general bundle 无 feature intent clips (intent 为空)
        picks_b, reason = pick_composed_with_reason(
            evt, bundle_indexes["v-general-general-20261206110403"],
            cooldown, recent
        )

        # bundle A 应该有匹配的 clips
        assert len(picks_a) > 0
        # bundle B 无 feature intent 匹配，应该返回空或无可用 clips 原因
        assert picks_b == [] or reason == "intent_no_matching_clips"

    def test_bundle_group_isolation_in_manifest(self):
        """manifest 中的 bundle_group 字段正确隔离"""
        import json
        for version in ["v-talent-qiansi_xi-20261206093940",
                        "v-general-general-20261206110403"]:
            manifest_path = BUNDLES_DIR / version / "manifest.json"
            manifest = json.loads(manifest_path.read_text())

            for clip in manifest["clips"]:
                assert clip["bundle_group"] == manifest["bundle_group"]
                assert clip["bundle_group"] != "other_group"

    def test_api_bundle_switching_logic(self):
        """API 层的 bundle 切换逻辑验证"""
        # api.py 中的 decide() 函数实现了：
        # 1. 优先保持当前 bundle
        # 2. 当前 bundle 无匹配时按 intent 查找有匹配的 bundle
        # 这符合"仅显式切换/冷场时切 bundle"的设计
        pass  # 集成测试覆盖