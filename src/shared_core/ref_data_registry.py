"""版本化资产注册表：模板 / 变量槽 / 变体 / 词库 / 分类法。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DIR = _ROOT / "config"


class RefNotFound(KeyError):
    pass


def _read(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_registry(config_dir: str | Path | None = None) -> dict:
    d = Path(config_dir) if config_dir else _DEFAULT_DIR
    registry = _read(d / "ref_data_registry.json")
    lexicon = _read(d / "compliance_lexicon.json")
    taxonomy = _read(d / "intent_taxonomy.json")
    return {
        "matrices": registry,
        "lexicon": lexicon,
        "taxonomy": taxonomy,
        "versions": {
            "ref_data_registry": str(registry["ref_version"]),
            "compliance_lexicon": str(lexicon["ref_version"]),
            "intent_taxonomy": str(taxonomy["ref_version"]),
        },
        "content_sha256": {
            name: hashlib.sha256((d / name).read_bytes()).hexdigest()
            for name in ("ref_data_registry.json", "compliance_lexicon.json", "intent_taxonomy.json")
        },
    }


def resolve(ref_type: str, registry: dict, ref_version: str | None = None) -> dict:
    """解析一个版本化资产块。版本缺失 -> RefNotFound。"""
    versions = registry["versions"]
    known = {
        "template": "ref_data_registry",
        "variable_slot": "ref_data_registry",
        "expression_variant": "ref_data_registry",
        "lexicon": "compliance_lexicon",
        "intent_taxonomy": "intent_taxonomy",
        "product_db": "compliance_lexicon",
    }
    if ref_type not in known:
        raise RefNotFound(f"unknown ref_type: {ref_type}")
    src = known[ref_type]
    want = ref_version or versions[src]
    if want != versions[src]:
        raise RefNotFound(f"ref_version mismatch for {src}: want={want} have={versions[src]}")
    if src == "compliance_lexicon":
        return registry["lexicon"] if ref_type == "lexicon" else registry["lexicon"]["product_db"]
    if src == "intent_taxonomy":
        return registry["taxonomy"]
    return registry["matrices"]


def ref_versions_json(registry: dict) -> dict:
    return dict(registry["versions"])


def combination_count(registry: dict) -> int:
    m = registry["matrices"]
    n = len(m["templates"])
    for values in m["variable_slots"].values():
        n *= len(values)
    n *= len(m["expression_variants"])
    return n


def capacity_headroom(registry: dict, daily_target: int) -> float:
    """V6：余量必须 >= 每日目标的 3 倍。"""
    if daily_target <= 0:
        return float("inf")
    return combination_count(registry) / daily_target
