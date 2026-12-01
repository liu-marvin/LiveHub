"""可配置的外部标签工具适配器（cntc260 / gtkit / dsh-ai-label-verify）。

每个二进制路径仅来自环境变量。路径缺失或
未设置时会抛出 ProviderUnavailable；绝不返回伪造的成功。
所有命令都是带超时上限的回读/校验辅助工具。
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from shared_core.provider_ports import ProviderUnavailable

_TIMEOUT_S = 120


@dataclass(frozen=True)
class LabelToolResult:
    name: str
    ok: bool
    stdout: str
    stderr: str


def _run(name: str, env_key: str, args: list[str]) -> LabelToolResult:
    binary = os.environ.get(env_key, "").strip()
    if not binary:
        raise ProviderUnavailable(
            f"{name} not configured: set {env_key} to the binary path")
    if not os.path.isfile(binary):
        raise ProviderUnavailable(f"{name} binary not found: {binary}")
    try:
        proc = subprocess.run(
            [binary, *args], check=False, capture_output=True, text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProviderUnavailable(f"{name} execution failed: {exc}") from exc
    return LabelToolResult(name, proc.returncode == 0, proc.stdout, proc.stderr)


def cntc260(args: list[str]) -> LabelToolResult:
    """CNTC260 水印/标记工具（CNTC260_BIN）。"""
    return _run("cntc260", "CNTC260_BIN", args)


def gtkit(args: list[str]) -> LabelToolResult:
    """GTKIT 封装工具（GTKIT_BIN）。"""
    return _run("gtkit", "GTKIT_BIN", args)


def dsh_ai_label_verify(args: list[str]) -> LabelToolResult:
    """DSH AI 标签校验器（DSH_AI_LABEL_VERIFY_BIN）。"""
    return _run("dsh-ai-label-verify", "DSH_AI_LABEL_VERIFY_BIN", args)


TOOLS = (cntc260, gtkit, dsh_ai_label_verify)
ENV_KEYS = ("CNTC260_BIN", "GTKIT_BIN", "DSH_AI_LABEL_VERIFY_BIN")
