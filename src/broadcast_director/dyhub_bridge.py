"""DyHub Webhook 回调桥接：验签、镜像防环、DanmakuEvent → EventRequest 字段。

本模块不写数据库、不做调度决策；只把 dyhub 的标准事件翻译成 B 侧
``EventRequest`` 可接受的最小字段集，随后复用 ``/api/event`` 的共享处理链。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request

from .realism import _infer_intent

_ALLOWED_TYPES = frozenset({
    "chat", "gift", "member", "like", "follow", "room", "roomStatus", "unknown",
})


def enabled() -> bool:
    return os.environ.get("DYHUB_INTEGRATION_ENABLED", "false").strip().lower() in {
        "1", "true", "yes",
    }


def infer_intent_enabled() -> bool:
    return os.environ.get("DYHUB_INFER_INTENT", "false").strip().lower() in {
        "1", "true", "yes",
    }


def secret() -> str:
    return os.environ.get("DYHUB_CALLBACK_SECRET", "").strip()


def verify_signature(raw: bytes, signature: str, expected: str) -> bool:
    if not expected or not signature.startswith("sha256="):
        return False
    digest = signature.split("=", 1)[1]
    mac = hmac.new(expected.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, digest)


def parse_payload(raw: bytes) -> dict[str, object] | None:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def is_mirror(ev: dict[str, object]) -> bool:
    return ev.get("platform") == "livehub" or ev.get("rawMethod") == "livehub.mirror"


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return 0


def _parts_text(parts: object) -> str:
    if not isinstance(parts, list):
        return ""
    chunks: list[str] = []
    for item in parts:
        if not isinstance(item, dict):
            continue
        text = _as_str(item.get("text"))
        if text:
            chunks.append(text)
            continue
        name = _as_str(item.get("name"))
        if name:
            chunks.append(f"[{name}]")
    return "".join(chunks)


def to_event_fields(
    ev: dict[str, object], *, infer_intent: bool = False,
) -> dict[str, str | int | None] | None:
    etype = _as_str(ev.get("type"))
    if etype not in _ALLOWED_TYPES:
        return None
    data = ev.get("data")
    if not isinstance(data, dict):
        return None
    event_id = _as_str(ev.get("id")).strip()
    if not event_id:
        return None
    room_id = _as_str(ev.get("roomId")).strip() or "default"
    occurred = _as_int(ev.get("ts")) or _as_int(ev.get("receivedAt")) or 0

    user_obj = ev.get("user")
    nickname = "user"
    if isinstance(user_obj, dict):
        nickname = _as_str(user_obj.get("nickname")) or _as_str(user_obj.get("id")) or "user"

    kind = ""
    text = ""
    if etype == "chat":
        kind = "chat"
        text = _as_str(data.get("content")) or _parts_text(data.get("parts"))
        if not text.strip():
            return None
        text = text[:200]
    elif etype == "gift":
        kind = "gift"
        name = _as_str(data.get("giftName")) or "礼物"
        count = _as_int(data.get("repeatCount")) or 1
        text = f"{name}x{count}"
    elif etype == "member":
        kind = "enter"
        text = f"{nickname} 来了"
    elif etype == "like":
        kind = "like"
        text = ""
    elif etype == "follow":
        kind = "follow"
        text = nickname
    else:
        return None

    fields: dict[str, str | int | None] = {
        "source": "dyhub",
        "upstream_event_id": event_id,
        "kind": kind,
        "user": nickname,
        "text": text,
        "room_id": room_id,
        "occurred_at_ms": occurred,
    }
    if infer_intent:
        fields["intent"] = _infer_intent(kind, text)
    return fields


def api_base() -> str:
    return os.environ.get("DYHUB_API_BASE", "http://127.0.0.1:8757").strip().rstrip("/")


def callback_url() -> str:
    return os.environ.get(
        "DYHUB_CALLBACK_URL", "http://127.0.0.1:8766/api/dyhub/callback",
    ).strip()


def _request_json(
    method: str, path: str, body: dict[str, object] | None = None,
) -> tuple[int, dict[str, object]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        api_base() + path, data=data, method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=3) as response:
        payload = json.loads(response.read() or b"{}")
    return response.status, payload if isinstance(payload, dict) else {}


def register_stream_callback(room_id: str) -> tuple[bool, str]:
    """在推流成功后幂等注册 Webhook；任何失败都不影响推流本身。"""
    if not enabled():
        return False, "integration disabled"
    expected = secret()
    if not expected:
        return False, "DYHUB_CALLBACK_SECRET not configured"
    room = room_id.strip() or os.environ.get("DYHUB_ROOM_ID", "").strip()
    if not room:
        return False, "room id missing"
    url = callback_url()
    types = ["chat", "gift", "member", "like", "follow"]
    try:
        _status, listed = _request_json("GET", "/api/webhooks")
        targets = listed.get("webhooks")
        if isinstance(targets, list):
            for target in targets:
                if not isinstance(target, dict):
                    continue
                if target.get("url") == url and str(target.get("roomId", "")) == room:
                    return True, "already registered"
        _status, created = _request_json("POST", "/api/webhooks", {
            "roomId": room, "url": url, "secret": expected, "types": types,
        })
        if created.get("ok") is True:
            return True, "registered"
        return False, str(created.get("error") or "registration rejected")
    except urllib.error.HTTPError as exc:
        return False, f"dyhub HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return False, f"dyhub unreachable: {type(exc).__name__}"
