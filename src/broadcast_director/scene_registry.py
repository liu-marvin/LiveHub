"""播出导演场景注册表：场景 -> Bundle 分组列表 + 事件库文件。

配置层：只读 config/scenes.json 与 config/scene_events/*.json，
不持有运行时状态、不访问数据库、不导入 Web 框架。新增场景只需在
注册表追加一项并放入对应事件库文件，调度内核无需改动。

每个场景包含多个 bundle_group（如 talent 场景的 music/dance 分组），
每个 bundle_group 绑定一个 bundle_version。场景切换时会合并该场景
所有 bundle_group 的 clips 并重建合并索引。

唯一的例外是 ``write_bundle_group_version``：素材导入会产生新的
bundle，必须登记回场景的 bundle_group，否则它只是磁盘上的孤儿目录，
场景切换不会加载它。该函数是唯一的写入入口，写回采用 tmp + os.replace。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import cast

SCENES_FILE = "scenes.json"
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_GROUP_NAME_RE = re.compile(r"^[一-龥a-zA-Z][一-龥a-zA-Z0-9_-]{0,31}$")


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
class BundleGroupConfig:
    """Bundle 分组配置：名称 + 版本号（可为空，表示未配置）"""
    name: str
    bundle_version: str  # 空字符串表示未配置
    idle_enter: str = "fade"
    transition: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "name": self.name,
            "bundle_version": self.bundle_version or None,
            "idle_enter": self.idle_enter,
        }
        if self.transition is not None:
            result["transition"] = dict(self.transition)
        return result


@dataclass(frozen=True)
class SceneConfig:
    key: str
    label: str
    bundle_groups: tuple[BundleGroupConfig, ...]
    event_library: str | None
    presets: tuple[EventPreset, ...] = ()
    # 冷场策略与阈值：config/scenes.json 是唯一来源
    cold_scene_strategy: str = "round_robin"  # round_robin | weighted | fixed_sequence | disabled
    cold_scene_config: dict | None = None
    cold_scene_trigger_ms: int = 30000
    cold_scene_min_interval_ms: int = 60000

    @property
    def configured(self) -> bool:
        """场景是否已配置：至少有一个 bundle_group 有非空版本号"""
        return any(g.bundle_version for g in self.bundle_groups)

    @property
    def bundle_versions(self) -> tuple[str, ...]:
        """获取所有非空的 bundle_version"""
        return tuple(g.bundle_version for g in self.bundle_groups if g.bundle_version)

    @property
    def primary_bundle_version(self) -> str | None:
        """获取主 bundle_version（第一个有版本的分组），用于兼容旧接口"""
        for g in self.bundle_groups:
            if g.bundle_version:
                return g.bundle_version
        return None

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            # 兼容旧契约：主 bundle 版本（第一个已配置分组）
            "bundle_version": self.primary_bundle_version,
            "bundle_groups": [g.as_dict() for g in self.bundle_groups],
            "bundle_versions": list(self.bundle_versions),
            "primary_bundle_version": self.primary_bundle_version,
            "event_library": self.event_library,
            "configured": self.configured,
            "events": [p.as_dict() for p in self.presets],
            "cold_scene_strategy": self.cold_scene_strategy,
            "cold_scene_config": self.cold_scene_config,
            "cold_scene_trigger_ms": self.cold_scene_trigger_ms,
            "cold_scene_min_interval_ms": self.cold_scene_min_interval_ms,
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
            if version in scene.bundle_versions:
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
        intent = entry.get("intent")
        if not isinstance(intent, str):
            raise ValueError(f"{context}.intent must be a string")
        presets.append(EventPreset(
            key=_require_str(entry, "key", context),
            label=_require_str(entry, "label", context),
            text=text,
            intent=intent.strip(),
        ))
    return tuple(presets)


def _parse_bundle_groups(data: dict[str, object], context: str) -> tuple[BundleGroupConfig, ...]:
    """解析 bundle_groups 数组，兼容旧版单一 bundle_version 字段

    bundle_version 可为 null/空字符串，表示该分组暂未配置版本。
    """
    groups: list[BundleGroupConfig] = []

    # 新版：bundle_groups 数组
    raw_groups = data.get("bundle_groups")
    if raw_groups is not None:
        if not isinstance(raw_groups, list):
            raise ValueError(f"{context}.bundle_groups must be a list")
        for idx, item in enumerate(raw_groups):
            gctx = f"{context}.bundle_groups[{idx}]"
            gdata = _as_object(item, gctx)
            name = _require_str(gdata, "name", gctx)
            if not _GROUP_NAME_RE.fullmatch(name):
                raise ValueError(f"{gctx}.name invalid: {name}")
            version = _optional_str(gdata, "bundle_version", gctx)
            if version is not None and not _VERSION_RE.fullmatch(version):
                raise ValueError(f"{gctx}.bundle_version invalid: {version}")
            idle_enter = _optional_str(gdata, "idle_enter", gctx) or "fade"
            transition_raw = gdata.get("transition")
            transition = dict(transition_raw) if isinstance(transition_raw, dict) else None
            groups.append(BundleGroupConfig(
                name=name,
                bundle_version=version or "",
                idle_enter=idle_enter,
                transition=transition,
            ))
        return tuple(groups)

    # 兼容旧版：单一 bundle_version 字段 -> 转为 default 分组
    version = _optional_str(data, "bundle_version", context)
    if version is not None:
        if not _VERSION_RE.fullmatch(version):
            raise ValueError(f"{context}.bundle_version invalid: {version}")
        groups.append(BundleGroupConfig(name="default", bundle_version=version))

    return tuple(groups)


def _parse_scene(root: Path, item: object, seen: set[str]) -> SceneConfig:
    data = _as_object(item, "scenes.json.scenes[]")
    key = _require_str(data, "key", "scenes.json.scenes[]")
    if not _KEY_RE.fullmatch(key):
        raise ValueError(f"invalid scene key: {key}")
    if key in seen:
        raise ValueError(f"duplicate scene key: {key}")
    seen.add(key)
    label = _require_str(data, "label", f"scene {key}")
    bundle_groups = _parse_bundle_groups(data, f"scene {key}")
    library = _optional_str(data, "event_library", f"scene {key}")
    # 冷场策略与阈值：config/scenes.json 是唯一来源，缺失时回退到默认值
    cold_scene_strategy = _optional_str(data, "cold_scene_strategy", f"scene {key}") or "round_robin"
    cold_scene_config_raw = data.get("cold_scene_config")
    cold_scene_config = cold_scene_config_raw if isinstance(cold_scene_config_raw, dict) else None
    trigger_raw = data.get("cold_scene_trigger_ms")
    interval_raw = data.get("cold_scene_min_interval_ms")
    trigger_ms = (trigger_raw if isinstance(trigger_raw, int)
                  and not isinstance(trigger_raw, bool) and trigger_raw >= 0 else 30000)
    interval_ms = (interval_raw if isinstance(interval_raw, int)
                   and not isinstance(interval_raw, bool) and interval_raw >= 0 else 60000)
    return SceneConfig(key=key, label=label, bundle_groups=bundle_groups,
                       event_library=library, presets=_load_presets(root, library, key),
                       cold_scene_strategy=cold_scene_strategy,
                       cold_scene_config=cold_scene_config,
                       cold_scene_trigger_ms=trigger_ms,
                       cold_scene_min_interval_ms=interval_ms)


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


def write_bundle_group_version(config_dir: str | Path, scene_key: str,
                               group_name: str, bundle_version: str) -> Path:
    """把 bundle 版本登记到场景的某个 bundle_group（原子写回 scenes.json）。

    场景 -> bundle 的映射以本文件为准：场景切换只按这里声明的
    bundle_group 解析资源集合，因此素材导入产生的新 bundle 必须写回
    这里，才会在下次切换时被加载。分组不存在时追加到该场景末尾。
    """
    root = Path(config_dir).resolve()
    path = root / SCENES_FILE
    if not _GROUP_NAME_RE.fullmatch(group_name):
        raise ValueError(f"invalid bundle group name: {group_name}")
    if not _VERSION_RE.fullmatch(bundle_version):
        raise ValueError(f"invalid bundle_version: {bundle_version}")
    data = _read_json(path)
    scenes = _as_list(data.get("scenes"), "scenes.json.scenes")
    for index, item in enumerate(scenes):
        if not isinstance(item, dict):
            continue
        if item.get("key") != scene_key:
            continue
        groups = item.get("bundle_groups")
        if not isinstance(groups, list):
            legacy = item.get("bundle_version")
            groups = [{"name": "default",
                       "bundle_version": legacy if isinstance(legacy, str) else None}]
            item["bundle_groups"] = groups
        for group in groups:
            if not isinstance(group, dict):
                continue
            if group.get("name") == group_name:
                group["bundle_version"] = bundle_version
                break
        else:
            groups.append({
                "name": group_name,
                "bundle_version": bundle_version,
                "idle_enter": "slide",
                "transition": {
                    "type": "camera_switch",
                    "duration_ms": 300,
                },
            })
        scenes[index] = item
        break
    else:
        raise ValueError(f"unknown scene: {scene_key}")
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    return path
