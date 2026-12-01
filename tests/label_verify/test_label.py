"""标识举证：T-13 流水线顺序、附录 E 七要素读回一致、篡改/失配/拒收。

生产路径只有真实 XMP 写标（ExifTool）；缺后端时显式 skip，不伪称通过。
纯契约断言（字段构造 / validate_v2 / 非 xmp carrier 拒收）无需后端，始终运行。
真机子项用 real_verify 标记并 skip，详见 tests/REAL_VERIFY.md。
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from content_factory import bundle_builder
from content_factory.implicit_label import (
    ISSUER,
    LabelError,
    assert_label_fields,
    build_label_payload,
    carrier_reader,
    carrier_writer,
    verify_label,
)
from shared_core.content_contract import Rejected, validate_v2
from shared_core.provider_ports import MediaArtifact
from shared_core.unified_spec import appendix_e_fields
from tests.real_deps import require_real_backends

HEX = "a" * 64  # 合法 64 位 hex（D-23：sha256 真校验字符）


def _media(tmp_path: Path, name: str = "clip01") -> MediaArtifact:
    p = tmp_path / f"{name}.mp4"
    p.write_bytes(b"deterministic-media-bytes-for-labelling")
    media = MediaArtifact(
        path=str(p), sha256=HEX, fps=25, duration_ms=8000,
        seam_ms=350, profile="bake", container="mp4", width=320, height=180,
    )
    return media


# ---------------------------------------------------------------------------
# 组 3：T-13 顺序护栏（label 是最后一个写媒体步骤）
# ---------------------------------------------------------------------------

def test_t13_pipeline_order_label_is_last_write(monkeypatch):
    """assert_pipeline_order() 通过；label 之后无 write_media；护栏对违规顺序抛错。"""
    assert bundle_builder.assert_pipeline_order() is None

    names = [n for n, _ in bundle_builder.PIPELINE_STEPS]
    kinds = [k for _, k in bundle_builder.PIPELINE_STEPS]
    label_idx = names.index("label")
    assert kinds[label_idx] == "write_media"
    assert all(k in ("read_only", "fs_pointer") for k in kinds[label_idx + 1:]), kinds
    assert "transcode" not in bundle_builder.POST_LABEL_READONLY_CALLS
    assert "label" in names and names[-1] == "activate"

    tampered = bundle_builder.PIPELINE_STEPS + (("transcode_again", "write_media"),)
    monkeypatch.setattr(bundle_builder, "PIPELINE_STEPS", tampered)
    with pytest.raises(AssertionError):
        bundle_builder.assert_pipeline_order()


def test_production_carrier_is_real_xmp_only():
    """生产 writer/reader 只有真实 XMP；其他 carrier 一律 fail-loud。"""
    assert carrier_writer().__class__.__name__ == "RealLabelWriter"
    assert carrier_writer("xmp").__class__.__name__ == "RealLabelWriter"
    assert carrier_reader().__class__.__name__ == "RealLabelReader"
    for carrier in ("sidecar", "dry_run", "anything"):
        with pytest.raises(LabelError, match="production requires xmp"):
            carrier_writer(carrier)
        with pytest.raises(LabelError, match="production requires xmp"):
            carrier_reader(carrier)


def test_appendix_e_payload_contract(tmp_path):
    """附录 E 七要素齐、Label=1、ProduceID 对齐 contract_id。"""
    media = _media(tmp_path)
    contract = {"contract_id": "clip01@2.0.0"}
    payload = build_label_payload(contract, media.sha256, 1_700_000_000_000)

    fields = appendix_e_fields()
    assert len(fields) == 7, fields
    assert set(payload.appendix_e()) == set(fields), payload.appendix_e()
    assert payload.Label == 1
    assert payload.ProduceID == contract["contract_id"]
    assert payload.PropagateID == contract["contract_id"]
    assert payload.ContentProducer == ISSUER == payload.ContentPropagator
    assert payload.content_digest == media.sha256
    assert_label_fields(payload, contract, media.sha256)


def test_label_field_tampering_rejected(tmp_path):
    """Label=0 / digest 失配 / 缺字段：共享校验一律拒收。"""
    media = _media(tmp_path)
    contract = {"contract_id": "clip01@2.0.0"}
    payload = build_label_payload(contract, media.sha256, 1_700_000_000_000)

    bad = replace(payload, Label=0)
    with pytest.raises(LabelError):
        assert_label_fields(bad, contract, media.sha256)

    mutated = "b" * 64
    with pytest.raises(LabelError, match="content_digest"):
        assert_label_fields(payload, contract, mutated)

    for key in appendix_e_fields():
        assert key in payload.to_dict()


def test_digest_mismatch_after_media_mutation_rejected():
    """打标后媒体字节被改：content_digest 与当前 sha256 失配被拒。"""
    contract = {"contract_id": "clip01@2.0.0"}
    payload = build_label_payload(contract, HEX, 1_700_000_000_000)
    current = "c" * 64
    assert current != payload.content_digest
    with pytest.raises(LabelError, match="content_digest"):
        assert_label_fields(payload, contract, current)


def test_verify_label_with_reader_rejection(tmp_path):
    """Reader 抛错 / 字段不符：verify_label 返回 ok=False，不伪装通过。"""
    media = _media(tmp_path)
    contract = {"contract_id": "clip01@2.0.0"}
    payload = build_label_payload(contract, HEX, 1_700_000_000_000)

    class _BadReader:
        def read(self, labeled):
            raise RuntimeError("XMP read failed")

    from shared_core.provider_ports import LabeledMedia
    x = LabeledMedia(media.path, media.path, payload, "xmp")
    assert not verify_label(x, _BadReader(), contract, HEX).ok


def test_real_xmp_write_readback(tmp_path):
    """真实 ExifTool XMP 写入+读回；缺后端显式 skip。"""
    require_real_backends()
    from content_factory.implicit_label import write_implicit_label

    media = _media(tmp_path)
    contract = {"contract_id": "clip01@2.0.0"}
    payload = build_label_payload(contract, media.sha256, 1_700_000_000_000)
    labeled = write_implicit_label(media, payload, carrier_writer(), str(tmp_path))
    assert labeled.carrier == "xmp"
    vr = verify_label(labeled, carrier_reader(), contract, media.sha256)
    assert vr.ok, vr.reason


# ---------------------------------------------------------------------------
# V4 补充：validate_v2 对非法 sha256 拒收（D-23），合法 hex 通过
# ---------------------------------------------------------------------------

def _valid_contract() -> dict:
    return {
        "schema_version": "2.0.0",
        "contract_id": "clip01@2.0.0",
        "spec_profile": "bake",
        "media": {
            "path": "clips/clip01.mp4", "codec": "mp4/bake",
            "width": 320, "height": 180, "fps": 25, "duration_ms": 8000,
            "sha256": HEX,
            "implicit_label": {"issuer": ISSUER, "generated_at_ms": 1, "content_digest": HEX},
        },
        "semantic": {
            "clip_id": "clip01", "kind": "speech",
            "transcript": {"speech": "hello", "product": "p001"},
            "scene": "default", "in_seam_ms": 350, "out_seam_ms": 350,
            "tone": "neutral", "expression": "plain", "intent": "general",
            "role": "core", "topic": "通用",
        },
        "ref_versions_json": {},
        "license": {"status": "active", "revoke_policy": "hard_offline"},
        "compliance": {"ai_label_required": True,
                       "review": {"check_result": "pass", "checker": "offline_gate"}},
        "produced_by": "rule_matrix", "produced_at_ms": 1,
    }


def test_validate_v2_rejects_nonhex_sha256():
    good = validate_v2(_valid_contract())
    assert not isinstance(good, Rejected), good
    for bad_digest in ("z" * 64, "a" * 63, "中文" * 16, ""):
        c = _valid_contract()
        c["media"]["sha256"] = bad_digest
        v = validate_v2(c)
        assert isinstance(v, Rejected), (bad_digest, v)
        assert "hex" in v.reason or "missing" in v.reason, v.reason


# ---------------------------------------------------------------------------
# 真机子项：显式 skip（不伪装通过）
# ---------------------------------------------------------------------------

@pytest.mark.real_verify
def test_real_verify_label_readback_after_transcode():
    pytest.skip("需真机 GPU/torch、ExifTool 写标与真转码后读回；本轮不伪称通过")


@pytest.mark.real_verify
def test_real_verify_no_gpu_torch():
    pytest.skip("无 GPU/torch，720 真规与吞吐真值不可举证；V14 本轮不承诺")
