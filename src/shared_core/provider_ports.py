"""Provider 端口与共享值对象（纯类型，零 IO）。

六个 Port 是确定性契约逻辑与不可控物理 IO
（GPU/TTS/ExifTool/verification CLI）之间唯一的接缝。真实
实现满足这些 Protocol；缺失的后端会抛出
ProviderUnavailable，且绝不改动编排代码。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

from .unified_spec import Spec


@dataclass(frozen=True)
class Script:
    """一条经规则展开的脚本。零生成模型内容（U-5）。"""
    clip_id: str
    text: str
    template_id: str
    tone: str
    expression: str
    intent: str
    role: str
    topic: str
    product_id: str
    product_numbers: tuple[int, ...]
    slot_values: dict[str, str] = field(default_factory=dict)
    variant_id: str = "v_plain"
    ref_versions: dict[str, str] = field(default_factory=dict)
    out_dir: str = ""
    # 用于模型驱动生成的可选视觉素材引用。键为
    # 语义角色（person / product / prop / background），值为本地
    # 文件路径。旧版规则展开矩阵中为空。提供默认值以便所有
    # 现有的 Script(...) 关键字构造保持源码兼容。
    asset_refs: dict[str, str] = field(default_factory=dict)
    generation_mode: str = "rule_matrix"
    # SKU 切片扩展：全部可选，旧 Script 构造保持兼容。
    clip_category: str = ""
    action: str = ""
    trigger_phrases: tuple[str, ...] = ()
    has_variable_info: bool = False
    interruptible: bool = False
    in_pose: str = ""
    out_pose: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["product_numbers"] = list(self.product_numbers)
        d["trigger_phrases"] = list(self.trigger_phrases)
        return d


@dataclass(frozen=True)
class AudioArtifact:
    path: str
    sha256: str
    duration_ms: int


@dataclass(frozen=True)
class VideoArtifact:
    path: str
    sha256: str
    fps: int
    duration_ms: int
    seam_ms: int


@dataclass(frozen=True)
class MediaArtifact:
    path: str
    sha256: str
    fps: int
    duration_ms: int
    seam_ms: int
    profile: str
    container: str
    width: int
    height: int


@dataclass(frozen=True)
class LabelPayload:
    """GB 45438-2025 附录 E 的七要素 + implicit_label 字段。"""
    Label: int
    ContentProducer: str
    ProduceID: str
    ReservedCode1: str
    ContentPropagator: str
    PropagateID: str
    ReservedCode2: str
    issuer: str
    generated_at_ms: int
    content_digest: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "LabelPayload":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__})

    def appendix_e(self) -> dict[str, Any]:
        d = self.to_dict()
        return {k: d[k] for k in (
            "Label", "ContentProducer", "ProduceID", "ReservedCode1",
            "ContentPropagator", "PropagateID", "ReservedCode2",
        )}


@dataclass(frozen=True)
class LabeledMedia:
    media_path: str
    label_path: str
    payload: LabelPayload
    carrier: str = "xmp"


@dataclass(frozen=True)
class GateResult:
    passed: bool
    mode: str
    checks: dict[str, Any]
    reason: str = ""


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    reason: str = ""


class ProviderUnavailable(RuntimeError):
    """本轮未装配真实 provider；绝不可视作通过。"""


@runtime_checkable
class TTSProvider(Protocol):
    def synthesize(self, script: Script, out_dir: str) -> AudioArtifact: ...


@runtime_checkable
class RenderProvider(Protocol):
    def render(self, script: Script, audio: AudioArtifact, spec: Spec, out_dir: str) -> VideoArtifact: ...


@runtime_checkable
class MediaNormalizer(Protocol):
    def transcode(self, src: VideoArtifact, spec: Spec, out_dir: str) -> MediaArtifact: ...


@runtime_checkable
class LabelWriter(Protocol):
    def write(self, media: MediaArtifact, payload: LabelPayload, out_dir: str) -> LabeledMedia: ...


@runtime_checkable
class LabelReader(Protocol):
    def read(self, labeled: LabeledMedia) -> LabelPayload: ...


@runtime_checkable
class ComputeGate(Protocol):
    def bench(self, spec: Spec) -> GateResult: ...


@dataclass(frozen=True)
class Ports:
    tts: TTSProvider
    render: RenderProvider
    normalizer: MediaNormalizer
    label_writer: LabelWriter
    label_reader: LabelReader
    gate: ComputeGate
    mode: str = "real"
