# Spec: Streaming Pipe Redesign — Single Scheduler, Pure Pipe, Mirror Preview

> 状态：已按当前实现同步（2026-12-09）。本文以已落地代码（`PlayoutExecutor` + `PlayoutClock` + `ObsPipeWorker` + 三通道 OBS + 常开 Web 镜像）、已确认决策 D1–D6 和 `tests/integration/test_streaming_pipe_e2e.py` 为准。
> 历史稿中的“两套调度器 / 前端本地选片 / `/api/stream/play` 仍可用”等描述已经失效，不得作为当前契约依据。

## 1. Problem Statement

旧实现把“推流开关”与“选片播放”揉在一起：

| 路径 | 旧行为 | 问题 |
|---|---|---|
| `/api/stream/play` | 直接调用 `streamer.play(clip_id)` | 绕过 `SceneController`，只播一片，调度器仍停在 `IDLE` |
| Web 预览 | 前端 `advancePlayback` / `pickTransitionClip` / 1s `followObs` 自行选片 | 与 OBS 不同步 |
| stop/start | 停止标志与续播状态混用 | stop 后守护误重启，restart 从头选片 |

目标态：**SceneController 是唯一调度器**；`start/stop` 只是 OBS 推流管道开关；Web 预览只消费 WebSocket 帧。

## 2. 目标架构

```text
/api/dyhub/callback ─┐
/api/event          ─┼→ _handle_event → SceneController.handle_user_event / handle_global_event
                     │                                  ↓ ScheduleAction[]
PlayoutClock (0.1s) ─┴→ on_clip_finished / 1s check_cold_scene(now_ms) ─┘
                                                    ↓
                                   PlayoutExecutor (唯一执行层)
                                 ↙                              ↘
                管道 A: WsHub (常开镜像)                管道 B: ObsPipeWorker (OBS 闸门)
          video_play / audio_play / general_audio         OBS_OFF → OBS_SYNCING → OBS_STREAMING
          audio_duck / audio_restore / status             双静音视频槽 + BGM/互动独立音频源
                                ↓
                      Web Preview 纯镜像 (双<video>+双<audio>)
```

- `POST /api/stream/start|stop` 只控制 OBS 推流管道开关（`obs_pipe_state`：`OBS_OFF → OBS_SYNCING → OBS_STREAMING → OBS_OFF`）；不阻塞或暂停调度器与 Web 预览。
- 所有 clip 切换必须经过 `SceneController → ScheduleAction → PlayoutExecutor.execute_action()`。
- `stop` 后调度器与 `PlayoutClock` 继续推进；`start` 后按 `PlayoutSnapshot` 游标对齐 OBS 视频与 BGM 通道并推流。
- `BundlePlaybackState` 状态循环为 `IDLE → OPENING → MAIN_LOOP → ENDING → TRANSITIONING → IDLE`；`current_clip_id` 是调度器侧 clip 真相源。

## 3. 模块边界

| 模块 | 允许 | 禁止 |
|---|---|---|
| `SceneController` + `BundlePlaybackState` | 决定播什么、何时切、为何切；产出 `ScheduleAction` | 直接操作 OBS；调用 `streamer.switch_bundle()`；启停推流 |
| `PlayoutExecutor` + `PlayoutClock` (`playout_executor.py`) | 维护内部时钟与 `PlayoutSnapshot`；无条件广播管道 A（Web）；按 `obs_pipe_state` 异步投递管道 B（OBS） | 自行选片；因 OBS 关闭停播 |
| `streamer` (`start_streaming` / `stop_streaming` / `switch_clip` / `apply_transition`) | 执行 OBS 三通道操作（双静音视频槽 + BGM/互动独立音频源）与推流开关 | 二次节流/打断拦截；选片；隐式 `StartStream` |
| `WsHub` | 线程安全广播 `video_play`/`audio_play`/`general_audio`/`audio_duck`/`audio_restore`/`status`/`alert` | 业务逻辑 |
| `ConsoleB.tsx` | 常开镜像消费 WS 帧（双静音 `<video>` + 双 `<audio>`）；受 `compliance_state` 暂停 | 本地选片、轮询 OBS、因 `OBS_OFF` 暂停预览 |

`obs_transition` 由 `PlayoutExecutor` 接线至 `streamer.apply_transition()`（可选触发 BGM 淡出与 Web `audio_duck`），随后执行 `switch_bundle` 激活目标 bundle。

## 4. 已确认决策

| 决策 | 落地状态 |
|---|---|
| D1 `/api/stream/play` 保留 422 硬废弃，旧 UI 迁到 `start`/`force_next` | 已落地 |
| D2 `StreamStartRequest` 移除 `clip_id`；人工干预只走 `force_next` | 已落地 |
| D3 全局音频只发一个 `play_general_audio` action，非阻塞，无重复 duck/restore | 已落地 |
| D4 `WsHub.publish` 保留外层 `ts`；`reason` 扩展待落地，见 §6.3 | 部分落地 |
| D5 `BundlePlaybackState.current_clip_id` 为直接字段，不引入 context | 已落地 |
| D6 `config/scenes.json` 是冷场策略与阈值唯一来源，manifest 仅回退 | 已落地 |

## 5. 验收标准 P1–P4

### P1 单一调度器

- 真实直播事件（`/api/dyhub/callback`）与 Web 模拟事件（`/api/event`）共用 `_handle_event`。
- 事件路径调用 `SceneController.handle_user_event()`，全局音频调用 `handle_global_event()`；事件路径不再主动触发冷场。
- 自然结束按 clip 身份分派：music 不重复触发冷场；ending 忽略；`MAIN_LOOP` 主片调 `on_main_clip_ended()`。
- 场景切换产出 `switch_bundle` action；`SceneController.switch_to_bundle()` 是唯一 bundle 激活路径。
- executor 禁止调用 `streamer.switch_bundle()`；禁止新增 `ScheduleAction.type`。

### P2 纯管道流

- `StreamStartRequest` 仅允许 `request_id` / `room_id`，`extra="forbid"`；传 `clip_id` 会被 422 拒绝。
- `post_stream_start` 先 `_ensure_scheduler_active()`，再打开 OBS 管道；`phase` 由调度器状态机提供，不在 streamer 中硬编码。
- `post_stream_stop` 调 `streamer.stop_streaming()`，置 `_RUNTIME.user_stopped=True`，不清 `_RUNTIME.current_clip`，不置 `manual_stop`。
- `supervise()` 同时尊重 `manual_stop` 与 `user_stopped`；`watch_media()` 的调度续播只看 `manual_stop`。
- 场景未配置时 `/api/stream/start` 返回 422 `scene not configured`，前端禁用开始按钮。

### P3 单帧与双驱动

- 一次事件产生的每个 clip 切换恰好一帧 `play`；`event_id` 取 `evt.dedup_id`，前端据此标记事件。
- 事件级 `request_id` 通过 `state._action_request_id` 注入 executor；不需要在 `decide()` 内二次发帧。
- `play_general_audio` 不进 `_action_collector`、不发 `play` 帧，避免前端收到 `general:*` 播放帧。
- 1s 常驻 tick 是冷场唯一触发入口；它先调 `SceneController.check_cold_scene()`，不依赖 `streaming`。
- tick 使用现有 `threading.Event` + daemon Thread + `finally` 中 `set()` / `join(timeout=1.0)` 模式。

### P4 Web 纯镜像

- `ConsoleB.tsx` 无 1s `followObs`、无 `obs.follow`、无 `outPose()` 本地预选、无 baseline/scene.switch/event.play/recover/manual 的 `playClip()` 直调。
- `video_play` / `audio_play` / `general_audio` / `audio_duck` / `audio_restore` / `status` 帧驱动双静音 `<video>` 与双 `<audio>`（BGM / 互动音频）常开镜像；推流开关仅控制 OBS 管道，不暂停 Web 预览（仅 `compliance_state !== "AI_LIVE"` 时暂停）。
- 推流启停按钮绑定 `stream?.obs_pipe_enabled ?? stream?.streaming`；点击解锁音频同时解锁 BGM 与互动 `<audio>`。
- `src/console/pages/dist` 已随 TSX 变化重建；生产页面由该目录提供。

## 6. API 与帧契约

### 6.1 Streaming Pipe API

`POST /api/stream/start`

```json
{ "request_id": "optional", "room_id": "optional" }
```

- 成功：返回 streamer 结果，附加 `phase` 与 `dyhub` 注册结果，并发布 `status` 帧。
- 失败：场景未配置 → 422 `scene not configured`；调度器无可用 bundle → 400；OBS 拒绝 → 422。

`POST /api/stream/stop`

```json
{ "request_id": "optional" }
```

返回 `{"streaming": false, "stopped": false|true}` 并发布 `status` 帧。

`POST /api/stream/force_next`

```json
{ "clip_id": "required", "reason": "manual_override", "request_id": "optional" }
```

向当前 machine 注入 `ScheduleAction(type="play_clip", clip_id=..., muted=True, request_id=...)`。

`POST /api/stream/play`：固定返回 422 `deprecated: use POST /api/stream/start instead (streaming pipe redesign)`；不再有隐式选片兜底。

Console shell（8765）把 `/api/stream/start`、`/api/stream/stop`、`/api/stream/force_next`、`/api/stream/play` 均代理到 B（8766）。

### 6.2 ScheduleAction

`type` 是 `Literal` 的 8 个值：

```text
play_clip | play_music | queue_ending | duck_music | restore_music |
play_general_audio | obs_transition | switch_bundle
```

字段包括 `clip_id`、`muted`、`is_music`、`loop`、`fade_in`、`fade_out`、`transition`、`target_bundle`、`duck_db`、`event_type`、`request_id`。

### 6.3 WebSocket 帧

`WsHub.publish(kind, data)` 统一在**外层**附加 `ts`（毫秒epoch）；`data` 内不再重复放 `ts`。前端 `PlaybackFrame` 只消费 `kind` 与 `data`，忽略外层 `ts`。

**`play` 帧**（每个 clip 切换恰好一帧）：

```json
{
  "kind": "play",
  "ts": 1704067200000,
  "data": {
    "clip_id": "v-scene-main-003",
    "room_id": "default",
    "event_id": "evt-123",
    "bundle_version": "v-scene-20240101",
    "reason": "main_loop"
  }
}
```

当前 `reason` 实际由 `execute_action()` 生成：

| 值 | 触发 |
|---|---|
| `ending` | `queue_ending` |
| `music` | `play_music` |
| `opening` | 当前 machine phase 为 `opening` 时的 clip 动作 |
| `main_loop` | 其余 clip 动作，包括 `force_next` 与自然续播 |

> **D4 已知差距（按当前代码记录）**：`event` / `cold` / `manual`（以及 `manual_override`）目前只作为调度触发原因、请求字段或内部参数存在，未透传到 `play.data.reason`；用户已确认本次按当前代码写规格，不把这三个值写成已发帧值。

**`status` 帧**（状态变化时立即发布；推流中每秒一次）：

```json
{
  "kind": "status",
  "ts": 1704067200000,
  "data": {
    "streaming": true,
    "mode": "live",
    "current_clip": "v-scene-main-003",
    "media_cursor_ms": 1500,
    "media_state": "PLAYING",
    "bundle_version": "v-scene-20240101",
    "phase": "main_loop",
    "rtmp_endpoint_redacted": "rtmp://... <redacted>",
    "started_at_ms": 1704067200000,
    "restart_count": 0
  }
}
```

**`alert` 帧**：用于 action 失败、`obs_transition_unhandled`、审计降级等；不得用 `{"accepted": true}` 代替真实执行。

## 7. E2E 场景（帧级）

唯一验收文件：`tests/integration/test_streaming_pipe_e2e.py`。使用真实 lifespan + `TestClient` + `SceneController` + `ActionExecutor` + `WsHub`，OBS 用 mock，不依赖 Playwright（web 无该依赖）。

1. **冷启动** — `/api/stream/start` → OBS streaming，SceneController `MAIN_LOOP`；`play` 帧依次为 opening/music/main。
2. **stop / resume** — stop 后 OBS stopped、调度仍 `MAIN_LOOP`、`user_stopped=True`；6s 不自动重开；再次 start 后 `user_stopped=False` 并从当前 clip 续播。
3. **事件单帧（双入口）** — `/api/event` 与 `/api/dyhub/callback` 均返回 `decision.status == "accepted"`；每个入口只产生对应的一帧 `play`，`event_id` 与请求 id 一致。
4. **冷 tick 切 bundle** — 音乐剩余低于阈值 → 1s tick → `switch_bundle` action → 新 bundle 的 opening/music `play` 帧；触发入口只有 tick。
5. **force_next** — 注入 `play_clip` action → 恰好一帧 `play`，`clip_id` 与 `event_id` 匹配请求。

预览镜像验证按 issue 13 降级为帧级断言：后端 `play`/`status` 帧已覆盖；浏览器级 WYSIWYG 未自动化。

## 8. 冷场策略与全局音频

- `config/scenes.json` 中每个场景的 `cold_scene_strategy`、`cold_scene_config`、`cold_scene_trigger_ms`、`cold_scene_min_interval_ms` 是唯一来源；manifest 值仅作回退。
- `SceneConfig` 解析并暴露这些字段；热更新写回 `config/scenes.json` 后重载 catalog。
- `check_cold_scene()` 由 1s tick 唯一调用；事件路径不再检查冷场，music 自然结束也不重复触发。
- `BundlePlaybackState.on_global_event()` 仅在 `OPENING` / `MAIN_LOOP` 活跃态产出单个 `play_general_audio` action；`PlayoutExecutor` 同步广播 `general_audio` + `audio_duck` 帧并异步投递 OBS 独立音频源，到期后由 `PlayoutClock` 双路发 `audio_restore` 恢复 BGM 音量（不再依赖 OBS `MEDIA_ENDED`）。

## 9. 验证状态

```bash
PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_streaming_pipe_e2e.py -q
# 5 passed, 1 warning in 0.36s

PYTHONPATH=src .venv/bin/python scripts/guard_all.py
# RESULT: ALL PASS

npx tsc --noEmit -p web/tsconfig.json
# exit 0

npm run build
# success -> src/console/pages/dist/assets/index-CIwZpi6L.js
```

测试债清理后全量测试已全绿：`599 passed, 103 skipped, 1 warning in 6.05s`。跳过项均为真实后端/真机条件未配置时的显式 skip，不作通过声明。E2E 文件单独 ruff 检查通过；全仓 ruff 仍有 286 条历史错误，本次改动未新增 lint 错误。

## 10. Out of Scope

DyHub 进程本身、System A、合规闸门/SAFE 终态、bundle 导入/回滚、AI 标签/XMP、数据库 schema 均不在本规格改动范围。本文不恢复历史 docs 树，也不把 `.scratch/` 中已作废的中间态分析作为依据。
