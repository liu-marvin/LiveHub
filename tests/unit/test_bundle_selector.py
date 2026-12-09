"""Bundle 级选择器测试（新架构）

测试：
1. pick_bundle_for_event() - 关键词匹配包含即切换
2. pick_next_bundle_cold() - 三种冷场策略：round_robin / weighted / fixed_sequence
"""


import pytest


class TestPickBundleForEvent:
    """pick_bundle_for_event 关键词匹配测试"""

    @pytest.fixture
    def sample_bundles(self):
        return [
            {
                "bundle_version": "v-talent-qiansi_xi-001",
                "bundle_group": "牵丝戏",
                "bundle_group_code": "qiansi_xi",
                "keywords": ["牵丝戏", "经典", "传统"],
                "interruptible": True,
            },
            {
                "bundle_version": "v-talent-pipa_wu-002",
                "bundle_group": "琵琶舞",
                "bundle_group_code": "pipa_wu",
                "keywords": ["琵琶舞", "古典", "舞蹈"],
                "interruptible": True,
            },
            {
                "bundle_version": "v-talent-song_dance-003",
                "bundle_group": "歌舞组合",
                "bundle_group_code": "song_dance",
                "keywords": ["歌舞", "组合", "现代"],
                "interruptible": False,  # 不可打断
            },
        ]

    def test_pick_bundle_keyword_match_returns_target(self, sample_bundles):
        """关键词匹配返回目标 bundle_version"""
        from src.broadcast_director.selector import pick_bundle_for_event

        event_text = "我想看牵丝戏"
        current_bundle = "v-talent-pipa_wu-002"

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        assert result == "v-talent-qiansi_xi-001"

    def test_pick_bundle_partial_keyword_match(self, sample_bundles):
        """部分关键词匹配也返回目标"""
        from src.broadcast_director.selector import pick_bundle_for_event

        event_text = "牵丝戏真好看"
        current_bundle = "v-talent-pipa_wu-002"

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        assert result == "v-talent-qiansi_xi-001"

    def test_pick_bundle_multiple_keywords_first_match(self, sample_bundles):
        """多个关键词匹配时返回第一个匹配的"""
        from src.broadcast_director.selector import pick_bundle_for_event

        # 同时包含 "经典" 和 "古典"，按 bundles 顺序第一个匹配
        event_text = "经典古典都行"
        current_bundle = "v-talent-song_dance-003"

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        # 牵丝戏在列表第一个，关键词 "经典" 匹配
        assert result == "v-talent-qiansi_xi-001"

    def test_pick_bundle_no_match_returns_none(self, sample_bundles):
        """无关键词匹配返回 None"""
        from src.broadcast_director.selector import pick_bundle_for_event

        event_text = "随便聊聊"
        current_bundle = "v-talent-qiansi_xi-001"

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        assert result is None

    def test_pick_bundle_non_interruptible_not_returned(self, sample_bundles):
        """interruptible=False 的 bundle 不被返回"""
        from src.broadcast_director.selector import pick_bundle_for_event

        # 歌舞组合 interruptible=False，关键词 "歌舞" 匹配但不可打断
        event_text = "想看歌舞"
        current_bundle = "v-talent-qiansi_xi-001"

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        # 应该返回 None，因为唯一匹配的 bundle 不可打断
        assert result is None

    def test_pick_bundle_same_bundle_not_returned(self, sample_bundles):
        """当前 bundle 即使匹配也不返回（避免自切换）"""
        from src.broadcast_director.selector import pick_bundle_for_event

        event_text = "牵丝戏真好"
        current_bundle = "v-talent-qiansi_xi-001"  # 当前就是牵丝戏

        result = pick_bundle_for_event(event_text, current_bundle, sample_bundles)

        assert result is None

    def test_pick_bundle_empty_text_returns_none(self, sample_bundles):
        """空文本返回 None"""
        from src.broadcast_director.selector import pick_bundle_for_event

        result = pick_bundle_for_event("", "v-talent-pipa_wu-002", sample_bundles)
        assert result is None

        result = pick_bundle_for_event(None, "v-talent-pipa_wu-002", sample_bundles)
        assert result is None

    def test_pick_bundle_empty_bundles_list_returns_none(self):
        """空 bundle 列表返回 None"""
        from src.broadcast_director.selector import pick_bundle_for_event

        result = pick_bundle_for_event("牵丝戏", "v-test", [])
        assert result is None


class TestPickNextBundleCold:
    """pick_next_bundle_cold 冷场策略测试"""

    @pytest.fixture
    def sample_bundle_groups(self):
        return [
            {"name": "牵丝戏", "bundle_version": "v-talent-qiansi_xi-001"},
            {"name": "琵琶舞", "bundle_version": "v-talent-pipa_wu-002"},
            {"name": "歌舞组合", "bundle_version": "v-talent-song_dance-003"},
        ]

    def test_round_robin_strategy(self, sample_bundle_groups):
        """轮询策略：按顺序切换到下一 bundle"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        current = "v-talent-qiansi_xi-001"  # 牵丝戏

        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "round_robin")

        assert result == "v-talent-pipa_wu-002"  # 下一是琵琶舞

        # 再次轮询
        result, idle_enter = pick_next_bundle_cold(result, sample_bundle_groups, "round_robin")
        assert result == "v-talent-song_dance-003"  # 再下一是歌舞组合

        # 循环回头
        result, idle_enter = pick_next_bundle_cold(result, sample_bundle_groups, "round_robin")
        assert result == "v-talent-qiansi_xi-001"

    def test_round_robin_single_bundle_returns_same(self):
        """单 bundle 时轮询返回自身"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        groups = [{"name": "only", "bundle_version": "v-only-001"}]
        result, idle_enter = pick_next_bundle_cold("v-only-001", groups, "round_robin")

        assert result == "v-only-001"

    def test_weighted_strategy(self, sample_bundle_groups):
        """权重策略：根据配置权重随机选择（排除当前 bundle）"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        config = {
            "weighted": {
                "weights": {
                    "牵丝戏": 0.5,
                    "琵琶舞": 0.3,
                    "歌舞组合": 0.2,
                }
            }
        }

        current = "v-talent-qiansi_xi-001"  # 当前是 牵丝戏

        # 运行多次验证分布：当前 bundle 被排除，剩余权重归一化
        # 琵琶舞: 0.3 / (0.3 + 0.2) = 60%, 歌舞组合: 0.2 / (0.3 + 0.2) = 40%
        counts = {"牵丝戏": 0, "琵琶舞": 0, "歌舞组合": 0}
        for _ in range(10000):
            result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "weighted", config)
            for group in sample_bundle_groups:
                if group["bundle_version"] == result:
                    counts[group["name"]] += 1
                    break

        # 验证：当前 bundle (牵丝戏) 不应被选中
        assert counts["牵丝戏"] == 0
        # 琵琶舞约 60%，歌舞组合约 40%
        assert 5500 < counts["琵琶舞"] < 6500
        assert 3500 < counts["歌舞组合"] < 4500

    def test_weighted_strategy_excludes_current(self, sample_bundle_groups):
        """权重策略排除当前 bundle"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        config = {
            "weighted": {
                "weights": {
                    "牵丝戏": 0.5,
                    "琵琶舞": 0.3,
                    "歌舞组合": 0.2,
                }
            }
        }

        current = "v-talent-qiansi_xi-001"

        # 运行多次，当前 bundle 不应被选中
        for _ in range(100):
            result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "weighted", config)
            assert result != current

    def test_fixed_sequence_strategy(self, sample_bundle_groups):
        """固定序列策略：按预设顺序切换"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        config = {
            "fixed_sequence": ["牵丝戏", "琵琶舞", "歌舞组合"]
        }

        current = "v-talent-qiansi_xi-001"  # 牵丝戏
        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "fixed_sequence", config)
        assert result == "v-talent-pipa_wu-002"  # 琵琶舞

        current = "v-talent-pipa_wu-002"
        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "fixed_sequence", config)
        assert result == "v-talent-song_dance-003"  # 歌舞组合

        current = "v-talent-song_dance-003"
        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "fixed_sequence", config)
        assert result == "v-talent-qiansi_xi-001"  # 循环回牵丝戏

    def test_fixed_sequence_current_not_in_sequence(self, sample_bundle_groups):
        """当前 bundle 不在固定序列中时返回第一个"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        config = {
            "fixed_sequence": ["牵丝戏", "琵琶舞"]
        }

        current = "v-talent-song_dance-003"  # 不在序列中
        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "fixed_sequence", config)
        assert result == "v-talent-qiansi_xi-001"  # 返回序列第一个

    def test_unknown_strategy_fallback_to_round_robin(self, sample_bundle_groups):
        """未知策略降级为轮询"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        current = "v-talent-qiansi_xi-001"
        result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, "unknown_strategy")

        # 应该按轮询返回下一个
        assert result == "v-talent-pipa_wu-002"

    def test_cold_switch_excludes_current_bundle(self, sample_bundle_groups):
        """所有冷场策略都排除当前 bundle"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        current = "v-talent-qiansi_xi-001"

        for strategy in ["round_robin", "weighted", "fixed_sequence"]:
            config = {}
            if strategy == "weighted":
                config = {"weighted": {"weights": {"牵丝戏": 0.5, "琵琶舞": 0.3, "歌舞组合": 0.2}}}
            elif strategy == "fixed_sequence":
                config = {"fixed_sequence": ["牵丝戏", "琵琶舞", "歌舞组合"]}

            result, idle_enter = pick_next_bundle_cold(current, sample_bundle_groups, strategy, config)
            assert result != current, f"策略 {strategy} 不应返回当前 bundle"

    def test_empty_groups_returns_none(self):
        """空 bundle 列表返回 None"""
        from src.broadcast_director.selector import pick_next_bundle_cold

        result, idle_enter = pick_next_bundle_cold("v-test", [], "round_robin")
        assert result is None


class TestBundleSelectorIndex:
    """Bundle 级索引维护测试"""

    def test_bundle_index_structure(self):
        """验证 bundle 索引包含必要字段"""
        from src.broadcast_director.selector import BundleIndex

        index = BundleIndex()
        assert hasattr(index, "bundle_index")
        assert isinstance(index.bundle_index, dict)

    def test_bundle_index_add_bundle(self):
        """添加 bundle 到索引"""
        from src.broadcast_director.selector import BundleIndex

        index = BundleIndex()
        manifest = {
            "bundle_version": "v-test-001",
            "bundle_group": "test",
            "bundle_group_code": "test",
            "keywords": ["test"],
            "interruptible": True,
            "cold_scene_strategy": "round_robin",
            "cold_scene_config": {},
            "cold_scene_trigger_ms": 30000,
            "cold_scene_min_interval_ms": 60000,
            "idle_enter": "fade",
            "transition": {"type": "crossfade", "duration_ms": 450},
            "clips": [
                {"clip_id": "main-001", "clip_type": "main", "clip_struct_type": "special"},
                {"clip_id": "music-001", "clip_type": "music", "duration_ms": 180000},
            ]
        }

        index.add_bundle(manifest)

        assert "v-test-001" in index.bundle_index
        bundle = index.bundle_index["v-test-001"]
        assert bundle["bundle_group"] == "test"
        assert bundle["keywords"] == ["test"]
        assert bundle["interruptible"] is True
        assert "main-001" in bundle["main_clip_ids"]
        # P2 新增字段
        assert bundle["cold_scene_min_interval_ms"] == 60000
        assert bundle["idle_enter"] == "fade"
        assert bundle["transition"] == {"type": "crossfade", "duration_ms": 450}

    def test_bundle_index_remove_bundle(self):
        """从索引移除 bundle"""
        from src.broadcast_director.selector import BundleIndex

        index = BundleIndex()
        manifest = {
            "bundle_version": "v-test-001",
            "bundle_group": "test",
            "keywords": ["test"],
            "interruptible": True,
            "clips": [{"clip_id": "main-001", "clip_type": "main"}]
        }

        index.add_bundle(manifest)
        assert "v-test-001" in index.bundle_index

        index.remove_bundle("v-test-001")
        assert "v-test-001" not in index.bundle_index

    def test_bundle_index_get_all_bundles(self):
        """获取所有 bundle 列表"""
        from src.broadcast_director.selector import BundleIndex

        index = BundleIndex()
        for i in range(3):
            manifest = {
                "bundle_version": f"v-test-{i:03d}",
                "bundle_group": f"group{i}",
                "keywords": [f"kw{i}"],
                "interruptible": True,
                "clips": []
            }
            index.add_bundle(manifest)

        bundles = index.get_all_bundles()
        assert len(bundles) == 3


if __name__ == "__main__":
    pytest.main([__file__, "-v"])