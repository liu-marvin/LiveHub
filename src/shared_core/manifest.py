"""Manifest：ContentContract v2 的派生视图（P-2）。可随时重建。"""
from __future__ import annotations

from typing import Any

from .content_contract import Rejected, validate_v2


class ManifestError(ValueError):
    pass


def build_manifest(contracts: list[dict], reviews: dict[str, dict],
                   label_marks: dict[str, dict], bundle_version: str,
                   provider_mode: str = "real", label_carrier: str = "xmp",
                   env: str | None = None) -> dict[str, Any]:
    """每个切片都必须带有通过的审核和隐式标签标记。

    ``env`` 是构建时的真实运行环境；调用方可以传入
    显式值（测试），否则从 LIVEHUB_ENV 解析。
    """
    if env is None:
        from .policy_config import runtime_env

        env = runtime_env()
    items: list[dict] = []
    for c in contracts:
        v = validate_v2(c)
        if isinstance(v, Rejected):
            raise ManifestError(f"contract rejected: {v.reason}")
        clip_id = c["semantic"]["clip_id"]
        review = reviews.get(clip_id)
        if not review or review.get("check_result") != "pass":
            raise ManifestError(f"clip {clip_id} has no passing review mark")
        mark = label_marks.get(clip_id)
        if not mark or not mark.get("present"):
            raise ManifestError(f"clip {clip_id} has no implicit-label mark")
        c["compliance"]["review"] = review
        items.append({
            "clip_id": clip_id,
            "contract_id": c["contract_id"],
            "media": c["media"]["path"],
            "media_sha256": c["media"]["sha256"],
            "media_kind": str(c["media"].get("kind") or "video"),
            "duration_ms": int(c["media"].get("duration_ms") or 0),
            "clip_type": str(c["semantic"].get("clip_type") or c.get("clip_type") or "main"),
            "clip_phase": str(
                c["semantic"].get("clip_phase")
                or c["semantic"].get("clip_category")
                or "main"
            ),
            "spec_profile": c["spec_profile"],
            "product_id": str(c["semantic"]["transcript"].get("product") or ""),
            "semantic": {
                "intent": c["semantic"]["intent"],
                "role": c["semantic"]["role"],
                "topic": c["semantic"]["topic"],
                "kind": c["semantic"]["kind"],
                "clip_category": c["semantic"].get("clip_category", ""),
                "action": c["semantic"].get("action", ""),
                "trigger_phrases": list(c["semantic"].get("trigger_phrases") or []),
                "has_variable_info": bool(c["semantic"].get("has_variable_info", False)),
                "interruptible": bool(c["semantic"].get("interruptible", False)),
                "in_pose": c["semantic"].get("in_pose", ""),
                "out_pose": c["semantic"].get("out_pose", ""),
            },
            "response_key": c["semantic"].get("response_key", ""),
            "compliance_review": review,
            "implicit_label_present": True,
            "ai_label_required": True,
        })
    return {
        "schema_version": "2.0.0",
        "bundle_version": bundle_version,
        "provider_mode": provider_mode,
        "label_carrier": label_carrier,
        "env": env,
        "clip_count": len(items),
        "clips": items,
    }
