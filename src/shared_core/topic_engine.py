"""主题引擎仅 L1/L2（L3 LLM 已由 U-5 移除）。

通过 intent_taxonomy 掌管 intent/role/topic 的运行时事实，它是唯一的映射
来源（D-2）。纯确定性展开——没有模型，没有随机性。

P3（2026-11-28）：从 docs/dh_lab/topic_engine.py 移植了纯粹的冷却 / 近邻新鲜度
排序和重复率统计。仍然是纯逻辑（G1）：
usage 由调用方从 `content_job.topic` 传入，这里没有 DB/FS IO。
"""
from __future__ import annotations

from itertools import product
from typing import Any

from .provider_ports import Script
from .variable_template import fill, slots_in


class TopicError(ValueError):
    pass


def decorate(template_meta: dict, taxonomy: dict) -> dict:
    """从模板元数据物料化 semantic.intent / role / topic。"""
    intent = str(template_meta["intent"])
    items = {i["intent"]: i for i in taxonomy["items"]}
    if intent not in items:
        raise TopicError(f"intent {intent!r} not in intent_taxonomy {taxonomy['ref_version']}")
    it = items[intent]
    role = str(template_meta.get("role") or it["role"])
    if role not in taxonomy["role_values"]:
        raise TopicError(f"role {role!r} not in role_values")
    return {"intent": intent, "role": role, "topic": str(template_meta.get("topic") or it["topic"])}


def expand(matrix: dict, taxonomy: dict, count: int, offset: int = 0,
           out_dir: str = "", product_db: dict | None = None) -> list[Script]:
    """L1/L2 笛卡尔展开。确定性：(offset, count) 选取一个稳定的切片。

    组合顺序由配置顺序固定，因此重放的 batch_id 绝不会
    产生不同的脚本（V7）。
    """
    if count <= 0 or offset < 0:
        raise TopicError("count must be > 0 and offset >= 0")
    slot_names = list(matrix["variable_slots"].keys())
    slot_values = [matrix["variable_slots"][k] for k in slot_names]
    variant_ids = list(matrix["expression_variants"].keys())
    combos = product(matrix["templates"], product(*slot_values), variant_ids)
    total = 1
    for vals in slot_values:
        total *= len(vals)
    total *= len(matrix["templates"]) * len(variant_ids)
    if offset + count > total:
        raise TopicError(f"matrix exhausted: offset={offset} count={count} total={total}")

    scripts: list[Script] = []
    for idx, (tpl, values, variant_id) in enumerate(combos):
        if idx < offset:
            continue
        if len(scripts) >= count:
            break
        slot_map = dict(zip(slot_names, values, strict=True))
        product_id = slot_map.get("商品名", "")
        # 产品名称/规格来自版本化的产品数据库，绝不来自自由文本。
        if product_db and product_id in product_db:
            display = str(product_db[product_id]["name"])
            numbers = tuple(int(n) for n in product_db[product_id]["allowed_numbers"])
        else:
            display, numbers = product_id, ()
        # 只把该模板实际引用的槽传给
        # fill()：variable_template 会拒绝超出范围的槽值。
        resolved = {k: slot_map[k] for k in slots_in(str(tpl["text"]))}
        if "商品名" in resolved:
            resolved["商品名"] = display
        suffix = str(matrix["expression_variants"][variant_id].get("suffix", ""))
        text = fill(str(tpl["text"]), resolved) + suffix
        semantic = decorate(tpl, taxonomy)
        scripts.append(Script(
            clip_id=f"clip-{offset + len(scripts):08d}",
            text=text,
            template_id=str(tpl["template_id"]),
            tone=str(tpl["tone"]),
            expression=str(tpl["expression"]),
            intent=semantic["intent"],
            role=semantic["role"],
            topic=semantic["topic"],
            product_id=product_id,
            product_numbers=numbers,
            slot_values=resolved,
            variant_id=variant_id,
            ref_versions={"intent_taxonomy": taxonomy["ref_version"]},
            out_dir=out_dir,
        ))
    return scripts


# ---------------------------------------------------------------------------
# P3：纯冷却 / 重复率辅助函数（从 dh_lab topic_engine 移植）。
# 无 IO：调用方从 content_job.topic 聚合 usage 后传入。
# ---------------------------------------------------------------------------

def _topic_key(topic: dict) -> str:
    """稳定标识。存在时使用 id/topic_id，否则使用渲染后的文本。"""
    for key in ("id", "topic_id", "template_id"):
        value = topic.get(key)
        if value:
            return str(value)
    return str(topic.get("text") or topic.get("topic") or "")


def _topic_score(topic: dict, now_ms: int, cooldown_ms: int,
                 usage: dict[str, int], rng: Any) -> float:
    """值越大 = 越早被选中。冷却中 -> -inf；近邻新鲜度和频次会被惩罚。"""
    key = _topic_key(topic)
    last = usage.get(key, 0)
    # 当 usage 值 >= 1e12（epoch 毫秒）时携带上次使用的时间戳。计数
    # 单独保存在 usage[f"{key}#n"] 中，以保持确定性。
    if last >= 1_000_000_000_000 and now_ms - last < cooldown_ms:
        return float("-inf")
    recency_penalty = 0.0
    if last >= 1_000_000_000_000:
        age = now_ms - last
        recency_penalty = max(0.0, 1.0 - age / (cooldown_ms * 2))
    count = int(usage.get(key + "#n", 0))
    weight = float(topic.get("weight", 1.0))
    draw = rng.random() if rng is not None else 0.5
    return weight * draw - recency_penalty * 2 - count * 0.05


def rank_topics(topics: list[dict], usage: dict[str, int], now_ms: int,
                cooldown_ms: int, *, seed: int = 42) -> list[dict]:
    """返回按最优优先排序的主题，被冷却阻断的项排在最后。

    对于固定的 seed + 输入是确定性的。镜像 dh_lab 的 `_score` 语义
    (weight*random - 2*recency - 0.05*count)，且不改动其输入。
    """
    import random
    rng = random.Random(seed)
    scored = [(_topic_score(t, now_ms, cooldown_ms, usage, rng), i, t)
              for i, t in enumerate(topics)]
    # -inf 升序排序时排在最前；显式将被冷却阻断的项推到末尾。
    available = [x for x in scored if x[0] != float("-inf")]
    blocked = [x for x in scored if x[0] == float("-inf")]
    available.sort(key=lambda x: (-x[0], x[1]))
    blocked.sort(key=lambda x: x[1])
    return [t for _, _, t in available + blocked]


def duplicate_rate(window: list[str]) -> float:
    """对主题键列表计算 1 - unique/window_size（少于 2 项时为 0.0）。"""
    if len(window) < 2:
        return 0.0
    return 1.0 - len(set(window)) / len(window)
