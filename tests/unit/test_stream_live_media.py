"""Regression tests for OBS-backed LIVE streaming.

Covers:
  D1 - _clip_path reads v2 string media refs and legacy dict shapes, and
       rejects absolute paths, URLs and directory traversal.
  D2 - play() writes the clip into the OBS media source and starts OBS
       streaming; no local ffmpeg process is spawned.
  D3 - supervise() is bounded by MAX_RESTART and a manual play() resets it.
  D4 - a missing OBS stream service is a loud failure, never a fake success.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from broadcast_director import obs_client, streamer


def _make_bundle(tmp_path: Path, clips: list[dict], version: str = "v-test") -> Path:
    root = tmp_path / version
    (root / "clips").mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "2.0.0",
        "bundle_version": version,
        "clips": clips,
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


class FakeObs:
    """测试桩：兼容 RestrictedObsClient.query、FullObsClient.call 接口。"""
    def __init__(self, streaming: bool = False, service: bool = True) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.streaming = streaming
        self.service = service

    # --- RestrictedObsClient.query 接口 ---
    def query(self, op: str, payload: dict | None = None) -> dict:
        self.calls.append((op, dict(payload or {})))
        if op == "GetStreamServiceSettings":
            return {"streamServiceSettings": (
                {"server": "rtmp://live.example/app/key"} if self.service else {})}
        if op == "GetStreamStatus":
            return {"outputActive": self.streaming}
        # ObsDirector 双缓冲验证查询
        if op == "GetCurrentProgramScene":
            return {"currentProgramSceneName": "AI_LIVE"}
        if op == "GetSceneList":
            return {"scenes": [{"sceneName": "AI_LIVE"}, {"sceneName": "SAFE"}]}
        if op == "GetSceneItemList":
            scene_name = (payload or {}).get("sceneName", "AI_LIVE")
            return {"sceneItems": [
                {"sourceName": "媒体-A", "sourceType": "OBS_SOURCE_TYPE_INPUT", "sceneItemEnabled": True},
                {"sourceName": "媒体-B", "sourceType": "OBS_SOURCE_TYPE_INPUT", "sceneItemEnabled": True},
            ]}
        if op == "GetMediaInputStatus":
            return {"mediaState": "OBS_MEDIA_STATE_PLAYING"}
        if op == "GetInputSettings":
            return {"inputSettings": {"local_file": "/fake/path.mp4"}}
        raise AssertionError(f"unexpected query: {op}")

    # --- FullObsClient.call 接口：返回 ObsReceipt ---
    def call(self, op: str, payload: dict | None = None) -> obs_client.ObsReceipt:
        self.calls.append((op, dict(payload or {})))
        if op == "StartStream":
            self.streaming = True
        if op == "StopStream":
            self.streaming = False
        return obs_client.ObsReceipt(True, "ok")

    # _send 写操作后调用
    def invalidate_cache(self, op: str | None = None, payload: dict | None = None) -> None:
        pass

    # snapshot() 调用
    def get_current_media_file(self, input_name: str = "媒体") -> str | None:
        return "/fake/path.mp4"


class FakeV5:
    """测试桩：兼容 _V5.call 接口（返回原始 requestStatus 字典）。"""
    def __init__(self, streaming: bool = False, service: bool = True, call_recorder: list | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.streaming = streaming
        self.service = service
        self._call_recorder = call_recorder  # 共享调用记录

    def call(self, op: str, payload: dict | None = None) -> dict:
        call_record = (op, dict(payload or {}))
        self.calls.append(call_record)
        if self._call_recorder is not None:
            self._call_recorder.append(call_record)
        if op == "StartStream":
            self.streaming = True
        if op == "StopStream":
            self.streaming = False
        return {"requestStatus": {"result": 100}, "responseData": {}}

    def invalidate_cache(self, op: str | None = None, payload: dict | None = None) -> None:
        pass


@pytest.fixture(autouse=True)
def _clean_runtime(monkeypatch: pytest.MonkeyPatch):
    streamer.reset_runtime()
    # 重置 ObsDirector 单例
    streamer._DIRECTOR = None
    monkeypatch.setenv("OBS_WS_HOST", "127.0.0.1")
    # 打桩 _V5 单例，避免真实连接进入 backoff
    fake_v5 = FakeV5()
    monkeypatch.setattr(obs_client, "_V5_CLIENT", fake_v5)
    # 让 _v5() 返回我们的 fake_v5
    monkeypatch.setattr(obs_client, "_v5", lambda: fake_v5)
    yield
    streamer.reset_runtime()
    streamer._DIRECTOR = None


def _install_fake(monkeypatch: pytest.MonkeyPatch, fake: FakeObs) -> None:
    monkeypatch.setattr(streamer, "_READ", fake)
    monkeypatch.setattr(streamer, "_WRITE", fake)
    # ObsDirector 使用 obs_client._READ 进行验证，也需要打桩
    monkeypatch.setattr(obs_client, "_READ", fake)
    # ObsDirector.client (FullObsClient) 内部通过 _send -> _v5() 调用，使用 FakeV5 共享调用记录
    fake_v5 = FakeV5(call_recorder=fake.calls)
    monkeypatch.setattr(obs_client, "_V5_CLIENT", fake_v5)
    monkeypatch.setattr(obs_client, "_v5", lambda: fake_v5)


# ---------------------------------------------------------------- D1 -------

def test_clip_path_reads_string_media(tmp_path):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    assert streamer._clip_path(tmp_path, {"bundle_version": "v-test"}, "c1") == \
           root / "clips" / "c1.mp4"


def test_clip_path_reads_dict_media(tmp_path):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": {"path": "clips/c1.mp4"}}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    assert streamer._clip_path(tmp_path, {"bundle_version": "v-test"}, "c1") == \
           root / "clips" / "c1.mp4"


def test_clip_path_falls_back_to_clip_path_key(tmp_path):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "path": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    assert streamer._clip_path(tmp_path, {"bundle_version": "v-test"}, "c1") == \
           root / "clips" / "c1.mp4"


@pytest.mark.parametrize("bad", ["/etc/passwd", "../../escape.mp4",
                                 "http://evil/x.mp4", "clips/../../escape.mp4"])
def test_clip_path_rejects_unsafe_refs(tmp_path, bad):
    _make_bundle(tmp_path, [{"clip_id": "c1", "media": bad}])
    assert streamer._clip_path(tmp_path, {"bundle_version": "v-test"}, "c1") is None


def test_clip_path_clip_without_path_returns_none(tmp_path):
    _make_bundle(tmp_path, [{"clip_id": "c1", "semantic": {}}])
    assert streamer._clip_path(tmp_path, {"bundle_version": "v-test"}, "c1") is None


def test_clip_path_no_active_or_version(tmp_path):
    assert streamer._clip_path(tmp_path, None, "c1") is None
    assert streamer._clip_path(tmp_path, {}, "c1") is None


# ---------------------------------------------------------------- D2 -------

def test_play_writes_media_source_and_starts_obs_stream(tmp_path, monkeypatch):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    # 禁用双缓冲以兼容原测试断言（单缓冲模式）
    # 需要打桩模块级常量，因为它们在导入时读取环境变量
    monkeypatch.setattr(obs_client, "MEDIA_SOURCE_A", "媒体")
    monkeypatch.setattr(obs_client, "MEDIA_SOURCE_B", "媒体")
    monkeypatch.setenv("OBS_MEDIA_SOURCE_A", "媒体")
    monkeypatch.setenv("OBS_MEDIA_SOURCE_B", "媒体")
    fake = FakeObs()
    _install_fake(monkeypatch, fake)

    result = streamer.play("c1", tmp_path, {"bundle_version": "v-test"}, "r1")
    assert result["accepted"] is True
    assert result["source"] == obs_client.MEDIA_SOURCE
    assert ("StartStream", {}) in fake.calls
    assert any(op == "SetInputSettings" and
               payload["inputSettings"]["local_file"] == str(root / "clips" / "c1.mp4")
               for op, payload in fake.calls)
    assert "secret" not in json.dumps(result, ensure_ascii=False)
    assert streamer.snapshot()["streaming"] is True


def test_play_uses_configured_scene(tmp_path, monkeypatch):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    fake = FakeObs(streaming=True)
    _install_fake(monkeypatch, fake)

    streamer.play("c1", tmp_path, {"bundle_version": "v-test"}, "r2")
    assert ("SetCurrentProgramScene", {"sceneName": obs_client.SCENE_AI_LIVE}) in fake.calls


# ---------------------------------------------------------------- D3 -------

def test_supervise_restarts_obs_stream_bounded(tmp_path, monkeypatch):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    fake = FakeObs(streaming=False)
    _install_fake(monkeypatch, fake)
    active = {"bundle_version": "v-test"}
    streamer.play("c1", tmp_path, active, "r3")

    for expected in (1, 2, 3):
        fake.streaming = False  # simulate OBS stream dropping after each restart
        streamer.supervise(tmp_path, lambda: active)
        assert streamer._RUNTIME.restart_count == expected
    fake.streaming = False
    streamer.supervise(tmp_path, lambda: active)
    assert streamer._RUNTIME.restart_count == streamer.MAX_RESTART
    assert "restart limit reached" in streamer.snapshot()["last_error"]


def test_manual_play_resets_restart_budget(tmp_path, monkeypatch):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    _install_fake(monkeypatch, FakeObs())
    active = {"bundle_version": "v-test"}
    streamer.play("c1", tmp_path, active, "r4")
    streamer._RUNTIME.restart_count = 3
    streamer.play("c1", tmp_path, active, "restart-x", is_restart=True)
    assert streamer._RUNTIME.restart_count == 3
    streamer.play("c1", tmp_path, active, "r5")
    assert streamer._RUNTIME.restart_count == 0


# ---------------------------------------------------------------- D4 -------

def test_play_without_obs_stream_service_fails_loud(tmp_path, monkeypatch):
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    fake = FakeObs(service=False)
    _install_fake(monkeypatch, fake)
    # 清除缓存并重新加载（使用 service=False 的 fake）
    streamer.refresh_stream_service_cache()

    result = streamer.play("c1", tmp_path, {"bundle_version": "v-test"}, "r6")
    assert result["accepted"] is False
    assert "OBS stream service is not configured" in result["error"]
    snap = streamer.snapshot()
    assert snap["streaming"] is False and snap["mode"] == "unconfigured"


def test_manual_stop_prevents_supervisor_restart(tmp_path, monkeypatch):
    """Manual stop must be terminal: supervise() must not restart OBS."""
    root = _make_bundle(tmp_path, [{"clip_id": "c1", "media": "clips/c1.mp4"}])
    (root / "clips" / "c1.mp4").write_bytes(b"mp4")
    fake = FakeObs(streaming=True)
    _install_fake(monkeypatch, fake)
    active = {"bundle_version": "v-test"}
    streamer.play("c1", tmp_path, active, "r7")
    calls_before_stop = len(fake.calls)

    stopped = streamer.stop()
    assert stopped["stopped"] is True
    assert streamer._RUNTIME.last_clip_id == ""
    for _ in range(5):
        streamer.supervise(tmp_path, lambda: active)
    restarts = [op for op, _ in fake.calls[calls_before_stop:] if op == "StartStream"]
    assert restarts == [], "supervisor restarted OBS stream after manual stop"


def test_configure_rejects_rtmp_url_after_obs_migration(monkeypatch):
    _install_fake(monkeypatch, FakeObs())
    with pytest.raises(ValueError, match="no longer accepted"):
        streamer.configure("rtmp://live.example/app/key")
