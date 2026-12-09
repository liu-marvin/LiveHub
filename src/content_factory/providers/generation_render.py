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
from ._ffmpeg import loudnorm_filter, loudnorm_two_pass_first, loudnorm_two_pass_second, sha256_file
from ._ffmpeg import probe as _probe
from ._ffmpeg import run as _run


class GenerationRender:
    """生成路径使用的渲染 provider。满足 RenderProvider 协议。

    音频响度标准化使用 EBU R128 双遍模式：
    1. 第一遍：分析音频，生成 measured 参数（input_i, input_tp, input_lra, input_thresh, target_offset）
    2. 第二遍：应用 measured 参数进行精确标准化到 -16 LUFS
    这比单遍 linear 模式更准确，彻底解决素材间音量不一致问题。
    """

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
            # 无图片：直接渲染测试源 + 音频，使用双遍 loudnorm
            self._render_with_two_pass_loudnorm(
                video_input=[
                    "-f", "lavfi", "-i",
                    f"testsrc2=size={spec.width}x{spec.height}:rate={spec.fps}:duration={dur}"
                ],
                audio_input=["-i", audio.path],
                video_encode_args=[
                    "-c:v", spec.video_codec, "-pix_fmt", spec.pix_fmt, "-r", str(spec.fps)
                ],
                audio_encode_args=[
                    "-c:a", "aac", "-ar", str(spec.audio_hz)
                ],
                output_path=dst,
                shortest=True,
            )
        else:
            images = images[:4]
            seg = max(1.0, dur / len(images))

            # 使用文件级 concat demuxer 避免 PTS 不连续导致的重影/黑帧
            # 1. 先将每个图片渲染为独立的临时视频段（纯视频，无音频）
            segment_files = []
            for idx, img in enumerate(images):
                seg_path = d / f"{script.clip_id}_seg{idx}.mp4"
                _run(["-hide_banner", "-loglevel", "error", "-y",
                      "-loop", "1", "-framerate", str(fps), "-t", f"{seg:.3f}", "-i", img,
                      "-vf", (f"scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase,"
                              f"crop={spec.width}:{spec.height},"
                              f"zoompan=z='min(zoom+0.0012,1.18)':d=1:s={spec.width}x{spec.height}:fps={fps},"
                              f"trim=duration={seg:.3f},setpts=PTS-STARTPTS"),
                      "-c:v", spec.video_codec, "-pix_fmt", spec.pix_fmt, "-r", str(fps),
                      "-an", str(seg_path)])
                segment_files.append(seg_path)

            # 生成 concat 列表文件
            concat_list = d / f"{script.clip_id}_concat.txt"
            with open(concat_list, "w") as f:
                for seg_path in segment_files:
                    f.write(f"file '{seg_path}'\n")

            # 2. 文件级拼接视频（无重新编码，stream copy 保证 PTS 连续）
            concat_video = d / f"{script.clip_id}_concat_video.mp4"
            _run(["-hide_banner", "-loglevel", "error", "-y",
                  "-f", "concat", "-safe", "0", "-i", str(concat_list),
                  "-c:v", "copy", str(concat_video)])

            # 3. 拼接视频 + 音频混合，使用双遍 loudnorm 标准化音频
            self._render_with_two_pass_loudnorm(
                video_input=["-i", str(concat_video)],
                audio_input=["-i", audio.path],
                video_encode_args=[
                    "-c:v", spec.video_codec, "-pix_fmt", spec.pix_fmt, "-r", str(fps)
                ],
                audio_encode_args=[
                    "-c:a", "aac", "-ar", str(spec.audio_hz)
                ],
                output_path=dst,
                shortest=True,
            )

            # 清理临时文件
            for seg_path in segment_files:
                try:
                    seg_path.unlink()
                except Exception:
                    pass
            try:
                concat_list.unlink()
                concat_video.unlink()
            except Exception:
                pass

        info = _probe(dst)
        st = info["streams"][0]
        return VideoArtifact(
            str(dst), sha256_file(dst), _fps(st.get("r_frame_rate", "25/1")),
            int(round(float(info["format"]["duration"]) * 1000)),
            spec.seam_ms_min,
        )

    def _render_with_two_pass_loudnorm(self, video_input: list[str], audio_input: list[str],
                                       video_encode_args: list[str], audio_encode_args: list[str],
                                       output_path: Path, shortest: bool = False) -> None:
        """使用双遍 loudnorm 进行音频响度标准化渲染。

        策略：先将视频和音频分别处理，然后在第二遍合并时应用 loudnorm。
        由于 loudnorm 需要音频输入，我们采用：
        1. 第一遍：只处理音频输入，运行 loudnorm 分析，获取 measured 参数
        2. 第二遍：视频 + 音频合并编码，应用 measured 参数的 loudnorm
        """
        import json
        import subprocess

        # 创建临时音频文件用于第一遍分析
        temp_audio = output_path.with_suffix(".temp_audio.aac")

        try:
            # 第一遍：仅音频输入跑 loudnorm 分析
            # 注意：loudnorm 需要完整的音频流，我们用原始音频文件
            first_pass_argv = loudnorm_two_pass_first(audio_input[1])  # audio_input = ["-i", path]
            # 运行第一遍，捕获 stderr 中的 JSON 输出
            result = subprocess.run(first_pass_argv, capture_output=True, text=True, timeout=300)
            if result.returncode != 0:
                raise RuntimeError(f"loudnorm first pass failed: {result.stderr[:400]}")

            # 解析第一遍输出的 JSON（在 stderr 最后几行）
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
                # 兜底：使用单遍 linear 模式
                print("[GenerationRender] WARNING: Failed to parse loudnorm JSON, fallback to linear mode")
                self._render_single_pass(
                    video_input, audio_input, video_encode_args, audio_encode_args, output_path, shortest
                )
                return

            # 第二遍：视频 + 音频合并，应用 measured 参数
            second_pass_argv = loudnorm_two_pass_second(
                audio_input[1],  # input path
                str(output_path),  # output path
                measured_json,
                **dict(zip(video_encode_args[::2], video_encode_args[1::2], strict=False)),
                **dict(zip(audio_encode_args[::2], audio_encode_args[1::2], strict=False)),
            )
            # 添加视频输入和 shortest
            final_argv = ["-hide_banner", "-loglevel", "error", "-y"]
            final_argv.extend(video_input)
            final_argv.extend(audio_input)
            # 替换输出路径
            final_argv = [a for a in final_argv if a != str(output_path)]
            final_argv.extend(second_pass_argv[1:])  # 跳过第一个 "ffmpeg"
            if shortest:
                # shortest 需要在输入之后、输出之前
                idx = final_argv.index(str(output_path))
                final_argv.insert(idx, "-shortest")

            _run(final_argv)

        finally:
            # 清理临时文件
            try:
                temp_audio.unlink()
            except Exception:
                pass

    def _render_single_pass(self, video_input: list[str], audio_input: list[str],
                            video_encode_args: list[str], audio_encode_args: list[str],
                            output_path: Path, shortest: bool = False) -> None:
        """兜底：单遍 linear 模式渲染。"""
        argv = ["-hide_banner", "-loglevel", "error", "-y"]
        argv.extend(video_input)
        argv.extend(audio_input)
        argv.extend(video_encode_args)
        argv.extend(audio_encode_args)
        argv.append("-af")
        argv.append(loudnorm_filter(two_pass=False))
        if shortest:
            argv.append("-shortest")
        argv.append(str(output_path))
        _run(argv)
