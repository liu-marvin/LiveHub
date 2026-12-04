"""真实依赖启动闸门：快速失败，绝不回显秘密值。

契约位于 config/env.schema.json（只有名称、用途、格式）。
结果 detail 以变量/策略名为键，值是状态字符串，绝不是配置值。
缺少真实依赖是显式失败，既不回退 dry-run，也不静默跳过。
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_SCHEMA = _ROOT / "config" / "env.schema.json"
_DEFAULT_CONFIG = _ROOT / "config" / "policy_config.yaml"


@dataclass(frozen=True)
class EnvCheckResult:
    ok: bool
    missing: tuple[str, ...]
    detail: dict[str, str] = field(default_factory=dict)


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"startup schema must be a JSON object: {path}")
    return data


def _raw_value(name: str) -> str:
    return os.environ.get(name, "").strip()


def _format_ok(spec: dict[str, Any], value: str) -> bool:
    """只做语法校验。绝不返回或记录值本身。"""
    kind = spec.get("format", "")
    if kind == "enum" or kind == "token" or kind == "host" or kind == "path":
        allowed = spec.get("allowed")
        if isinstance(allowed, list):
            return value in [str(x) for x in allowed]
        return bool(value)
    if kind == "port":
        try:
            return 1 <= int(value) <= 65535
        except ValueError:
            return False
    if kind == "url":
        schemes = spec.get("schemes", [])
        return bool(value) and (not schemes or any(value.startswith(s) for s in schemes))
    return bool(value)


def _check_policy(cfg: dict[str, Any], schema: dict[str, Any],
                  detail: dict[str, str], missing: list[str]) -> str:
    effective = _raw_value("LIVEHUB_ENV").upper() or str(cfg.get("env", "")).strip().upper()
    for key in ("env", "provider_mode", "label_carrier"):
        rule = schema["policy"].get(key, {})
        allowed = [str(x) for x in rule.get("allowed", [])]
        value = effective if key == "env" else str(cfg.get(key, "")).strip()
        if key == "env":
            detail[key] = "configured" if value in allowed else "invalid"
        else:
            detail[key] = "configured" if value in allowed else "invalid"
        if value not in allowed:
            missing.append(f"policy.{key}")
    return effective


def _check_variables(schema: dict[str, Any], cfg: dict[str, Any], env: str,
                     detail: dict[str, str], missing: list[str]) -> None:
    for spec in schema.get("variables", []):
        name = str(spec["name"])
        value = _raw_value(name)
        policy_gate = spec.get("required_if_policy")
        required = bool(spec.get("required")) or (
            bool(spec.get("required_if_env")) and spec.get("required_if_env") == env
        ) or (bool(policy_gate) and bool(cfg.get(str(policy_gate))))
        if not value:
            detail[name] = "missing" if required else "unset"
            if required:
                missing.append(name)
            continue
        if not _format_ok(spec, value):
            detail[name] = "invalid_format"
            missing.append(name)
            continue
        detail[name] = "configured"


def _check_any_of(schema: dict[str, Any], cfg: dict[str, Any],
                  detail: dict[str, str], missing: list[str]) -> None:
    for group in schema.get("any_of", []):
        group_id = str(group["id"])
        policy_gate = group.get("required_if_policy")
        if policy_gate and not bool(cfg.get(str(policy_gate))):
            detail[group_id] = "not_required"
            continue
        names = [str(n) for n in group.get("names", [])]
        ok = any(_raw_value(n) for n in names)
        detail[group_id] = "configured" if ok else "missing"
        if not ok:
            missing.append(group_id)


def _check_tools(schema: dict[str, Any], detail: dict[str, str], missing: list[str]) -> None:
    for tool in schema.get("required_tools", []):
        name = str(tool)
        present = shutil.which(name) is not None
        detail[f"tool.{name}"] = "configured" if present else "missing"
        if not present:
            missing.append(f"tool.{name}")


def verify_real_environment(config_path: str | None = None,
                            schema_path: str | None = None) -> EnvCheckResult:
    """一次扫描校验策略 + 真实环境变量 + 本地工具。

    返回带清洗后 detail 的 fail-loud 结果；绝不打印或保存配置值。
    schema/配置不可读时抛异常（显式失败）。
    """
    schema = _load_json(Path(schema_path or _DEFAULT_SCHEMA))
    cfg = _load_json(Path(config_path or _DEFAULT_CONFIG))
    detail: dict[str, str] = {}
    missing: list[str] = []
    env = _check_policy(cfg, schema, detail, missing)
    _check_variables(schema, cfg, env, detail, missing)
    _check_any_of(schema, cfg, detail, missing)
    _check_tools(schema, detail, missing)
    return EnvCheckResult(ok=not missing, missing=tuple(missing), detail=detail)


def main() -> int:
    result = verify_real_environment()
    for name, status in result.detail.items():
        print(f" {name}: {status}")
    if result.ok:
        print("STARTUP OK: real dependencies configured; LIVE release still needs sign-off.")
        return 0
    print("STARTUP FAIL: missing/invalid real dependencies: " + ", ".join(result.missing))
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
