"""Image-aware render port for model-driven generation.

Wraps the existing DryRunRender. When a Script carries asset_refs (images
supplied via POST /api/generate), the still images are composited into the
video with ffmpeg (Ken-Burns zoompan, sequential cross scenes) so the clip
actually shows the operator's person/product/prop images. With no asset_refs
it delegates byte-for-byte to the legacy DryRunRender path, so the V2 rule
matrix is completely unaffected.
"""
from __future__ import annotations

from pathlib import Path

from shared_core.provider_ports import AudioArtifact, Script, VideoArtifact
from shared_core.unified_spec import Spec

from .dry_run import DryRunRender, _fps, _probe, _run, sha256_file


class GenerationRender(DryRunRender):
    def render(self, script: Script, audio: AudioArtifact, spec: Spec,
               out_dir: str) -> VideoArtifact:
        refs = getattr(script, "asset_refs", {}) or {}
        images = [p for p in (
            refs.get("person"), refs.get("product"),
            *[v for k, v in sorted(refs.items()) if k.startswith("prop_")],
            refs.get("background"),
        ) if p]
        if not images:
            return super().render(script, audio, spec, out_dir)

        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"{script.clip_id}.raw.mp4"
        dur = int(spec.clip_duration_s)
        fps = int(spec.fps)
        images = images[:4]
        seg = max(1.0, dur / len(images))

        inputs: list[str] = []
        filters: list[str] = []
        labels: list[str] = []
        for idx, img in enumerate(images):
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{seg:.3f}", "-i", img]
            filters.append(
                f"[{idx}:v]scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase,"
                f"crop={spec.width}:{spec.height},"
                f"zoompan=z='min(zoom+0.0012,1.18)':d=1:s={spec.width}x{spec.height}:fps={fps},"
                f"trim=duration={seg:.3f},setpts=PTS-STARTPTS[v{idx}]"
            )
            labels.append(f"[v{idx}]")
        if len(labels) == 1:
            map_label = labels[0]
        else:
            filters.append("".join(labels) + f"concat=n={len(labels)}:v=1:a=0[vcat]")
            map_label = "[vcat]"

        argv = ["-hide_banner", "-loglevel", "error", "-y", *inputs,
                "-filter_complex", ";".join(filters),
                "-map", map_label, "-i", audio.path,
                "-c:v", spec.video_codec, "-pix_fmt", spec.pix_fmt, "-r", str(fps),
                "-c:a", "aac", "-ar", str(spec.audio_hz), "-shortest", str(dst)]
        _run(argv)
        info = _probe(dst)
        st = info["streams"][0]
        return VideoArtifact(
            str(dst), sha256_file(dst), _fps(st.get("r_frame_rate", "25/1")),
            int(round(float(info["format"]["duration"]) * 1000)),
            spec.seam_ms_min,
        )
