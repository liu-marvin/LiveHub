"""启动时 provider 绑定。唯一的模式是真实 provider 集合。

缺失的后端配置会在首次使用时以 ProviderUnavailable 暴露 ——
没有静默回退，也没有兼容层。
"""
from __future__ import annotations

from dataclasses import dataclass

from shared_core.policy_config import get as policy_get
from shared_core.provider_ports import (
    ComputeGate,
    LabelReader,
    LabelWriter,
    MediaNormalizer,
    Ports,
    RenderProvider,
    TTSProvider,
)

from . import real

_PORT_NAMES = ("tts", "render", "normalizer", "label_writer", "label_reader", "gate")
_VALID_MODES = ("real",)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class BoundPorts:
    ports: Ports
    mode: str
    overrides: dict[str, str]
    bound_at_ms: int


def _pick(name: str):
    mapping = {
        "tts": ("TTS", TTSProvider),
        "render": ("Render", RenderProvider),
        "normalizer": ("Normalizer", MediaNormalizer),
        "label_writer": ("LabelWriter", LabelWriter),
        "label_reader": ("LabelReader", LabelReader),
        "gate": ("Gate", ComputeGate),
    }
    suffix, protocol = mapping[name]
    impl = getattr(real, "Real" + suffix)()
    if not isinstance(impl, protocol):
        raise ConfigError(f"Real{suffix} does not satisfy {protocol.__name__}")
    return impl


def bind(mode: str | None = None, overrides: dict[str, str] | None = None,
         policy: dict | None = None) -> Ports:
    """组装真实 provider 集合。任何非真实模式都会在启动时被拒绝。

    后端凭证/模型由各 provider 在首次使用时检查，
    缺失时抛出 ProviderUnavailable；缺失的后端绝不会
    被当作通过的检查。
    """
    base = str(mode or policy_get("provider_mode", "real", policy))
    if base != "real":
        raise ConfigError(f"unknown provider_mode: {base!r}; valid={_VALID_MODES}")
    ovr = dict(overrides if overrides is not None else {})
    for name, value in ovr.items():
        if name not in _PORT_NAMES:
            raise ConfigError(f"unknown provider override port: {name}")
        if value != "real":
            raise ConfigError(f"non-real provider mode for {name}: {value!r}")
    return Ports(
        tts=_pick("tts"),
        render=_pick("render"),
        normalizer=_pick("normalizer"),
        label_writer=_pick("label_writer"),
        label_reader=_pick("label_reader"),
        gate=_pick("gate"),
        mode=base,
    )


def bind_with_meta(mode: str | None = None, overrides: dict | None = None,
                   policy: dict | None = None, now_ms: int = 0) -> BoundPorts:
    base = str(mode or policy_get("provider_mode", "real", policy))
    ovr = dict(overrides if overrides is not None else {})
    return BoundPorts(bind(base, ovr, policy), base, ovr, now_ms)
