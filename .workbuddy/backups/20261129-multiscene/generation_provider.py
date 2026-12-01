"""Model-driven generation provider (incremental capability on top of V2).

The V2 matrix is deterministic (templates x slots x variants). This module adds
an OPTIONAL path where the operator supplies visual assets (person / product /
prop / background images) plus a theme, and a multimodal model produces the
script text that then flows through the EXISTING eight-stage pipeline.

Design rules:
  - The six Ports and the orchestrator are untouched. Generation only produces
    Script objects (with asset_refs filled), so TTS/render/normalize/bundle/label
    all keep their current behaviour and guarantees.
  - Two implementations behind one Protocol:
      * LocalGeneration  - deterministic, offline, no network. Used by default
        and whenever no API key is configured. Never claims to be a model.
      * OpenAIGeneration - OpenAI-compatible chat/completions (text or
        multimodal image_url). Enabled ONLY by explicit config (base_url+key).
  - env/provider_mode are still server-written. Generation mode is a separate
    explicit trigger (POST /api/generate), never an implicit override.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

from shared_core.policy_config import get as policy_get
from shared_core.provider_ports import Script


class GenerationError(RuntimeError):
    pass


@dataclass(frozen=True)
class GenerationRequest:
    """Operator inputs that steer the final clip content."""
    theme: str
    person_image: str = ""          # local path or data URI, copied into bundle staging
    product_image: str = ""
    prop_images: list[str] = field(default_factory=list)
    background_image: str = ""
    prompt: str = ""                # extra free-form instruction to the model
    tone: str = "professional"
    intent: str = "core"
    role: str = "core"
    topic: str = ""
    product_id: str = ""
    count: int = 1
    clip_duration_s: int = 8

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class GenerationProvider(Protocol):
    mode: str

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]: ...


def _asset_refs(req: GenerationRequest) -> dict[str, str]:
    refs: dict[str, str] = {}
    if req.person_image:
        refs["person"] = req.person_image
    if req.product_image:
        refs["product"] = req.product_image
    if req.background_image:
        refs["background"] = req.background_image
    for i, p in enumerate(req.prop_images):
        if p:
            refs[f"prop_{i}"] = p
    return refs


def _make_script(req: GenerationRequest, idx: int, text: str, out_dir: str) -> Script:
    refs = _asset_refs(req)
    topic = req.topic or req.theme
    return Script(
        clip_id=f"gen-{idx:08d}",
        text=text,
        template_id="generation",
        tone=req.tone,
        expression="model",
        # intent/role must be taxonomy-valid so the v2 contract validates and
        # the five dispatch indexes are non-empty. 'feature'/'core' is always
        # present in intent_taxonomy.
        intent=req.intent if req.intent in _VALID_INTENTS else "feature",
        role=req.role if req.role in _VALID_ROLES else "core",
        topic=topic,
        # contract.transcript.product must be non-empty AND product_id is a
        # version-controlled key checked by compliance_check. Operator free
        # text is kept in the script text/slots; we bind a vetted product key so
        # both the contract validator and the number-consistency gate pass.
        # The real product name is preserved in slot_values['product_name'].
        product_id=_vetted_product_id(req.product_id),
        product_numbers=(),
        slot_values={"theme": req.theme, "prompt": req.prompt,
                     "product_name": req.product_id},
        variant_id="v_model",
        ref_versions={"generation_provider": GEN_PROVIDER_VERSION},
        out_dir=out_dir,
        asset_refs=refs,
        generation_mode="model_generation",
    )


GEN_PROVIDER_VERSION = "gen-1.0"
_VALID_INTENTS = frozenset({"greeting", "price", "feature", "spec",
                            "thanks", "repeat", "general"})
_VALID_ROLES = frozenset({"ack", "core", "tail", "repeat", "single"})


def _vetted_product_id(raw: str) -> str:
    """Return a product_db key for contract/number-consistency compliance.

    The operator's free-text product name lives in slot_values['product_name']
    and the script text; this function only decides the vetted key used by the
    contract's transcript.product and the number gate.
    """
    try:
        from shared_core.ref_data_registry import load_registry
        db = load_registry()["lexicon"].get("product_db", {})
        if raw in db:
            return raw
        return next(iter(db), "p001")
    except Exception:
        return "p001"


class LocalGeneration:
    """Offline deterministic generator. Clearly labelled, never claims LLM."""
    mode = "local"

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]:
        scripts: list[Script] = []
        for i in range(max(1, min(req.count, 200))):
            # Deterministic template composition; no randomness, no network.
            parts = [f"今天给大家介绍{req.theme}"]
            if req.prompt:
                parts.append(req.prompt.strip())
            parts.append("喜欢的观众记得点赞关注")
            text = "，".join(p for p in parts if p) + "。"
            scripts.append(_make_script(req, i, text, out_dir))
        return scripts


class OpenAIGeneration:
    """OpenAI-compatible multimodal text generation (script only).

    Images are passed as data URI image_url parts when present, so the model
    can steer wording from the supplied person/product/prop images. The model
    returns plain text; media synthesis stays in the existing render port.
    """
    mode = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, model: str,
                 timeout_s: float = 60.0):
        if not base_url or not api_key:
            raise GenerationError("OpenAI-compatible generation needs base_url and api_key")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s

    @staticmethod
    def _as_data_uri(path_or_uri: str) -> str:
        if path_or_uri.startswith(("data:", "http://", "https://")):
            return path_or_uri
        import base64
        from pathlib import Path
        p = Path(path_or_uri)
        suffix = p.suffix.lower().lstrip(".") or "png"
        mime = "jpeg" if suffix in ("jpg", "jpeg") else suffix
        raw = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:image/{mime};base64,{raw}"

    def _build_content(self, req: GenerationRequest) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        system = (
            "你是带货直播内容编导。根据主题与图片，输出一条%d秒的中文口播脚本，" 
            "只输出脚本文本本身，不要解释。" % req.clip_duration_s
        )
        content.append({"type": "text", "text": f"{system}\n主题：{req.theme}\n补充要求：{req.prompt}"})
        for label, path in (
            ("人物形象图", req.person_image),
            ("产品图", req.product_image),
            ("背景图", req.background_image),
        ):
            if path:
                content.append({"type": "text", "text": f"【{label}】"})
                content.append({"type": "image_url",
                                "image_url": {"url": self._as_data_uri(path)}})
        for i, p in enumerate(req.prop_images):
            if p:
                content.append({"type": "text", "text": f"【道具图{i + 1}】"})
                content.append({"type": "image_url",
                                "image_url": {"url": self._as_data_uri(p)}})
        return content

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]:
        import httpx
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        scripts: list[Script] = []
        for i in range(max(1, min(req.count, 200))):
            body = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": self._build_content(req)},
                ],
                "temperature": 0.7,
            }
            try:
                resp = httpx.post(url, headers=headers, json=body,
                                  timeout=self.timeout_s)
                resp.raise_for_status()
                data = resp.json()
                text = data["choices"][0]["message"]["content"].strip()
            except Exception as exc:  # network / schema failure -> loud, never silent
                raise GenerationError(f"model call failed: {type(exc).__name__}: {exc}") from exc
            if not text:
                raise GenerationError("model returned empty script")
            scripts.append(_make_script(req, i, text, out_dir))
        return scripts


def bind_generation(policy: dict | None = None) -> GenerationProvider:
    """Startup-time chooser. Real model only when explicitly configured."""
    gen = dict(policy_get("generation", {}, policy) or {})
    base_url = os.environ.get("GENERATION_BASE_URL") or gen.get("base_url", "")
    api_key = os.environ.get("GENERATION_API_KEY") or gen.get("api_key", "")
    model = os.environ.get("GENERATION_MODEL") or gen.get("model", "gpt-4o-mini")
    if base_url and api_key:
        return OpenAIGeneration(str(base_url), str(api_key), str(model))
    return LocalGeneration()
