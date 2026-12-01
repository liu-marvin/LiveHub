"""OpenMotion MCP 渲染适配器（参考视频复刻 → 导出 MP4）。

OpenMotion 是 Agent 驱动的视频工作台，不提供 Python SDK；本模块通过
Streamable HTTP MCP 的 ``tools/call`` 调用其公开一期工具。场景内容由
确定性 HTML 模板生成（零 LLM），参考视频来自运营方配置的公开 URL。

配置（全部来自环境变量，绝不硬编码凭据）：
  OPENMOTION_MCP_URL   MCP 端点，例如 https://<origin>/mcp
  OPENMOTION_TOKEN     PAT（om_pat_*）或 OAuth access token
  OPENMOTION_REFERENCE_URL  默认参考视频 URL（请求未给时使用）

未配置时显式抛 OpenMotionError / ProviderUnavailable，绝不伪造成功。
"""
from __future__ import annotations

import html
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from shared_core.provider_ports import ProviderUnavailable

_TIMEOUT_S = 60.0
_MAX_POLL = 60
_POLL_INTERVAL_S = 2.0


class OpenMotionError(RuntimeError):
    """OpenMotion 调用或产物校验失败。"""


@dataclass(frozen=True)
class OpenMotionJob:
    job_id: str
    scene: str
    title: str
    requirements: str
    reference_url: str = ""
    params: dict[str, str] = field(default_factory=dict)
    status: str = "pending"
    project_id: str = ""
    export_job_id: str = ""
    download_url: str = ""
    result_path: str = ""
    error: str = ""
    polls: int = 0


class OpenMotionClient:
    """最小 MCP 客户端：JSON-RPC tools/call over Streamable HTTP。"""

    def __init__(self, endpoint: str, token: str, timeout_s: float = _TIMEOUT_S):
        if not endpoint or not token:
            raise ProviderUnavailable(
                "openmotion: OPENMOTION_MCP_URL and OPENMOTION_TOKEN are required")
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    @classmethod
    def from_env(cls) -> "OpenMotionClient":
        endpoint = os.environ.get("OPENMOTION_MCP_URL", "").strip()
        token = os.environ.get("OPENMOTION_TOKEN", "").strip()
        return cls(endpoint, token)

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        body = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        try:
            resp = httpx.post(self.endpoint, json=body, headers=headers,
                              timeout=self.timeout_s)
            resp.raise_for_status()
            data: Any = resp.json()
        except Exception as exc:
            raise OpenMotionError(
                f"openmotion {name} transport failed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, dict):
            raise OpenMotionError(f"openmotion {name} returned non-object response")
        if data.get("error"):
            raise OpenMotionError(f"openmotion {name} error: {data['error']}")
        result = data.get("result")
        if not isinstance(result, dict):
            raise OpenMotionError(f"openmotion {name} missing result")
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = result.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and isinstance(first.get("text"), str):
                try:
                    import json
                    parsed: Any = json.loads(first["text"])
                except ValueError:
                    return {"text": first["text"]}
                if isinstance(parsed, dict):
                    return parsed
        raise OpenMotionError(f"openmotion {name} returned no structured content")


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def build_scene_html(job: OpenMotionJob) -> str:
    """确定性场景 HTML（9:16，供 OpenMotion 原生引擎渲染）。"""
    p = job.params
    scenes = {
        "ecommerce": ("直播带货", p.get("product_intro", job.title)),
        "talent": ("才艺时刻", f"背景音乐：{p.get('music', '')}"),
        "chitchat": ("闲聊互动", p.get("chat_topic", job.title)),
        "knowledge": ("知识讲解", p.get("course_topic", job.title)),
        "local": ("本地生活", p.get("store_name", job.title)),
        "matrix": ("矩阵直播", p.get("theme", job.title)),
    }
    label, subtitle = scenes.get(job.scene, scenes["ecommerce"])
    price = ""
    if p.get("product_price") or p.get("promo_price"):
        price = (f'<div class="price">原价 {_esc(p.get("product_price", ""))} '
                 f'· 促销价 {_esc(p.get("promo_price", ""))}</div>')
    images = "".join(
        f'<img class="media" src="{_esc(path)}" alt="">'
        for key in ("person_image", "product_image", "store_image")
        if (path := p.get(key, ""))
    )
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<style>
body{{margin:0;background:#080d18;color:#e6edf7;font-family:sans-serif;overflow:hidden}}
.wrap{{width:720px;height:1280px;position:relative;padding:80px 48px;box-sizing:border-box}}
.media{{position:absolute;max-width:80%;max-height:55%;object-fit:contain;border-radius:16px}}
.media:nth-of-type(1){{left:48px;top:120px}}
.media:nth-of-type(2){{right:48px;top:420px}}
.media:nth-of-type(3){{left:48px;top:720px}}
h1{{font-size:72px;margin:0 0 24px}}
.sub{{font-size:34px;opacity:.85}}
.price{{font-size:40px;color:#5eead4;margin-top:40px}}
.tail{{position:absolute;bottom:80px;font-size:28px;opacity:.6}}
</style></head><body><div class="wrap">
<h1>{_esc(label)}</h1><div class="sub">{_esc(subtitle)}</div>
{images}{price}<div class="tail">{_esc(p.get('suffix', 'AI 生成内容'))}</div>
</div></body></html>"""


def _download(url: str, dst: Path, token: str, timeout_s: float) -> None:
    try:
        with httpx.stream("GET", url, headers={"Authorization": f"Bearer {token}"},
                          timeout=timeout_s, follow_redirects=True) as resp:
            resp.raise_for_status()
            dst.write_bytes(resp.read())
    except Exception as exc:
        raise OpenMotionError(f"openmotion export download failed: {exc}") from exc


def render(job: OpenMotionJob, out_dir: str, client: OpenMotionClient | None = None) -> OpenMotionJob:
    """完整流程：创建参考视频工程 → 写入确定性 HTML → 导出 → 下载 MP4。"""
    c = client or OpenMotionClient.from_env()
    reference = job.reference_url or os.environ.get("OPENMOTION_REFERENCE_URL", "").strip()
    if not reference:
        raise OpenMotionError("openmotion: reference video URL is required")
    created = c.call_tool("openmotion_create_project", {
        "requestId": job.job_id,
        "projectType": "reference_video",
        "referenceUrl": reference,
        "title": job.title,
        "requirements": job.requirements,
    })
    project_id = str(created.get("projectId", ""))
    if not project_id:
        raise OpenMotionError("openmotion_create_project returned no projectId")
    current = c.call_tool("openmotion_get_project", {"projectId": project_id})
    revision = str(current.get("revision", ""))
    version_id = str(current.get("currentVersionId", ""))
    if not revision or not version_id:
        raise OpenMotionError("openmotion_get_project returned no version identities")
    c.call_tool("openmotion_edit_project", {
        "projectId": project_id,
        "requestId": f"{job.job_id}-edit",
        "expectedRevision": revision,
        "expectedVersionId": version_id,
        "files": [{"path": "index.html", "content": build_scene_html(job)}],
    })
    exported = c.call_tool("openmotion_export_request", {
        "projectId": project_id,
        "requestId": f"{job.job_id}-export",
        "expectedRevision": revision,
        "versionId": version_id,
    })
    export_id = str(exported.get("id") or exported.get("jobId") or "")
    if not export_id:
        raise OpenMotionError("openmotion_export_request returned no job id")
    for _ in range(_MAX_POLL):
        state = c.call_tool("openmotion_get_project", {
            "projectId": project_id, "exportJobId": export_id})
        status = str(state.get("state", ""))
        if status == "completed":
            url = str(state.get("downloadUrl", ""))
            if not url:
                raise OpenMotionError("openmotion export completed without downloadUrl")
            dst_dir = Path(out_dir)
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst = dst_dir / f"{job.job_id}.mp4"
            _download(url, dst, c.token, c.timeout_s)
            return OpenMotionJob(**{**job.__dict__, "status": "completed",
                                    "project_id": project_id, "export_job_id": export_id,
                                    "download_url": url, "result_path": str(dst)})
        if status == "failed":
            raise OpenMotionError(f"openmotion export failed: {state.get('error', '')}")
        time.sleep(_POLL_INTERVAL_S)
    raise OpenMotionError("openmotion export timed out")
