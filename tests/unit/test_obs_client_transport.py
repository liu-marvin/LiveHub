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
