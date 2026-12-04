"""带货场景 SKU CSV 解析（仅标准库，无新增依赖）。

输入是前端从 CSV 文件读取的原始文本，输出是结构化的商品描述字段，
由 ``_materialise_request`` 合并进 scene_params，最终进入脚本槽位与 LLM 提示词。
列头支持中文主名与常见别名；缺失必需描述列或选中 SKU 不存在时显式报错，
绝不静默丢弃字段或伪造默认值。
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "sku_id": ("sku编码", "sku码", "商品编码", "货号", "sku_id", "skuid", "sku", "sku_code", "skucode"),
    "name": ("商品名称", "商品名", "商品", "名称", "name", "title"),
    "price": ("商品价格", "原价", "价格", "price", "original_price"),
    "promo_price": ("促销价", "优惠价", "活动价", "promo_price", "promoprice", "sale_price"),
    "intro": ("商品介绍", "商品描述", "介绍", "描述", "intro", "description"),
    "selling_points": ("商品卖点", "卖点", "核心卖点", "selling_points", "sellingpoints", "highlights"),
    "features": ("功能说明", "功能", "功能描述", "features", "function"),
    "after_sales": ("售后服务", "售后", "售后说明", "after_sales", "aftersales", "after_sales_service"),
}

_HEADER_LABELS: dict[str, str] = {
    "sku_id": "SKU编码",
    "name": "商品名称",
    "price": "商品价格",
    "promo_price": "促销价",
    "intro": "商品介绍",
    "selling_points": "商品卖点",
    "features": "功能说明",
    "after_sales": "售后服务",
}

_REQUIRED_FIELDS: tuple[str, ...] = ("intro", "selling_points", "features", "after_sales")


@dataclass(frozen=True)
class SkuRecord:
    """一行 SKU 的描述字段；空值保持空字符串，由调用方决定是否合并。"""
    sku_id: str
    name: str
    price: str
    promo_price: str
    intro: str
    selling_points: str
    features: str
    after_sales: str


def _normalize_header(value: str) -> str:
    return (value.strip().lstrip("\ufeff").lower()
            .replace(" ", "").replace("_", "").replace("-", ""))


def _resolve_columns(fieldnames: list[str]) -> dict[str, str]:
    normalized = {_normalize_header(name): name for name in fieldnames if name}
    columns: dict[str, str] = {}
    for key, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            found = normalized.get(_normalize_header(alias))
            if found is not None:
                columns[key] = found
                break
    missing_labels = [_HEADER_LABELS[key] for key in _REQUIRED_FIELDS if key not in columns]
    if "sku_id" not in columns and "name" not in columns:
        missing_labels.append("SKU编码或商品名称")
    if missing_labels:
        raise ValueError(f"SKU CSV 缺少必需列：{', '.join(missing_labels)}")
    return columns


def _cell(row: dict[str, str | None], columns: dict[str, str], key: str) -> str:
    column = columns.get(key)
    if column is None:
        return ""
    value = row.get(column)
    return str(value).strip() if value is not None else ""


def parse_sku_csv(text: str) -> list[SkuRecord]:
    """解析整个 CSV；解析失败抛出带明确原因的 ValueError。"""
    if not text or not text.strip().lstrip("\ufeff"):
        raise ValueError("SKU CSV 内容为空")
    try:
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
        columns = _resolve_columns(list(reader.fieldnames or []))
        records: list[SkuRecord] = []
        for line_no, row in enumerate(reader, start=2):
            if not any(str(value or "").strip() for value in row.values() if isinstance(value, str)):
                continue

            code = _cell(row, columns, "sku_id")
            name = _cell(row, columns, "name")
            records.append(SkuRecord(
                sku_id=code or name or f"row-{line_no - 1}",
                name=name or code,
                price=_cell(row, columns, "price"),
                promo_price=_cell(row, columns, "promo_price"),
                intro=_cell(row, columns, "intro"),
                selling_points=_cell(row, columns, "selling_points"),
                features=_cell(row, columns, "features"),
                after_sales=_cell(row, columns, "after_sales"),
            ))
    except csv.Error as exc:
        raise ValueError(f"SKU CSV 格式错误：{exc}") from exc
    if not records:
        raise ValueError("SKU CSV 没有数据行")
    return records


def select_sku(records: list[SkuRecord], sku_id: str) -> SkuRecord:
    """按 SKU 编码/商品名称选中一条；多 SKU 未指定时显式失败。"""
    if sku_id:
        for record in records:
            if sku_id in (record.sku_id, record.name):
                return record
        raise ValueError(f"SKU CSV 中不存在 '{sku_id}'")
    if len(records) == 1:
        return records[0]
    preview = ", ".join(record.sku_id for record in records[:5])
    raise ValueError(f"SKU CSV 含 {len(records)} 条商品，请指定 sku_id（可选：{preview}）")


def sku_scene_params(record: SkuRecord) -> dict[str, str]:
    """把 SKU 字段映射为场景参数键，完整进入槽位与提示词。"""
    return {
        "sku_id": record.sku_id,
        "sku_name": record.name,
        "product_price": record.price,
        "promo_price": record.promo_price,
        "product_intro": record.intro,
        "product_selling_points": record.selling_points,
        "product_features": record.features,
        "after_sales_service": record.after_sales,
    }
