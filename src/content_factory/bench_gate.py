"""离线批次闸门：TTS 之前两个串行硬检查点中的第一个。"""
from __future__ import annotations

from shared_core.provider_ports import GateResult, Ports
from shared_core.unified_spec import Spec


class GateHalt(RuntimeError):
    """真实模式闸门失败：暂停生产、告警、重新评估后端。"""


def check(spec: Spec, ports: Ports) -> GateResult:
    """始终执行。provider 失败绝不会被转换为 passed=True。"""
    result = ports.gate.bench(spec)
    if not isinstance(result, GateResult):
        raise GateHalt("gate returned a non-structured verdict")
    if result.mode == "real" and not result.passed:
        raise GateHalt(f"real gate failed: {result.reason}; halt -> switch backend -> restate daily commitment")
    return result
