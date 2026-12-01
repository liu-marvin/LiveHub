"""厂商渲染适配器：通过 httpx 进行真实的 HTTP 提交 + 轮询。

每个 provider 将 RenderJob 映射为统一的契约字典。仅当设置了相应
API-key 环境变量时才使用 HTTP；否则 submit()/poll() 以
ProviderUnavailable 显式失败（绝不伪造'done'）。端点可通过
环境变量覆盖，因此真实的厂商基础 URL 是部署输入，
而非硬编码的机密。
"""
from __future__ import annotations

import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from shared_core.provider_ports import ProviderUnavailable

_TIMEOUT_S = 60.0
_MAX_POLL = 60
_POLL_INTERVAL_S = 2.0


@dataclass
class RenderJob:
    job_id: str
    clip_id: str
    text: str = ""
    audio_url: str = ""
    avatar_image: str = ""
    reference_images: dict[str, str] = field(default_factory=dict)
    status: str = "pending"
    result_path: str = ""
    cost_units: float = 0.0
    provider: str = ""
    error: str = ""
    task_id: str = ""
    polls: int = 0


class RenderProvider(ABC):
    name = "base"

    @abstractmethod
    def submit(self, job: RenderJob) -> RenderJob: ...

    @abstractmethod
    def poll(self, job: RenderJob) -> RenderJob: ...

    def _key(self, env_name: str) -> str:
        key = os.environ.get(env_name, "").strip()
        if not key:
            raise ProviderUnavailable(
                f"{self.name}: {env_name} not configured; refusing fake render")
        return key

    def to_contract(self, job: RenderJob, kw: dict[str, Any] | None = None) -> dict[str, Any]:
        kw = kw or {}
        return {
            "media": {"path": job.result_path, "duration": kw.get("duration", 5.0)},
            "semantic": {
                "clip_id": job.clip_id, "kind": kw.get("kind", "speech"),
                "transcript": job.text, "scene": kw.get("scene", "default"),
                "product_ids": kw.get("product_ids", []),
                "in_seam": kw.get("in_seam", 0.4), "out_seam": kw.get("out_seam", 0.4),
            },
            "produced_by": self.name,
            "produced_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "license": kw.get("license", "未填写"),
        }


class _HttpProvider(RenderProvider):
    api_key_env = ""
    endpoint_env = ""
    default_endpoint = ""
    submit_path = ""
    poll_path = ""
    cost_factor = 1.0

    def _endpoint(self) -> str:
        value = os.environ.get(self.endpoint_env, "").strip() or self.default_endpoint
        if not value:
            raise ProviderUnavailable(f"{self.name}: {self.endpoint_env} not configured")
        return value.rstrip("/")

    def _headers(self, key: str) -> dict[str, str]:
        return {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}

    def _submit_body(self, job: RenderJob) -> dict[str, Any]:
        return {"prompt": job.text, "image": job.avatar_image,
                "audio_url": job.audio_url, "clip_id": job.clip_id}

    @staticmethod
    def _task_id(data: dict[str, Any]) -> str:
        for key in ("task_id", "id", "video_id", "taskId"):
            value = data.get(key)
            if value:
                return str(value)
        raise ProviderUnavailable("vendor submit response has no task id")

    @staticmethod
    def _result(data: dict[str, Any]) -> str:
        for key in ("url", "video_url", "result_url", "output"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        if isinstance(data.get("results"), list) and data["results"]:
            first = data["results"][0]
            if isinstance(first, dict) and first.get("url"):
                return str(first["url"])
        return ""

    def submit(self, job: RenderJob) -> RenderJob:
        key = self._key(self.api_key_env)
        url = self._endpoint() + self.submit_path
        try:
            resp = httpx.post(url, json=self._submit_body(job),
                              headers=self._headers(key), timeout=_TIMEOUT_S)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailable(
                f"{self.name}: submit failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, dict):
            raise ProviderUnavailable(f"{self.name}: submit response is not an object")
        job.status = "running"
        job.provider = self.name
        job.task_id = self._task_id(data)
        job.cost_units = 5.0 * self.cost_factor
        job.error = ""
        return job

    def poll(self, job: RenderJob) -> RenderJob:
        if job.status != "running" or not job.task_id:
            raise ProviderUnavailable(f"{self.name}: poll before submit")
        key = self._key(self.api_key_env)
        url = self._endpoint() + self.poll_path.format(task_id=job.task_id)
        try:
            resp = httpx.get(url, headers=self._headers(key), timeout=_TIMEOUT_S)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailable(
                f"{self.name}: poll failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, dict):
            raise ProviderUnavailable(f"{self.name}: poll response is not an object")
        job.polls += 1
        state = str(data.get("status", data.get("state", ""))).lower()
        if state in ("failed", "error", "rejected"):
            job.status = "failed"
            job.error = str(data.get("error") or data.get("message") or "vendor failed")
        elif state in ("succeeded", "success", "completed", "done"):
            result = self._result(data)
            if not result:
                raise ProviderUnavailable(f"{self.name}: completed without a result URL")
            job.status = "done"
            job.result_path = result
        else:
            if job.polls >= _MAX_POLL:
                raise ProviderUnavailable(f"{self.name}: poll timed out after {_MAX_POLL}")
            time.sleep(_POLL_INTERVAL_S)
        return job


class ViduProvider(_HttpProvider):
    name = "vidu_api"
    api_key_env = "VIDU_API_KEY"
    endpoint_env = "VIDU_ENDPOINT"
    default_endpoint = "https://platform.vidu.cn"
    submit_path = "/vidu/v1/text2video"
    poll_path = "/vidu/v1/tasks/{task_id}"
    cost_factor = 1.0

    def _headers(self, key: str) -> dict[str, str]:
        return {"Content-Type": "application/json", "Authorization": f"Token {key}"}

    def _submit_body(self, job: RenderJob) -> dict[str, Any]:
        return {"model": "vidu2.0", "prompt": job.text, "img_url": job.avatar_image}


class KlingProvider(_HttpProvider):
    name = "kling_api"
    api_key_env = "KLING_API_KEY"
    endpoint_env = "KLING_ENDPOINT"
    default_endpoint = "https://api.klingai.com"
    submit_path = "/v1/generation/text-to-video"
    poll_path = "/v1/generation/text-to-video/{task_id}"
    cost_factor = 0.8

    def _submit_body(self, job: RenderJob) -> dict[str, Any]:
        return {"model_name": "kling-v1", "prompt": job.text,
                "image": job.avatar_image}


class HeyGenProvider(_HttpProvider):
    name = "heygen_api"
    api_key_env = "HEYGEN_API_KEY"
    endpoint_env = "HEYGEN_ENDPOINT"
    default_endpoint = "https://api.heygen.com"
    submit_path = "/v2/video/generate"
    poll_path = "/v1/video_status.get?video_id={task_id}"
    cost_factor = 0.6

    def _headers(self, key: str) -> dict[str, str]:
        return {"Content-Type": "application/json", "X-Api-Key": key}

    def _submit_body(self, job: RenderJob) -> dict[str, Any]:
        return {"video_inputs": {"text": job.text, "image": job.avatar_image}}


class Local4060Provider(RenderProvider):
    name = "local_4060"

    def submit(self, job: RenderJob) -> RenderJob:
        job.status = "running"
        job.provider = self.name
        job.cost_units = 0.0
        job.result_path = f"/clips/local_{job.clip_id}.mp4"
        return job

    def poll(self, job: RenderJob) -> RenderJob:
        if job.status != "running":
            raise ProviderUnavailable(f"{self.name}: poll before submit")
        # 本地推理由 RealRender/GPU 主机驱动；不伪造完成。
        raise ProviderUnavailable(f"{self.name}: local inference job not assembled")


PROVIDERS: dict[str, type[RenderProvider]] = {
    "vidu": ViduProvider, "kling": KlingProvider,
    "heygen": HeyGenProvider, "local": Local4060Provider,
}


def bind_render_provider(name: str) -> RenderProvider:
    """选择厂商 provider；未知名称 -> ProviderUnavailable。"""
    impl = PROVIDERS.get(str(name).strip().lower())
    if impl is None:
        raise ProviderUnavailable(
            f"unknown render provider {name!r}; valid={sorted(PROVIDERS)}")
    return impl()
