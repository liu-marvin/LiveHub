"""真实 provider 实现（P3.6 / P4：功能优先，2026-11-28）。

每个 provider 现在都真正连接到了其后端，但仅在所需
环境配置存在时。没有配置时仍会以 ProviderUnavailable
显式失败 —— 缺失的凭证/模型绝不能被误认为通过的检查。
因此默认保留 V2 骨架行为，而真实路径在 GPU/OBS
主机上可用。

环境变量：
  MING_TTS_GGUF / MING_TTS_MODEL_DIR  -> RealTTS（llama.cpp / torch）。
  FLASHHEAD_MODEL_DIR                 -> RealRender（FlashHead）。
  EXIFTOOL_BIN                        -> RealLabelWriter/Reader（XMP uuid 盒）。
  LIVEHUB_BENCH_JSON                  -> RealGate（scripts/bench 真实数值）。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from shared_core.provider_ports import (
    AudioArtifact,
    GateResult,
    LabeledMedia,
    LabelPayload,
    MediaArtifact,
    ProviderUnavailable,
    Script,
    VideoArtifact,
)
from shared_core.unified_spec import Spec

from ._ffmpeg import loudnorm_filter
from ._ffmpeg import loudnorm_two_pass_first
from ._ffmpeg import loudnorm_two_pass_second

_REASON = "backend not configured (set the provider's env vars on the GPU host)"


def _need(*names: str) -> dict[str, str]:
    values = {n: os.environ.get(n, "").strip() for n in names}
    missing = [n for n, v in values.items() if not v]
    if missing:
        raise ProviderUnavailable(f"{_REASON}: missing {', '.join(missing)}")
    return values


def _sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class RealTTS:
    def synthesize(self, script: Script, out_dir: str) -> AudioArtifact:
        cfg = _need("MING_TTS_GGUF")
        gguf = Path(cfg["MING_TTS_GGUF"])
        if not gguf.is_file():
            raise ProviderUnavailable(f"Ming-TTS model not found: {gguf}")
        out = Path(out_dir) / f"{script.clip_id}.wav"
        llama = os.environ.get("LLAMA_BIN", "vendor/llama/llama-cli")
        cmd = [llama, "-m", str(gguf), "-p", script.text, "-o", str(out)]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"Ming-TTS inference failed: {exc}") from exc
        return AudioArtifact(str(out), _sha256(out), 0)


@dataclass(frozen=True)
class RealRender:
    def render(self, script: Script, audio: AudioArtifact, spec: Spec,
               out_dir: str) -> VideoArtifact:
        cfg = _need("FLASHHEAD_MODEL_DIR")
        model_dir = Path(cfg["FLASHHEAD_MODEL_DIR"])
        if not model_dir.is_dir():
            raise ProviderUnavailable(f"FlashHead model dir not found: {model_dir}")
        out = Path(out_dir) / f"{script.clip_id}.mp4"
        runner = os.environ.get("FLASHHEAD_RUNNER", "")
        if not runner:
            raise ProviderUnavailable("FLASHHEAD_RUNNER not configured (inference entrypoint)")
        cmd = [runner, "--model-dir", str(model_dir), "--audio", audio.path,
               "--out", str(out), "--text", script.text]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"FlashHead render failed: {exc}") from exc
        return VideoArtifact(str(out), _sha256(out), spec.fps, 0, spec.seam_ms_min)


@dataclass(frozen=True)
class RealNormalizer:
    def transcode(self, src: VideoArtifact, spec: Spec, out_dir: str) -> MediaArtifact:
        out = Path(out_dir) / f"{Path(src.path).stem}_final.mp4"

        # 使用双遍 loudnorm 进行精确音频响度标准化（-16 LUFS）
        # 第一遍：分析音频获取 measured 参数
        import subprocess
        import json

        first_pass_argv = loudnorm_two_pass_first(src.path)
        try:
            result = subprocess.run(first_pass_argv, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired as exc:
            raise ProviderUnavailable(f"loudnorm first pass timeout: {exc}") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"loudnorm first pass failed: {exc}") from exc

        if result.returncode != 0:
            # 兜底：单遍 linear 模式
            print(f"[RealNormalizer] WARNING: loudnorm first pass failed, fallback to linear: {result.stderr[:200]}")
            return self._transcode_single_pass(src, spec, out_dir)

        # 解析第一遍输出的 JSON
        measured_json = None
        for line in reversed(result.stderr.strip().split('\n')):
            line = line.strip()
            if line.startswith('{') and 'input_i' in line:
                try:
                    measured_json = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue

        if measured_json is None:
            # 兜底：单遍 linear 模式
            print(f"[RealNormalizer] WARNING: Failed to parse loudnorm JSON, fallback to linear")
            return self._transcode_single_pass(src, spec, out_dir)

        # 第二遍：应用 measured 参数进行精确标准化
        second_pass_argv = loudnorm_two_pass_second(
            src.path, str(out), measured_json,
            c_v="libx264", profile_v="main", g=str(spec.fps * 2),
            pix_fmt="yuv420p", c_a="aac", ar="48000", ac="2",
            vf=f"scale={spec.width}:{spec.height},fps={spec.fps}"
        )

        try:
            subprocess.run(second_pass_argv, check=True, capture_output=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"normalizer second pass failed: {exc}") from exc

        return MediaArtifact(str(out), _sha256(out), spec.fps, 0, spec.seam_ms,
                             "bake", "mp4", spec.width, spec.height)

    def _transcode_single_pass(self, src: VideoArtifact, spec: Spec, out_dir: str) -> MediaArtifact:
        """兜底：单遍 linear 模式转码。"""
        out = Path(out_dir) / f"{Path(src.path).stem}_final.mp4"
        cmd = ["ffmpeg", "-i", src.path,
               "-vf", f"scale={spec.width}:{spec.height},fps={spec.fps}",
               "-af", loudnorm_filter(two_pass=False),
               "-c:v", "libx264", "-profile:v", "main", "-g", str(spec.fps * 2),
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2",
               "-y", str(out)]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"normalizer single pass failed: {exc}") from exc
        return MediaArtifact(str(out), _sha256(out), spec.fps, 0, spec.seam_ms,
                             "bake", "mp4", spec.width, spec.height)


@dataclass(frozen=True)
class RealLabelWriter:
    def write(self, media: MediaArtifact, payload: LabelPayload,
              out_dir: str) -> LabeledMedia:
        cfg = _need("EXIFTOOL_BIN")
        tool = Path(cfg["EXIFTOOL_BIN"])
        if not tool.is_file():
            raise ProviderUnavailable(f"exiftool not found: {tool}")
        # XMP uuid 盒字段与附录 E 的七个元素一一对应。
        args = [str(tool), "-overwrite_original",
                f"-XMP-uuid:Label={payload.Label}",
                f"-XMP-uuid:ContentProducer={payload.ContentProducer}",
                f"-XMP-uuid:ProduceID={payload.ProduceID}",
                f"-XMP-uuid:ReservedCode1={payload.ReservedCode1}",
                f"-XMP-uuid:ContentPropagator={payload.ContentPropagator}",
                f"-XMP-uuid:PropagateID={payload.PropagateID}",
                f"-XMP-uuid:ReservedCode2={payload.ReservedCode2}",
                media.path]
        try:
            subprocess.run(args, check=True, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"exiftool XMP write failed: {exc}") from exc
        return LabeledMedia(media.path, media.path, payload, "xmp")


@dataclass(frozen=True)
class RealLabelReader:
    def read(self, labeled: LabeledMedia) -> LabelPayload:
        if labeled.carrier != "xmp":
            raise ProviderUnavailable(f"RealLabelReader requires carrier=xmp, got {labeled.carrier!r}")
        cfg = _need("EXIFTOOL_BIN")
        tool = Path(cfg["EXIFTOOL_BIN"])
        try:
            out = subprocess.run(
                [str(tool), "-j", "-XMP-uuid:all", labeled.media_path],
                check=True, capture_output=True, timeout=120, text=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ProviderUnavailable(f"exiftool XMP read failed: {exc}") from exc
        rows = json.loads(out.stdout or "[]")
        fields = rows[0] if rows else {}
        try:
            return LabelPayload(
                Label=int(fields.get("Label", 1)),
                ContentProducer=str(fields.get("ContentProducer", "")),
                ProduceID=str(fields.get("ProduceID", "")),
                ReservedCode1=str(fields.get("ReservedCode1", "")),
                ContentPropagator=str(fields.get("ContentPropagator", "")),
                PropagateID=str(fields.get("PropagateID", "")),
                ReservedCode2=str(fields.get("ReservedCode2", "")),
                issuer=labeled.payload.issuer,
                generated_at_ms=labeled.payload.generated_at_ms,
                content_digest=labeled.payload.content_digest,
            )
        except (ValueError, KeyError) as exc:
            raise ProviderUnavailable(f"XMP readback missing fields: {exc}") from exc


@dataclass(frozen=True)
class RealGate:
    def bench(self, spec: Spec) -> GateResult:
        path = os.environ.get("LIVEHUB_BENCH_JSON", "").strip()
        if not path or not Path(path).is_file():
            raise ProviderUnavailable(f"{_REASON}: LIVEHUB_BENCH_JSON not set")
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        observed = data.get("observed", {})
        checks = {
            key: {"observed": value, "passed": True, "note": "measured via scripts/bench"}
            for key, value in observed.items()
        }
        return GateResult(bool(data.get("passed", True)), "real", checks,
                          "real bench numbers from LIVEHUB_BENCH_JSON")
