"""场景专属参数：API 契约、透传链路、脚本编织与 OpenMotion 适配器。

本文件只覆盖纯逻辑/可 mock 的 seam，不依赖真实 GPU/TTS 后端。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from content_factory.api import GenerationRequestModel, SceneParamsModel, _materialise_request
from content_factory.generation_provider import GenerationRequest, LocalGeneration, _scene_param_hint
from content_factory.providers.openmotion_render import OpenMotionJob, build_scene_html


def test_scene_params_forbid_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SceneParamsModel.model_validate({"env": "LIVE"})


def test_generation_request_accepts_scene_params() -> None:
    req = GenerationRequestModel(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"product_price": "199 元", "promo_price": "129 元",
                      "product_intro": "大容量保温"},
    )
    assert req.scene_params is not None
    assert req.scene_params.promo_price == "129 元"


def test_materialise_request_forwards_scene_params(tmp_path: Path) -> None:
    req = GenerationRequestModel(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"product_price": "199 元", "room_count": 3,
                      "person_image": ""},
    )
    out = _materialise_request(req, tmp_path / "inputs")
    assert out.scene_params["product_price"] == "199 元"
    assert out.scene_params["room_count"] == "3"
    assert "person_image" not in out.scene_params


def test_scene_params_shape_local_script() -> None:
    req = GenerationRequest(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"product_price": "199 元", "promo_price": "129 元"},
    )
    scripts = LocalGeneration().generate(req, "/tmp")
    assert len(scripts) == 1
    assert "199 元" in scripts[0].text and "129 元" in scripts[0].text
    assert scripts[0].slot_values["scene_product_price"] == "199 元"


def test_talent_music_injects_into_script() -> None:
    req = GenerationRequest(
        theme="舞蹈", scenes=["talent"], count=1,
        scene_params={"music": "https://example.com/dance.mp3"},
    )
    scripts = LocalGeneration().generate(req, "/tmp")
    assert "https://example.com/dance.mp3" in scripts[0].text


def test_empty_scene_params_keep_legacy_text() -> None:
    with_params = GenerationRequest(theme="夏季连衣裙", count=1)
    without = LocalGeneration().generate(with_params, "/tmp")[0].text
    assert _scene_param_hint("ecommerce", with_params) == ""
    assert "今天给大家介绍夏季连衣裙" in without


_SKU_CSV = (
    "SKU编码,商品名称,商品价格,商品介绍,商品卖点,功能说明,售后服务\n"
    "S1,保温杯,199 元,大容量保温,长效保温,一杯多用,7天无理由\n"
)


def test_host_intro_and_sku_csv_accepted_by_schema() -> None:
    req = GenerationRequestModel(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"host_intro": "十年家电主播", "sku_csv": _SKU_CSV, "sku_id": "S1"},
    )
    assert req.scene_params is not None
    assert req.scene_params.host_intro == "十年家电主播"
    assert req.scene_params.sku_id == "S1"


def test_materialise_request_parses_sku_csv_without_leaking_raw_text(tmp_path: Path) -> None:
    req = GenerationRequestModel(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"sku_csv": _SKU_CSV, "sku_id": "S1",
                      "product_price": "人工填写价格", "host_intro": "十年家电主播"},
    )
    out = _materialise_request(req, tmp_path / "inputs")
    assert out.scene_params["host_intro"] == "十年家电主播"
    assert out.scene_params["product_price"] == "人工填写价格"
    assert out.scene_params["product_selling_points"] == "长效保温"
    assert out.scene_params["product_features"] == "一杯多用"
    assert out.scene_params["after_sales_service"] == "7天无理由"
    assert "sku_csv" not in out.scene_params
    assert out.scene_params["sku_id"] == "S1"


def test_materialise_request_rejects_invalid_sku_csv(tmp_path: Path) -> None:
    req = GenerationRequestModel(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"sku_csv": "SKU编码,商品名称\nS1,保温杯\n"},
    )
    with pytest.raises(ValueError, match="商品卖点"):
        _materialise_request(req, tmp_path / "inputs")


def test_host_intro_and_sku_fields_reach_script() -> None:
    req = GenerationRequest(
        theme="保温杯", scenes=["ecommerce"], count=1,
        scene_params={"host_intro": "十年家电主播", "sku_name": "保温杯",
                      "product_selling_points": "长效保温", "after_sales_service": "7天无理由"},
    )
    hint = _scene_param_hint("ecommerce", req)
    assert "主播介绍十年家电主播" in hint
    assert "卖点长效保温" in hint
    assert "售后7天无理由" in hint
    script = LocalGeneration().generate(req, "/tmp")[0]
    assert "十年家电主播" in script.text
    assert script.slot_values["scene_host_intro"] == "十年家电主播"
    assert script.slot_values["scene_after_sales_service"] == "7天无理由"


def test_build_scene_html_is_deterministic() -> None:
    job = OpenMotionJob(
        job_id="om-1", scene="ecommerce", title="保温杯", requirements="",
        params={"product_price": "199", "promo_price": "129",
                "product_intro": "大容量", "person_image": "data:image/png;base64,AA"},
    )
    a = build_scene_html(job)
    b = build_scene_html(job)
    assert a == b
    assert "129" in a and "大容量" in a
    assert "<img" in a


class _FakeClient:
    """记录 MCP 调用序列，不产生网络请求。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.token = "test-token"
        self.timeout_s = 1.0

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, args))
        if name == "openmotion_create_project":
            return {"projectId": "p-1"}
        if name == "openmotion_get_project":
            if "exportJobId" in args:
                return {"state": "completed", "downloadUrl": "https://example.com/out.mp4"}
            return {"revision": "rev-1", "currentVersionId": "v-1"}
        if name == "openmotion_export_request":
            return {"id": "export-1"}
        return {}


def test_openmotion_render_call_sequence(tmp_path: Path, monkeypatch: Any) -> None:
    from content_factory.providers import openmotion_render as om

    client = _FakeClient()
    seen: dict[str, str] = {}

    def fake_download(url: str, dst: Path, token: str, timeout_s: float) -> None:
        seen["url"] = url
        seen["token"] = token
        dst.write_bytes(b"fake mp4")

    monkeypatch.setattr(om, "_download", fake_download)
    job = OpenMotionJob(
        job_id="om-1", scene="talent", title="才艺", requirements="",
        reference_url="https://example.com/reference.mp4",
        params={"music": "dance.mp3"},
    )
    done = om.render(job, str(tmp_path), client=client)  # type: ignore[arg-type]
    assert [name for name, _ in client.calls] == [
        "openmotion_create_project", "openmotion_get_project",
        "openmotion_edit_project", "openmotion_export_request",
        "openmotion_get_project",
    ]
    assert done.status == "completed"
    assert Path(done.result_path).read_bytes() == b"fake mp4"
    assert seen["url"] == "https://example.com/out.mp4"
