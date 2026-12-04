"""P4 regression tests for real-machine integrations.

- DyHub adapter: KIND_MAP / GIFT_TIERS / Dedup / event mapping.
- ExifTool path: implicit_label carrier selection fails loudly without config.
- OBS real client: env opt-in, no network by default.
- Douyin stream: RTMP URL redaction + LIVE mode gating (P0 recap).
"""
from __future__ import annotations

import sys
import types

import pytest

from broadcast_director import dyhub_adapter, obs_client, streamer
from content_factory import implicit_label
from content_factory.providers.real import RealLabelWriter, RealTTS
from shared_core.provider_ports import ProviderUnavailable


def test_dyhub_kind_map_and_gift_tiers():
    assert dyhub_adapter.KIND_MAP["member"] == "enter"
    assert dyhub_adapter.gift_priority(1000) == 9
    assert dyhub_adapter.gift_priority(50) == 6
    assert dyhub_adapter.gift_priority(0) == 5


def test_dyhub_dedup_lru():
    d = dyhub_adapter.Dedup(maxlen=2)
    assert d.seen("a") is False
    assert d.seen("a") is True
    assert d.seen("b") is False
    assert d.seen("c") is False
    assert "a" not in d.d  # oldest evicted


def test_dyhub_to_event_mapping():
    ev = dyhub_adapter.to_event({
        "type": "gift", "id": "g1", "giftName": "火箭", "repeatCount": 2,
        "diamondCount": 1000, "user": {"nickname": "VIP"},
    }, "room1")
    assert ev is not None and ev.kind == "gift" and ev.priority == 9
    assert ev.value == 1000.0 and ev.raw["room_id"] == "room1"
    assert dyhub_adapter.to_event({"type": "unknown"}) is None
    assert dyhub_adapter.to_event({"type": "chat", "content": "   "}) is None


def test_livetap_normalisation_and_cookie_failure():
    ev = dyhub_adapter.livetap_to_event({
        "type": "gift", "id": "lt-1", "giftName": "火箭",
        "user": {"nickname": "VIP"}, "diamondCount": 1000,
    }, "room1")
    assert ev is not None and ev.source == "livetap" and ev.priority == 9
    assert ev.raw["source"] == "livetap"
    assert dyhub_adapter.is_cookie_failure("cookie expired") is True
    assert dyhub_adapter.is_cookie_failure("登录失效") is True
    assert dyhub_adapter.is_cookie_failure("connection reset") is False


def test_failover_primary_to_backup_then_baseline():
    alerts: list[tuple[str, str, str]] = []
    fo = dyhub_adapter.SourceFailover(alert_fn=lambda *a: alerts.append(a))

    st = fo.primary_failed("cookie expired")
    assert st.active == "livetap" and st.baseline_only is False
    assert alerts[-1][1] == "dyhub_down"

    st = fo.backup_failed("LIVETAP_WS unreachable")
    assert st.active == "baseline" and fo.should_play_baseline() is True
    assert alerts[-1][1] == "livetap_down"
    assert len(alerts) == 2  # both failures alerted; baseline never black out

    st = fo.primary_recovered()
    assert st.active == "dyhub" and fo.should_play_baseline() is False


def test_dyhub_run_zero_retry_wait_still_backs_off(monkeypatch):
    """max_retry_wait=0 不得让断连退避变成零延迟忙循环（高 CPU 回归）。"""
    def _fail_connect(*_args: object, **_kwargs: object) -> object:
        raise ConnectionError("simulated disconnect")

    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(
        create_connection=_fail_connect))
    sleeps: list[float] = []
    monkeypatch.setattr(dyhub_adapter, "time", types.SimpleNamespace(
        sleep=lambda seconds: sleeps.append(seconds)))

    calls = {"n": 0}

    def _stop() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    dyhub_adapter.run(lambda _ev: True, stop=_stop, max_retry_wait=0)

    assert sleeps, "disconnect must incur at least one backoff wait"
    assert sleeps[0] >= dyhub_adapter._MIN_RETRY_WAIT_S


@pytest.mark.parametrize("carrier", ["", "xmp"])
def test_carrier_writer_selection_real_xmp(carrier: str) -> None:
    assert isinstance(implicit_label.carrier_writer(carrier), RealLabelWriter)


@pytest.mark.parametrize("carrier", ["sidecar", "both", "dry_run", "bogus"])
def test_non_xmp_carrier_fails_loud(carrier: str) -> None:
    with pytest.raises(implicit_label.LabelError):
        implicit_label.carrier_writer(carrier)


def test_real_writer_fails_loudly_without_config(monkeypatch):
    monkeypatch.delenv("EXIFTOOL_BIN", raising=False)
    with pytest.raises(ProviderUnavailable):
        RealLabelWriter().write(None, None, "")


def test_real_tts_fails_loudly_without_model(monkeypatch):
    monkeypatch.delenv("MING_TTS_GGUF", raising=False)
    with pytest.raises(ProviderUnavailable):
        RealTTS().synthesize(None, "")


def test_obs_no_outbound_by_default(monkeypatch):
    for name in ("OBS_WS_HOST", "OBS_WS_PORT", "OBS_WS_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    obs_client.reset_v5()
    assert obs_client._v5() is None
    with pytest.raises(obs_client.ObsUnavailable):
        obs_client.RestrictedObsClient().call("GetVersion")


def test_obs_no_config_fails_loudly_in_production(monkeypatch):
    for name in ("OBS_WS_HOST", "OBS_WS_PORT", "OBS_WS_PASSWORD",
                 "OBS_INTENT_ONLY"):
        monkeypatch.delenv(name, raising=False)
    obs_client.reset_v5()
    with pytest.raises(obs_client.ObsUnavailable, match="OBS_WS_HOST"):
        obs_client.RestrictedObsClient().call("GetVersion")


def test_obs_real_reqclient_used(monkeypatch):
    sent: list[tuple[str, dict]] = []

    class _FakeReqClient:
        def __init__(self, **kwargs):
            assert kwargs["host"] == "obs.local"
            assert kwargs["port"] == 4455

        def send(self, op, data=None, raw=False):
            sent.append((op, data or {}))

        def base_client(self):
            return None

    monkeypatch.setenv("OBS_WS_HOST", "obs.local")
    monkeypatch.delenv("OBS_INTENT_ONLY", raising=False)
    monkeypatch.setattr("obsws_python.ReqClient", _FakeReqClient, raising=False)
    obs_client.reset_v5()
    try:
        receipt = obs_client.RestrictedObsClient().call(
            "GetCurrentProgramScene", {"sceneName": "SAFE"})
        assert receipt.accepted is True
        assert "GetCurrentProgramScene" in receipt.detail
        assert sent == [("GetCurrentProgramScene", {"sceneName": "SAFE"})]
    finally:
        obs_client.reset_v5()


def test_vip_nickname_sets_text_input():
    calls: list[tuple[str, dict]] = []

    class _Spy:
        def call(self, op, payload=None):
            calls.append((op, payload or {}))
            return obs_client.ObsReceipt(True, "ok")

    # 显式传入单缓冲模式槽位，避免双缓冲验证
    director = obs_client.ObsDirector(client=_Spy(), slots=("媒体", "媒体"))
    receipt = director.set_vip_nickname("尊贵的VIP", source="vip_text")
    assert receipt.accepted is True
    assert calls == [("SetInputSettings", {
        "inputName": "vip_text", "inputSettings": {"text": "尊贵的VIP"}})]


def test_streamer_redacts_rtmp_url():
    assert streamer._redact("rtmp://live.example.com/app/live?key=SECRET") == \
           "rtmp://live.example.com/<redacted>"
    assert streamer._redact("") == ""
