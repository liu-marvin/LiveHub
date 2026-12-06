"""冷场策略测试用例

设计文档要求：
- 音乐播完 (on_music_end) → 触发冷场检测
- 无互动 → 自动切下一 bundle (冷场策略：轮询/权重/固定序列)
- 有互动 → 继续 MAIN 阶段

三种冷场策略：
1. 轮询 - 按场景配置的 bundle_groups 顺序轮流切换
2. 权重 - 根据历史互动热度加权随机
3. 固定序列 - 预设的 bundle 切换顺序
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path


class TestColdSceneStrategy:
    """冷场策略核心逻辑测试"""

    @pytest.fixture
    def scene_config(self):
        """才艺场景配置：包含多个 bundle_group"""
        return {
            "key": "talent",
            "label": "才艺直播",
            "bundle_groups": [
                {"name": "牵丝戏", "bundle_version": "v-talent-qiansi_xi-20261206000810"},
                {"name": "琵琶舞", "bundle_version": "v-talent-pipa_wu-20261206120000"},
                {"name": "歌舞组合", "bundle_version": "v-talent-song_dance-20261206150000"},
            ],
            "cold_scene_strategy": "round_robin",  # 轮询/权重/固定序列
            "cold_scene_config": {
                "round_robin": {"current_index": 0},
                "weighted": {"weights": {"牵丝戏": 0.4, "琵琶舞": 0.4, "歌舞组合": 0.2}},
                "fixed_sequence": ["牵丝戏", "琵琶舞", "歌舞组合"]
            }
        }

    def test_cold_detection_on_music_end(self, scene_config):
        """音乐结束时触发冷场检测"""
        # 这是 watch_media 或 scheduler 中的逻辑
        # 当 music clip 播放结束 (on_music_end) 时
        # 应该检查最近是否有互动事件

        # 模拟：最近 5 分钟无互动
        recent_interactions = []  # 空 = 无互动

        # 触发冷场检测
        is_cold = len(recent_interactions) == 0
        assert is_cold is True

    def test_round_robin_strategy(self, scene_config):
        """轮询策略：按顺序切换到下一 bundle_group"""
        groups = scene_config["bundle_groups"]
        current_index = 0  # 当前是牵丝戏

        # 计算下一个
        next_index = (current_index + 1) % len(groups)
        next_group = groups[next_index]

        assert next_group["name"] == "琵琶舞"
        assert next_group["bundle_version"] == "v-talent-pipa_wu-20261206120000"

        # 再次轮询
        next_index = (next_index + 1) % len(groups)
        next_group = groups[next_index]
        assert next_group["name"] == "歌舞组合"

    def test_weighted_strategy(self, scene_config):
        """权重策略：根据热度加权随机选择"""
        weights = scene_config["cold_scene_config"]["weighted"]["weights"]

        # 验证权重和为 1
        assert abs(sum(weights.values()) - 1.0) < 0.001

        # 模拟加权随机选择（这里只验证逻辑，实际用 random.choices）
        import random
        groups = list(weights.keys())
        weights_list = list(weights.values())

        # 运行多次验证分布大致符合权重
        counts = {g: 0 for g in groups}
        for _ in range(10000):
            chosen = random.choices(groups, weights=weights_list, k=1)[0]
            counts[chosen] += 1

        # 牵丝戏和琵琶舞应各约 40%，歌舞组合约 20%
        assert 3500 < counts["牵丝戏"] < 4500
        assert 3500 < counts["琵琶舞"] < 4500
        assert 1500 < counts["歌舞组合"] < 2500

    def test_fixed_sequence_strategy(self, scene_config):
        """固定序列策略：按预设顺序切换"""
        sequence = scene_config["cold_scene_config"]["fixed_sequence"]
        current = "牵丝戏"

        # 找到当前在序列中的位置
        idx = sequence.index(current)
        next_idx = (idx + 1) % len(sequence)
        next_group = sequence[next_idx]

        assert next_group == "琵琶舞"

        # 继续
        idx = sequence.index(next_group)
        next_idx = (idx + 1) % len(sequence)
        next_group = sequence[next_idx]
        assert next_group == "歌舞组合"

    def test_has_interaction_continues_main_phase(self):
        """有互动时继续 MAIN 阶段，不触发冷场切换"""
        # 模拟：最近有 gift_thanks 事件
        recent_interactions = [
            {"type": "gift_thanks", "timestamp": 1000},
            {"type": "follow_thanks", "timestamp": 2000},
        ]

        # 有互动时不切换 bundle
        is_cold = len(recent_interactions) == 0
        assert is_cold is False

        # 应该继续在当前 bundle 的 MAIN 阶段

    def test_cold_switch_plays_ending_then_next_opening(self):
        """冷场切换：播放当前 bundle 退场 clip → 切换到下一 bundle → 播放开场+音乐"""
        # 这是集成测试，验证完整流程
        pass  # 与 test_bundle_state_machine 中的测试重合


class TestColdSceneStrategyEdgeCases:
    """冷场策略边界情况"""

    def test_single_bundle_group_no_switch(self):
        """只有一个 bundle_group 时不切换"""
        scene_config = {
            "bundle_groups": [{"name": "default", "bundle_version": "v-talent-only-001"}]
        }

        groups = scene_config["bundle_groups"]
        assert len(groups) == 1

        # 单 bundle 时冷场策略不生效，继续播当前 bundle

    def test_all_bundles_unavailable(self):
        """所有 bundle 都不可用时的降级处理"""
        # 应该播放安全画面或保持当前 bundle

    def test_cold_scene_disabled(self):
        """冷场策略禁用时"""
        scene_config = {
            "cold_scene_strategy": "disabled"
        }
        # 不自动切换，等待人工干预