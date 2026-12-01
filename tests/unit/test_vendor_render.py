"""Vidu / Kling / HeyGen real HTTP submit+poll with fail-loud credentials."""
from __future__ import annotations

import pytest

from content_factory.providers import vendor_render as vr
from shared_core.provider_ports import ProviderUnavailable


@pytest.mark.parametrize("name,key_env", [
    ("vidu", "VIDU_API_KEY"),
    ("kling", "KLING_API_KEY"),
    ("heygen", "HEYGEN_API_KEY"),
])
def test_vendor_without_key_fails_loudly(monkeypatch, name, key_env) -> None:
    monkeypatch.delenv(key_env, raising=False)
    provider = vr.bind_render_provider(name)
    with pytest.raises(ProviderUnavailable, match=key_env):
        provider.submit(vr.RenderJob(job_id="j1", clip_id="c1", text="hello"))


def test_unknown_provider_fails_loudly() -> None:
    with pytest.raises(ProviderUnavailable, match="unknown render provider"):
        vr.bind_render_provider("bogus")


class _Resp:
    def __init__(self, data: dict):
        self._data = data
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._data


def test_vidu_submit_and_poll_with_mocked_http(monkeypatch) -> None:
    monkeypatch.setenv("VIDU_API_KEY", "test-key")
    posts: list[dict] = []
    gets: list[str] = []

    def fake_post(url, **kwargs):
        posts.append({"url": url, "headers": kwargs["headers"],
                      "json": kwargs["json"]})
        return _Resp({"task_id": "vidu-task-1"})

    def fake_get(url, **kwargs):
        gets.append(url)
        return _Resp({"status": "succeeded", "url": "https://cdn.example/v.mp4"})

    monkeypatch.setattr(vr.httpx, "post", fake_post)
    monkeypatch.setattr(vr.httpx, "get", fake_get)

    provider = vr.ViduProvider()
    job = provider.submit(vr.RenderJob(job_id="j1", clip_id="c1", text="hello"))
    assert job.status == "running" and job.task_id == "vidu-task-1"
    assert posts[0]["headers"]["Authorization"] == "Token test-key"
    assert "vidu/v1" in posts[0]["url"]

    done = provider.poll(job)
    assert done.status == "done" and done.result_path == "https://cdn.example/v.mp4"
    assert "vidu-task-1" in gets[0]


def test_poll_before_submit_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("KLING_API_KEY", "k")
    with pytest.raises(ProviderUnavailable, match="poll before submit"):
        vr.KlingProvider().poll(vr.RenderJob(job_id="j", clip_id="c"))
