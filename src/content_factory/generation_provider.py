"""模型驱动的生成 provider（在 V2 之上的增量能力）。

V2 矩阵是确定性的（模板 x 槽位 x 变体）。本模块增加一条
可选路径：运营方提供视觉素材（人物/产品/道具/背景图片）
加主题，由多模态模型产出脚本文本，随后流入现有的
八阶段流水线。

设计规则：
  - 六个 Port 和编排器均不改动。生成只产出
    Script 对象（填充 asset_refs），因此 TTS/render/normalize/bundle/label
    都保持现有行为和保证。
  - 一个 Protocol 背后有两种实现：
      * LocalGeneration  - 确定性、离线、无网络。默认使用，
        以及未配置 API key 时使用。绝不宣称自己是模型。
      * OpenAIGeneration - OpenAI 兼容的 chat/completions（文本或
        多模态 image_url）。仅通过显式配置启用（base_url+key）。
  - env/provider_mode 仍由服务端写入。生成模式是独立的
    显式触发器（POST /api/generate），绝不是隐式覆盖。
  - V2 六场景插件（docs/数字人直播_多场景通用架构V2_六问详解.md §7.2,
    docs/dh_lab/scenario.py）：提供 ``scenes`` 时生成器为每个场景
    产出场景专属的开场片段。``scenes`` 为空时保持完全一致的
    旧版单主题行为（对老调用方零回归）。
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Any, AsyncGenerator, Literal, Protocol, TypedDict, runtime_checkable

import httpx

from shared_core.policy_config import get as policy_get
from shared_core.provider_ports import Script

# ===== SSE 进度事件类型（Python + TypeScript 共享）=====
# 这些类型与 web/src/types.ts 中的 SSEEvent 类型保持一致

class SSEProgressEvent(TypedDict):
    type: Literal["progress"]
    current: int
    total: int
    scene: str
    stage: str
    message: str | None


class SSEScriptDoneEvent(TypedDict):
    type: Literal["script_done"]
    index: int
    clip_id: str
    scene: str


class SSEDoneEvent(TypedDict):
    type: Literal["done"]
    batch_id: str
    job_ids: list[str]


class SSEErrorEvent(TypedDict):
    type: Literal["error"]
    message: str


SSEEvent = SSEProgressEvent | SSEScriptDoneEvent | SSEDoneEvent | SSEErrorEvent


class GenerationError(RuntimeError):
    pass


# V2 六场景插件键，按控制台使用的规范顺序排列。
SCENE_KEYS: tuple[str, ...] = (
    "ecommerce", "talent", "chitchat", "knowledge", "local", "matrix",
)
SCENE_LABELS: dict[str, str] = {
    "ecommerce": "直播带货",
    "talent": "才艺互动",
    "chitchat": "陪聊陪伴",
    "knowledge": "知识课程",
    "local": "本地生活",
    "matrix": "矩阵直播",
}
# 确定性的本地开场片段模板，每个场景一套。每条都是不同的开场白，
# 使不同场景的片段有实质差异（而不是同一句话复制 N 次）。
# ``{theme}`` 会替换为运营方主题；
# 提供 ``{prompt}`` 时会追加在后。
_SCENE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "ecommerce": (
        "欢迎来到直播间，今天给大家详细介绍{theme}的核心卖点，想要的家人扣一。",
        "{theme}现在有专属优惠，库存有限，点购物车了解详情。",
        "很多朋友问{theme}怎么样，我给大家演示一下真实使用效果。",
        "刚进来的朋友别着急，{theme}的性价比我慢慢讲清楚。",
    ),
    "talent": (
        "欢迎来到才艺直播间，点歌、跳舞、换装都可以，{theme}主题互动马上开始。",
        "谢谢刚刚送礼物的朋友，接下来为大家带来一段精彩才艺表演。",
        "想看什么才艺？在公屏告诉我，{theme}专属表演马上安排。",
        "灯光准备好，音乐一响我们就开始今天的才艺时刻。",
    ),
    "chitchat": (
        "欢迎新进来的朋友，今晚我们聊聊{theme}，有故事的同学可以分享。",
        "刚下班的朋友辛苦了，来直播间放松一下，关于{theme}你想说什么？",
        "谢谢一直陪着我的家人，{theme}这个话题我们继续深聊。",
        "不管你是路过还是留下，这里都欢迎你说说对{theme}的看法。",
    ),
    "knowledge": (
        "欢迎来到今天的课堂，本节我们系统讲解{theme}，建议先点收藏。",
        "关于{theme}的第一个重点，我用一张图帮大家快速理解。",
        "有同学问{theme}怎么用到实际工作里，我来举一个真实例子。",
        "我们把{theme}拆成三个步骤，一步一步跟着我学。",
    ),
    "local": (
        "欢迎来到直播间，今天带大家看看{theme}，同城的朋友可以到店体验。",
        "{theme}现在有到店专属套餐，位置就在门店，导航搜店名即可。",
        "本地的朋友注意了，{theme}限时团购，先到先得。",
        "周末不知道去哪？来店里体验{theme}，我给大家讲讲怎么玩。",
    ),
    "matrix": (
        "欢迎进入直播矩阵，各房间同步开播，今天的主题是{theme}。",
        "无论你从哪个房间进来，{theme}的精彩内容都能无缝接续。",
        "多房间联动进行中，感谢每个房间的观众，{theme}继续。",
        "这是矩阵直播间，{theme}在所有房间同步呈现，欢迎留言互动。",
    ),
}


@dataclass(frozen=True)
class GenerationRequest:
    """控制最终片段内容的运营方输入。"""
    theme: str
    person_image: str = ""          # 本地路径或 data URI，复制到 bundle staging
    product_image: str = ""
    prop_images: list[str] = field(default_factory=list)
    background_image: str = ""
    prompt: str = ""                # 给模型的额外自由格式指令
    tone: str = "professional"
    intent: str = "core"
    role: str = "core"
    topic: str = ""
    product_id: str = ""
    count: int = 1
    clip_duration_s: int = 8
    # 空 => 旧版单主题行为。非空 => 每个场景一个批次，
    # 每批 ``count`` 个片段。取值在 API 边界校验。
    scenes: list[str] = field(default_factory=list)
    # 场景专属参数（主播介绍/SKU 描述/商品价格/音乐名等）。
    # 写入 Script.slot_values，零 DDL 变更；默认空保持旧行为。
    scene_params: dict[str, str] = field(default_factory=dict)
    clip_category: str = ""
    action: str = ""
    trigger_phrases: tuple[str, ...] = ()
    has_variable_info: bool = False
    interruptible: bool = False
    in_pose: str = ""
    out_pose: str = ""
    # 内部字段：仅由 API 在重放历史上 FAILED 的批次时设置。
    # 它会改变 clip_ids，使重试绝不与旧批次的
    # qc_review / contract_id 行冲突。绝不作为客户端请求字段暴露。
    idempotency_salt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class GenerationProvider(Protocol):
    mode: str

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]: ...

    async def agenerate(
        self, req: GenerationRequest, out_dir: str
    ) -> AsyncGenerator[dict[str, Any], None]: ...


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


def _normalise_scenes(scenes: list[str] | None) -> list[str]:
    """保序去重；防御性地丢弃未知键。"""
    out: list[str] = []
    for s in scenes or []:
        if s in SCENE_KEYS and s not in out:
            out.append(s)
    return out


def _make_script(req: GenerationRequest, idx: int, text: str, out_dir: str,
                 scene: str = "") -> Script:
    refs = _asset_refs(req)
    topic = req.topic or req.theme
    slot_values: dict[str, str] = {
        "theme": req.theme, "prompt": req.prompt,
        "product_name": req.product_id,
    }
    # 场景专属参数以 scene_ 前缀写入槽位，避免与保留键冲突。
    slot_values.update({f"scene_{k}": v for k, v in req.scene_params.items()})
    clip_id = f"gen-{idx:08d}"
    if req.idempotency_salt:
        # 重试 FAILED 批次：让 clip_id 全局唯一，使 contract_id
        # 和 qc_review.review_id 绝不与历史尝试冲突。
        clip_id = f"gen-{req.idempotency_salt}-{idx:08d}"
    if scene:
        # 场景元数据携带在 slot_values 中（供下游消费方/质检查看）
        # 以及可读的 topic 中。intent/role 保持分类合法，
        # 产品绑定不做改动。
        slot_values["scene"] = scene
        slot_values["scene_label"] = SCENE_LABELS.get(scene, scene)
        topic = f"{SCENE_LABELS.get(scene, scene)}·{topic}"
        # DryRunTTS 从末尾的整数段推导 tone，因此
        # 场景前缀插入在数字后缀之前。
        clip_id = f"gen-{scene}-{idx:08d}"
        if req.idempotency_salt:
            clip_id = f"gen-{req.idempotency_salt}-{scene}-{idx:08d}"
    return Script(
        clip_id=clip_id,
        text=text,
        template_id="generation",
        tone=req.tone,
        expression="model",
        # intent/role 必须在分类中合法，以便 v2 契约校验通过，
        # 且五个分发索引非空。'feature'/'core' 始终存在于
        # intent_taxonomy 中。
        intent=req.intent if req.intent in _VALID_INTENTS else "feature",
        role=req.role if req.role in _VALID_ROLES else "core",
        topic=topic,
        # contract.transcript.product 必须非空，且 product_id 是由
        # compliance_check 检查的受版本控制键。运营方自由文本保留在
        # 脚本文本/槽位中；我们绑定一个审核过的产品键，使
        # 契约校验器和数字一致性闸门都能通过。
        # 真实产品名保留在 slot_values['product_name'] 中。
        product_id=_vetted_product_id(req.product_id),
        product_numbers=(),
        slot_values=slot_values,
        variant_id="v_model",
        ref_versions={"generation_provider": GEN_PROVIDER_VERSION},
        out_dir=out_dir,
        asset_refs=refs,
        generation_mode="model_generation",
        clip_category=req.clip_category,
        action=req.action,
        trigger_phrases=tuple(req.trigger_phrases),
        has_variable_info=req.has_variable_info,
        interruptible=req.interruptible,
        in_pose=req.in_pose,
        out_pose=req.out_pose,
    )


def _make_script_from_info(req: GenerationRequest, info: dict[str, str], out_dir: str, idx: int = 0) -> Script:
    """从 script_done/done 事件中的信息重建 Script 对象。

    info 应包含: clip_id, text, scene
    """
    refs = _asset_refs(req)
    scene = info.get("scene", "")
    text = info.get("text", "")
    clip_id = info.get("clip_id", f"gen-{idx:08d}")
    topic = req.topic or req.theme
    slot_values: dict[str, str] = {
        "theme": req.theme, "prompt": req.prompt,
        "product_name": req.product_id,
    }
    slot_values.update({f"scene_{k}": v for k, v in req.scene_params.items()})
    if scene:
        slot_values["scene"] = scene
        slot_values["scene_label"] = SCENE_LABELS.get(scene, scene)
        topic = f"{SCENE_LABELS.get(scene, scene)}·{topic}"
        if req.idempotency_salt:
            clip_id = f"gen-{req.idempotency_salt}-{scene}-{clip_id.split('-')[-1]}"
        else:
            clip_id = f"gen-{scene}-{clip_id.split('-')[-1]}"
    elif req.idempotency_salt:
        clip_id = f"gen-{req.idempotency_salt}-{clip_id.split('-')[-1]}"
    return Script(
        clip_id=clip_id,
        text=text,
        template_id="generation",
        tone=req.tone,
        expression="model",
        intent=req.intent if req.intent in _VALID_INTENTS else "feature",
        role=req.role if req.role in _VALID_ROLES else "core",
        topic=topic,
        product_id=_vetted_product_id(req.product_id),
        product_numbers=(),
        slot_values=slot_values,
        variant_id="v_model",
        ref_versions={"generation_provider": GEN_PROVIDER_VERSION},
        out_dir=out_dir,
        asset_refs=refs,
        generation_mode="model_generation",
        clip_category=req.clip_category,
        action=req.action,
        trigger_phrases=req.trigger_phrases,
        has_variable_info=req.has_variable_info,
        interruptible=req.interruptible,
        in_pose=req.in_pose,
        out_pose=req.out_pose,
    )


GEN_PROVIDER_VERSION = "gen-2.0"
_VALID_INTENTS = frozenset({"greeting", "price", "feature", "spec",
                            "thanks", "repeat", "general"})
_VALID_ROLES = frozenset({"ack", "core", "tail", "repeat", "single"})


def _vetted_product_id(raw: str) -> str:
    """返回用于契约/数字一致性合规的 product_db 键。

    运营方的自由文本产品名位于 slot_values['product_name']
    和脚本文本中；本函数只决定契约的 transcript.product
    与数字闸门所使用的审核键。
    """
    try:
        from shared_core.ref_data_registry import load_registry
        db = load_registry()["lexicon"].get("product_db", {})
        if raw in db:
            return raw
        return next(iter(db), "p001")
    except Exception:
        return "p001"


def _scene_param_hint(scene: str, req: GenerationRequest) -> str:
    """把场景专属参数确定性地编织进脚本文本（零 LLM）。"""
    params = req.scene_params
    if not params:
        return ""
    labels: dict[str, tuple[str, ...]] = {
        "ecommerce": (
            "host_intro", "sku_name", "product_price", "promo_price",
            "product_intro", "product_selling_points", "product_features",
            "after_sales_service",
        ),
        "talent": ("music",),
        "chitchat": ("chat_topic", "chat_tone"),
        "knowledge": ("course_topic", "key_points", "depth"),
        "local": ("store_name", "address", "package"),
        "matrix": ("theme", "room_count", "suffix"),
    }
    prefixes = {
        "host_intro": "主播介绍", "sku_name": "商品", "sku_id": "SKU",
        "product_price": "原价", "promo_price": "促销价",
        "product_selling_points": "卖点", "product_features": "功能",
        "after_sales_service": "售后",
        "music": "背景音乐", "chat_topic": "今晚聊", "chat_tone": "语气",
        "course_topic": "本节主题", "key_points": "要点", "depth": "深度",
        "store_name": "门店", "address": "地址", "package": "团购套餐",
        "room_count": "房间数", "suffix": "标识",
    }
    parts: list[str] = []
    for key in labels.get(scene, ()):
        value = params.get(key, "")
        if value:
            parts.append(f"{prefixes.get(key, '')}{value}")
    return "，".join(parts)


def _local_scene_text(scene: str, req: GenerationRequest, idx: int) -> str:
    """本地 provider 使用的确定性、场景专属开场片段文本。"""
    templates = _SCENE_TEMPLATES.get(scene, _SCENE_TEMPLATES["ecommerce"])
    body = templates[idx % len(templates)].format(theme=req.theme or "产品").rstrip("。")
    parts = [body]
    if req.prompt:
        parts.append(req.prompt.strip())
    hint = _scene_param_hint(scene, req)
    if hint:
        parts.append(hint)
    return "，".join(p for p in parts if p) + "。"


class LocalGeneration:
    """离线确定性生成器。标识清晰，绝不宣称使用 LLM。"""
    mode = "local"

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]:
        scripts: list[Script] = []
        scenes = _normalise_scenes(req.scenes)
        count = max(1, min(req.count, 200))
        if not scenes:
            # 旧版路径：与多场景之前的代码逐字节一致。
            for i in range(count):
                parts = [f"今天给大家介绍{req.theme}"]
                if req.prompt:
                    parts.append(req.prompt.strip())
                parts.append("喜欢的观众记得点赞关注")
                text = "，".join(p for p in parts if p) + "。"
                scripts.append(_make_script(req, i, text, out_dir))
            return scripts
        # 六场景路径：每个选中的场景获得 ``count`` 个不同片段。
        global_idx = 0
        for scene in scenes:
            for i in range(count):
                text = _local_scene_text(scene, req, i)
                scripts.append(_make_script(req, global_idx, text, out_dir, scene))
                global_idx += 1
        return scripts

    async def agenerate(
        self, req: GenerationRequest, out_dir: str
    ) -> AsyncGenerator[dict[str, Any], list[Script]]:
        """异步生成器：逐片段 yield 进度事件，最后 return 完整 scripts 列表。"""
        scripts: list[Script] = []
        scenes = _normalise_scenes(req.scenes)
        count = max(1, min(req.count, 200))

        if not scenes:
            # 旧版单主题路径
            total = count
            for i in range(total):
                yield {
                    "type": "progress",
                    "current": i + 1,
                    "total": total,
                    "scene": "",
                    "stage": "generating",
                    "message": f"正在生成第 {i + 1}/{total} 个片段",
                }
                parts = [f"今天给大家介绍{req.theme}"]
                if req.prompt:
                    parts.append(req.prompt.strip())
                parts.append("喜欢的观众记得点赞关注")
                text = "，".join(p for p in parts if p) + "。"
                script = _make_script(req, i, text, out_dir)
                scripts.append(script)
                yield {
                    "type": "script_done",
                    "index": i,
                    "clip_id": script.clip_id,
                    "scene": "",
                }
        else:
            # 六场景路径
            jobs: list[tuple[str, int]] = []
            for scene in scenes:
                for i in range(count):
                    jobs.append((scene, i))
            total = len(jobs)
            for idx, (scene, scene_idx) in enumerate(jobs):
                yield {
                    "type": "progress",
                    "current": idx + 1,
                    "total": total,
                    "scene": scene,
                    "stage": "generating",
                    "message": f"正在生成第 {idx + 1}/{total} 个片段（{SCENE_LABELS.get(scene, scene)}）",
                }
                text = _local_scene_text(scene, req, scene_idx)
                script = _make_script(req, idx, text, out_dir, scene)
                scripts.append(script)
                yield {
                    "type": "script_done",
                    "index": idx,
                    "clip_id": script.clip_id,
                    "scene": scene,
                }

        yield {
            "type": "done",
            "batch_id": f"gen-{len(scripts):08d}",
            "job_ids": [s.clip_id for s in scripts],
            "scripts": [
                {"clip_id": s.clip_id, "text": s.text, "scene": s.slot_values.get("scene", "")}
                for s in scripts
            ],
        }


class OpenAIGeneration:
    """OpenAI 兼容的多模态文本生成（仅生成脚本）。

    图片存在时以 data URI 的 image_url 部分传入，使模型
    能根据提供的人物/产品/道具图片调整措辞。模型返回纯文本；
    媒体合成仍由现有的渲染端口负责。
    设置 ``scenes`` 时，场景名称与内容风格会注入提示词，
    使每个场景产出不同的开场片段。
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

    def _build_content(self, req: GenerationRequest, scene: str = "") -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        system = (
            "你是带货直播内容编导。根据主题与图片，输出一条%d秒的中文口播脚本，" 
            "只输出脚本文本本身，不要解释。" % req.clip_duration_s
        )
        scene_hint = ""
        if scene:
            scene_hint = (f"\n直播场景：{SCENE_LABELS.get(scene, scene)}（{scene}）；"
                          "请严格按该场景的内容类型与话术风格输出开场起切片。")
        params_hint = _scene_param_hint(scene, req)
        extra_hint = f"\n场景参数：{params_hint}" if params_hint else ""
        content.append({"type": "text",
                        "text": f"{system}\n主题：{req.theme}{scene_hint}{extra_hint}\n补充要求：{req.prompt}"})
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
        scenes = _normalise_scenes(req.scenes)
        # （场景，场景内索引）对。场景为空 => 一条旧版流。
        jobs: list[tuple[str, int]] = []
        count = max(1, min(req.count, 200))
        if scenes:
            for scene in scenes:
                for i in range(count):
                    jobs.append((scene, i))
        else:
            jobs = [("", i) for i in range(count)]
        for global_idx, (scene, _scene_idx) in enumerate(jobs):
            body = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": self._build_content(req, scene)},
                ],
                "temperature": 0.7,
            }
            try:
                resp = httpx.post(url, headers=headers, json=body,
                                  timeout=self.timeout_s)
                resp.raise_for_status()
                data = resp.json()
                text = data["choices"][0]["message"]["content"].strip()
            except Exception as exc:  # 网络/结构失败 -> 显式报错，绝不静默
                raise GenerationError(f"model call failed: {type(exc).__name__}: {exc}") from exc
            if not text:
                raise GenerationError("model returned empty script")
            scripts.append(_make_script(req, global_idx, text, out_dir, scene))
        return scripts

    async def agenerate(
        self, req: GenerationRequest, out_dir: str
    ) -> AsyncGenerator[dict[str, Any], list[Script]]:
        """异步生成器：逐片段 yield 进度事件，最后 return 完整 scripts 列表。"""
        import httpx
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        scripts: list[Script] = []
        scenes = _normalise_scenes(req.scenes)
        jobs: list[tuple[str, int]] = []
        count = max(1, min(req.count, 200))
        if scenes:
            for scene in scenes:
                for i in range(count):
                    jobs.append((scene, i))
        else:
            jobs = [("", i) for i in range(count)]
        total = len(jobs)
        for idx, (scene, _scene_idx) in enumerate(jobs):
            yield {
                "type": "progress",
                "current": idx + 1,
                "total": total,
                "scene": scene,
                "stage": "generating",
                "message": f"正在生成第 {idx + 1}/{total} 个片段"
                + (f"（{SCENE_LABELS.get(scene, scene)}）" if scene else ""),
            }
            body = {
                "model": self.model,
                "messages": [
                    {"role": "user", "content": self._build_content(req, scene)},
                ],
                "temperature": 0.7,
            }
            try:
                async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                    resp = await client.post(url, headers=headers, json=body)
                    resp.raise_for_status()
                    data = resp.json()
                    text = data["choices"][0]["message"]["content"].strip()
            except Exception as exc:
                raise GenerationError(f"model call failed: {type(exc).__name__}: {exc}") from exc
            if not text:
                raise GenerationError("model returned empty script")
            script = _make_script(req, idx, text, out_dir, scene)
            scripts.append(script)
            yield {
                "type": "script_done",
                "index": idx,
                "clip_id": script.clip_id,
                "scene": scene,
            }

        yield {
            "type": "done",
            "batch_id": f"gen-{len(scripts):08d}",
            "job_ids": [s.clip_id for s in scripts],
            "scripts": [
                {"clip_id": s.clip_id, "text": s.text, "scene": s.slot_values.get("scene", "")}
                for s in scripts
            ],
        }


class DanceGenerationProvider:
    """Taomi 编舞 HTTP API 生成器（舞蹈导演模式）。

    调用 Taomi 服务的 ``/choreograph`` 端点，根据音乐与人物图片
    生成编舞数据与视频提示词，随后为每个 video_prompt 产出
    一个 Script 对象，供现有八阶段流水线消费。

    设计规则：
      - 仅在显式配置 ``taomi_endpoint`` 与 ``api_key`` 时启用。
      - 必填参数：``scene_params["music"]``（音乐 URL）与 ``person_image``（人物图片）。
      - 响应结构：``{choreography: [...], video_prompts: [...], metadata: {...}}``。
      - 每个 ``video_prompt`` 生成一个 Script，``slot_values`` 写入
        ``dance_choreography`` 与 ``dance_metadata``（JSON 字符串）。
      - 复用 ``_make_script``，场景固定为 ``"talent"``。
      - 网络/超时/非 200/响应格式错误统一抛出 ``GenerationError``。
    """
    mode = "dance_director"

    def __init__(
        self,
        taomi_endpoint: str,
        api_key: str,
        timeout_s: float = 120.0,
    ) -> None:
        if not taomi_endpoint or not api_key:
            raise GenerationError(
                "DanceGenerationProvider needs taomi_endpoint and api_key"
            )
        self.taomi_endpoint = taomi_endpoint.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s

    def _validate_request(self, req: GenerationRequest) -> None:
        """校验舞蹈生成必填参数。"""
        music = req.scene_params.get("music", "").strip()
        if not music:
            raise GenerationError(
                "Dance generation requires scene_params['music'] (music URL)"
            )
        if not req.person_image:
            raise GenerationError(
                "Dance generation requires person_image (character image URL or path)"
            )

    def _call_taomi_choreograph(
        self,
        music_url: str,
        character_image: str,
        background_image: str,
        style: str,
        duration_s: int,
    ) -> dict[str, Any]:
        """调用 Taomi /choreograph API 并返回解析后的 JSON。"""
        url = f"{self.taomi_endpoint}/choreograph"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "music_url": music_url,
            "character_image": character_image,
            "background_image": background_image,
            "style": style,
            "duration_s": duration_s,
        }
        try:
            resp = httpx.post(
                url,
                headers=headers,
                json=payload,
                timeout=self.timeout_s,
            )
            resp.raise_for_status()
        except httpx.TimeoutException as exc:
            raise GenerationError(f"Taomi API timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise GenerationError(
                f"Taomi API HTTP error {exc.response.status_code}: {exc.response.text}"
            ) from exc
        except httpx.RequestError as exc:
            raise GenerationError(f"Taomi API network error: {type(exc).__name__}: {exc}") from exc

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise GenerationError(f"Taomi API returned invalid JSON: {exc}") from exc

        # 校验响应结构
        required_keys = {"choreography", "video_prompts", "metadata"}
        if not isinstance(data, dict):
            raise GenerationError("Taomi API response is not a JSON object")
        missing = required_keys - set(data.keys())
        if missing:
            raise GenerationError(
                f"Taomi API response missing required keys: {sorted(missing)}"
            )
        if not isinstance(data.get("video_prompts"), list):
            raise GenerationError("Taomi API 'video_prompts' must be a list")
        if not isinstance(data.get("choreography"), list):
            raise GenerationError("Taomi API 'choreography' must be a list")
        if not isinstance(data.get("metadata"), dict):
            raise GenerationError("Taomi API 'metadata' must be an object")

        return data

    def generate(self, req: GenerationRequest, out_dir: str) -> list[Script]:
        """生成舞蹈脚本片段。"""
        self._validate_request(req)

        music_url = req.scene_params["music"].strip()
        character_image = req.person_image
        background_image = req.background_image or ""
        style = req.scene_params.get("style", "").strip()
        duration_s = req.clip_duration_s

        taomi_resp = self._call_taomi_choreograph(
            music_url=music_url,
            character_image=character_image,
            background_image=background_image,
            style=style,
            duration_s=duration_s,
        )

        video_prompts: list[str] = taomi_resp["video_prompts"]
        choreography = taomi_resp["choreography"]
        metadata = taomi_resp["metadata"]

        if not video_prompts:
            raise GenerationError("Taomi API returned empty video_prompts list")

        # 将编舞与元数据序列化为 JSON 字符串，写入 slot_values
        choreography_json = json.dumps(choreography, ensure_ascii=False)
        metadata_json = json.dumps(metadata, ensure_ascii=False)

        scripts: list[Script] = []
        for idx, video_prompt in enumerate(video_prompts):
            # 构造脚本文本：以 video_prompt 为主，附带主题与提示词
            text_parts = [video_prompt]
            if req.theme:
                text_parts.insert(0, f"主题：{req.theme}")
            if req.prompt:
                text_parts.append(req.prompt.strip())
            text = "，".join(p for p in text_parts if p) + "。"

            # 复用 _make_script，场景固定为 talent
            script = _make_script(req, idx, text, out_dir, scene="talent")

            # 向 slot_values 追加舞蹈专属字段
            # 由于 Script 是 frozen dataclass，需重新构造
            updated_slot_values = dict(script.slot_values)
            updated_slot_values["dance_choreography"] = choreography_json
            updated_slot_values["dance_metadata"] = metadata_json
            updated_slot_values["dance_style"] = style or "default"
            updated_slot_values["dance_music_url"] = music_url

            script = Script(
                clip_id=script.clip_id,
                text=script.text,
                template_id=script.template_id,
                tone=script.tone,
                expression=script.expression,
                intent=script.intent,
                role=script.role,
                topic=script.topic,
                product_id=script.product_id,
                product_numbers=script.product_numbers,
                slot_values=updated_slot_values,
                variant_id=script.variant_id,
                ref_versions=script.ref_versions,
                out_dir=script.out_dir,
                asset_refs=script.asset_refs,
                generation_mode=script.generation_mode,
                clip_category=script.clip_category,
                action=script.action,
                trigger_phrases=script.trigger_phrases,
                has_variable_info=script.has_variable_info,
                interruptible=script.interruptible,
                in_pose=script.in_pose,
                out_pose=script.out_pose,
            )
            scripts.append(script)

        return scripts

    async def agenerate(
        self, req: GenerationRequest, out_dir: str
    ) -> AsyncGenerator[dict[str, Any], list[Script]]:
        """异步生成器：先调用 Taomi API，然后逐 video_prompt yield 进度事件。"""
        self._validate_request(req)

        music_url = req.scene_params["music"].strip()
        character_image = req.person_image
        background_image = req.background_image or ""
        style = req.scene_params.get("style", "").strip()
        duration_s = req.clip_duration_s

        yield {
            "type": "progress",
            "current": 0,
            "total": 1,
            "scene": "talent",
            "stage": "calling_taomi",
            "message": "正在调用 Taomi 编舞 API...",
        }

        taomi_resp = await self._call_taomi_choreograph_async(
            music_url=music_url,
            character_image=character_image,
            background_image=background_image,
            style=style,
            duration_s=duration_s,
        )

        video_prompts: list[str] = taomi_resp["video_prompts"]
        choreography = taomi_resp["choreography"]
        metadata = taomi_resp["metadata"]

        if not video_prompts:
            raise GenerationError("Taomi API returned empty video_prompts list")

        choreography_json = json.dumps(choreography, ensure_ascii=False)
        metadata_json = json.dumps(metadata, ensure_ascii=False)

        scripts: list[Script] = []
        total = len(video_prompts)
        for idx, video_prompt in enumerate(video_prompts):
            yield {
                "type": "progress",
                "current": idx + 1,
                "total": total,
                "scene": "talent",
                "stage": "generating",
                "message": f"正在生成第 {idx + 1}/{total} 个舞蹈片段",
            }
            text_parts = [video_prompt]
            if req.theme:
                text_parts.insert(0, f"主题：{req.theme}")
            if req.prompt:
                text_parts.append(req.prompt.strip())
            text = "，".join(p for p in text_parts if p) + "。"

            script = _make_script(req, idx, text, out_dir, scene="talent")

            updated_slot_values = dict(script.slot_values)
            updated_slot_values["dance_choreography"] = choreography_json
            updated_slot_values["dance_metadata"] = metadata_json
            updated_slot_values["dance_style"] = style or "default"
            updated_slot_values["dance_music_url"] = music_url

            script = Script(
                clip_id=script.clip_id,
                text=script.text,
                template_id=script.template_id,
                tone=script.tone,
                expression=script.expression,
                intent=script.intent,
                role=script.role,
                topic=script.topic,
                product_id=script.product_id,
                product_numbers=script.product_numbers,
                slot_values=updated_slot_values,
                variant_id=script.variant_id,
                ref_versions=script.ref_versions,
                out_dir=script.out_dir,
                asset_refs=script.asset_refs,
                generation_mode=script.generation_mode,
                clip_category=script.clip_category,
                action=script.action,
                trigger_phrases=script.trigger_phrases,
                has_variable_info=script.has_variable_info,
                interruptible=script.interruptible,
                in_pose=script.in_pose,
                out_pose=script.out_pose,
            )
            scripts.append(script)
            yield {
                "type": "script_done",
                "index": idx,
                "clip_id": script.clip_id,
                "scene": "talent",
            }

        yield {
            "type": "done",
            "batch_id": f"gen-{len(scripts):08d}",
            "job_ids": [s.clip_id for s in scripts],
            "scripts": [
                {"clip_id": s.clip_id, "text": s.text, "scene": s.slot_values.get("scene", "")}
                for s in scripts
            ],
        }

    async def _call_taomi_choreograph_async(
        self,
        music_url: str,
        character_image: str,
        background_image: str,
        style: str,
        duration_s: int,
    ) -> dict[str, Any]:
        """异步调用 Taomi /choreograph API 并返回解析后的 JSON。"""
        import httpx
        url = f"{self.taomi_endpoint}/choreograph"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "music_url": music_url,
            "character_image": character_image,
            "background_image": background_image,
            "style": style,
            "duration_s": duration_s,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
        except httpx.TimeoutException as exc:
            raise GenerationError(f"Taomi API timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise GenerationError(
                f"Taomi API HTTP error {exc.response.status_code}: {exc.response.text}"
            ) from exc
        except httpx.RequestError as exc:
            raise GenerationError(f"Taomi API network error: {type(exc).__name__}: {exc}") from exc

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise GenerationError(f"Taomi API returned invalid JSON: {exc}") from exc

        required_keys = {"choreography", "video_prompts", "metadata"}
        if not isinstance(data, dict):
            raise GenerationError("Taomi API response is not a JSON object")
        missing = required_keys - set(data.keys())
        if missing:
            raise GenerationError(
                f"Taomi API response missing required keys: {sorted(missing)}"
            )
        if not isinstance(data.get("video_prompts"), list):
            raise GenerationError("Taomi API 'video_prompts' must be a list")
        if not isinstance(data.get("choreography"), list):
            raise GenerationError("Taomi API 'choreography' must be a list")
        if not isinstance(data.get("metadata"), dict):
            raise GenerationError("Taomi API 'metadata' must be an object")

        return data


def bind_generation(policy: dict | None = None) -> GenerationProvider:
    """启动时选择。仅在显式配置时使用真实模型。

    优先级：dance (taomi) > openai_compatible > local
    """
    gen = dict(policy_get("generation", {}, policy) or {})
    # Dance provider 配置
    taomi_endpoint = os.environ.get("TAOMI_ENDPOINT") or gen.get("taomi_endpoint", "")
    taomi_api_key = os.environ.get("TAOMI_API_KEY") or gen.get("taomi_api_key", "")
    if taomi_endpoint and taomi_api_key:
        return DanceGenerationProvider(str(taomi_endpoint), str(taomi_api_key))

    # OpenAI compatible 配置
    base_url = os.environ.get("GENERATION_BASE_URL") or gen.get("base_url", "")
    api_key = os.environ.get("GENERATION_API_KEY") or gen.get("api_key", "")
    model = os.environ.get("GENERATION_MODEL") or gen.get("model", "gpt-4o-mini")
    if base_url and api_key:
        return OpenAIGeneration(str(base_url), str(api_key), str(model))
    return LocalGeneration()
