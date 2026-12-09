"""OBS 真三通道底层能力单元测试（不连接真实 OBS，使用 Fake 传输层）。"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any

import pytest

from broadcast_director import obs_client


@dataclass
class _FakeObsTransport:
    """记录所有写操作与查询的 Fake OBS 传输层。"""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    media_states: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    volumes: dict[str, float] = field(default_factory=dict)
    fail_on: dict[str, obs_client.ObsReceipt] = field(default_factory=dict)
    scene_items: list[dict[str, Any]] = field(default_factory=lambda: [
        {"sourceName": obs_client.MEDIA_SOURCE_A, "sceneItemId": 1, "sceneItemIndex": 1, "sceneItemEnabled": True},
        {"sourceName": obs_client.MEDIA_SOURCE_B, "sceneItemId": 2, "sceneItemIndex": 0, "sceneItemEnabled": False},
    ])
    video_settings: dict[str, Any] = field(default_factory=dict)
    transitions: list[dict[str, Any]] = field(default_factory=list)

    def call(self, op: str, payload: dict[str, Any] | None = None) -> obs_client.ObsReceipt:
        data = dict(payload or {})
        self.calls.append((op, data))
        if op in self.fail_on:
            return self.fail_on[op]
        if op == "SetInputVolume":
            if "inputVolumeDb" not in data and "inputVolumeMul" not in data:
                return obs_client.ObsReceipt(
                    False,
                    "OBSSDKRequestError: Request SetInputVolume returned code 300. "
                    "With message: You must specify one volume field.",
                )
            if "inputName" in data and "inputVolumeDb" in data:
                self.volumes[data["inputName"]] = float(data["inputVolumeDb"])
        if op == "SetSceneItemEnabled":
            for item in self.scene_items:
                if item.get("sceneItemId") == data.get("sceneItemId"):
                    item["sceneItemEnabled"] = data.get("sceneItemEnabled")
        return obs_client.ObsReceipt(True, f"ok:{op}")

    def query(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if op == "GetCurrentProgramScene":
            return {"currentProgramSceneName": obs_client.SCENE_AI_LIVE}
        if op == "GetSceneItemList":
            return {"sceneItems": list(self.scene_items)}
        if op == "GetSourceFilterList":
            return {"filters": []}
        if op == "GetSceneList":
            return {"scenes": [{"sceneName": obs_client.SCENE_AI_LIVE}]}
        if op == "GetVideoSettings":
            return dict(self.video_settings)
        if op == "GetSceneTransitionList":
            return {"transitions": list(self.transitions)} if self.transitions else {}
        return {}

    def query_uncached(self, op: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        if op == "GetMediaInputStatus":
            name = data.get("inputName", "")
            queue = self.media_states.get(name)
            if queue:
                return queue.pop(0) if len(queue) > 1 else dict(queue[0])
            return {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 100}
        if op == "GetInputVolume":
            name = data.get("inputName", "")
            return {"inputVolumeDb": self.volumes.get(name, -60.0)}
        return {}


@pytest.fixture
def fake_transport(monkeypatch: pytest.MonkeyPatch) -> _FakeObsTransport:
    transport = _FakeObsTransport()
    monkeypatch.setattr(obs_client, "_READ", transport)
    monkeypatch.setattr(obs_client, "_PREWARM_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(obs_client, "_SWITCH_PLAY_TIMEOUT", 0.05)
    return transport


def test_permission_sets_include_input_mute() -> None:
    assert "GetInputMute" in obs_client._READONLY_OPS
    assert "SetInputMute" in obs_client._MEDIA_OPS
    assert "GetInputMute" in obs_client.RestrictedObsClient.allowed_ops
    assert "SetInputMute" not in obs_client.RestrictedObsClient.allowed_ops
    assert "SetInputMute" in obs_client.FullObsClient.allowed_ops

    restricted = obs_client.RestrictedObsClient()
    with pytest.raises(PermissionError):
        restricted.call("SetInputMute", {"inputName": "BGM音频", "inputMuted": True})


def test_audio_source_constants_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert obs_client.BGM_AUDIO_SOURCE
    assert obs_client.GENERAL_AUDIO_SOURCE

    monkeypatch.setenv("OBS_BGM_AUDIO_SOURCE", "CustomBGM")
    monkeypatch.setenv("OBS_GENERAL_AUDIO_SOURCE", "CustomGeneral")
    reloaded = importlib.reload(obs_client)
    try:
        assert reloaded.BGM_AUDIO_SOURCE == "CustomBGM"
        assert reloaded.GENERAL_AUDIO_SOURCE == "CustomGeneral"
    finally:
        monkeypatch.delenv("OBS_BGM_AUDIO_SOURCE", raising=False)
        monkeypatch.delenv("OBS_GENERAL_AUDIO_SOURCE", raising=False)
        importlib.reload(obs_client)


def test_dual_buffer_switch_never_sets_zero_db_or_crossfade(
    fake_transport: _FakeObsTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    director = obs_client.ObsDirector(client=fake_transport)  # type: ignore[arg-type]
    assert director.video_muted is True

    # 模拟旧槽正在播放（非 MEDIA_ENDED），确保也不会触发 _crossfade_audio 或 0.0 dB
    fake_transport.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 500},
    ]
    fake_transport.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]

    def _forbid_crossfade(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("_crossfade_audio must not be called when video_muted=True")

    monkeypatch.setattr(director, "_crossfade_audio", _forbid_crossfade)
    monkeypatch.setattr(director, "_dissolve_out", lambda _src: True)

    prep = director.prepare("/tmp/next.mp4")
    assert prep.accepted

    sw = director.switch("/tmp/next.mp4")
    assert sw.accepted

    vol_calls = [p for op, p in fake_transport.calls if op == "SetInputVolume"]
    mute_calls = [p for op, p in fake_transport.calls if op == "SetInputMute"]
    assert vol_calls
    assert all(p["inputVolumeDb"] == -60.0 for p in vol_calls)
    assert all(p["inputVolumeDb"] != 0.0 for p in vol_calls)
    assert mute_calls
    assert all(p["inputMuted"] is True for p in mute_calls)


def test_dual_buffer_rollback_keeps_video_muted(
    fake_transport: _FakeObsTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    director = obs_client.ObsDirector(client=fake_transport)  # type: ignore[arg-type]
    fake_transport.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]
    monkeypatch.setattr(director, "_dissolve_out", lambda _src: True)

    orig_set_slot_visible = director.set_slot_visible

    def _fail_hide_old(source: str, visible: bool) -> obs_client.ObsReceipt:
        if source == obs_client.MEDIA_SOURCE_A and visible is False:
            return obs_client.ObsReceipt(False, "hide failed")
        return orig_set_slot_visible(source, visible)

    monkeypatch.setattr(director, "set_slot_visible", _fail_hide_old)

    sw = director.switch("/tmp/next.mp4")
    assert sw.accepted is False

    vol_calls = [p for op, p in fake_transport.calls if op == "SetInputVolume"]
    assert all(p["inputVolumeDb"] == -60.0 for p in vol_calls)


def test_single_buffer_prepare_and_switch_stay_muted(fake_transport: _FakeObsTransport) -> None:
    director = obs_client.ObsDirector(
        client=fake_transport,  # type: ignore[arg-type]
        slots=("媒体", "媒体"),
        media_source="媒体",
    )
    assert director.dual_buffer is False

    assert director.prepare("/tmp/a.mp4").accepted
    assert director.switch("/tmp/b.mp4").accepted

    vol_calls = [p for op, p in fake_transport.calls if op == "SetInputVolume"]
    mute_calls = [p for op, p in fake_transport.calls if op == "SetInputMute"]
    assert len(vol_calls) == 2
    assert all(p["inputVolumeDb"] == -60.0 for p in vol_calls)
    assert len(mute_calls) == 2
    assert all(p["inputMuted"] is True for p in mute_calls)


def test_load_and_play_audio_sequence_and_cursor_capping(fake_transport: _FakeObsTransport) -> None:
    director = obs_client.ObsDirector(client=fake_transport, slots=("媒体", "媒体"))  # type: ignore[arg-type]
    fake_transport.media_states[obs_client.BGM_AUDIO_SOURCE] = [
        {"mediaState": "OBS_MEDIA_STATE_OPENING", "mediaCursor": 0},
        {"mediaState": "OBS_MEDIA_STATE_OPENING", "mediaCursor": 0},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 0},
    ]
    sleeps: list[float] = []

    receipt = director.load_and_play_audio(
        obs_client.BGM_AUDIO_SOURCE,
        "/tmp/bgm.mp3",
        volume_db=-12.0,
        cursor_ms=9950,
        duration_ms=10000,
        looping=True,
        sleep_fn=sleeps.append,
    )
    assert receipt.accepted
    assert len(sleeps) == 2

    ops = [op for op, _ in fake_transport.calls]
    assert ops == [
        "SetInputSettings",
        "SetInputMute",
        "SetInputVolume",
        "TriggerMediaInputAction",
        "SetMediaInputCursor",
    ]
    assert fake_transport.calls[1][1] == {"inputName": obs_client.BGM_AUDIO_SOURCE, "inputMuted": False}
    assert fake_transport.calls[2][1] == {"inputName": obs_client.BGM_AUDIO_SOURCE, "inputVolumeDb": -12.0}
    assert fake_transport.calls[3][1] == {
        "inputName": obs_client.BGM_AUDIO_SOURCE,
        "mediaAction": obs_client.MEDIA_RESTART,
    }
    # duration_ms=10000 -> 封顶为 10000 - 250 = 9750
    assert fake_transport.calls[4][1] == {"inputName": obs_client.BGM_AUDIO_SOURCE, "mediaCursor": 9750}

    # duration_ms <= 0 时不封顶
    fake_transport.calls.clear()
    fake_transport.media_states[obs_client.BGM_AUDIO_SOURCE] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 0},
    ]
    receipt_uncapped = director.load_and_play_audio(
        obs_client.BGM_AUDIO_SOURCE,
        "/tmp/bgm.mp3",
        cursor_ms=12345,
        duration_ms=0,
        sleep_fn=sleeps.append,
    )
    assert receipt_uncapped.accepted
    assert fake_transport.calls[-1] == (
        "SetMediaInputCursor",
        {"inputName": obs_client.BGM_AUDIO_SOURCE, "mediaCursor": 12345},
    )


def test_load_video_and_seek_forces_mute(fake_transport: _FakeObsTransport) -> None:
    director = obs_client.ObsDirector(client=fake_transport)  # type: ignore[arg-type]
    fake_transport.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 0},
    ]

    receipt = director.load_video_and_seek(
        0,
        "/tmp/clip.mp4",
        cursor_ms=5000,
        duration_ms=5100,
    )
    assert receipt.accepted
    assert director.loaded[0] == "/tmp/clip.mp4"
    assert ("SetInputMute", {"inputName": obs_client.MEDIA_SOURCE_A, "inputMuted": True}) in fake_transport.calls
    assert ("SetInputVolume", {"inputName": obs_client.MEDIA_SOURCE_A, "inputVolumeDb": -60.0}) in fake_transport.calls
    assert (
        "SetMediaInputCursor",
        {"inputName": obs_client.MEDIA_SOURCE_A, "mediaCursor": 4850},
    ) in fake_transport.calls


def test_set_audio_volume_interpolation_and_mute(fake_transport: _FakeObsTransport) -> None:
    director = obs_client.ObsDirector(client=fake_transport, slots=("媒体", "媒体"))  # type: ignore[arg-type]

    # fade_ms == 0 直接设置
    direct = director.set_audio_volume(obs_client.BGM_AUDIO_SOURCE, -12.0, fade_ms=0)
    assert direct.accepted
    assert fake_transport.calls == [
        ("SetInputVolume", {"inputName": obs_client.BGM_AUDIO_SOURCE, "inputVolumeDb": -12.0}),
    ]

    # fade_ms > 0 分步 dB 插值
    fake_transport.calls.clear()
    sleeps: list[float] = []
    faded = director.set_audio_volume(
        obs_client.BGM_AUDIO_SOURCE,
        0.0,
        fade_ms=120,
        steps=4,
        sleep_fn=sleeps.append,
    )
    assert faded.accepted
    assert len(sleeps) == 3
    dbs = [p["inputVolumeDb"] for op, p in fake_transport.calls if op == "SetInputVolume"]
    assert dbs == [-9.0, -6.0, -3.0, 0.0]

    # mute_audio_source
    fake_transport.calls.clear()
    assert director.mute_audio_source(obs_client.GENERAL_AUDIO_SOURCE, True).accepted
    assert director.mute_audio_source(obs_client.GENERAL_AUDIO_SOURCE, False).accepted
    assert fake_transport.calls == [
        ("SetInputMute", {"inputName": obs_client.GENERAL_AUDIO_SOURCE, "inputMuted": True}),
        ("SetInputMute", {"inputName": obs_client.GENERAL_AUDIO_SOURCE, "inputMuted": False}),
    ]


@pytest.mark.parametrize(
    ("transition_type", "expected_obs_name"),
    [
        ("crossfade", "Fade"),
        ("fade", "Fade"),
        ("camera_switch", "Cut"),
        ("cut", "Cut"),
        ("slide", "Slide"),
        ("Stinger", "Stinger"),
    ],
)
def test_set_scene_transition_mapping_and_two_step_calls(
    fake_transport: _FakeObsTransport,
    transition_type: str,
    expected_obs_name: str,
) -> None:
    director = obs_client.ObsDirector(client=fake_transport, slots=("媒体", "媒体"))  # type: ignore[arg-type]
    receipt = director._set_scene_transition(transition_type, 350)
    assert receipt.accepted
    assert fake_transport.calls == [
        ("SetCurrentSceneTransition", {"transitionName": expected_obs_name}),
        ("SetCurrentSceneTransitionDuration", {"transitionDuration": 350}),
    ]


def test_set_scene_transition_resolves_localized_names_and_skips_fixed_duration(
    fake_transport: _FakeObsTransport,
) -> None:
    fake_transport.transitions = [
        {"transitionName": "淡入淡出", "transitionKind": "fade_transition", "transitionFixed": False},
        {"transitionName": "直接切换", "transitionKind": "cut_transition", "transitionFixed": True},
    ]
    director = obs_client.ObsDirector(client=fake_transport, slots=("媒体", "媒体"))  # type: ignore[arg-type]

    fade_receipt = director._set_scene_transition("crossfade", 450)
    assert fade_receipt.accepted
    assert fake_transport.calls == [
        ("SetCurrentSceneTransition", {"transitionName": "淡入淡出"}),
        ("SetCurrentSceneTransitionDuration", {"transitionDuration": 450}),
    ]

    fake_transport.calls.clear()
    cut_receipt = director._set_scene_transition("camera_switch", 300)
    assert cut_receipt.accepted
    assert fake_transport.calls == [
        ("SetCurrentSceneTransition", {"transitionName": "直接切换"}),
    ]


def test_video_slots_fit_canvas_bounds_on_load_and_prepare(
    fake_transport: _FakeObsTransport,
) -> None:
    fake_transport.video_settings = {"baseWidth": 1080, "baseHeight": 1920}
    fake_transport.media_states[obs_client.MEDIA_SOURCE_A] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 0},
    ]
    director = obs_client.ObsDirector(client=fake_transport)  # type: ignore[arg-type]

    receipt = director.load_video_and_seek(0, "/tmp/clip_480x864.mp4")
    assert receipt.accepted
    transform_calls = [p for op, p in fake_transport.calls if op == "SetSceneItemTransform"]
    assert len(transform_calls) == 1
    assert transform_calls[0]["sceneName"] == obs_client.SCENE_AI_LIVE
    assert transform_calls[0]["sceneItemId"] == 1
    assert transform_calls[0]["sceneItemTransform"] == {
        "positionX": 0.0,
        "positionY": 0.0,
        "alignment": 5,
        "rotation": 0.0,
        "boundsType": "OBS_BOUNDS_SCALE_OUTER",
        "boundsAlignment": 0,
        "boundsWidth": 1080.0,
        "boundsHeight": 1920.0,
        "cropLeft": 0,
        "cropRight": 0,
        "cropTop": 0,
        "cropBottom": 0,
    }

    fake_transport.calls.clear()
    prep = director.prepare("/tmp/clip_768x1344.mp4")
    assert prep.accepted
    prep_transforms = [p for op, p in fake_transport.calls if op == "SetSceneItemTransform"]
    assert len(prep_transforms) == 1
    assert prep_transforms[0]["sceneItemId"] == 2
    assert prep_transforms[0]["sceneItemTransform"]["boundsWidth"] == 1080.0
    assert prep_transforms[0]["sceneItemTransform"]["boundsHeight"] == 1920.0


def test_switch_refits_canvas_before_going_on_air(
    fake_transport: _FakeObsTransport,
) -> None:
    """切换上线前重新锁定画布边界，避免场景集合恢复的 OBS_BOUNDS_NONE 残留。"""
    fake_transport.video_settings = {"baseWidth": 1080, "baseHeight": 1920}
    fake_transport.media_states[obs_client.MEDIA_SOURCE_B] = [
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 10},
        {"mediaState": obs_client.MEDIA_PLAYING, "mediaCursor": 30},
    ]
    director = obs_client.ObsDirector(client=fake_transport)  # type: ignore[arg-type]
    fake_transport.calls.clear()

    assert director.switch("/tmp/next.mp4").accepted
    transforms = [p for op, p in fake_transport.calls if op == "SetSceneItemTransform"]
    assert transforms, "switch must re-apply canvas fit before the new source goes on air"
    assert all(p["sceneItemId"] == 2 for p in transforms)
    assert all(p["sceneItemTransform"]["boundsType"] == "OBS_BOUNDS_SCALE_OUTER" for p in transforms)
    assert all(p["sceneItemTransform"]["boundsWidth"] == 1080.0 for p in transforms)
