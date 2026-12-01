"""A 侧单批次渲染后端。将所有物理 IO 委托给 Port。

没有 BackendRouter，没有 preload/rpc/stream 模式，没有实时回退树
（V2.0 已删除它们）。批次为串行，C=1。
"""
from __future__ import annotations

from .provider_ports import MediaArtifact, Ports, Script
from .unified_spec import Spec


def render_one(script: Script, spec: Spec, ports: Ports, out_dir: str) -> MediaArtifact:
    audio = ports.tts.synthesize(script, out_dir)
    video = ports.render.render(script, audio, spec, out_dir)
    return ports.normalizer.transcode(video, spec, out_dir)


def render_batch(scripts: list[Script], spec: Spec, ports: Ports,
                 out_dir: str) -> list[MediaArtifact]:
    """按设计串行（C=1，GPU 独占）。单个失败不会终止整个批次。"""
    return [render_one(s, spec, ports, out_dir) for s in scripts]
