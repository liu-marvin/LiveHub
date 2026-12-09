"""media_probe 时长探测与磁盘资产基线一致性单元测试。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from broadcast_director import bundle_importer, media_probe, scene_registry
from shared_core.ref_data_registry import load_registry

ROOT = Path(__file__).resolve().parents[2]


def test_probe_duration_fake_bytes_falls_back_to_default(tmp_path: Path) -> None:
    fake_mp4 = tmp_path / "fake.mp4"
    fake_mp4.write_bytes(b"AAAA")
    assert media_probe.probe_duration_ms(fake_mp4) == 8000
    assert media_probe.probe_duration_ms(fake_mp4, default_ms=180000) == 180000


def test_probe_duration_fake_bytes_falls_back_to_metadata(tmp_path: Path) -> None:
    fake_mp4 = tmp_path / "fake.mp4"
    fake_mp4.write_bytes(b"AAAA")
    assert media_probe.probe_duration_ms(fake_mp4, metadata={"duration_ms": 12345}) == 12345
    assert media_probe.probe_duration_ms(fake_mp4, metadata={"duration_ms": "9500.4"}) == 9500


@pytest.mark.parametrize("bad_value", [None, 0, -500, "invalid", True, False, float("nan"), float("inf")])
def test_probe_duration_ignores_invalid_metadata(tmp_path: Path, bad_value: object) -> None:
    fake_mp4 = tmp_path / "fake.mp4"
    fake_mp4.write_bytes(b"AAAA")
    assert media_probe.probe_duration_ms(fake_mp4, metadata={"duration_ms": bad_value}, default_ms=7777) == 7777


def test_probe_duration_missing_file_uses_fallback(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent.mp4"
    assert media_probe.probe_duration_ms(missing, metadata={"duration_ms": 4200}, default_ms=8000) == 4200
    assert media_probe.probe_duration_ms(missing, default_ms=8000) == 8000


def test_probe_duration_ffprobe_success_and_timeout_arg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = tmp_path / "clip.mp4"
    sample.write_bytes(b"dummy")
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        captured["timeout"] = kwargs.get("timeout")
        return subprocess.CompletedProcess(cmd, 0, stdout="15.083333\n", stderr="")

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)
    assert media_probe.probe_duration_ms(sample, metadata={"duration_ms": 9999}, default_ms=8000) == 15083
    assert captured["timeout"] == 5


@pytest.mark.parametrize("stdout", ["0\n", "-1.5\n", "N/A\n", ""])
def test_probe_duration_ffprobe_non_positive_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    sample = tmp_path / "clip.mp4"
    sample.write_bytes(b"dummy")

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)
    assert media_probe.probe_duration_ms(sample, metadata={"duration_ms": 6500}, default_ms=8000) == 6500
    assert media_probe.probe_duration_ms(sample, default_ms=8000) == 8000


def test_probe_duration_ffprobe_missing_or_timeout_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = tmp_path / "clip.mp4"
    sample.write_bytes(b"dummy")

    def raise_missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("ffprobe not found")

    monkeypatch.setattr(media_probe.subprocess, "run", raise_missing)
    assert media_probe.probe_duration_ms(sample, metadata={"duration_ms": 5100}, default_ms=8000) == 5100

    def raise_timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd=["ffprobe"], timeout=5)

    monkeypatch.setattr(media_probe.subprocess, "run", raise_timeout)
    assert media_probe.probe_duration_ms(sample, default_ms=9100) == 9100


def test_probe_duration_real_bundle_media() -> None:
    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe unavailable")
    video = ROOT / "bundles/v-talent-qiansi_xi-20261206181254/clips/v-talent-qiansi_xi-20261206181254-opening.mp4"
    audio = ROOT / "bundles/v-talent-qiansi_xi-20261206181254/clips/talent-牵丝戏-4-20261206181254.mp3"
    assert media_probe.probe_duration_ms(video) == 15083
    assert media_probe.probe_duration_ms(audio, default_ms=180000) == 164214


def test_disk_bundles_and_scenes_config_aligned() -> None:
    bundles_root = ROOT / "bundles"
    taxonomy = load_registry(str(ROOT / "config"))["taxonomy"]
    catalog = scene_registry.load_catalog(ROOT / "config")

    default_scene = catalog.get(catalog.default_scene)
    assert default_scene.configured is True
    for version in default_scene.bundle_versions:
        assert (bundles_root / version / "manifest.json").is_file()

    # 所有磁盘 bundle 必须通过四方校验且每个切片均带正 duration_ms
    for bundle_dir in sorted(bundles_root.iterdir()):
        if not bundle_dir.is_dir() or not bundle_dir.name.startswith("v-"):
            continue
        verdict = bundle_importer.verify_bundle_dir_b(bundle_dir, taxonomy)
        assert verdict.ok, f"{bundle_dir.name} verify failed: {verdict.reason}"
        manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
        for clip in manifest["clips"]:
            assert isinstance(clip.get("duration_ms"), int) and clip["duration_ms"] > 0

    # active_bundle.json 指向默认场景真实 bundle 且 content_sha256 一致
    active = bundle_importer.read_active(bundles_root)
    assert active is not None
    active_ver = str(active["bundle_version"])
    assert active_ver in default_scene.bundle_versions
    checksums = bundle_importer._read_checksums_b(bundles_root / active_ver)
    assert active["content_sha256"] == bundle_importer._content_sha_b(checksums)
