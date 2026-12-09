"""ContentContract v2：schema、校验器注册表、v1->v2 导入器。

Contract 是唯一事实来源（P-2）；manifest 和 dispatch_index 是可重建的派生视图。
拒绝是终局性的：缺失/无效的字段绝不会被自动填充（V4，`ai_label_required=false`
不得被洗成 1）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .provider_ports import LabelPayload, MediaArtifact, Script
from .ref_data_registry import ref_versions_json

SCHEMA_VERSION = "2.0.0"
VALIDATORS: dict[str, Callable[[dict], "Validated | Rejected"]] = {}

REQUIRED_TOP = (
    "schema_version", "contract_id", "spec_profile", "media", "semantic",
    "ref_versions_json", "license", "compliance", "produced_by", "produced_at_ms",
)
REQUIRED_MEDIA = ("path", "codec", "width", "height", "fps", "duration_ms", "sha256", "implicit_label")
REQUIRED_MEDIA_AUDIO = ("path", "codec", "duration_ms", "sha256", "implicit_label")
MEDIA_KINDS = frozenset({"video", "audio"})
REQUIRED_SEMANTIC = ("clip_id", "kind", "transcript", "scene", "in_seam_ms", "out_seam_ms",
                     "tone", "expression", "intent", "role", "topic")
ROLE_VALUES = frozenset({"ack", "core", "tail", "repeat", "single"})
# SKU 切片扩展字段：全部可选，旧合同/manifest 不得因缺失而被拒绝。
CLIP_CATEGORIES = frozenset({
    "opening", "introduction", "demonstration", "qa", "interaction",
    "transition", "marketing", "rhythm", "outro", "music", "fallback",
})
COMMON_CATEGORIES = frozenset({
    "opening", "interaction", "transition", "rhythm", "fallback",
})
OPTIONAL_STRING_FIELDS = ("clip_category", "action", "in_pose", "out_pose")
OPTIONAL_BOOL_FIELDS = ("has_variable_info", "interruptible")


@dataclass(frozen=True)
class Validated:
    contract: dict


@dataclass(frozen=True)
class Rejected:
    reason: str


def _missing(d: dict, keys: tuple[str, ...], prefix: str = "") -> str | None:
    for k in keys:
        if k not in d or d[k] in (None, ""):
            return f"missing {prefix}{k}"
    return None


def _validate_optional_semantic(sem: dict) -> str | None:
    """校验 SKU 扩展字段；字段缺失一律合法。"""
    category = sem.get("clip_category")
    if category is not None:
        if not isinstance(category, str) or category not in CLIP_CATEGORIES:
            return "semantic.clip_category invalid"
    for key in OPTIONAL_STRING_FIELDS:
        value = sem.get(key)
        if value is not None and (not isinstance(value, str) or len(value) > 64):
            return f"semantic.{key} must be str<=64"
    for key in OPTIONAL_BOOL_FIELDS:
        value = sem.get(key)
        if value is not None and not isinstance(value, bool):
            return f"semantic.{key} must be bool"
    phrases = sem.get("trigger_phrases")
    if phrases is not None:
        if not isinstance(phrases, list) or len(phrases) > 50:
            return "semantic.trigger_phrases must be list<=50"
        if any(not isinstance(p, str) or len(p) > 128 for p in phrases):
            return "semantic.trigger_phrases item must be str<=128"
    return None


def _validate_v2_impl(c: dict) -> Validated | Rejected:
    if not isinstance(c, dict):
        return Rejected("contract must be an object")
    miss = _missing(c, REQUIRED_TOP)
    if miss:
        return Rejected(miss)

    major = str(c["schema_version"]).split(".")[0]
    if not major.isdigit() or int(major) > 2:
        return Rejected(f"no validator for schema_version={c['schema_version']}")
    if int(major) < 2:
        return Rejected("v1 contract must go through migrate_v1_to_v2 first")

    # V4：绝不用 1 填充假值。
    compliance = c["compliance"]
    if compliance.get("ai_label_required") is not True:
        return Rejected("ai_label_required=false or missing: reject, never patch to 1")
    review = compliance.get("review")
    if not isinstance(review, dict) or review.get("check_result") != "pass":
        return Rejected("compliance.review missing or check_result != pass")
    if review.get("checker") != "offline_gate":
        return Rejected("compliance.review.checker must be offline_gate")

    media = c["media"]
    if not isinstance(media, dict):
        return Rejected("media must be an object")
    media_kind = media.get("kind", "video")
    if not isinstance(media_kind, str) or media_kind not in MEDIA_KINDS:
        return Rejected(f"media.kind invalid: {media_kind}")
    required_media = REQUIRED_MEDIA_AUDIO if media_kind == "audio" else REQUIRED_MEDIA
    miss = _missing(media, required_media, "media.")
    if miss:
        return Rejected(miss)
    duration_ms = media.get("duration_ms")
    if (isinstance(duration_ms, bool)
            or not isinstance(duration_ms, (int, float))
            or int(duration_ms) <= 0):
        return Rejected("media.duration_ms must be > 0")
    digest = media["sha256"]
    if (not isinstance(digest, str) or len(digest) != 64
            or any(ch not in "0123456789abcdefABCDEF" for ch in digest)):
        return Rejected("media.sha256 must be a 64-char hex digest")
    if media_kind == "video" and int(media["fps"]) < 24:
        return Rejected("fps < 24")
    if not isinstance(media.get("implicit_label"), dict) or not media["implicit_label"]:
        return Rejected("media.implicit_label missing")
    for key in ("issuer", "generated_at_ms", "content_digest"):
        if key not in media["implicit_label"]:
            return Rejected(f"media.implicit_label.{key} missing")

    sem = c["semantic"]
    miss = _missing(sem, REQUIRED_SEMANTIC, "semantic.")
    if miss:
        return Rejected(miss)
    if int(sem["in_seam_ms"]) < 350 or int(sem["out_seam_ms"]) < 350:
        return Rejected("seam < 350ms")
    if sem["role"] not in ROLE_VALUES:
        return Rejected(f"semantic.role invalid: {sem['role']}")
    tr = sem["transcript"]
    if not isinstance(tr, dict) or not tr.get("speech") or not tr.get("product"):
        return Rejected("speech/product transcript missing")
    optional_error = _validate_optional_semantic(sem)
    if optional_error:
        return Rejected(optional_error)
    if str(c["spec_profile"]).startswith("legacy-"):
        return Rejected("legacy profile: read-only, no new production")

    lic = c["license"]
    if lic.get("status") in ("expired", "revoked") and lic.get("revoke_policy") == "hard_offline":
        return Rejected("license expired/revoked with hard_offline")
    return Validated(c)


VALIDATORS["2"] = _validate_v2_impl


def validate_v2(contract: dict) -> Validated | Rejected:
    major = "?"
    if isinstance(contract, dict):
        major = str(contract.get("schema_version", "?")).split(".")[0]
    fn = VALIDATORS.get(major)
    if fn is None:
        return Rejected(f"no validator registered for schema_version major={major}")
    return fn(contract)


def migrate_v1_to_v2(v1: dict, taxonomy: dict) -> dict | Rejected:
    """最小可行导入器（D-5）：物料化 intent/role/topic，然后校验。

    完整的兼容性矩阵（旧版分类、双写期）在本轮刻意
    不在范围内。
    """
    if not isinstance(v1, dict):
        return Rejected("v1 contract must be an object")
    key = str(v1.get("response_key", ""))
    prefix = key.split("_", 1)[0] if key else "general"
    items = {i["intent"]: i for i in taxonomy["items"]}
    item = items.get(prefix, items.get("general"))
    if item is None:
        return Rejected("intent_taxonomy has no general fallback")
    sem = dict(v1.get("semantic", {}))
    sem.setdefault("intent", item["intent"])
    sem.setdefault("role", item["role"])
    sem.setdefault("topic", item["topic"])
    sem.setdefault("kind", "speech")
    sem.setdefault("transcript", {"speech": v1.get("text", ""), "product": v1.get("product", "")})
    out = {
        "schema_version": SCHEMA_VERSION,
        "contract_id": f"{v1.get('clip_id', 'unknown')}@{SCHEMA_VERSION}",
        "bundle_version": v1.get("bundle_version", ""),
        "spec_profile": v1.get("spec_profile", "bake"),
        "media": dict(v1.get("media", {})),
        "semantic": sem,
        "ref_versions_json": dict(v1.get("ref_versions", {})),
        "license": dict(v1.get("license", {"status": "active"})),
        "compliance": dict(v1.get("compliance", {})),
        "produced_by": v1.get("produced_by", "legacy"),
        "produced_at_ms": int(v1.get("produced_at_ms", 0)),
        "legacy_v1_json": v1,
    }
    # v1 没有审核标记，也没有隐式标签。旧版导入不能被
    # 悄悄洗白：除非两者都显式存在，否则拒绝。
    # ContractV2 以普通 dict 返回（§2 / §5.2）；校验仍然
    # 作为门禁运行，只有其 Rejected 判定会向外传播。
    verdict = validate_v2(out)
    if isinstance(verdict, Rejected):
        return verdict
    return out


def build_contract_v2(script: Script, media: MediaArtifact, review: dict,
                      payload: LabelPayload, registry: dict, bundle_version: str,
                      produced_at_ms: int, kind: str = "speech",
                      scene: str = "default", license_id: str | None = None) -> dict:
    """从已审计的产物构造 v2 契约。"""
    semantic = {
        "clip_id": script.clip_id,
        "kind": kind,
        "transcript": {"speech": script.text, "product": script.product_id},
        "scene": scene,
        "in_seam_ms": media.seam_ms,
        "out_seam_ms": media.seam_ms,
        "tone": script.tone,
        "expression": script.expression,
        "intent": script.intent,
        "role": script.role,
        "topic": script.topic,
        "response_key": f"{script.intent}_{script.role}",
    }
    extension = {
        "clip_category": script.clip_category,
        "action": script.action,
        "trigger_phrases": list(script.trigger_phrases),
        "has_variable_info": script.has_variable_info,
        "interruptible": script.interruptible,
        "in_pose": script.in_pose,
        "out_pose": script.out_pose,
    }
    semantic.update({k: v for k, v in extension.items() if v not in ("", [], False, None)})
    return {
        "schema_version": SCHEMA_VERSION,
        "contract_id": f"{script.clip_id}@{SCHEMA_VERSION}",
        "bundle_version": bundle_version,
        "spec_profile": media.profile,
        "media": {
            "path": media.path,
            "codec": f"{media.container}/{media.profile}",
            "width": media.width,
            "height": media.height,
            "fps": media.fps,
            "duration_ms": media.duration_ms,
            "sha256": media.sha256,
            "implicit_label": {
                "issuer": payload.issuer,
                "generated_at_ms": payload.generated_at_ms,
                "content_digest": payload.content_digest,
            },
        },
        "semantic": semantic,
        "ref_versions_json": ref_versions_json(registry),
        "license": {
            "license_id": license_id or "self-owned",
            "scope": "personal_non_commercial",
            "status": "active",
            "revoke_policy": "hard_offline",
        },
        "compliance": {
            "ai_label_required": True,
            "lexicon_version": registry["lexicon"]["ref_version"],
            "review": review,
        },
        "produced_by": "rule_matrix",
        "produced_at_ms": int(produced_at_ms),
    }
