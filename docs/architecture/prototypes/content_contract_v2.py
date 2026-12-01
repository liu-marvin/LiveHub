"""
原型：ContentContract v2 校验器 —— 生成-验证反向校准用。

目的：把 03_数据库表结构.md §6 和 01_需求说明.md 的"拒收硬条件"变成可运行的判据，
反过来校准文档里的字段/阈值是否自洽。不是生产代码。

来源（逐条对照原文）：
- 优化版 §5.1 ContentContract v2 顶层结构 + 拒收硬条件：
  ai_label_required=false | media.sha256 与实文件不符 | fps<24 | seam<350ms |
  speech/product 缺 transcript | 缺 produced_by | schema_version 无 validator | license 到期/撤销且 hard_offline
- 实施版 §5.2 validate_v2()：ai_label_required=false 或缺 key 拒收，不得补 1
- 优化版 §5.1 spec_profile 只读/禁新产/禁跨spec拼接
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

VALID_MAJOR = 2
MIN_FPS = 24
MIN_SEAM_MS = 350
VALID_ROLES = {"ack", "core", "tail", "repeat", "single"}
VALID_SPEC_PROFILES = {"bake/h264", "alpha/vp9-yuva", "legacy-v1-30fps"}
TRANSCRIPT_REQUIRED_KINDS = {"speech", "product"}


@dataclass
class Verdict:
    ok: bool
    contract_id: str = ""
    reject_reasons: list[str] = field(default_factory=list)
    normalized: dict[str, Any] = field(default_factory=dict)


def _get(d: dict, *path: str) -> Any:
    cur: Any = d
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def validate_v2(contract: dict, *, actual_sha256: Optional[str] = None) -> Verdict:
    """校验 ContentContract v2。返回 Validated(ok=True) 或 Rejected(ok=False, reasons)。"""
    reasons: list[str] = []

    # schema_version 必须有 validator（MAJOR==2）
    sv = _get(contract, "schema_version")
    if not isinstance(sv, str) or not sv.count(".") == 2:
        reasons.append("schema_version_malformed")
    else:
        try:
            major = int(sv.split(".")[0])
            if major != VALID_MAJOR:
                reasons.append(f"schema_version_major_{major}_no_validator")
        except ValueError:
            reasons.append("schema_version_malformed")

    # ai_label_required 必须显式 true，不得缺省补 1
    if _get(contract, "compliance", "ai_label_required") is not True:
        reasons.append("ai_label_required_false_or_missing")

    # media.sha256 必填且与实文件一致（导入重算）
    declared_sha = _get(contract, "media", "sha256")
    if not declared_sha:
        reasons.append("media_sha256_missing")
    elif actual_sha256 is not None and declared_sha != actual_sha256:
        reasons.append("media_sha256_mismatch")

    # fps >= 24
    fps = _get(contract, "media", "fps")
    if fps is None or (isinstance(fps, (int, float)) and fps < MIN_FPS):
        reasons.append(f"fps_below_{MIN_FPS}")

    # 入/出 seam >= 350ms
    for key in ("in_seam_ms", "out_seam_ms"):
        v = _get(contract, "semantic", key)
        if v is None or (isinstance(v, (int, float)) and v < MIN_SEAM_MS):
            reasons.append(f"{key}_below_{MIN_SEAM_MS}")

    # spec_profile 必须在白名单
    if _get(contract, "spec_profile") not in VALID_SPEC_PROFILES:
        reasons.append("spec_profile_invalid")

    # produced_by 必填
    if not _get(contract, "produced_by"):
        reasons.append("produced_by_missing")

    # speech/product 必须有 transcript
    kind = _get(contract, "semantic", "kind")
    if kind in TRANSCRIPT_REQUIRED_KINDS and not _get(contract, "semantic", "transcript"):
        reasons.append(f"transcript_required_for_{kind}")

    # role 五值；缺 role 时物化 single（不拒收，但要标注 normalized）
    normalized = dict(contract)
    role = _get(contract, "semantic", "role")
    sem = dict(_get(contract, "semantic") or {})
    if role not in VALID_ROLES:
        if role is not None:
            reasons.append("role_out_of_vocabulary")
        else:
            sem["role"] = "single"  # 物化兜底
            sem["role_inferred"] = True
            normalized["semantic"] = sem

    # license 到期/撤销且 hard_offline
    lic_status = _get(contract, "license", "status")
    if lic_status in ("expired", "revoked"):
        reasons.append(f"license_{lic_status}")

    return Verdict(
        ok=not reasons,
        contract_id=_get(contract, "contract_id") or "",
        reject_reasons=reasons,
        normalized=normalized,
    )
