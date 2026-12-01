"""播出导演场景注册表：场景 -> 切片库版本 + 事件库文件。

纯配置层：只读 config/scenes.json 与 config/scene_events/*.json，
不持有运行时状态、不访问数据库、不导入 Web 框架。新增场景只需在
注册表追加一项并放入对应事件库文件，调度内核无需改动。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

SCENES_FILE = "scenes.json"
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


@dataclass(frozen=True)
class EventPreset:
    key: str
    label: str
    text: str
    intent: str

    def as_dict(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label,
                "text": self.text, "intent": self.intent}


@dataclass(frozen=True)
class SceneConfig:
    key: str
    label: str
    bundle_version: str | None
    event_library: str | None
    presets: tuple[EventPreset, ...] = ()

    @property
    def configured(self) -> bool:
        return self.bundle_version is not None

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            "bundle_version": self.bundle_version,
            "event_library": self.event_library,
            "configured": self.configured,
            "events": [p.as_dict() for p in self.presets],
        }


@dataclass(frozen=True)
class SceneCatalog:
    default_scene: str
    scenes: tuple[SceneConfig, ...]

    def get(self, key: str) -> SceneConfig:
        for scene in self.scenes:
            if scene.key == key:
                return scene
        raise KeyError(f"unknown scene: {key}")

    def find_by_bundle(self, version: str | None) -> SceneConfig | None:
        if not version:
            return None
        for scene in self.scenes:
            if scene.bundle_version == version:
                return scene
        return None

    def as_dict(self, current_scene: str) -> dict[str, object]:
        return {
            "default_scene": self.default_scene,
            "current_scene": current_scene,
            "scenes": [scene.as_dict() for scene in self.scenes],
        }


def _as_object(value: object, context: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be an object")
    mapping = cast(dict[object, object], value)
    return {str(k): v for k, v in mapping.items()}


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read scene config {path}: {exc}") from exc
    return _as_object(payload, f"scene config root {path}")


def _as_list(value: object, context: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"{context} must be a list")
    return cast(list[object], value)


def _require_str(data: dict[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context}.{key} must be a non-empty string")
    return value.strip()


def _optional_str(data: dict[str, object], key: str, context: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{context}.{key} must be a string or null")
    return value.strip() or None


def _load_presets(root: Path, library: str | None, scene_key: str) -> tuple[EventPreset, ...]:
    if library is None:
        return ()
    path = (root / library).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"event_library escapes config dir: {library}")
    data = _read_json(path)
    owner = _require_str(data, "scene", str(path))
    if owner != scene_key:
        raise ValueError(f"event_library {library} belongs to {owner}, not {scene_key}")
    items = _as_list(data.get("presets"), f"{path}.presets")
    presets: list[EventPreset] = []
    for index, item in enumerate(items):
        context = f"{path}.presets[{index}]"
        entry = _as_object(item, context)
        text = entry.get("text")
        if not isinstance(text, str):
            raise ValueError(f"{context}.text must be a string")
        presets.append(EventPreset(
            key=_require_str(entry, "key", context),
            label=_require_str(entry, "label", context),
            text=text,
            intent=_require_str(entry, "intent", context),
        ))
    return tuple(presets)


def _parse_scene(root: Path, item: object, seen: set[str]) -> SceneConfig:
    data = _as_object(item, "scenes.json.scenes[]")
    key = _require_str(data, "key", "scenes.json.scenes[]")
    if not _KEY_RE.fullmatch(key):
        raise ValueError(f"invalid scene key: {key}")
    if key in seen:
        raise ValueError(f"duplicate scene key: {key}")
    seen.add(key)
    label = _require_str(data, "label", f"scene {key}")
    version = _optional_str(data, "bundle_version", f"scene {key}")
    if version is not None and not _VERSION_RE.fullmatch(version):
        raise ValueError(f"scene {key} has invalid bundle_version: {version}")
    library = _optional_str(data, "event_library", f"scene {key}")
    return SceneConfig(key=key, label=label, bundle_version=version,
                       event_library=library, presets=_load_presets(root, library, key))


def load_catalog(config_dir: str | Path) -> SceneCatalog:
    root = Path(config_dir).resolve()
    data = _read_json(root / SCENES_FILE)
    default = _require_str(data, "default_scene", SCENES_FILE)
    raw_scenes = _as_list(data.get("scenes"), "scenes.json.scenes")
    if not raw_scenes:
        raise ValueError("scenes.json.scenes must be a non-empty list")
    seen: set[str] = set()
    scenes = tuple(_parse_scene(root, item, seen) for item in raw_scenes)
    if default not in seen:
        raise ValueError(f"default_scene {default} is not registered")
    return SceneCatalog(default_scene=default, scenes=scenes)
