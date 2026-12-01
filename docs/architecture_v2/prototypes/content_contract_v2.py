"""原型：ContentContract v2 校验器（反向校准用，不是生产代码）。"""

from __future__ import annotations

from dataclasses import dataclass, field

VALID_MAJOR = 2
MIN_FPS = 24
MIN_SEAM_MS = 350
VALID_ROLES = frozenset({"ack", "core", "tail", "repeat", "single"})
VALID_SPEC_PROFILES = frozenset({"bake/h264", "alpha/vp9-yuva", "legacy-v1-30fps"})
TRANSCRIPT_REQUIRED_KINDS = frozenset({"speech", "product"})


@dataclass(frozen=True)
class Verdict:
    ok: bool
    contract_id: str = ""
    reject_reasons: tuple[str, ...] = ()
    normalized: dict[str, object] = field(default_factory=dict)


def _get(data: dict[str, object], *path: str) -> object | None:
    current: object = data
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_v2(
    contract: dict[str, object],
    *,
    actual_sha256: str | None = None,
) -> Verdict:
    """校验 ContentContract v2；拒收条件来自 03_数据库表结构.md §6。"""
    reasons: list[str] = []

    schema_version = _get(contract, "schema_version")
    if not isinstance(schema_version, str) or schema_version.count(".") != 2:
        reasons.append("schema_version_malformed")
    else:
        try:
            major = int(schema_version.split(".")[0])
        except ValueError:
            reasons.append("schema_version_malformed")
        else:
            if major != VALID_MAJOR:
                reasons.append(f"schema_version_major_{major}_no_validator")

    if _get(contract, "compliance", "ai_label_required") is not True:
        reasons.append("ai_label_required_false_or_missing")

    declared_sha = _get(contract, "media", "sha256")
    if not isinstance(declared_sha, str) or not declared_sha:
        reasons.append("media_sha256_missing")
    elif actual_sha256 is not None and declared_sha != actual_sha256:
        reasons.append("media_sha256_mismatch")

    fps = _get(contract, "media", "fps")
    if not _is_number(fps) or fps < MIN_FPS:
        reasons.append(f"fps_below_{MIN_FPS}")

    for key in ("in_seam_ms", "out_seam_ms"):
        value = _get(contract, "semantic", key)
        if not _is_number(value) or value < MIN_SEAM_MS:
            reasons.append(f"{key}_below_{MIN_SEAM_MS}")

    if _get(contract, "spec_profile") not in VALID_SPEC_PROFILES:
        reasons.append("spec_profile_invalid")

    produced_by = _get(contract, "produced_by")
    if not isinstance(produced_by, str) or not produced_by:
        reasons.append("produced_by_missing")

    kind = _get(contract, "semantic", "kind")
    transcript = _get(contract, "semantic", "transcript")
    if kind in TRANSCRIPT_REQUIRED_KINDS and (
        not isinstance(transcript, str) or not transcript
    ):
        reasons.append(f"transcript_required_for_{kind}")

    normalized: dict[str, object] = dict(contract)
    raw_semantic = _get(contract, "semantic")
    semantic: dict[str, object] = dict(raw_semantic) if isinstance(raw_semantic, dict) else {}
    role = _get(contract, "semantic", "role")
    if role not in VALID_ROLES:
        if role is not None:
            reasons.append("role_out_of_vocabulary")
        else:
            semantic["role"] = "single"
            semantic["role_inferred"] = True
    normalized["semantic"] = semantic

    license_status = _get(contract, "license", "status")
    if license_status in ("expired", "revoked"):
        reasons.append(f"license_{license_status}")

    contract_id = _get(contract, "contract_id")
    return Verdict(
        ok=not reasons,
        contract_id=contract_id if isinstance(contract_id, str) else "",
        reject_reasons=tuple(reasons),
        normalized=normalized,
    )
