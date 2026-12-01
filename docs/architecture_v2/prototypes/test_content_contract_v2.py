"""ContentContract v2 校验器反向校准测试。运行：python3 -m unittest discover -s docs/architecture_v2/prototypes -v"""

from __future__ import annotations

import copy
import unittest

from content_contract_v2 import validate_v2

BASE: dict[str, object] = {
    "schema_version": "2.0.0",
    "contract_id": "clip_001@2.0.0",
    "spec_profile": "bake/h264",
    "media": {"sha256": "a" * 64, "fps": 25, "codec": "h264"},
    "semantic": {"kind": "faq", "role": "core", "in_seam_ms": 400, "out_seam_ms": 400},
    "compliance": {"ai_label_required": True},
    "produced_by": "content_factory",
    "license": {"status": "active"},
}


class ContentContractV2Test(unittest.TestCase):
    def test_baseline_valid(self) -> None:
        verdict = validate_v2(copy.deepcopy(BASE), actual_sha256="a" * 64)
        self.assertTrue(verdict.ok, verdict.reject_reasons)
        self.assertEqual(verdict.normalized["semantic"]["role"], "core")

    def test_reject_conditions(self) -> None:
        cases: list[tuple[str, object, str, dict[str, object]]] = [
            (
                "ai_label_false",
                lambda c: c["compliance"].update(ai_label_required=False),
                "ai_label_required_false_or_missing",
                {},
            ),
            ("ai_label_missing", lambda c: c["compliance"].clear(), "ai_label_required_false_or_missing", {}),
            ("sha_mismatch", lambda c: None, "media_sha256_mismatch", {"actual_sha256": "b" * 64}),
            ("sha_missing", lambda c: c["media"].pop("sha256"), "media_sha256_missing", {}),
            ("fps_below_24", lambda c: c["media"].update(fps=23), "fps_below_24", {}),
            ("seam_below_350", lambda c: c["semantic"].update(in_seam_ms=200), "in_seam_ms_below_350", {}),
            ("transcript_missing", lambda c: c["semantic"].update(kind="speech"), "transcript_required_for_speech", {}),
            ("produced_by_missing", lambda c: c.pop("produced_by"), "produced_by_missing", {}),
            (
                "major_no_validator",
                lambda c: c.update(schema_version="3.0.0"),
                "schema_version_major_3_no_validator",
                {},
            ),
            ("license_revoked", lambda c: c["license"].update(status="revoked"), "license_revoked", {}),
            ("spec_profile_invalid", lambda c: c.update(spec_profile="bogus"), "spec_profile_invalid", {}),
        ]
        for name, mutate, expected, kwargs in cases:
            with self.subTest(name=name):
                contract = copy.deepcopy(BASE)
                mutate(contract)
                verdict = validate_v2(contract, **kwargs)
                self.assertFalse(verdict.ok, name)
                self.assertIn(expected, verdict.reject_reasons)

    def test_missing_role_materializes_single(self) -> None:
        contract = copy.deepcopy(BASE)
        contract["semantic"].pop("role")
        verdict = validate_v2(contract, actual_sha256="a" * 64)
        self.assertTrue(verdict.ok, verdict.reject_reasons)
        self.assertEqual(verdict.normalized["semantic"]["role"], "single")
        self.assertIs(verdict.normalized["semantic"]["role_inferred"], True)


if __name__ == "__main__":
    unittest.main()
