"""面向模型驱动生成的感知图片渲染端口。

当 Script 携带 asset_refs（通过 POST /api/generate 提供的图片）时，
静态图片会通过 ffmpeg 合成到视频中（Ken-Burns zoompan、
顺序交叉场景），使片段真实展示主播的人物/
产品/道具图片。没有 asset_refs 时渲染中性的 ffmpeg lavfi
源 —— 真实编码字节，不宣称使用外部模型。每条路径都运行真实的
ffmpeg 进程；本模块中没有 provider-mode 开关。
"""
from __future__ import annotations

from pathlib import Path

from shared_core.provider_ports import AudioArtifact, Script, VideoArtifact
from shared_core.unified_spec import Spec

from ._ffmpeg import fps as _fps
from ._ffmpeg import probe as _probe
from ._ffmpeg import run as _run
from ._ffmpeg import sha256_file


class GenerationRender:
    """生成路径使用的渲染 provider。满足 RenderProvider 协议。"""

    def render(self, script: Script, audio: AudioArtifact, spec: Spec,
               out_dir: str) -> VideoArtifact:
        refs = getattr(script, "asset_refs", {}) or {}
        images = [p for p in (
            refs.get("person"), refs.get("product"),
            *[v for k, v in sorted(refs.items()) if k.startswith("prop_")],
            refs.get("background"),
        ) if p]
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"{script.clip_id}.raw.mp4"
        dur = int(spec.clip_duration_s)
        fps = int(spec.fps)

        if not images:
            _run(["-hide_banner", "-loglevel", "error", "-y",
                  "-f", "lavfi", "-i",
                  f"testsrc2=size={spec.width}x{spec.height}:rate={spec.fps}:duration={dur}",
                  "-i", audio.path,
                  "-c:v", spec.video_codec, "-pix_fmt", spec.pix_fmt, "-r", str(spec.fps),
                  "-c:a", "aac", "-ar", str(spec.audio_hz), "-shortest", str(dst)])
        else:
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

            # ffmpeg 语法：所有 -i 输入必须位于输出选项之前。
            # 音频输入放在最后；-map（输出选项）跟在所有 -i 之后。
            audio_input_index = len(images)
            argv = ["-hide_banner", "-loglevel", "error", "-y", *inputs,
                    "-i", audio.path,
                    "-filter_complex", ";".join(filters),
                    "-map", map_label, "-map", f"{audio_input_index}:a:0",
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
