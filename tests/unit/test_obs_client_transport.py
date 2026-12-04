"""OBS v5 传输层：连接失败的异常上下文回归测试。"""
from __future__ import annotations

from collections.abc import Iterator

import pytest

from broadcast_director import obs_client


class _RefusedClient:
    def __init__(self, host: str, port: int, password: str) -> None:
        raise ConnectionRefusedError(61, "Connection refused")


@pytest.fixture(autouse=True)
def _reset_v5(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("OBS_WS_HOST", "127.0.0.1")
    obs_client.reset_v5()
    yield
    obs_client.reset_v5()


def test_v5_call_wraps_connect_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """连接建立失败必须作为 requestStatus 返回，不得裸抛 ConnectionRefusedError。"""
    monkeypatch.setattr("obsws_python.ReqClient", _RefusedClient)

    data = obs_client._V5().call("GetStreamStatus")

    assert data["requestStatus"]["result"] == 0
    assert "ConnectionRefusedError" in data["requestStatus"]["comment"]


def test_query_reports_connect_failure_with_op(monkeypatch: pytest.MonkeyPatch) -> None:
    """query() 上层必须把失败包装成带操作名的 RuntimeError。"""
    monkeypatch.setattr("obsws_python.ReqClient", _RefusedClient)

    with pytest.raises(RuntimeError, match="GetStreamStatus failed"):
        obs_client.RestrictedObsClient().query("GetStreamStatus")


def test_status_and_media_requests_are_serialized() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    first_entered = Event()
    second_attempted = Event()
    second_entered = Event()
    release_first = Event()

    class FakeClient:
        def send(self, op, *_args, **_kwargs):
            if op == "GetStreamStatus":
                first_entered.set()
                assert release_first.wait(3)
                return {"outputActive": True}
            second_entered.set()
            return {"mediaState": "OBS_MEDIA_STATE_ENDED"}

    client = obs_client._V5()
    client._client = FakeClient()

    def check_media():
        second_attempted.set()
        return client.uncached_call("GetMediaInputStatus", {"inputName": "media"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        stream = pool.submit(client.call, "GetStreamStatus")
        try:
            assert first_entered.wait(2)
            media = pool.submit(check_media)
            assert second_attempted.wait(2)
            assert not second_entered.wait(0.1)
        finally:
            release_first.set()
        assert stream.result()["responseData"] == {"outputActive": True}
        assert media.result()["responseData"] == {"mediaState": "OBS_MEDIA_STATE_ENDED"}


def test_obs_rejection_keeps_transport() -> None:
    from obsws_python.error import OBSSDKRequestError

    class FakeClient:
        def send(self, op, *_args, **_kwargs):
            if op == "StartStream":
                raise OBSSDKRequestError(op, 500, "already streaming")
            return {"outputActive": True}

    client = obs_client._V5()
    transport = FakeClient()
    client._client = transport
    assert client.call("StartStream")["requestStatus"]["result"] == 0
    assert client._client is transport
    assert client.call("GetStreamStatus")["responseData"]["outputActive"] is True
