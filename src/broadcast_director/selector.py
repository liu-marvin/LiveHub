"""Bundle 级选择器：极简选择器，仅维护 bundle 级索引

新架构：
- 不再使用 clip 级 5 索引（by_intent, by_role, by_topic, by_intent_role, by_clip_id）
- 仅维护 bundle 级索引：bundle_version -> {keywords, interruptible, main_clip_ids, ...}
- 事件调度：关键词匹配 bundle.keywords，包含即切换
- 冷场策略：round_robin / weighted / fixed_sequence
"""

from __future__ import annotations

from shared_core.dispatch_index import IndexError_ as SharedIndexError_


class BundleIndex:
    """Bundle 级索引：内存中的 bundle 元数据缓存"""

    def __init__(self):
        self.bundle_index: dict[str, dict] = {}

    def add_bundle(self, manifest: dict) -> None:
        """从 manifest 添加 bundle 到索引"""
        bundle_version = manifest.get("bundle_version")
        if not bundle_version:
            return

        # 解析关键词（兼容字符串和列表）
        keywords = manifest.get("keywords", [])
        if isinstance(keywords, str):
            keywords = [k.strip() for k in keywords.split(",") if k.strip()]

        # 提取主片段
        main_clip_ids = []
        for clip in manifest.get("clips", []):
            clip_type = clip.get("clip_type", "main")
            clip_phase = clip.get("clip_phase", clip_type)
            if clip_type == "main" or clip_phase == "main":
                clip_id = clip.get("clip_id")
                if clip_id:
                    main_clip_ids.append(clip_id)

        self.bundle_index[bundle_version] = {
            "bundle_version": bundle_version,
            "bundle_group": manifest.get("bundle_group", "unknown"),
            "bundle_group_code": manifest.get("bundle_group_code", "unknown"),
            "keywords": keywords,
            "interruptible": manifest.get("interruptible", True),
            "cold_scene_strategy": manifest.get("cold_scene_strategy", "round_robin"),
            "cold_scene_config": manifest.get("cold_scene_config", {}),
            "cold_scene_trigger_ms": manifest.get("cold_scene_trigger_ms", 5000),
            # P2 新增：冷场最小间隔控制
            "cold_scene_min_interval_ms": manifest.get("cold_scene_min_interval_ms", 60000),
            # P2 新增：冷场进入过渡动画
            "idle_enter": manifest.get("idle_enter", "fade"),
            # P2 新增：bundle 切换过渡效果配置
            "transition": manifest.get("transition", {"type": "crossfade", "duration_ms": 450}),
            "main_clip_ids": main_clip_ids,
        }

    def remove_bundle(self, bundle_version: str) -> None:
        """从索引移除 bundle"""
        self.bundle_index.pop(bundle_version, None)

    def get_bundle(self, bundle_version: str) -> dict | None:
        """获取单个 bundle 信息"""
        return self.bundle_index.get(bundle_version)

    def get_all_bundles(self) -> list[dict]:
        """获取所有 bundle 列表"""
        return list(self.bundle_index.values())

    def get_all_bundle_versions(self) -> list[str]:
        """获取所有 bundle_version 列表"""
        return list(self.bundle_index.keys())


# 全局单例索引
_bundle_index = BundleIndex()


def get_bundle_index() -> BundleIndex:
    """获取全局 bundle 索引"""
    return _bundle_index


def clear_bundle_index() -> None:
    """清空索引（测试用）"""
    _bundle_index.bundle_index.clear()


def pick_bundle_for_event(
    event_text: str | None,
    current_bundle: str,
    all_bundles: list[dict] | None = None,
) -> str | None:
    """关键词匹配：包含即切换

    Args:
        event_text: 事件文本（弹幕内容、礼物名等）
        current_bundle: 当前正在播放的 bundle_version
        all_bundles: 可选，直接传入 bundle 列表；不传则使用全局索引

    Returns:
        目标 bundle_version，无匹配返回 None
    """
    if not event_text:
        return None

    bundles = all_bundles if all_bundles is not None else _bundle_index.get_all_bundles()
    if not bundles:
        return None

    for bundle in bundles:
        # 跳过当前 bundle（避免自切换）
        if bundle.get("bundle_version") == current_bundle:
            continue

        # 检查 interruptible
        if not bundle.get("interruptible", True):
            continue

        keywords = bundle.get("keywords", [])
        if not keywords:
            continue

        # 包含即切换
        for kw in keywords:
            if kw and kw in event_text:
                return bundle.get("bundle_version")

    return None


def pick_next_bundle_cold(
    current_bundle: str,
    bundle_groups: list[dict],
    strategy: str = "round_robin",
    config: dict | None = None,
    cold_scene_trigger_ms: int = 30000,
    min_interval_ms: int = 60000,
    last_cold_switch_ms: int = 0,
    now_ms: int | None = None,
) -> tuple[str | None, str | None]:
    """冷场策略选择下一 bundle

    Args:
        current_bundle: 当前 bundle_version
        bundle_groups: 场景配置的 bundle_groups 列表
            [{"name": "牵丝戏", "bundle_version": "v-xxx"}, ...]
        strategy: "round_robin" | "weighted" | "fixed_sequence" | "disabled"
        config: 策略配置
            - weighted: {"weights": {"bundle_group_name": weight}}
            - fixed_sequence: ["bundle_group_name1", "bundle_group_name2", ...]
        cold_scene_trigger_ms: 冷场触发阈值(ms)，默认 30秒
        min_interval_ms: 两次冷场切换的最小间隔(ms)，默认 60秒
        last_cold_switch_ms: 上次冷场切换的时间戳(ms)，用于间隔控制
        now_ms: 可选当前时间戳(ms)，未传时读取 wall_ms()

    Returns:
        (目标 bundle_version, idle_enter_transition_type)
        无可用 bundle 返回 (None, None)
        idle_enter_transition_type: "fade" | "slide" | "zoom" | None (用于冷场进入时的过渡动画)
    """
    if strategy == "disabled":
        return None, None

    from infra.timebase import wall_ms
    current_ms = wall_ms() if now_ms is None else now_ms

    # 冷场间隔控制：未达到最小间隔则不触发冷场切换
    if last_cold_switch_ms > 0 and (current_ms - last_cold_switch_ms) < min_interval_ms:
        return None, None

    if not bundle_groups:
        return None, None

    # 构建 name -> bundle_version 映射
    name_to_version = {}
    version_to_name = {}
    for group in bundle_groups:
        name = group.get("name")
        version = group.get("bundle_version")
        if name and version:
            name_to_version[name] = version
            version_to_name[version] = name

    if current_bundle not in version_to_name:
        # 当前 bundle 不在组中，返回第一个可用
        for group in bundle_groups:
            version = group.get("bundle_version")
            if version and version != current_bundle:
                return version, None
        return None, None

    current_name = version_to_name[current_bundle]

    # 单 bundle 情况：无其他可选，返回自身
    other_groups = [g for g in bundle_groups
                   if g.get("bundle_version") and g.get("bundle_version") != current_bundle]
    if not other_groups:
        return current_bundle, None

    next_version = None
    idle_enter = None

    if strategy == "round_robin":
        # 轮询：在 bundle_groups 中找到当前位置，取下一个
        current_idx = -1
        for i, group in enumerate(bundle_groups):
            if group.get("bundle_version") == current_bundle:
                current_idx = i
                break

        if current_idx >= 0:
            next_idx = (current_idx + 1) % len(bundle_groups)
            next_version = bundle_groups[next_idx].get("bundle_version")
            # 单 bundle 情况：next_version == current_bundle，直接返回
            if next_version:
                idle_enter = bundle_groups[next_idx].get("idle_enter", "fade")

        # 兜底：返回第一个可用的
        if not next_version:
            for group in bundle_groups:
                version = group.get("bundle_version")
                if version:
                    next_version = version
                    idle_enter = group.get("idle_enter", "fade")
                    break
        return next_version, idle_enter

    elif strategy == "weighted":
        # 权重随机：根据配置权重选择，排除当前
        if not config or "weighted" not in config or "weights" not in config["weighted"]:
            # 无配置降级轮询
            return pick_next_bundle_cold(current_bundle, bundle_groups, "round_robin", config,
                                        cold_scene_trigger_ms, min_interval_ms, last_cold_switch_ms)

        weights = config["weighted"]["weights"]
        # 过滤掉当前 bundle 和无权重的
        candidates = []
        total_weight = 0.0
        for group in other_groups:
            name = group.get("name")
            version = group.get("bundle_version")
            if name in weights and version:
                w = weights[name]
                if w > 0:
                    candidates.append((version, w, group.get("idle_enter", "fade")))
                    total_weight += w

        if not candidates:
            return pick_next_bundle_cold(current_bundle, bundle_groups, "round_robin", config,
                                        cold_scene_trigger_ms, min_interval_ms, last_cold_switch_ms)

        # 加权随机选择
        import random
        r = random.random() * total_weight
        accumulated = 0.0
        for version, weight, idle in candidates:
            accumulated += weight
            if r <= accumulated:
                return version, idle

        # 兜底返回最后一个
        return candidates[-1][0], candidates[-1][2]

    elif strategy == "fixed_sequence":
        # 固定序列：按预设顺序切换
        if not config or "fixed_sequence" not in config:
            return pick_next_bundle_cold(current_bundle, bundle_groups, "round_robin", config,
                                        cold_scene_trigger_ms, min_interval_ms, last_cold_switch_ms)

        sequence = config["fixed_sequence"]
        if not sequence:
            return pick_next_bundle_cold(current_bundle, bundle_groups, "round_robin", config,
                                        cold_scene_trigger_ms, min_interval_ms, last_cold_switch_ms)

        # 找到当前在序列中的位置
        try:
            current_seq_idx = sequence.index(current_name)
            next_seq_idx = (current_seq_idx + 1) % len(sequence)
            next_name = sequence[next_seq_idx]
            next_version = name_to_version.get(next_name)
            if next_version:
                # 找到对应的 group 获取 idle_enter
                for group in bundle_groups:
                    if group.get("bundle_version") == next_version:
                        idle_enter = group.get("idle_enter", "fade")
                        break
            return next_version, idle_enter
        except ValueError:
            # 当前不在序列中，返回序列第一个
            first_name = sequence[0]
            next_version = name_to_version.get(first_name)
            if next_version:
                for group in bundle_groups:
                    if group.get("bundle_version") == next_version:
                        idle_enter = group.get("idle_enter", "fade")
                        break
            return next_version, idle_enter

    else:
        # 未知策略降级轮询
        return pick_next_bundle_cold(current_bundle, bundle_groups, "round_robin", config,
                                    cold_scene_trigger_ms, min_interval_ms, last_cold_switch_ms,
                                    now_ms=current_ms)


# General Audio 索引：5 种固定通用音频类型
GENERAL_AUDIO_INDEX = {
    "user_enter": "general-user_enter",
    "user_like": "general-user_like",
    "user_gift": "general-user_gift",
    "user_share": "general-user_share",
    "user_follow": "general-user_follow",
}


# 兼容旧接口：build_five_indexes 已废弃
def build_five_indexes(*args, **kwargs):
    """废弃：clip 级 5 索引已移除，改用 bundle 级索引"""
    raise NotImplementedError("clip 级 5 索引已废弃，请使用 BundleIndex")


# 兼容旧接口
class IndexError_(SharedIndexError_):
    """索引错误（兼容别名，保持与 shared_core 异常链一致）"""
    pass


# 兼容旧接口：PRIMARY_INDEXES, ROLE_ORDER 已废弃
PRIMARY_INDEXES = ()
ROLE_ORDER = ()


def load_indexes(*args, **kwargs):
    """废弃：请使用 BundleIndex.add_bundle()"""
    raise NotImplementedError("请使用 BundleIndex")


def pick_composed(*args, **kwargs):
    """废弃：clip 级选择已移除"""
    raise NotImplementedError("clip 级选择已废弃，请使用 BundlePlaybackState")


def pick_composed_with_reason(
    evt: object,
    indexes: dict,
    cooldown: dict,
    recent: list,
) -> tuple[list[str], str | None]:
    """兼容层：旧选择器接口 -> 新架构 BundlePlaybackState 逻辑

    兼容 dict 与 object 两种事件形态；保留 product / trigger_phrase 过滤，
    供 V1 兼容状态机与旧测试使用。实际调度走新架构。
    """

    def value(key: str) -> str:
        if isinstance(evt, dict):
            raw = evt.get(key, "")
        else:
            raw = getattr(evt, key, "")
        return str(raw or "")

    primary = ("by_intent", "by_role", "by_topic", "by_intent_role", "by_clip_id")
    indexes = indexes or {}
    if any(key not in indexes for key in primary):
        raise IndexError_("index set missing as a whole: reject bundle")

    main_clip_ids = set(indexes["by_clip_id"])
    if not main_clip_ids:
        return [], "no_main_clips_available"

    intent = value("intent")
    product_id = value("product_id")
    trigger_phrase = value("trigger_phrase")

    allowed = set(main_clip_ids)
    product_specific: set[str] = set()
    if product_id:
        product_specific = set(indexes.get("by_product", {}).get(product_id, []))
        scoped = set(product_specific)
        scoped.update(indexes.get("by_product", {}).get("__common__", []))
        if not scoped:
            return [], "product_no_clips"
        allowed &= scoped

    candidate_ids = set()
    by_intent_role = indexes.get("by_intent_role", {})
    for role in ("ack", "core", "tail", "single", "repeat"):
        candidate_ids.update(by_intent_role.get((intent, role), []))
        candidate_ids.update(by_intent_role.get(f"{intent}|{role}", []))
    if not candidate_ids:
        candidate_ids.update(indexes.get("by_intent", {}).get(intent, []))

    phrase_picks = [
        cid for cid in indexes.get("by_trigger_phrase", {}).get(trigger_phrase, [])
        if cid in allowed
    ]
    candidates = [cid for cid in candidate_ids if cid in allowed]
    if product_id and any(cid in product_specific for cid in candidates):
        candidates = [cid for cid in candidates if cid in product_specific]
    ordered = list(dict.fromkeys(phrase_picks + candidates))

    now_ms = __import__('infra.timebase', fromlist=['wall_ms']).wall_ms()

    def cooling(cid: str) -> bool:
        if isinstance(cooldown, dict):
            return cid in cooldown and now_ms < cooldown[cid]
        checker = getattr(cooldown, "is_cooling", None)
        return bool(checker(cid)) if callable(checker) else False

    available = [cid for cid in ordered if not cooling(cid) and cid not in recent]
    if not available:
        return [], "no_available_after_filter"
    return available[:3], None