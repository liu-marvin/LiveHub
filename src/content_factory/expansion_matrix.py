"""基于规则的扩展矩阵（模板 x 变量槽位 x 表达变体）。

仅包含纯确定性函数；零生成模型（U-5）。矩阵容量必须
对日目标保持 >= 3 倍的余量（V6）。
"""
from __future__ import annotations

from shared_core.provider_ports import Script
from shared_core.ref_data_registry import capacity_headroom as _headroom
from shared_core.topic_engine import expand as _expand


class MatrixCapacityError(RuntimeError):
    pass


def expand(registry: dict, count: int, offset: int = 0,
           out_dir: str = "") -> list[Script]:
    """笛卡尔积的确定性切片。相同的 (offset,count)
    总是产生逐字节相同的脚本，这正是重放
    batch_id 安全的原因（V2/V7）。
    """
    matrix = registry["matrices"]
    taxonomy = registry["taxonomy"]
    product_db = registry["lexicon"].get("product_db", {})
    return _expand(matrix, taxonomy, count, offset, out_dir, product_db)


def capacity_headroom(registry: dict, daily_target: int) -> float:
    return _headroom(registry, daily_target)


def assert_capacity(registry: dict, daily_target: int, minimum: float = 3.0) -> float:
    h = capacity_headroom(registry, daily_target)
    if h < minimum:
        raise MatrixCapacityError(
            f"matrix headroom {h:.2f}x < {minimum}x; expand word lists before auto-publish"
        )
    return h
