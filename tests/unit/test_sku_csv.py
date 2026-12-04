"""带货 SKU CSV 解析：表头别名、引号转义、选品与字段映射。"""
from __future__ import annotations

import pytest

from content_factory.sku_csv import parse_sku_csv, select_sku, sku_scene_params

_FULL_CSV = (
    "SKU编码,商品名称,商品价格,促销价,商品介绍,商品卖点,功能说明,售后服务\r\n"
    'S001,"保温杯, 大容量",199 元,129 元,大容量保温,"长效保温, 便携",一杯多用,7天无理由\r\n'
)


def test_parse_sku_csv_handles_bom_crlf_and_quoted_commas() -> None:
    records = parse_sku_csv("\ufeff" + _FULL_CSV)
    assert len(records) == 1
    record = records[0]
    assert record.sku_id == "S001"
    assert record.name == "保温杯, 大容量"
    assert record.selling_points == "长效保温, 便携"
    assert record.after_sales == "7天无理由"


def test_parse_sku_csv_accepts_aliases_and_skips_blank_rows() -> None:
    text = (
        "货号,商品名,价格,优惠价,商品描述,卖点,功能,售后\n"
        "A1,帆布包,59 元,49 元,可装电脑,耐磨,大容量,退换无忧\n"
        ",,,,,,,\n"
    )
    records = parse_sku_csv(text)
    assert len(records) == 1
    assert records[0].sku_id == "A1"
    assert records[0].price == "59 元"
    assert records[0].features == "大容量"


def test_parse_sku_csv_reports_missing_columns() -> None:
    with pytest.raises(ValueError, match="商品卖点"):
        parse_sku_csv("SKU编码,商品名称,商品介绍,功能说明,售后服务\nS1,杯子,介绍,功能,售后\n")


def test_parse_sku_csv_reports_empty_input() -> None:
    with pytest.raises(ValueError, match="内容为空"):
        parse_sku_csv("")


def test_select_sku_explicit_and_implicit() -> None:
    a, b = parse_sku_csv(
        "SKU编码,商品名称,商品介绍,商品卖点,功能说明,售后服务\n"
        "S1,杯子A,介绍A,卖点A,功能A,售后A\n"
        "S2,杯子B,介绍B,卖点B,功能B,售后B\n"
    )
    assert select_sku([a, b], "S2") == b
    assert select_sku([a], "") == a
    with pytest.raises(ValueError, match="请指定 sku_id"):
        select_sku([a, b], "")
    with pytest.raises(ValueError, match="不存在"):
        select_sku([a, b], "S9")


def test_sku_scene_params_maps_all_description_fields() -> None:
    record = parse_sku_csv(_FULL_CSV)[0]
    params = sku_scene_params(record)
    assert params["sku_id"] == "S001"
    assert params["product_intro"] == "大容量保温"
    assert params["product_selling_points"] == "长效保温, 便携"
    assert params["product_features"] == "一杯多用"
    assert params["after_sales_service"] == "7天无理由"
