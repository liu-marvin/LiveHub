"""验证 config/scene_events/*.json 与服务端调度中心实际支持事件完全对齐。"""
from __future__ import annotations

import json
from pathlib import Path

from broadcast_director import scene_registry
from broadcast_director.selector import GENERAL_AUDIO_INDEX
from tests import ab_support as S

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"

EXPECTED_GLOBAL_INTENTS = set(GENERAL_AUDIO_INDEX.keys())
EXPECTED_PRESET_INTENTS = [
    "user_enter",
    "user_like",
    "user_gift",
    "user_share",
    "user_follow",
    "",
]


def test_all_scene_event_libraries_align_with_scheduler_events() -> None:
    """config/scenes.json 注册的所有场景事件库均对齐调度中心支持的 5+1 事件。"""
    catalog = scene_registry.load_catalog(CONFIG_DIR)
    assert len(catalog.scenes) >= 6
    for scene in catalog.scenes:
        intents = [preset.intent for preset in scene.presets]
        assert intents == EXPECTED_PRESET_INTENTS, (
            f"scene {scene.key} intents mismatch: {intents}"
        )
        assert EXPECTED_GLOBAL_INTENTS.issubset(set(intents))


def test_talent_presets_all_dispatch_via_api_event(
    tmp_path: Path, monkeypatch,
) -> None:
    """talent 场景所有事件测试台预设发送到 POST /api/event 均能被调度中心真实受理。"""
    catalog = scene_registry.load_catalog(CONFIG_DIR)
    talent = catalog.get("talent")

    with S.open_configured_bundle_client(
        tmp_path, monkeypatch, keywords=("牵丝戏", "舞蹈"),
    ) as (state, versions, client):
        # 构造本地通用互动音频目录，覆盖 5 种全局事件
        gen_dir = tmp_path / "general_audio"
        gen_dir.mkdir(parents=True, exist_ok=True)
        for etype in EXPECTED_GLOBAL_INTENTS:
            (gen_dir / f"{etype}.mp3").write_bytes(b"ID3test-audio")
        state.general_audio_dir = gen_dir
        assert state.playout_executor is not None
        state.playout_executor._general_audio_dir = gen_dir

        # 先将状态机推进到 MAIN_LOOP
        assert state.scene_controller is not None
        with state.playout_executor.suppress_action_callback():
            actions = state.scene_controller.on_clip_finished(
                f"{versions[0]}-opening", "opening"
            )
        state.playout_executor.execute_actions(actions)

        # 验证 5 个全局互动事件（每个触发后复位播放窗口，避免 4s 播中防打断拦截下一条）
        for idx, preset in enumerate(talent.presets):
            if preset.intent == "":
                continue
            payload: dict[str, object] = {
                "source": "console",
                "kind": preset.key,
                "event_id": f"align-evt-{idx}",
                "text": preset.text,
                "intent": preset.intent,
            }
            if preset.intent == "user_like":
                payload["value"] = 10
            elif preset.intent == "user_gift":
                payload["value"] = 1

            # 模拟前一条互动音频已播完
            with state.playout_executor._lock:
                state.playout_executor._snapshot.audio.general_audio_event = None
                state.playout_executor._snapshot.audio.general_audio_ends_at_ms = 0

            resp = S.assert_ok(client.post("/api/event", json=payload))
            decision = resp["data"]["decision"]
            assert decision["status"] == "accepted", (preset, decision)
            assert decision["general_audio"] is True, (preset, decision)

        # 验证第 6 项 chat 预设（kind=chat, intent=""，包含“舞蹈”关键词）可触发跨 bundle 切换
        chat_preset = next(p for p in talent.presets if p.key == "chat")
        assert chat_preset.intent == ""
        chat_resp = S.assert_ok(client.post("/api/event", json={
            "source": "console",
            "kind": chat_preset.key,
            "event_id": "align-evt-chat",
            "text": chat_preset.text,
            "trigger_phrase": chat_preset.text,
        }))
        chat_decision = chat_resp["data"]["decision"]
        assert chat_decision["status"] == "accepted", (chat_preset, chat_decision)
        assert chat_decision["clips"] == [f"{versions[0]}-ending"]

    # 额外确认真实磁盘上的 v-general-live-interactive 包含全部 5 类全局事件
    general_manifest_path = ROOT / "bundles" / "v-general-live-interactive" / "manifest.json"
    if general_manifest_path.is_file():
        manifest = json.loads(general_manifest_path.read_text(encoding="utf-8"))
        triggers = {str(c.get("trigger_type") or "") for c in manifest.get("clips", [])}
        assert EXPECTED_GLOBAL_INTENTS.issubset(triggers)
