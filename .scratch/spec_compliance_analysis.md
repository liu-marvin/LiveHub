> **已作废（2026-12-08）**：本文基于改造中间态，评分与“违规”结论已过时，且与已确认决策（D1–D6）及当前 E2E 结果矛盾，仅作历史记录，禁止作为当前合规依据。当前以 `.scratch/streaming-pipe-redesign/issues/`、已落地的代码与 E2E 为准。

# 规格合规性深度分析：当前实现 vs `streaming-pipe-redesign.md`

> 基准文档：`docs/specs/streaming-pipe-redesign.md`（与粘贴文本一致）
> 分析对象：`streaming-pipe-redesign` 分支当前代码

---

## 总体评分：⚠️ **65% 合规**（架构骨架到位，边界与细节多处渗漏）

| 维度 | 合规度 | 关键偏差数 |
|------|--------|-----------|
| 核心组件职责分离 | 75% | 3 处边界渗漏 |
| ScheduleAction 契约 | 60% | 缺字段、类型不符、分支缺失 |
| Streaming Pipe API | 70% | 路由缺失、选片入口残留、phase 硬编码 |
| WebSocket 帧格式 | 90% | reason 值集不全 |
| 状态机生命周期 | 80% | TRANSITIONING 未用、_clip_ended_hook 失效 |
| 前端纯镜像 | 55% | 仍有 5 处直调、1s 轮询自播 |
| 迁移验收标准 | 40% | P1-P4 均有未达标项 |
| E2E 场景 | 30% | 仅骨架，旧测试冲突 |

---

## 逐条对照表

### 1. 核心原则（文档第 3-15 行）

| 规格要求 | 当前实现 | 判定 | 证据 |
|---------|---------|------|------|
| SceneController：唯一调度器，决定播什么/何时切/为什么切，**不碰 OBS、不启停推流** | ⚠️ 部分违规 | **违规**：`/api/scene/switch` 直接 `switch_to_bundle`、不产出 `switch_bundle` action；`ColdSceneEngine` (V1) 仍完整残留并可被调用 | `api.py:2328-2347`、`:2463`、`bundle_state_machine.py:62-371` |
| Action Executor：执行 ScheduleAction，**零调度逻辑、不选片** | ⚠️ 两处实现漂移 | **违规**：两处 `_on_action_callback` 复制粘贴，第二处缺 `_action_collector` 导致场景切换后事件路径恒判 `unmatched`；缺 `play_general_audio` 分支；`obs_transition` 假成功 | `api.py:1050` vs `:2373`、`:1131-1133`、`:1117-1120`、`:1704-1709` |
| Streaming Pipe：start/stop 仅控 OBS 推流开关，**完全不选片、不切片** | ❌ 违规 | **违规**：`start_streaming` 内 `switch_clip(first_clip_id)` 读 manifest 音频/可打断配置（属于选片逻辑）；`api.py:2559-2569` 允许 `clip_id` 注入 `play_clip` | `streamer.py:1083-1097`、`:279-389`、`api.py:2559-2569` |
| Web Preview：WS 镜像，**零本地调度** | ❌ 违规 | **违规**：5 处直调 `playClip`（baseline/scene.switch/event.play/recover/manual）、1s `followObs` 轮询自播、`outPose` 本地预选 | `ConsoleB.tsx:444`、`:890`、`:930`、`:1001`、`:1177-1181`、`:453-510`、`:385-390` |

---

### 2. ScheduleAction 契约（文档第 73-94 行）

| 字段 | 规格 | 当前实现 | 判定 |
|------|------|---------|------|
| `type` | `Literal["play_clip","play_music","queue_ending","obs_transition","switch_bundle","duck_music","restore_music","play_general_audio"]` | `str` | ❌ 无类型约束 |
| `clip_id` | `Optional[str]` | ✅ | ✅ |
| `muted` | `bool = False` | ✅ | ✅ |
| `is_music` | `bool = False` | ✅ | ✅ |
| `loop` | `bool = False` | ✅ | ✅ |
| `fade_in` | `bool = False` | ✅ | ✅ |
| `fade_out` | `bool = False` | ✅ | ✅ |
| `transition` | `str = "crossfade"` | ✅ | ✅ |
| `target_bundle` | `Optional[str]` | ✅ | ✅ |
| `duck_db` | `float = -12.0` | ✅ | ✅ |
| `event_type` | `Optional[str]` | ✅ | ✅ |
| `request_id` | `Optional[str]` | ❌ **缺失** | ❌ |

**执行器分支缺失**：
- `play_general_audio` 两处 `_on_action_callback` 无分支 → 落入 `Unknown action type` 警告
- `obs_transition` 直接返回 `{"accepted": True}` 无实际 OBS 操作

---

### 3. Streaming Pipe API（文档第 95-116 行）

| 接口 | 规格要求 | 当前实现 | 判定 | 关键偏差 |
|------|---------|---------|------|---------|
| `POST /api/stream/start` | 1. 无 bundle → `enter_initial_bundle()`<br>2. 配置 OBS<br>3. StartStreaming<br>4. 发 status `{streaming:true, current_clip...}` | ✅ 基本流程到位 | ⚠️ | 1. **Console 路由缺失** → 404（`routes.py:57-60`）<br>2. `first_clip` 取自 `streamer._RUNTIME.current_clip` 而非 `BundlePlaybackState.context.current_clip_id`（后者恒 None）<br>3. `phase` 硬编码 `"main_loop"`（`streamer.py:1123`）<br>4. 允许 `clip_id` 注入 `play_clip`（文档说管道完全不选片）<br>5. 场景未配置返回 400 而非 422 `scene not configured` |
| `POST /api/stream/stop` | 1. StopStreaming<br>2. 发 status `{streaming:false}`<br>**调度继续跑** | ⚠️ 流程到位但**被 supervise() 破坏** | ❌ | `stop_streaming` 未置 `manual_stop=True`；`supervise()` 每 3s 检测 `_obs_streaming() is False` 即 `play(last_clip_id)` 重开推流（`streamer.py:1257-1268`、`:1166-1168`） |
| `POST /api/stream/force_next` | 注入 `play_clip` action 走调度器 | ✅ 基本到位 | ⚠️ | 缺 `request_id` 传递给 action；`reason` 被忽略 |
| `POST /api/stream/play` | **废弃或重定义为 force_next_clip** | ❌ 直接 422 | ⚠️ | 文档 6.2 要求「保留兼容层：内部转 start + 可选 force_next_clip」；issue 10 与代码直接 422。三处口径不一致 |

---

### 4. WebSocket 帧格式（文档第 117-141 行）

| 帧类型 | 规格字段 | 当前实现 | 判定 | 偏差 |
|--------|---------|---------|------|------|
| `play` | clip_id, event_id, bundle_version, reason, ts | ✅ 全字段 | ✅ | `reason` 值集仅 4 个（`opening/music/ending/main_loop`），缺 `event/cold/scene_switch/manual_override` |
| `status` | streaming, current_clip, media_cursor_ms, media_state, bundle_version, phase | ✅ 全字段 + 更多 | ✅ | 无 |
| `alert` | kind, ... | ✅ 有实现 | ✅ | 无 |

---

### 5. 状态机生命周期（文档第 144-178 行）

| 规格要求 | 当前实现 | 判定 | 偏差 |
|---------|---------|------|------|
| `BundlePhase` 五态：IDLE/OPENING/MAIN_LOOP/ENDING/TRANSITIONING | ✅ 定义齐全 | ✅ | `TRANSITIONING` 从未赋值，生命周期退化为 `IDLE→MAIN_LOOP` |
| `_ensure_scheduler_active`：无 machine 或 IDLE → `enter_initial_bundle()` | ✅ 实现到位 | ✅ | phase 检查用 `getattr(machine.phase, "value", str(...))`，V1/V2 混用风险 |
| `enter_initial_bundle()` 后进入 `MAIN_LOOP` | ✅ | ✅ |  |
| `current_machine.context.current_clip_id` 作为真相源 | ❌ **该字段不存在/恒 None** | ❌ | `BundlePlaybackState` 无 `context` 属性，`get_state_info()` 返回 `"current_clip_id": None`（`bundle_playback_state.py:339`） |
| `_clip_ended_hook` 推进自然续播 | ❌ **失效** | ❌ | 调用不存在的 `on_clip_ended` 被空 except 吞掉（`api.py:1211-1239`）；`_CLIP_SWITCH_HOOK` 从未被调用（`streamer.py:57`、`:80-83`） |

---

### 6. 前端纯镜像（文档第 181-208 行）

| 规格要求 | 当前实现 | 判定 | 具体违规点 |
|---------|---------|------|-----------|
| 删除 `advancePlayback/pickTransitionClip/pickColdFieldClip/shouldTriggerColdField/enqueuePending/queueRef/冷场定时器` | ✅ 已删 | ✅ |  |
| `ws.onmessage`：`play` 帧 → `playClip(clip_id, 'mirror')` | ✅ | ✅ |  |
| `status` 帧 → `setStreaming` + `streaming && current_clip !== current` → `playClip('sync')` | ❌ **未 `setStream`**，UI 推流状态靠轮询 | ❌ | `ConsoleB.tsx:669-705` 仅同步 `obsClockRef`、暂停视频，未 `setStream(snapshot)` |
| 预加载仅 `load()` 不播放 | ✅ `preloadNextClip` 仅 `load()` | ✅ |  |
| UI 仅：场景切换、事件注入、stream start/stop、紧急制动 | ❌ 仍有手动下拉框 `onChange → playClip('manual')` | ❌ | `ConsoleB.tsx:1177-1181` |
| 无本地预选下一片 | ❌ `outPose()` 本地预选下一片预加载 | ❌ | `ConsoleB.tsx:385-390` |
| 无 1s 轮询自播 | ❌ `followObs` 1s 轮询 `playClip(...,'obs.follow')` | ❌ | `ConsoleB.tsx:453-510` |

---

### 7. 迁移验收标准（文档第 211-223 行）

| Phase | 规格验收标准 | 当前状态 | 缺口 |
|-------|-------------|---------|------|
| **P1: Action Executor 完善** | 事件/冷场/场景切换 → 前端收到 play → 预览同步 | ⚠️ 部分 | 两处 `_on_action_callback` 漂移、缺 `play_general_audio`、缺 collector、场景切换不产出 action |
| **P2: Streaming Pipe 重构** | 点"开始推流" → OBS 推流；点"停止" → 停止；调度不受影响 | ❌ **阻断** | Console 路由缺失 → 404；stop 后 ~3s 被 supervise 重开 |
| **P3: 调度器自激活** | 无推流时点"开始" → 从 opening/music/main 正确续播 | ⚠️ 基本 | `first_clip` 取错源、phase 硬编码、current_clip_id 无真相源 |
| **P4: 前端纯镜像** | 预览 100% 跟随 OBS；手动选片仅预加载 | ❌ | 5 处直调、1s 轮询、手动下拉框直播、status 未驱动 UI |

---

### 8. 兼容性与风险（文档第 227-239 行）

| 风险 | 规格缓解 | 当前实现 | 判定 |
|------|---------|---------|------|
| 现有前端调用 `/api/stream/play` | 保留兼容层：内部转 start + 可选 force_next_clip | 直接 422 | ❌ 口径冲突（文档 vs issue 10 vs 代码） |
| 场景未配置时 start 行为 | 返回 422 "scene not configured" | 返回 400 "scene_controller not initialized" | ❌ |
| 手动切片需求 | 新增 `/api/stream/force_next` 发 play_clip action | ✅ 有实现 | ⚠️ 缺 request_id/reason 透传 |
| 性能：每帧 play 推送 | 仅切片时推送；status 1s/帧含 cursor | ✅ | ✅ |

---

### 9. E2E 验收场景（文档第 243-271 行）

| 场景 | 规格步骤 | 当前测试覆盖 | 判定 |
|------|---------|-------------|------|
| **1. 冷启动推流** | start → OBS 推流 opening→music→main_loop → 前端同步 | ❌ 无完整 E2E | 仅 `test_e2e_integration.py` 骨架，旧测试仍断言 `/api/stream/play` 成功（`tests/unit/test_dyhub_bridge.py:178`、`tests/unit/test_generation_streaming.py:169-170`） |
| **2. 推流中停止再开始** | stop → OBS 停止，调度继续 → start → 续播/从头 → 前端同步 | ❌ | supervise 会在 stop 后自动重开，场景天然失败 |
| **3. 推流中事件触发切片** | event → 选片 → action → OBS 切片 → ws play → 前端同步 | ⚠️ 单元测试通过但集成未验证 | `_action_collector` 缺失导致事件路径判 unmatched |
| **4. 冷场自动切换** | 音乐剩余<阈值 → check_cold_scene → switch_bundle → 新 opening+music → 前端同步 | ⚠️ 单元测试通过 | V1 `ColdSceneEngine` 残留可能干扰 |
| **5. 手动切片** | force_next → action → OBS 切片 → 前端同步 | ✅ 单元测试通过 | 缺 request_id 透传 |

---

## 根因归纳：三大结构性缺陷

### 缺陷 1：Console 代理层未同步（阻断级）
- `src/console/routes.py` 仍按旧接口注册，新增 `start/force_next` 走兜底 `local_api` → 404
- **影响**：前端「开始推流」按钮在任何环境（dev/prod）必现 404

### 缺陷 2：`supervise()` 与 `stop_streaming` 语义冲突（功能级）
- `stop_streaming` 明确保留 `last_clip_id`、不置 `manual_stop=True`，**意图是「调度继续、仅关管道」**
- `supervise()` 逻辑：`_obs_streaming() is False` 即 `play(last_clip_id)` 重开，**把「管道关闭」误判为「意外中断」**
- **影响**：用户点「停止」后 ~3s 推流自动恢复，E2E 场景 2 不可能通过

### 缺陷 3：双实现并存导致边界模糊（架构级）
| 双实现对 | 文件 | 后果 |
|---------|------|------|
| `BundlePlaybackState` V1 vs V2 | `bundle_state_machine.py` (V1 兼容层) vs `bundle_playback_state.py` (V2) | phase 枚举不一致（`OPENING` vs `ENTERING`）、reason 推导错误、测试依赖旧接口 |
| `_on_action_callback` ×2 | `api.py:1050` (lifespan) vs `:2373` (scene_switch 内部) | 行为漂移：第二处缺 collector、缺 `play_general_audio`、`obs_transition` 假成功 |
| `ColdSceneEngine` (V1) vs `SceneController.check_cold_scene` (V2) | `bundle_state_machine.py:62-371` vs `bundle_state_machine.py:496-507` | 两套冷场逻辑并存，可能竞争触发 |

---

## 修复路线图（按依赖序）

### Phase 0：解除阻断（≤2h）
1. `src/console/routes.py` 补 `/api/stream/start`、`/api/stream/force_next` → `"B"` 规则
2. `streamer.py`：`stop_streaming` 置 `manual_stop=True`（或新增 `_RUNTIME.user_stopped`），`supervise()` 判断该标记**不**重开
3. 验证：`curl POST /api/stream/start` → 200；stop 后等 5s OBS 不自动恢复

### Phase 1：收口边界（1-2d）
1. 删除 `bundle_state_machine.py` V1 兼容层，全量迁移到 `bundle_playback_state.py` V2
2. 合并两处 `_on_action_callback` 为单一实现，补 `play_general_audio`、collector、真 `obs_transition`
3. `streamer.play()` → `_play_first_clip()` 私有化
4. `GeneralAudioManager`、`/api/scene/switch`、`ColdSceneEngine` 全部改产出 `ScheduleAction`
5. `ScheduleAction` 加 `request_id`、`Literal` 类型
6. `BundlePlaybackState` 加 `context.current_clip_id` 真相源
7. 场景未配置返回 422 `scene not configured`

### Phase 2：前端纯镜像（0.5d）
1. 删 `followObs` 1s 轮询，status 帧驱动 `setStream` + `streaming===true` 时同步 `playClip`
2. 手动下拉框 `onChange → preloadNextClip`，删 `baseline`/`scene.switch`/`event.play`/`recover` 直调
3. 补「推流未开始」overlay

### Phase 3：测试与 E2E（1d）
1. 同步旧测试预期 422，清理 `src/console/pages/app.js`
2. 补齐 5 个 E2E 场景（在 `tests/integration/test_e2e_integration.py`）

---

## 立即可执行的验证命令

```bash
# 1. 验证 Console 路由阻断
curl -s -X POST http://127.0.0.1:8765/api/stream/start \
  -H 'Content-Type: application/json' -d '{}'
# 期望：200 accepted（当前必现 404 "no console route implemented"）

# 2. 验证 stop 后不自动恢复（需先启动服务并开始推流）
curl -s -X POST http://127.0.0.1:8765/api/stream/stop \
  -H 'Content-Type: application/json' -d '{}'
# 等待 5s，观察 OBS 推流状态不自动恢复（当前会在 ~3s 内自动恢复）

# 3. 运行核心测试套件
PYTHONPATH=src .venv/bin/python -m pytest \
  tests/test_bundle_state_machine.py \
  tests/test_manifest_fields.py \
  tests/test_scheduling_isolation.py \
  tests/test_three_layer_fallback.py \
  tests/test_smooth_transition.py -q
# 当前：46 passed（但测试的是旧接口/V1 兼容层）
```

---

## 结论

**当前实现符合「架构骨架」，但「运行时边界」未真正建立**。三大结构性缺陷（Console 路由缺失、supervise 语义冲突、双实现并存）导致核心 E2E 场景在静态层面就跑不通。建议按上述 Phase 0-3 顺序修复，Phase 0 完成后即可解除阻断，其余可并行推进。