"""事件规则引擎（P3，移植自 dh_lab trigger_workbench / rules.example.json）。

纯逻辑：从 JSON 加载规则，并按优先级顺序将归一化事件匹配到
候选片段 id。明确支持四种模式：
  contains / exact / regex / any。
空关键词列表仅在 mode == "any" 时表示 `any`（demo 无意中
依赖了这点）；否则视为不匹配。没有隐式行为。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_EVENTS = ("chat", "gift", "enter", "like", "timer", "manual")


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Match:
    rule_name: str
    clip_id: str
    priority: int
    mode: str


class RuleLoader:
    def __init__(self, rules: list[dict[str, Any]]):
        self.rules = [_validate(r) for r in rules]

    @classmethod
    def from_json(cls, path: str | Path) -> "RuleLoader":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rules = data.get("rules", data) if isinstance(data, dict) else data
        if not isinstance(rules, list):
            raise RuleError("rules payload must be a list")
        return cls(rules)

    def match(self, event: Any, limit: int | None = None) -> list[Match]:
        """返回所有命中，按优先级降序。空关键词 + mode=any 会命中。"""
        kind = str(event.get("kind") if isinstance(event, dict) else getattr(event, "kind", "") or "")
        text = str(event.get("text") if isinstance(event, dict) else getattr(event, "text", "") or "")
        value = float(event.get("value") if isinstance(event, dict) else getattr(event, "value", 0) or 0)
        hits: list[Match] = []
        for rule in sorted(self.rules, key=lambda r: -int(r.get("priority", 0))):
            if kind not in rule.get("events", DEFAULT_EVENTS):
                continue
            if float(rule.get("min_value", 0)) > value:
                continue
            mode = str(rule.get("mode", "contains"))
            keywords = [str(k) for k in rule.get("keywords", [])]
            if not _is_hit(mode, keywords, text):
                continue
            clip_id = rule.get("clip_id")
            if not clip_id:
                continue
            hits.append(Match(str(rule.get("name", "")), str(clip_id),
                              int(rule.get("priority", 0)), mode))
        return hits[:limit] if limit is not None else hits


def _validate(rule: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(rule, dict):
        raise RuleError("each rule must be an object")
    mode = str(rule.get("mode", "contains"))
    if mode not in ("contains", "exact", "regex", "any"):
        raise RuleError(f"unknown rule mode {mode!r}")
    if mode == "regex":
        for pattern in rule.get("keywords", []):
            try:
                re.compile(str(pattern))
            except re.error as exc:
                raise RuleError(f"invalid regex {pattern!r}: {exc}") from exc
    if not rule.get("clip_id"):
        raise RuleError("rule missing clip_id")
    return rule


def _is_hit(mode: str, keywords: list[str], text: str) -> bool:
    if not keywords:
        return mode == "any"  # 明确：空关键词仅在 `any` 模式下命中
    if mode == "exact":
        return text.strip() in keywords
    if mode == "regex":
        return any(re.search(k, text) for k in keywords)
    if mode == "contains":
        return any(k in text for k in keywords)
    return False  # `any` 配非空关键词：无关键词语义
