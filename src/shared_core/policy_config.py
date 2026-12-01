"""PolicyConfig：仅为参数层。运行时状态绝不放在这里（P-3）。

热重载返回一个新的 dict；它不会改动 session/cooldown/playback
状态，因为本模块完全不持有任何可变全局状态。

有效的运行时 ``env`` 在调用时从 LIVEHUB_ENV
环境变量解析（回退到配置值）。它绝不会被硬编码
为固定值：运维人员必须显式设置 GRAY/LIVE 才能进行真实发布。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CONFIG = _ROOT / "config" / "policy_config.yaml"

_MISSING = object()
_SERVER_WRITTEN = frozenset({"env", "provider_mode"})
_VALID_ENV = ("GRAY", "LIVE")


def load_policy(path: str | Path | None = None) -> dict:
    """config/*.yaml 使用 YAML 1.2 的 JSON 子集（D-12）。"""
    with open(path or _DEFAULT_CONFIG, encoding="utf-8") as fh:
        return json.load(fh)


def reload(path: str | Path | None = None) -> dict:
    """热更新：返回新的参数快照，不重置任何状态。"""
    return load_policy(path)


def get(key: str, default=_MISSING, policy: dict | None = None) -> object:
    cfg = policy if policy is not None else load_policy()
    if key in cfg:
        return cfg[key]
    if default is _MISSING:
        raise KeyError(f"policy key not found: {key}")
    return default


def assert_client_safe(payload: dict) -> None:
    """拒绝客户端提供的服务端写入字段（env、provider_mode）。"""
    leaked = _SERVER_WRITTEN.intersection(payload)
    if leaked:
        raise ValueError(f"server-written fields must not be supplied by client: {sorted(leaked)}")


def runtime_env(policy: dict | None = None) -> str:
    """有效的 env：LIVEHUB_ENV 覆盖配置值。

    只返回 DDL 合法的值；未知值会直接 fail-loud 报错，
    而不是静默降级为假成功模式。
    """
    raw = os.environ.get("LIVEHUB_ENV", "").strip().upper()
    if not raw:
        cfg = policy if policy is not None else load_policy()
        raw = str(cfg.get("env", "")).strip().upper()
    if raw not in _VALID_ENV:
        raise ValueError(
            f"invalid runtime env {raw!r}; set LIVEHUB_ENV to one of {_VALID_ENV}"
        )
    return raw


def server_snapshot() -> dict:
    """仅包含服务端写入的值；env 从真实运行时解析。

    provider_mode 恒为 'real'：唯一受支持的 provider 集合。未配置的后端
    在首次使用时以 ProviderUnavailable 直接 fail-loud 报错。
    """
    return {"env": runtime_env(), "provider_mode": "real"}
