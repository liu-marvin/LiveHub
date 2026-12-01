"""原型自测：验证 ContentContract v2 校验器与文档的拒收硬条件对拍。运行：python3 test_content_contract_v2.py"""
import copy
from content_contract_v2 import validate_v2

BASE = {
    "schema_version": "2.0.0",
    "contract_id": "clip_001@2.0.0",
    "spec_profile": "bake/h264",
    "media": {"sha256": "abc123", "fps": 25, "codec": "h264"},
    "semantic": {"kind": "faq", "role": "core", "in_seam_ms": 400, "out_seam_ms": 400},
    "compliance": {"ai_label_required": True},
    "produced_by": "content_factory",
    "license": {"status": "active"},
}

def check(name, mutate, expect_reason, **kw):
    c = copy.deepcopy(BASE)
    mutate(c)
    v = validate_v2(c, **kw)
    ok = (not v.ok) and expect_reason in v.reject_reasons
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: reasons={v.reject_reasons}")
    return ok

results = []
# 基线必须有效
v = validate_v2(copy.deepcopy(BASE), actual_sha256="abc123")
r0 = v.ok and v.normalized["semantic"]["role"] == "core"
print(f"  [{'PASS' if r0 else 'FAIL'}] 基线有效: ok={v.ok} role={v.normalized['semantic'].get('role')}")
results.append(r0)

# 文档拒收硬条件逐条对拍
results.append(check("ai_label_required=false 拒收", lambda c: c["compliance"].update(ai_label_required=False), "ai_label_required_false_or_missing"))
results.append(check("ai_label_required 缺失拒收(不补1)", lambda c: c["compliance"].clear(), "ai_label_required_false_or_missing"))
results.append(check("sha256 与实文件不符拒收", lambda c: None, "media_sha256_mismatch", actual_sha256="different"))
results.append(check("sha256 缺失拒收", lambda c: c["media"].pop("sha256"), "media_sha256_missing"))
results.append(check("fps<24 拒收", lambda c: c["media"].update(fps=23), "fps_below_24"))
results.append(check("in_seam<350 拒收", lambda c: c["semantic"].update(in_seam_ms=200), "in_seam_ms_below_350"))
results.append(check("speech 缺 transcript 拒收", lambda c: c["semantic"].update(kind="speech"), "transcript_required_for_speech"))
results.append(check("缺 produced_by 拒收", lambda c: c.pop("produced_by"), "produced_by_missing"))
results.append(check("schema_version MAJOR>2 无 validator 拒收", lambda c: c.update(schema_version="3.0.0"), "schema_version_major_3_no_validator"))
results.append(check("license revoked 拒收", lambda c: c["license"].update(status="revoked"), "license_revoked"))
results.append(check("spec_profile 非法拒收", lambda c: c.update(spec_profile="bogus"), "spec_profile_invalid"))

# 缺 role 应物化 single 而非拒收
c = copy.deepcopy(BASE); c["semantic"].pop("role")
v = validate_v2(c, actual_sha256="abc123")
r11 = v.ok and v.normalized["semantic"]["role"] == "single" and v.normalized["semantic"].get("role_inferred") is True
print(f"  [{'PASS' if r11 else 'FAIL'}] 缺 role 物化 single+告警: role={v.normalized['semantic'].get('role')} inferred={v.normalized['semantic'].get('role_inferred')}")
results.append(r11)

passed = sum(results)
print(f"\n===== 反向校准结果：{passed}/{len(results)} PASS =====")
if passed != len(results):
    raise SystemExit(1)
print("原型校验器与文档的 11 条拒收硬条件 + 缺 role 物化规则全部对拍一致。")
