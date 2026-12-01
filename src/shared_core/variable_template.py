"""变量槽填充：模板插值的唯一入口。"""
from __future__ import annotations

import re

_SLOT_RE = re.compile(r"\{([^{}]+)\}")


class SlotError(ValueError):
    pass


def slots_in(template: str) -> list[str]:
    return _SLOT_RE.findall(template)


def fill(template: str, slots: dict[str, str]) -> str:
    """确定性纯函数。缺失或多余的槽值都会报错。"""
    required = slots_in(template)
    missing = [k for k in required if k not in slots]
    if missing:
        raise SlotError(f"missing slot values: {missing}")
    extra = [k for k in slots if k not in required]
    if extra:
        raise SlotError(f"unknown slot values (out of range): {extra}")
    out = template
    for key in required:
        out = out.replace("{" + key + "}", str(slots[key]))
    if _SLOT_RE.search(out):
        raise SlotError("unresolved slot remains after filling")
    return out
