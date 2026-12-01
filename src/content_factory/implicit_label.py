"""AI 隐式标签的轻量编排层。

三个可独立测试的层：
  1. build_label_payload()  - 纯字段构造（附录 E，7 个元素）
  2. write_implicit_label() - 通过 LabelWriter Port 写入 XMP 容器
  3. verify_label()         - 通过 LabelReader Port 回读 + 共享断言

生产环境将附录 E 的载荷写入真实的 XMP uuid 盒。写入方被固定为
bundle 流水线中最后一个写媒体的步骤（T-13）。缺少 ExifTool
后端会抛出 ProviderUnavailable；绝不伪造。
"""
from __future__ import annotations

from shared_core.provider_ports import (
    LabeledMedia,
    LabelPayload,
    LabelReader,
    LabelWriter,
    MediaArtifact,
    VerifyResult,
)
from shared_core.unified_spec import appendix_e_fields

ISSUER = "liveHub-content-factory"


class LabelError(ValueError):
    pass


def build_label_payload(contract: dict, media_sha256: str,
                        generated_at_ms: int, issuer: str = ISSUER) -> LabelPayload:
    """纯函数。content_digest 是当前的媒体 sha256，因此任何后续的
    字节变更（转码 / MD5 重写 / 元数据剥离）都可被检测到。
    """
    fields = appendix_e_fields()
    if len(fields) != 7:
        raise LabelError("Appendix E must define exactly 7 elements")
    contract_id = str(contract.get("contract_id", ""))
    if not contract_id or not media_sha256:
        raise LabelError("contract_id and media_sha256 are required")
    return LabelPayload(
        Label=1,
        ContentProducer=issuer,
        ProduceID=contract_id,
        ReservedCode1="",
        ContentPropagator=issuer,
        PropagateID=contract_id,
        ReservedCode2="",
        issuer=issuer,
        generated_at_ms=int(generated_at_ms),
        content_digest=media_sha256,
    )


def assert_label_fields(payload: LabelPayload, contract: dict,
                        media_sha256: str) -> None:
    """隐式标签字段契约的共享断言。"""
    d = payload.to_dict()
    for key in appendix_e_fields():
        if key not in d:
            raise LabelError(f"Appendix E field missing: {key}")
    if payload.Label != 1:
        raise LabelError("Label must be 1")
    if payload.content_digest != media_sha256:
        raise LabelError("content_digest != current media sha256: media mutated after labelling")
    if payload.ProduceID != str(contract.get("contract_id", "")):
        raise LabelError("ProduceID does not match contract_id")


def write_implicit_label(media: MediaArtifact, payload: LabelPayload,
                         writer: LabelWriter, out_dir: str) -> LabeledMedia:
    return writer.write(media, payload, out_dir)


def write_xmp(media: MediaArtifact, payload: LabelPayload,
              out_dir: str = "") -> LabeledMedia:
    """将附录 E 的七个元素写入 XMP uuid 盒。

    使用真实的 ExifTool 支持的写入器。要求环境中设置 EXIFTOOL_BIN；
    缺失时写入器会显式失败（ProviderUnavailable），绝不返回伪造的
    "已写入"结果。结果的 `carrier` 为 'xmp'。
    """
    from .providers.real import RealLabelWriter
    return write_implicit_label(media, payload, RealLabelWriter(), out_dir)


def carrier_writer(carrier: str | None = None) -> LabelWriter:
    """选择 LabelWriter。生产载体始终是真实的 XMP 写入器。

    只接受 ``xmp``（或未设置载体）。任何其他载体值都会
    显式失败；不存在替代的生产标签路径。
    """
    from .providers.real import RealLabelWriter

    value = (carrier or "").strip().lower()
    if not value or value == "xmp":
        return RealLabelWriter()
    raise LabelError(f"unsupported label_carrier {carrier!r}; production requires xmp")


def carrier_reader(carrier: str | None = None) -> LabelReader:
    """与 :func:`carrier_writer` 配套的读取器（默认 = 真实 XMP）。"""
    from .providers.real import RealLabelReader

    value = (carrier or "").strip().lower()
    if not value or value == "xmp":
        return RealLabelReader()
    raise LabelError(f"unsupported label_carrier {carrier!r}; production requires xmp")


def production_label_ports() -> tuple[LabelWriter, LabelReader]:
    """生产默认路径使用的真实 XMP 写入器+读取器组合。

    当 EXIFTOOL_BIN 缺失时，两者都会以 ProviderUnavailable 显式失败。
    """
    from .providers.real import RealLabelReader, RealLabelWriter

    return RealLabelWriter(), RealLabelReader()


def verify_label(labeled: LabeledMedia, reader: LabelReader, contract: dict,
                 media_sha256: str) -> VerifyResult:
    try:
        payload = reader.read(labeled)
        assert_label_fields(payload, contract, media_sha256)
    except Exception as exc:
        return VerifyResult(False, f"label verification failed: {exc}")
    return VerifyResult(True)
